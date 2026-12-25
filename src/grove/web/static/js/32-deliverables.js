/* Grove dashboard: true deliverables of a node, and inline preview of deliverable documents.
   A node's deliverables are what its tasks actually produced: code commits & changed files (opening the diff),
   deliverable documents & reports (previewed inline on the node page), and evaluation / job logs. */
(function (G) {
  "use strict";
  const { esc, route, store, icon, chip, fmtBytes } = G;
  const views = G.views;
  const detail = G.detail;

  // Which deliverable document is open inline on each node page: ``runKey|nodeId`` -> ``taskId|path``
  const openPreviews = new Map();

  const previewKeyOf = (nodeId) => `${store.runKey}|${nodeId}`;

  function renderPreviewContent(path, raw) {
    const text = String(raw ?? "");
    const lower = String(path || "").toLowerCase();
    if (lower.endsWith(".md") || lower.endsWith(".markdown")) {
      return `<div class="nd-preview-doc">${detail.markdownDocument(text)}</div>`;
    }
    if (lower.endsWith(".json")) {
      let pretty = text;
      try {
        pretty = JSON.stringify(JSON.parse(text), null, 2);
      } catch {
        /* keep raw text when not valid JSON */
      }
      return `<pre class="code-box nd-preview-code">${detail.highlight(pretty, "json")}</pre>`;
    }
    return `<pre class="code-box nd-preview-code">${detail.highlight(text, detail.langOf(path))}</pre>`;
  }

  function inlinePreviewBox(taskId, path) {
    const loaded = detail.fullFileOf ? detail.fullFileOf(taskId, path) : undefined;
    if (loaded === undefined) {
      return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}">${detail.skeleton(3, [70, 45])}</div>`;
    }
    return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}">${renderPreviewContent(path, loaded)}</div>`;
  }

  function codeChangeItem(t) {
    const files = Array.isArray(t.changed_files) ? t.changed_files : [];
    const sha = t.head_commit ? `<span class="mono dim">${esc(String(t.head_commit).slice(0, 7))}</span>` : "";
    const stat = t.diff_stat ? `<span class="nd-stat mono">${esc(t.diff_stat)}</span>` : "";
    const fileButtons = files
      .slice(0, 8)
      .map(
        (f) =>
          `<button type="button" class="nd-file-pill mono" data-open-diff="${esc(t.task_id)}" data-diff-file="${esc(f)}" title="查看 ${esc(f)} 的差异">${icon("file", 12)}<span>${esc(f)}</span></button>`,
      );
    const more = files.length > 8 ? `<span class="dim mono">+${files.length - 8} 个文件</span>` : "";
    return `<div class="nd-item" data-key="deliv-code:${esc(t.task_id)}">
      <div class="nd-item-head">
        <span class="nd-item-title">${esc(views.taskLabel(t))}</span>
        ${sha}${stat}
        <button type="button" class="btn-ctl nd-act" data-open-diff="${esc(t.task_id)}">查看差异</button>
      </div>
      ${fileButtons.length ? `<div class="nd-pills">${fileButtons.join("")}${more}</div>` : ""}
    </div>`;
  }

  function deliverableDocRow(nodeId, t, d, activePair) {
    const pair = `${t.task_id}|${d.path}`;
    const isOpen = activePair === pair;
    const label = views.taskLabel(t);
    return `<div class="nd-doc-wrap" data-key="deliv-doc:${esc(t.task_id)}:${esc(d.path)}">
      <button type="button" class="file-row nd-doc-btn${isOpen ? " on" : ""}" data-node-preview="${esc(pair)}" aria-expanded="${isOpen}" title="${esc(d.path)}">
        <span class="file-ic">${icon("file", 14)}</span>
        <span class="file-name">${esc(d.path)}</span>
        <span class="nd-doc-from">${esc(label)}</span>
        <span class="file-meta">${esc(fmtBytes(d.size_bytes))} · ${isOpen ? "收起预览" : "预览"}</span>
      </button>
      ${isOpen ? inlinePreviewBox(t.task_id, d.path) : ""}
    </div>`;
  }

  function logOutputRow(t) {
    const readings = (t.result || [])
      .slice(0, 3)
      .map((r) => `${r.label || r.id}=${G.fmtScore(r.value)}`)
      .join(" · ");
    return `<div class="nd-item" data-key="deliv-log:${esc(t.task_id)}">
      <div class="nd-item-head">
        <span class="nd-item-title">${esc(views.taskLabel(t))}</span>
        ${readings ? `<span class="nd-stat mono">${esc(readings)}</span>` : ""}
        ${chip(t.status)}
        <button type="button" class="btn-ctl nd-act" data-open-log="${esc(t.task_id)}">查看日志</button>
      </div>
    </div>`;
  }

  function fallbackTaskRows(tasks) {
    const rows = tasks
      .map(
        (t) =>
          `<tr class="clickable" data-key="artifact:${esc(t.task_id)}" data-open-task="${esc(t.task_id)}" tabindex="0"><td>${esc(views.taskLabel(t))}</td><td class="nowrap">${chip(t.status)}</td></tr>`,
      )
      .join("");
    return `<div class="tbl-scroll"><table class="bt"><thead><tr><th>任务</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  }

  function groupBlock(title, count, body) {
    return `<div class="page-sec"><div class="page-sec-t">${esc(title)}<span class="sec-n">${esc(count)}</span></div>${body}</div>`;
  }

  detail.nodeArtifactsCard = function nodeArtifactsCard(node, tasks) {
    const codeTasks = tasks.filter((t) => Boolean(t.head_commit) || (t.changed_files && t.changed_files.length > 0));
    const docEntries = [];
    tasks.forEach((t) => {
      (t.deliverables || []).forEach((d) => {
        if (d && d.exists) docEntries.push({ task: t, doc: d });
      });
    });
    const logTasks = tasks.filter((t) => t.kind === "script" || Boolean(t.has_job_log));

    if (!codeTasks.length && !docEntries.length && !logTasks.length) {
      const legacy = tasks.filter((t) => t.has_artifact);
      if (!legacy.length) return "";
      return `<section class="card" data-key="node-artifacts">
        <div class="card-h"><h2 class="card-title">主要交付件</h2><span class="sec-n">${legacy.length} 个</span></div>
        ${fallbackTaskRows(legacy)}
      </section>`;
    }

    const activePair = openPreviews.get(previewKeyOf(node.id)) || "";
    const parts = [];
    if (codeTasks.length) {
      parts.push(
        groupBlock(
          "代码改动",
          `${codeTasks.length} 项`,
          `<div class="nd-list">${codeTasks.map(codeChangeItem).join("")}</div>`,
        ),
      );
    }
    if (docEntries.length) {
      const list = docEntries.map(({ task, doc }) => deliverableDocRow(node.id, task, doc, activePair)).join("");
      parts.push(groupBlock("方案与交付文档", `${docEntries.length} 个`, `<div class="file-list">${list}</div>`));
    }
    if (logTasks.length) {
      parts.push(
        groupBlock(
          "评测与训练日志",
          `${logTasks.length} 项`,
          `<div class="nd-list">${logTasks.map(logOutputRow).join("")}</div>`,
        ),
      );
    }
    const total = codeTasks.length + docEntries.length + logTasks.length;
    return `<section class="card" data-key="node-artifacts">
      <div class="card-h"><h2 class="card-title">主要交付件</h2><span class="sec-n">${total} 项</span></div>
      <div class="page-secs">${parts.join("")}</div>
    </section>`;
  };

  async function toggleNodePreview(el) {
    const raw = el.getAttribute("data-node-preview") || "";
    const sep = raw.indexOf("|");
    if (sep <= 0 || route.current.view !== "node") return;
    const taskId = raw.slice(0, sep);
    const path = raw.slice(sep + 1);
    const key = previewKeyOf(route.current.nodeId);
    if (openPreviews.get(key) === raw) {
      openPreviews.delete(key);
      G.redraw();
      return;
    }
    openPreviews.set(key, raw);
    G.redraw();
    const seq = store.loadSeq;
    if (detail.loadFullFile) {
      await detail.loadFullFile(taskId, path, seq);
      if (store.loadSeq === seq) G.redraw();
    }
  }

  function openTaskViewFromNode(taskId, viewName, extraParams) {
    if (!taskId) return;
    const r = route.current;
    const nodeId = r.view === "node" ? r.nodeId : r.get("node");
    const project = r.project || (store.run && store.run.project_id) || null;
    route.go(
      route.build(
        { view: "task", runId: r.runId, taskId },
        { params: { project, node: nodeId || null, view: viewName, ...(extraParams || {}) } },
      ),
    );
  }

  detail.stageSwitcher = function stageSwitcher(stages, activeId) {
    if (!stages || stages.length <= 1) return "";
    const pills = stages
      .map((t) => {
        const on = t.task_id === activeId;
        const tone = G.TONE[t.status] || "neutral";
        return `<button type="button" class="stage-pill${on ? " on" : ""}" data-node-stage="${esc(t.task_id)}" aria-pressed="${on}"><i class="dot" data-tone="${tone}"></i><span>${esc(views.taskLabel(t))}</span></button>`;
      })
      .join("");
    return `<div class="stage-tabs" role="tablist" aria-label="阶段曲线切换">${pills}</div>`;
  };

  detail.openTaskView = openTaskViewFromNode;

  G.onClick("[data-node-preview]", toggleNodePreview);
  G.onClick("[data-open-log]", (el) => openTaskViewFromNode(el.getAttribute("data-open-log"), "log"));
  G.onClick("[data-node-stage]", (el) => {
    const stageId = el.getAttribute("data-node-stage");
    if (stageId && route.current.view === "node") route.go(route.with({ stage: stageId }), { replace: true });
  });
})(window.Grove);
