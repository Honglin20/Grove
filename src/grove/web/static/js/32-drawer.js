/* Grove dashboard: universal level-1 slide-out node drawer (#node-drawer) and image lightbox.
   Opens via ?inspect=<node_id> on any run tab without leaving the tab, losing scroll or zoom.
   Normal click inspects in the drawer; Ctrl/Cmd+click or double-click opens the full node page. */
(function (G) {
  "use strict";
  const { esc, route, store, icon, chip, fmtScore } = G;
  const detail = G.detail;
  const drawer = (G.drawer = G.drawer || {});

  // Contextual sibling order captured when clicking a node inside a chart, table or canvas
  const state = { seq: [], seqKey: "", lightbox: null };

  const ALL_NODES = () => (store.run && store.run.nodes) || [];
  const nodeById = (id) => (id ? ALL_NODES().find((n) => n.id === id) || null : null);
  const nodeTitle = (n) => (n && (n.title || n.label || n.id)) || "";
  const isNum = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));
  const UNITS = { pct: "%", percent: "%", usec: "µs", µs: "µs" };

  function fmtVal(val, unit) {
    const num = fmtScore(val);
    if (!num || num === "—") return "—";
    const u = UNITS[String(unit || "").toLowerCase()] || String(unit || "");
    if (!u) return num;
    return u === "%" ? `${num}%` : `${num} ${u}`;
  }

  function deltaOf(m) {
    if (m.delta_text) return { text: m.delta_text, tone: m.delta_tone || m.tone || "" };
    if (!isNum(m.value) || !isNum(m.baseline) || Math.abs(Number(m.baseline)) <= 1e-12) return { text: "—", tone: "" };
    const diff = Number(m.value) - Number(m.baseline);
    const pct = (diff / Math.abs(Number(m.baseline))) * 100;
    if (Math.abs(pct) < 0.005) return { text: "持平", tone: "" };
    const tone =
      m.direction === "min" ? (diff < 0 ? "good" : "bad") : m.direction === "max" ? (diff > 0 ? "good" : "bad") : "";
    return { text: `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%`, tone };
  }

  function dedupe(ids) {
    const seen = new Set();
    return ids.filter((id) => {
      if (!id || seen.has(id) || !nodeById(id)) return false;
      seen.add(id);
      return true;
    });
  }

  function collectContextSequence(el) {
    if (!el || !el.closest) return ALL_NODES().map((n) => n.id);
    const card = el.closest(".gcard");
    if (card) {
      const milestones = [...card.querySelectorAll('[data-milestone="1"][data-inspect-node]')].map((x) =>
        x.getAttribute("data-inspect-node"),
      );
      const fromCard = milestones.length
        ? milestones
        : [...card.querySelectorAll("[data-inspect-node]")].map((x) => x.getAttribute("data-inspect-node"));
      const unique = dedupe(fromCard);
      if (unique.length) return unique;
    }
    const list = el.closest(".card-scroll, .twrap, table");
    if (list) {
      const rows = [...list.querySelectorAll("[data-inspect-node]")]
        .filter((x) => !x.hasAttribute("hidden"))
        .map((x) => x.getAttribute("data-inspect-node"));
      const unique = dedupe(rows);
      if (unique.length) return unique;
    }
    return ALL_NODES().map((n) => n.id);
  }

  function ensureSequence(nodeId, el) {
    if (el) {
      state.seq = collectContextSequence(el);
      state.seqKey = store.runKey;
    } else if (state.seqKey !== store.runKey || !state.seq.includes(nodeId)) {
      state.seq = ALL_NODES().map((n) => n.id);
      state.seqKey = store.runKey;
    }
    if (!state.seq.includes(nodeId) && nodeById(nodeId)) state.seq = [nodeId, ...state.seq];
  }

  function inspectNode(nodeId, el) {
    if (!nodeId || !nodeById(nodeId)) return;
    ensureSequence(nodeId, el);
    const alreadyOpen = Boolean(route.current.get("inspect"));
    route.go(route.with({ inspect: nodeId }), { replace: !alreadyOpen });
    if (typeof requestAnimationFrame === "function") {
      requestAnimationFrame(() => {
        const nodeEl = document.getElementById("node-drawer");
        if (nodeEl && nodeEl.classList.contains("is-open") && typeof nodeEl.focus === "function") {
          nodeEl.focus({ preventScroll: true });
        }
      });
    }
  }

  function closeDrawer() {
    if (!route.current.get("inspect")) return;
    route.go(route.with({ inspect: null }), { replace: true });
  }

  function stepDrawer(delta) {
    const cur = route.current.get("inspect");
    if (!cur) return;
    ensureSequence(cur, null);
    const idx = state.seq.indexOf(cur);
    if (idx < 0 || state.seq.length <= 1) return;
    const next = state.seq[(idx + delta + state.seq.length) % state.seq.length];
    if (next && next !== cur) route.go(route.with({ inspect: next }), { replace: true });
  }

  function metricsTableHTML(node) {
    const metrics = node.metrics || [];
    if (!metrics.length) {
      const msg = node.activity || node.summary || (node.state === "running" ? "正在执行中…" : "暂无评测指标");
      return `<div class="dr-empty">${esc(msg)}</div>`;
    }
    const rows = metrics
      .map((m) => {
        const d = deltaOf(m);
        const vTone = m.verdict === "达标" ? "good" : m.verdict === "未达标" ? "bad" : "";
        const verdict = vTone
          ? `<span class="verdict" data-tone="${vTone}">${esc(m.verdict)}</span>`
          : '<span class="dim">—</span>';
        const dHtml = d.tone ? `<span class="nd-delta" data-tone="${esc(d.tone)}">${esc(d.text)}</span>` : esc(d.text);
        return `<tr data-key="drawer:m:${esc(m.id || m.label || "")}"><td>${esc(m.label || m.id || "")}</td><td class="r mono nowrap">${esc(fmtVal(m.value, m.unit))}</td><td class="r mono nowrap">${dHtml}</td><td>${verdict}</td></tr>`;
      })
      .join("");
    return `<div class="tbl-scroll"><table class="bt dr-metrics"><thead><tr><th>指标</th><th class="r">本方案</th><th class="r">较基线</th><th>判定</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  function lineageNavHTML(node) {
    const parent = node.parent ? nodeById(node.parent) : null;
    const kids = ALL_NODES().filter((n) => n.parent === node.id);
    if (!parent && !kids.length) return "";
    const parts = [];
    if (parent) {
      parts.push(
        `<span class="dr-lin-grp"><span class="dr-lin-k">来自</span><button type="button" class="dr-lin-pill" data-drawer-node="${esc(parent.id)}" title="${esc(nodeTitle(parent))}">${esc(parent.label || parent.id)}</button></span>`,
      );
    }
    if (kids.length) {
      const pills = kids
        .slice(0, 6)
        .map(
          (k) =>
            `<button type="button" class="dr-lin-pill" data-drawer-node="${esc(k.id)}" title="${esc(nodeTitle(k))}">${esc(k.label || k.id)}</button>`,
        )
        .join("");
      parts.push(
        `<span class="dr-lin-grp"><span class="dr-lin-k">派生</span>${pills}${kids.length > 6 ? `<span class="dim">+${kids.length - 6}</span>` : ""}</span>`,
      );
    }
    return `<div class="dr-lineage" data-key="drawer:lineage">${parts.join("")}</div>`;
  }

  function deliverablesHTML(node) {
    const tasks = detail.tasksOfNode(node);
    const items = [];
    tasks.forEach((t) => {
      (t.deliverables || []).forEach((d) => {
        if (d && d.exists) items.push({ task: t, d });
      });
    });
    const codeTasks = tasks.filter((t) => Boolean(t.head_commit) || (t.changed_files && t.changed_files.length));
    if (!items.length && !codeTasks.length) return "";
    const imgs = items.filter(({ d }) => d.is_image && !d.too_large).slice(0, 4);
    const docs = items.filter(({ d }) => !d.is_image).slice(0, 5);
    const thumbHtml = imgs.length
      ? `<div class="dr-thumbs">${imgs
          .map(({ task, d }) => {
            const src = G.api.mediaSrc(task.task_id, d.path);
            const cap = d.caption || d.label || d.path;
            return `<button type="button" class="img-thumb-btn" data-lightbox-open="${esc(src)}" data-lightbox-caption="${esc(cap)}" data-lightbox-task="${esc(task.task_id)}" data-lightbox-path="${esc(d.path)}" title="放大查看 ${esc(cap)}"><img class="img-thumb" src="${esc(src)}" data-media-task="${esc(task.task_id)}" data-media-path="${esc(d.path)}" alt="${esc(cap)}"></button>`;
          })
          .join("")}</div>`
      : "";
    const linksHtml = [
      ...codeTasks.slice(0, 2).map((t) => {
        const patchUrl = G.api.patchDownloadUrl(t.task_id);
        const dl = patchUrl
          ? `<a class="btn-ic" href="${esc(patchUrl)}" download="${esc(`${node.id}_${t.task_id}.patch`)}" title="下载 ${esc(t.task_id)} 的差异补丁" aria-label="下载 ${esc(t.task_id)} 的差异补丁">${icon("download", 14)}</a>`
          : "";
        // The files as this step changed them, each saved under the node's id and the step's
        const fileDls = (t.changed_files || [])
          .slice(0, 3)
          .map((f) =>
            G.fileDownloadLink(t.task_id, f, {
              iconOnly: true,
              cls: "btn-ic",
              name: G.nodeFileName(node.id, t.task_id, f),
              title: `下载改动后的 ${f}（节点 ${node.id} · ${t.task_id}）`,
            }),
          )
          .join("");
        const label = `代码改动 · ${t.task_id}`;
        return `<div class="dr-file-row"><button type="button" class="dr-file-link" data-open-diff="${esc(t.task_id)}" title="查看 ${esc(t.task_id)} 的代码改动">${icon("compare", 13)}<span title="${esc(label)}">${esc(label)}</span></button>${dl}${fileDls}</div>`;
      }),
      ...docs.map(({ task, d }) => {
        const label = d.label || d.path;
        const dl = G.fileDownloadLink(task.task_id, d.path, {
          source: "deliverable",
          iconOnly: true,
          cls: "btn-ic",
          name: G.nodeFileName(node.id, task.task_id, d.path),
        });
        return `<div class="dr-file-row"><a class="dr-file-link" href="${esc(detail.nodeHref(node.id))}" data-open-node="${esc(node.id)}" title="${esc(task.task_id)}/${esc(d.path)}">${icon("file", 13)}<span title="${esc(label)}">${esc(label)}</span></a>${dl}</div>`;
      }),
    ].join("");
    return `<section class="dr-sec" data-key="drawer:deliv"><h3 class="dr-sec-t">交付与改动</h3>${thumbHtml}${linksHtml ? `<div class="dr-links">${linksHtml}</div>` : ""}</section>`;
  }

  function drawerHeadHTML(node, idx, total) {
    const pos = total > 1 && idx >= 0 ? `${idx + 1}/${total}` : "1/1";
    const dis = total <= 1 ? " disabled" : "";
    return `<div class="dr-top" data-key="drawer:top">
      <div class="dr-stepper" role="group" aria-label="上下文步进">
        <button type="button" class="btn-ic" data-drawer-step="-1" title="上一点 (←)" aria-label="上一点"${dis}>${icon("chevron-left", 15)}</button>
        <span class="dr-pos mono">${pos}</span>
        <button type="button" class="btn-ic" data-drawer-step="1" title="下一点 (→)" aria-label="下一点"${dis}>${icon("chevron-right", 15)}</button>
      </div>
      <span class="dr-id mono">${esc(node.id)}</span>
      <button type="button" class="btn-ic" data-drawer-close="1" title="关闭 (Esc)" aria-label="关闭抽屉">${icon("x", 16)}</button>
    </div>`;
  }

  function drawerHTML() {
    const r = route.current;
    const id = r && r.view === "run" ? r.get("inspect") : null;
    const node = id ? nodeById(id) : null;
    if (!node) return '<aside id="node-drawer" class="node-drawer" data-key="drawer:root" hidden></aside>';
    ensureSequence(node.id, null);
    const idx = state.seq.indexOf(node.id);
    const badges = [
      chip(node.state),
      node.best ? '<span class="ov-badge" data-tone="good">当前最佳</span>' : "",
      node.stage && node.stage.label ? `<span class="stage">${esc(node.stage.label)}</span>` : "",
    ]
      .filter(Boolean)
      .join("");
    const brief = String(node.brief || "").trim();
    const applyBtn = node.apply_command
      ? `<button type="button" class="btn dr-apply" data-drawer-copy="${esc(node.apply_command)}" title="${esc(node.apply_command)}">${icon("copy", 14)}复制 grove apply</button>`
      : "";
    return `<div class="drawer-backdrop" data-key="drawer:backdrop" data-drawer-close="1" aria-hidden="true"></div>
      <aside id="node-drawer" class="node-drawer is-open" data-key="drawer:root" role="dialog" aria-label="节点速览：${esc(nodeTitle(node))}" tabindex="-1">
        ${drawerHeadHTML(node, idx, state.seq.length)}
        <div class="dr-body" data-key="drawer:body">
          <div class="dr-head-info" data-key="drawer:info">
            <h2 class="dr-title">${esc(nodeTitle(node))}</h2>
            <div class="dr-badges">${badges}</div>
            ${brief && brief !== nodeTitle(node) ? `<p class="dr-brief">${esc(brief)}</p>` : ""}
          </div>
          ${
            node.trials
              ? `<section class="dr-sec" data-key="drawer:trials"><h3 class="dr-sec-t">内部验证 · ${esc(node.trials.label)}</h3>
            <p>Train ${esc(node.trials.train_count)} 次 · 验证 ${esc(node.trials.valid_count)} 次 · 验证最优 ${fmtScore(node.trials.best) || "—"} ${esc(node.trials.unit)}</p>
            <p>${esc(node.trials.change)}</p></section>`
              : ""
          }
          ${lineageNavHTML(node)}
          <section class="dr-sec" data-key="drawer:metrics"><h3 class="dr-sec-t">核心指标</h3>${metricsTableHTML(node)}</section>
          ${deliverablesHTML(node)}
        </div>
        <div class="dr-foot" data-key="drawer:foot">
          ${applyBtn}
          <a class="btn dr-primary" href="${esc(detail.nodeHref(node.id))}" data-open-node="${esc(node.id)}">查看完整步骤与交付明细${icon("arrow-right", 14)}</a>
        </div>
      </aside>`;
  }

  function lightboxHTML() {
    const lb = state.lightbox;
    if (!lb) return '<div id="lightbox" class="lightbox" data-key="drawer:lb" hidden></div>';
    const cap = lb.caption || "图片预览";
    const dl =
      lb.taskId && lb.relPath
        ? G.fileDownloadLink(lb.taskId, lb.relPath, { source: "deliverable", cls: "btn-ctl nd-act-btn" })
        : `<a class="btn-ctl nd-act-btn" href="${esc(lb.src)}" download title="下载图片">${icon("download", 13)}下载</a>`;
    return `<div id="lightbox" class="lightbox" data-key="drawer:lb" role="dialog" aria-modal="true" aria-label="图片预览">
      <div class="lb-backdrop" data-lightbox-close="1"></div>
      <div class="lb-panel">
        <div class="lb-head"><span class="lb-cap" title="${esc(cap)}">${esc(cap)}</span><div class="lb-acts">${dl}<button type="button" class="btn-ic" data-lightbox-close="1" aria-label="关闭预览">${icon("x", 16)}</button></div></div>
        <div class="lb-body"><img src="${esc(lb.src)}" alt="${esc(lb.caption || "")}"></div>
      </div>
    </div>`;
  }

  function openLightbox(src, caption, taskId, relPath) {
    if (!src) return;
    state.lightbox = { src, caption: caption || "", taskId: taskId || "", relPath: relPath || "" };
    G.redraw();
  }

  function closeLightbox() {
    if (!state.lightbox) return false;
    state.lightbox = null;
    G.redraw();
    return true;
  }

  function syncInspectedHighlight() {
    document.querySelectorAll(".is-inspected").forEach((el) => el.classList.remove("is-inspected"));
    const id = route.current && route.current.view === "run" ? route.current.get("inspect") : null;
    if (!id) return;
    const escaped = window.CSS && CSS.escape ? CSS.escape(id) : id;
    document
      .querySelectorAll(
        `[data-inspect-node="${escaped}"], [data-node-id="${escaped}"], [data-node-markers="${escaped}"]`,
      )
      .forEach((el) => el.classList.add("is-inspected"));
  }

  function onInspectClick(el, _t, ev) {
    const id = el.getAttribute("data-inspect-node");
    if (!id) return;
    if (ev.ctrlKey || ev.metaKey) {
      ev.preventDefault();
      detail.openNode(id);
      return;
    }
    if (route.current.view === "run" && nodeById(id)) {
      ev.preventDefault();
      inspectNode(id, el);
    }
  }

  async function onCopyApply(el) {
    const cmd = el.getAttribute("data-drawer-copy") || "";
    G.toast((await G.copyText(cmd)) ? "已复制 grove apply 命令" : "没有复制成功");
  }

  document.addEventListener("dblclick", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const el = t.closest("[data-inspect-node], .cv-scale [data-ref]");
    if (!el) return;
    const id =
      el.getAttribute("data-inspect-node") || el.getAttribute("data-node-id") || el.getAttribute("data-step-id");
    if (id && nodeById(id)) {
      ev.preventDefault();
      detail.openNode(id);
    }
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      if (closeLightbox()) {
        ev.stopPropagation();
        return;
      }
      if (route.current && route.current.view === "run" && route.current.get("inspect")) {
        ev.stopPropagation();
        closeDrawer();
      }
      return;
    }
    const inDrawer = ev.target instanceof Element && ev.target.closest("#node-drawer");
    if (inDrawer && (ev.key === "ArrowLeft" || ev.key === "ArrowRight")) {
      ev.preventDefault();
      stepDrawer(ev.key === "ArrowLeft" ? -1 : 1);
    }
  });

  for (const [selector, action] of [
    ["[data-inspect-node]", onInspectClick],
    ["[data-drawer-close]", () => closeDrawer()],
    ["[data-drawer-step]", (el) => stepDrawer(Number(el.getAttribute("data-drawer-step") || 0))],
    ["[data-drawer-node]", (el) => inspectNode(el.getAttribute("data-drawer-node"), null)],
    ["[data-drawer-copy]", onCopyApply],
    [
      "[data-lightbox-open]",
      (el) =>
        openLightbox(
          el.getAttribute("data-lightbox-open"),
          el.getAttribute("data-lightbox-caption"),
          el.getAttribute("data-lightbox-task"),
          el.getAttribute("data-lightbox-path"),
        ),
    ],
    [
      ".gimg-fig img",
      (el) => {
        const src = el.getAttribute("src");
        if (src) openLightbox(src, el.getAttribute("alt") || "");
      },
    ],
    ["[data-lightbox-close]", () => closeLightbox()],
  ]) {
    G.onClick(selector, action);
  }

  G.afterDraw(syncInspectedHighlight);

  drawer.inspect = inspectNode;
  drawer.close = closeDrawer;
  drawer.step = stepDrawer;
  drawer.html = drawerHTML;
  drawer.lightboxHTML = lightboxHTML;
  drawer.openLightbox = openLightbox;
  drawer.closeLightbox = closeLightbox;
  drawer.isLightboxOpen = () => Boolean(state.lightbox);
  drawer.collectContextSequence = collectContextSequence;
})(window.Grove);
