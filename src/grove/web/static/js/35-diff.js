/* Grove dashboard: the code diff.
   The overlay that covers the page to show what a task changed: the files as a tree, the hunks unified or side
   by side with coloured code, a delivered file in full. */
(function (G) {
  "use strict";
  const { esc, region, route, store, api, icon, fmtNum } = G;
  const views = G.views;
  const detail = G.detail;
  const k = detail.keyOf;

  function codeOf(ln, lang) {
    const segs = ln.segs && ln.segs.length ? ln.segs : [[ln.text ?? "", false]];
    // Within a changed line the parts that changed are marked, each coloured on its own
    return segs
      .map(([text, changed]) =>
        changed ? `<span class="intra">${detail.highlight(text, lang)}</span>` : detail.highlight(text, lang),
      )
      .join("");
  }

  function unifiedLines(h, lang) {
    const rows = (h.lines || [])
      .map((ln) => {
        const sign = ln.kind === "add" ? "+" : ln.kind === "del" ? "−" : " ";
        return `<div class="dl-u ${esc(ln.kind)}"><span class="ln">${esc(ln.old_no ?? "")}</span><span class="ln">${esc(ln.new_no ?? "")}</span><span class="sg">${sign}</span><code>${codeOf(ln, lang)}</code></div>`;
      })
      .join("");
    return `<section class="dl-hunk" data-hunk><div class="dl-u hunk"><span class="ln"></span><span class="ln"></span><span class="sg"></span><code>${esc(h.header || "")}</code></div>${rows}</section>`;
  }

  function splitLines(h, lang) {
    const rows = [];
    for (const ln of h.lines || []) {
      if (ln.kind === "add")
        rows.push(
          `<div class="sbs-row"><span class="sbs-ln"></span><div class="sbs-cell"></div><span class="sbs-ln">${esc(ln.new_no ?? "")}</span><div class="sbs-cell add"><code>${codeOf(ln, lang)}</code></div></div>`,
        );
      else if (ln.kind === "del")
        rows.push(
          `<div class="sbs-row"><span class="sbs-ln">${esc(ln.old_no ?? "")}</span><div class="sbs-cell del"><code>${codeOf(ln, lang)}</code></div><span class="sbs-ln"></span><div class="sbs-cell"></div></div>`,
        );
      else
        rows.push(
          `<div class="sbs-row"><span class="sbs-ln">${esc(ln.old_no ?? "")}</span><div class="sbs-cell"><code>${codeOf(ln, lang)}</code></div><span class="sbs-ln">${esc(ln.new_no ?? "")}</span><div class="sbs-cell"><code>${codeOf(ln, lang)}</code></div></div>`,
        );
    }
    return `<section class="dl-hunk" data-hunk><div class="sbs-row sbs-hunk"><span class="sbs-ln"></span><div class="sbs-cell hunk" style="grid-column:2 / -1"><code>${esc(h.header || "")}</code></div></div>${rows.join("")}</section>`;
  }

  // The files of a diff as a tree of folders
  function fileTree(files, current) {
    const root = { dirs: {}, files: {} };
    files.forEach((f) => {
      const parts = String(f.path).split("/");
      let node = root;
      parts.slice(0, -1).forEach((p) => {
        node.dirs[p] = node.dirs[p] || { dirs: {}, files: {} };
        node = node.dirs[p];
      });
      node.files[parts[parts.length - 1]] = f;
    });
    const walk = (node, prefix) =>
      Object.entries(node.dirs)
        .map(
          ([name, v]) =>
            `<details class="df-dir" open data-key="dir:${esc(prefix + name)}"><summary>${icon("chevron-down", 13)}<span class="df-name">${esc(name)}</span></summary><div class="df-kids">${walk(v, `${prefix + name}/`)}</div></details>`,
        )
        .join("") +
      Object.entries(node.files)
        .map(([name, f]) => {
          const on = current === f.path;
          return `<button type="button" class="diff-file-btn${on ? " on" : ""}" data-key="df:${esc(f.path)}" data-select-diff-file="${esc(f.path)}" title="${esc(f.path)}"><span class="df-name">${esc(name)}</span><span class="df-n"><span class="add-num">+${esc(f.additions)}</span> <span class="del-num">−${esc(f.deletions)}</span></span></button>`;
        })
        .join("");
    return walk(root, "");
  }

  // The files a task changed, as its detail lists them with their hunks (the offline page carries the same detail)
  const diffFilesOf = (d) => (Array.isArray(d.parsed_diff) ? d.parsed_diff : []);

  function fileHeader(f, taskId, fileOnly, isFull = false) {
    let action = "";
    if (!fileOnly) {
      const toggle = isFull
        ? `<button type="button" class="btn-ctl on" data-close-full-file="1" title="返回差异视图">${icon("chevron-left", 14)}返回差异</button>`
        : `<button type="button" class="btn-ctl" data-open-full-file="${esc(f.path)}" data-task="${esc(taskId)}" title="看这个文件改完之后的全文">${icon("file", 14)}完整文件</button>`;
      const dl = G.fileDownloadLink(taskId, f.path);
      action = `<span class="df-n"><span class="add-num">+${esc(f.additions)}</span> <span class="del-num">−${esc(f.deletions)}</span></span>${toggle}${dl}`;
    }
    return `<div class="diff-pane-h" data-file-head="${esc(f.path)}">
      <span class="df-path mono">${icon("file", 14)}${esc(f.path)}</span>
      ${action}
    </div>`;
  }

  // What the diff view is open on, read from the address
  function diffOpening(r, files) {
    const current = r.get("diff");
    const fileOnly = r.get("file") === "1";
    const full = r.get("full") === "1" && current;
    return {
      mode: r.get("mode") === "split" ? "split" : "unified",
      current,
      fileOnly,
      full,
      // A file shows on its own; all of them together when asked for, or when there is only one
      showAll: fileOnly || full ? false : !current || r.get("all") === "1" || files.length === 1,
    };
  }

  // Full texts of delivered files, read when a person asks for one
  const fullFiles = new Map();
  const fk = (taskId, path, source) => k(`${taskId}|${source || ""}|${path}`);

  async function ensureFullFile(taskId, path, seq, source) {
    const key = fk(taskId, path, source);
    if (fullFiles.has(key)) return fullFiles.get(key);
    const res = await api.file(taskId, path, source);
    if (store.loadSeq !== seq) return null;
    const content = res && res.content !== undefined ? res.content : "";
    fullFiles.set(key, res && res.archived && !content ? "（离线归档没有带上这个文件）" : content);
    return content;
  }

  detail.loadFullFile = ensureFullFile;
  detail.fullFileOf = (taskId, path, source) => fullFiles.get(fk(taskId, path, source));
  // How many files were read whole, for the page to know whether a load read anything
  detail.filesRead = () => fullFiles.size;

  // A delivered file, whole
  function fullFilePane(taskId, path) {
    const content = fullFiles.get(fk(taskId, path, "deliverable")) ?? "";
    const dl = G.fileDownloadLink(taskId, path, { source: "deliverable" });
    return `<div class="diff-pane-h"><span class="df-path mono">${icon("file", 14)}${esc(path)}</span><span class="df-n">${fmtNum(String(content).split("\n").length)} 行</span>${dl}</div><div class="full-file"><pre class="code-full">${detail.highlight(String(content), detail.langOf(path))}</pre></div>`;
  }

  // One file of the diff: its header, then its hunks, or its whole new text where that was asked for and read
  function diffFileSection(f, taskId, opening, wholeText) {
    const lang = detail.langOf(f.path);
    const isFull = wholeText !== undefined;
    const body = isFull
      ? `<div class="full-file"><pre class="code-full">${detail.highlight(String(wholeText), lang)}</pre></div>`
      : (f.hunks || []).map((h) => (opening.mode === "split" ? splitLines(h, lang) : unifiedLines(h, lang))).join("");
    const anchor = esc(f.path.replace(/[^A-Za-z0-9_-]/g, "_"));
    return `<section class="dl-file${f.path === opening.current ? " is-current" : ""}" data-key="file:${esc(f.path)}" id="df-${anchor}">
                ${fileHeader(f, taskId, false, isFull)}
                ${body}
              </section>`;
  }

  // What the diff shows: one file whole, the hunks of one file or of all of them, or why there is nothing to show
  function diffPane(d, taskId, files, opening) {
    if (opening.fileOnly && opening.current) return fullFilePane(taskId, opening.current);
    if (!files.length) {
      const singleFile = d.kind === "agent" && (d.deliverables || []).some((x) => x.exists);
      return `<div class="state state-in-card">${icon("file", 32)}<h2>没有代码改动</h2><p>${singleFile ? "单文件模式不产生 Git 差异，这一步的改动就是交付文件，在任务页的「交付文件」里可以点开看全文。" : "这个任务没有留下改动。"}</p></div>`;
    }
    const shown = opening.showAll ? files : files.filter((f) => f.path === opening.current);
    if (!shown.length) return `<div class="state state-in-card">${icon("file", 32)}<h2>选一个文件</h2></div>`;
    return shown
      .map((f) => {
        const wholeText =
          opening.full && f.path === opening.current ? fullFiles.get(fk(taskId, f.path, null)) : undefined;
        return diffFileSection(f, taskId, opening, wholeText);
      })
      .join("");
  }

  // The pane's markup, remembered by what it was made of. A redraw that changes nothing for the overlay re-uses
  // it: the region's fingerprint is the same, so morphdom leaves the thousands of diff lines alone. The task's
  // own object stands in its key, so a task whose detail was read again makes the pane anew.
  const paneCache = { task: null, opening: "", whole: undefined, html: "" };

  function diffPaneCached(d, taskId, files, opening) {
    const whole =
      opening.current && (opening.full || opening.fileOnly)
        ? fullFiles.get(fk(taskId, opening.current, opening.fileOnly ? "deliverable" : null))
        : undefined;
    const openingKey = JSON.stringify(opening);
    if (paneCache.task === d && paneCache.opening === openingKey && paneCache.whole === whole) return paneCache.html;
    paneCache.task = d;
    paneCache.opening = openingKey;
    paneCache.whole = whole;
    paneCache.html = region(diffPane(d, taskId, files, opening), 'data-key="diff-pane"');
    return paneCache.html;
  }

  function topDownloadControls(taskId, files, opening) {
    if (opening.fileOnly && opening.current) {
      return G.fileDownloadLink(taskId, opening.current, { source: "deliverable", label: "下载文件" });
    }
    const patchUrl = files.length ? api.patchDownloadUrl(taskId) : "";
    return patchUrl
      ? `<a class="btn-ctl" href="${esc(patchUrl)}" download="${esc(`${taskId}.patch`)}" title="下载整个任务的 Git 差异补丁">${icon("download", 14)}下载补丁</a>`
      : "";
  }

  function diffOverlayHTML() {
    const r = route.current;
    const open = detail.covered() && r.get("view") === "diff";
    const shell = `<div id="diff-overlay" class="overlay diff-view" role="dialog" aria-label="代码差异"${open ? "" : " hidden"}>`;
    if (!open) return `${shell}</div>`;
    const taskId = r.taskId;
    const d = detail.taskOf(taskId);
    if (!d) return `${shell}<div class="state">${icon("file", 32)}<h2>读取中</h2></div></div>`;
    const files = diffFilesOf(d);
    const opening = diffOpening(r, files);
    const stat = files.reduce(
      (acc, f) => ({ a: acc.a + Number(f.additions || 0), d: acc.d + Number(f.deletions || 0) }),
      { a: 0, d: 0 },
    );
    const title = opening.fileOnly ? "文件全文" : "代码改动";
    const sub = opening.fileOnly
      ? ""
      : `${fmtNum(stat.a)} 行新增，${fmtNum(stat.d)} 行删除，${fmtNum(files.length)} 个文件`;
    const split = opening.mode === "split";
    const many = files.length > 1 && !opening.fileOnly && !opening.full;
    return `${shell}
      <div class="ov-top">
        ${detail.backButton()}
        <div class="ov-crumb"><span class="ov-name" title="${esc(views.taskLabel(d))}">${esc(views.taskLabel(d))}</span><span class="ov-sep" aria-hidden="true">›</span><h2 class="ov-title">${esc(title)}</h2><span class="ov-sub">${esc(sub)}</span></div>
        <div class="ov-ctl">
          ${opening.fileOnly ? "" : detail.choice("差异的显示方式", "统一", 'data-diff-mode="unified"', "并排", 'data-diff-mode="split"', split)}
          ${many ? `<button type="button" class="btn-ctl${opening.showAll ? " on" : ""}" data-diff-all="${opening.showAll ? "0" : "1"}" aria-pressed="${opening.showAll}">${opening.showAll ? "逐个文件" : "全部文件"}</button>` : ""}
          ${topDownloadControls(taskId, files, opening)}
          ${detail.copyLinkBtn()}
        </div>
      </div>
      <div class="ov-body">
        <aside class="diff-files" aria-label="改动的文件">${opening.fileOnly ? "" : fileTree(files, opening.current)}</aside>
        <div class="diff-pane" data-diff-pane>${diffPaneCached(d, taskId, files, opening)}</div>
      </div>
    </div>`;
  }
  views.diffOverlay = diffOverlayHTML;

  // ---------- clicks on the diff ----------

  // A file a task delivered, read in full. The address changes once the file has been read, and only if the
  // page is still the one the click was made on: a click's result must not land on a page opened since
  async function openDeliveredFile(el) {
    const relPath = el.getAttribute("data-open-file");
    const taskId = route.current.taskId;
    const clickedOn = store.loadSeq;
    if (relPath && taskId) {
      await ensureFullFile(taskId, relPath, clickedOn, "deliverable");
      if (store.loadSeq === clickedOn)
        detail.openView({ view: "diff", diff: relPath, file: "1", full: null, mode: null, dispatch: null });
    }
  }

  function openDiff(el) {
    const taskId = el.getAttribute("data-open-diff");
    const fileHint = el.getAttribute("data-diff-file");
    if (!taskId) return;
    if (route.current.view !== "task" || route.current.taskId !== taskId) {
      if (detail.openTaskView) detail.openTaskView(taskId, "diff", { diff: fileHint || null });
      return;
    }
    detail.openView({
      view: "diff",
      diff: fileHint || null,
      mode: null,
      full: null,
      file: null,
      all: null,
      dispatch: null,
    });
  }

  function selectDiffFile(el) {
    route.patch({ diff: el.getAttribute("data-select-diff-file"), full: null, all: "0" });
  }

  function setDiffMode(el) {
    route.go(route.with({ mode: el.getAttribute("data-diff-mode") === "split" ? "split" : null, full: null }), {
      replace: true,
    });
  }

  // ``全部文件`` and ``只看这个文件``: which files the diff shows
  function setDiffScope(el) {
    const all = el.getAttribute("data-diff-all") === "1";
    route.go(route.with({ all: all ? "1" : null, diff: all ? null : route.current.get("diff") }), { replace: true });
  }

  // A changed file, read in full in place of the diff: as above, only if the page is still the diff it was
  // clicked in (返回 pressed while the file was being read leaves the task's page as it was)
  async function openFullFile(el) {
    const relPath = el.getAttribute("data-open-full-file");
    const taskId = route.current.taskId;
    const clickedOn = store.loadSeq;
    if (relPath && taskId) {
      await ensureFullFile(taskId, relPath, clickedOn);
      if (store.loadSeq === clickedOn) route.go(route.with({ diff: relPath, full: "1", all: null }), { replace: true });
    }
  }

  function closeFullFile() {
    route.go(route.with({ full: null }), { replace: true });
  }

  // In the diff, j and k go to the next file and the previous one
  function stepThroughDiffFiles(key) {
    const d = detail.taskOf(route.current.taskId);
    const files = d ? diffFilesOf(d) : [];
    if (!files.length) return;
    const idx = Math.max(
      0,
      files.findIndex((f) => f.path === route.current.get("diff")),
    );
    const next = files[Math.min(files.length - 1, Math.max(0, idx + (key === "j" ? 1 : -1)))];
    route.patch({ diff: next.path, full: null, all: "1" });
    const sec = document.querySelector(".dl-file.is-current");
    if (sec) sec.scrollIntoView({ block: "start" });
  }

  for (const [selector, action] of [
    ["[data-open-file]", openDeliveredFile],
    ["[data-open-diff]", openDiff],
    ["[data-select-diff-file]", selectDiffFile],
    ["[data-diff-mode]", setDiffMode],
    ["[data-diff-all]", setDiffScope],
    ["[data-open-full-file]", openFullFile],
    ["[data-close-full-file]", closeFullFile],
  ]) {
    G.onClick(selector, action);
  }

  document.addEventListener("keydown", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName);
    if ((ev.key === "j" || ev.key === "k") && route.current.get("view") === "diff" && !typing) {
      ev.preventDefault();
      stepThroughDiffFiles(ev.key);
    }
  });
})(window.Grove);
