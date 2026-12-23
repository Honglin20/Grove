/* Grove dashboard: the inspector.
   The panel beside the page that shows the open task: its node, its facts, its result, its work order, its
   files and its record; how it slides in while its detail is still being read. */
(function (G) {
  "use strict";
  const {
    esc,
    region,
    route,
    store,
    icon,
    chip,
    fmtDuration,
    fmtDateTimeSeconds,
    fmtBytes,
    fmtNum,
    STATUS_LABEL,
    TONE,
  } = G;
  const views = G.views;
  const detail = G.detail;
  const ui = G.ui;

  // The task the panel showed last, so it stays while the address has none open
  let lastShownTask = null;

  function fileRow(path, meta, attrs, extraCls) {
    return `<button type="button" class="file-row${extraCls || ""}" ${attrs} title="${esc(path)}"><span class="file-ic">${icon("file", 14)}</span><span class="file-name">${esc(path)}</span><span class="file-meta">${meta}</span></button>`;
  }

  function inspectorHead(title, status) {
    return `<div class="insp-head">
      <div class="insp-head-main"><span class="insp-title">${title}</span>${status ? chip(status) : ""}</div>
      <button type="button" class="btn-ic" data-close-inspector title="关闭" aria-label="关闭检查器">${icon("x", 16)}</button>
    </div>`;
  }

  function placeholderBody(taskId) {
    const row = ((store.run && store.run.all_tasks) || []).find((t) => t.task_id === taskId);
    const title = row
      ? `<span class="insp-name">${esc(views.taskLabel(row))}</span><span class="insp-id mono">${esc(row.task_id)}</span>`
      : `<span class="insp-id mono">${esc(taskId)}</span>`;
    return `${inspectorHead(title, row ? row.status : "")}<div class="insp-body">${detail.skeleton(4, [40, 30])}</div>`;
  }

  function nodeCard(node) {
    if (!node) return "";
    const cv = (store.run && store.run.process_canvas) || {};
    const nodes = cv.nodes || [];
    const parent = nodes.find((n) => n.id === node.parent);
    const children = nodes.filter((n) => n.parent === node.id && n.clickable !== false);
    const state = node.state || (cv.kind === "steps" ? "pending" : "done");
    const go = (id) => `data-goto-node="${esc(id)}"`;
    const name = (n) => esc(n.name || n.label || n.id);
    return `<section class="insp-sec insp-node" data-key="node">
      <div class="insp-node-name">${name(node)}</div>
      ${node.summary ? `<div class="insp-node-sum">${esc(node.summary)}</div>` : ""}
      <div class="insp-node-meta">${chip(state)}${node.outcome === "accepted" ? `<span class="chip" data-tone="good"><i class="dot"></i>已采纳</span>` : ""}${node.outcome === "rejected" ? `<span class="chip" data-tone="neutral"><i class="dot"></i>已淘汰</span>` : ""}${cv.best === node.id ? `<span class="chip" data-tone="accent"><i class="dot"></i>当前最优</span>` : ""}${(node.badges || []).map((b) => `<span class="chip chip-plain">${esc(b === "user" ? "人工插入" : b)}</span>`).join("")}</div>
      ${parent && parent.clickable !== false ? `<button type="button" class="link-row is-back" ${go(parent.id)} title="打开上一个节点">${icon("arrow-right", 13)}<span>来自</span><span class="link-row-t">${name(parent)}</span></button>` : ""}
      ${children.length ? `<div class="link-rows"><span class="link-rows-k">接下来</span>${children.map((c) => `<button type="button" class="link-row" ${go(c.id)}>${icon("arrow-right", 13)}<span class="link-row-t">${name(c)}</span>${chip(c.state || "done")}</button>`).join("")}</div>` : ""}
    </section>`;
  }

  // The tasks the node has, when there are several: one chip each, in time order
  function tasksStripSection(tasks, currentId) {
    if (tasks.length <= 1) return "";
    return `<section class="insp-sec"><div class="insp-sec-t">这个节点的任务<span class="sec-n">${tasks.length} 个，按时间排</span></div><div class="chip-list">${tasks
      .map(
        (t) =>
          `<button type="button" class="task-chip${t.task_id === currentId ? " on" : ""}" data-open-task="${esc(t.task_id)}" title="${esc(t.task_id)}"><i class="dot" data-tone="${TONE[t.status] || "neutral"}"></i>${esc(t.display_title || t.task_id)}</button>`,
      )
      .join("")}</div></section>`;
  }

  // What the task is and how it ran: its role, how many times, from when, for how long
  function factsSection(d) {
    const stillRunning = d.status === "running" && d.started_at;
    const took = stillRunning
      ? `<span data-elapsed="${Number(d.started_at)}">${esc(fmtDuration(Date.now() / 1000 - d.started_at))}</span>`
      : esc(fmtDuration(d.duration));
    return `<section class="insp-sec">
          <dl class="kv-grid">
            <dt>角色</dt><dd>${esc(d.role || (d.kind === "script" ? "脚本" : "子代理"))}</dd>
            <dt>执行</dt><dd>第 ${esc(Math.max(1, Number(d.dispatch_count || 0)))} 次</dd>
            <dt>开始</dt><dd class="mono">${esc(fmtDateTimeSeconds(d.started_at))}</dd>
            <dt>用时</dt><dd>${took}</dd>
          </dl>
        </section>`;
  }

  // What came of it: the summary or, for a failure, what went wrong and the line the run stopped on
  function resultSection(d) {
    const failed = d.status === "failed";
    const text = failed ? d.error_text || d.error_message || d.summary || "失败" : d.summary || "";
    return `<section class="insp-sec">
          <div class="insp-sec-t">${failed ? "失败原因" : "结果"}</div>
          <div class="insp-result${failed ? " neg" : ""}">${esc(text || "—")}</div>
          ${d.matched_line ? `<pre class="code-box">${esc(d.matched_line)}</pre>` : ""}
        </section>`;
  }

  // One tab per dispatch of the task; the reading views show the one that is selected
  function dispatchStrip(dispatches, activeDispatch) {
    if (!dispatches.length) return "";
    return `<div class="disp-list" role="tablist" aria-label="每次执行">${dispatches
      .map((d) => {
        const on = activeDispatch && d.dispatch === activeDispatch.dispatch;
        const tone =
          d.status === "ok" || d.status === "done"
            ? "good"
            : d.status === "failed"
              ? "bad"
              : d.status === "aborted"
                ? "neutral"
                : "running";
        return `<button type="button" class="disp-btn${on ? " on" : ""}" data-select-dispatch="${esc(d.dispatch)}" role="tab" aria-selected="${on}"><i class="dot" data-tone="${tone}"></i><span class="disp-k">第 ${esc(d.dispatch)} 次</span><span class="disp-v">${esc(STATUS_LABEL[d.status] || d.status)}${d.duration_seconds ? ` · ${esc(fmtDuration(d.duration_seconds))}` : ""}</span></button>`;
      })
      .join("")}</div>`;
  }

  // The work order of the dispatch the inspector is on: its first line here, the entry opens all of it
  function orderEntry(orderText, activeDispatch) {
    if (!orderText) return `<div class="sec-empty">这次执行没有工单。</div>`;
    const lines = orderText.split("\n").filter((ln) => ln.trim());
    return `<div class="doc-entry" data-read-open="order" data-read-dispatch="${activeDispatch ? esc(activeDispatch.dispatch) : ""}" role="button" tabindex="0" title="在阅读视图里打开全文">
          <div class="de-t">${esc((lines[0] || "").replace(/^#+\s*/, ""))}</div>
          <div class="de-s">${esc(fmtNum(lines.length))} 行${activeDispatch ? ` · 第 ${esc(activeDispatch.dispatch)} 次执行` : ""}</div>
          <div class="de-go">打开全文${icon("arrow-right", 13)}</div>
        </div>`;
  }

  function missingFileRow(path) {
    return `<div class="file-row is-missing" title="${esc(path)}"><span class="file-ic">${icon("file", 14)}</span><span class="file-name">${esc(path)}</span><span class="file-meta neg">没有生成</span></div>`;
  }

  // The files the task promised; one that is there opens in full
  function deliverablesList(deliverables) {
    if (!deliverables.length) return `<div class="sec-empty">这个任务没有约定交付文件。</div>`;
    return `<div class="file-list">${deliverables
      .map((d) =>
        d.exists ? fileRow(d.path, fmtBytes(d.size_bytes), `data-open-file="${esc(d.path)}"`) : missingFileRow(d.path),
      )
      .join("")}</div>`;
  }

  // The files the task changed, each with how much was added and removed; one opens its diff
  function changedFilesList(d, deliverables) {
    const changed = d.changed_files || [];
    const applyHint = d.apply_command ? `<div class="sec-empty mono">${esc(d.apply_command)}</div>` : "";
    if (!changed.length) {
      const singleFile = d.kind === "agent" && deliverables.some((x) => x.exists);
      return `<div class="sec-empty">${singleFile ? "单文件模式没有 Git 差异：这一步的改动就是上面的交付文件。" : "没有记录到代码改动。"}</div>${applyHint}`;
    }
    return `<div class="file-list">${changed
      .map((f) =>
        fileRow(
          f.path,
          `<span class="add-num">+${esc(f.additions)}</span> <span class="del-num">−${esc(f.deletions)}</span>`,
          `data-open-diff="${esc(d.task_id)}" data-diff-file="${esc(f.path)}"`,
        ),
      )
      .join("")}</div>${applyHint}`;
  }

  // The last lines of a script's log; the entry opens the whole of it in the reading view
  function scriptLogSection(d) {
    const total = d.log_total_lines;
    return `<section class="insp-sec">
            <div class="insp-sec-t">日志输出<span class="sec-n">${total ? `最后 ${Math.min(40, total)} 行，共 ${fmtNum(total)} 行` : ""}</span></div>
            <pre class="code-box">${esc(d.log_tail || "（暂无输出）")}</pre>
            ${total ? `<div class="doc-entry" data-read-open="log" data-read-dispatch="" role="button" tabindex="0" title="在阅读视图里打开全部日志"><div class="de-t">全部日志</div><div class="de-s">${fmtNum(total)} 行</div><div class="de-go">打开${icon("arrow-right", 13)}</div></div>` : ""}
          </section>`;
  }

  // For an agent's task: the conversation of each dispatch that left one; an entry opens it to be read
  function agentRecordSection(dispatches, activeDispatch) {
    const found = dispatches.filter((x) => x.transcript && x.transcript.found);
    const body = found.length
      ? `<div class="entry-list">${found
          .map((disp) => {
            const info = disp.transcript || {};
            return `<div class="doc-entry" data-read-open="transcript" data-read-dispatch="${esc(disp.dispatch)}" role="button" tabindex="0" title="在阅读视图里打开这次执行的代理会话">
                <div class="de-t">代理会话 · 第 ${esc(disp.dispatch)} 次执行</div>
                <div class="de-s">${esc(info.host === "cac" ? "CAC" : "Claude Code")} · ${esc(fmtBytes(info.size_bytes))}</div>
                <div class="de-go">打开${icon("arrow-right", 13)}</div>
              </div>`;
          })
          .join("")}</div>`
      : `<div class="sec-empty">${activeDispatch && activeDispatch.status === "running" ? "这次执行还在进行，会话结束后可以在这里读到。" : "没有找到这次执行的代理会话。Grove 在 ~/.claude/projects/ 和 ~/.cac/projects/ 下按工单路径找过。"}</div>`;
    return `<section class="insp-sec">
      <div class="insp-sec-t">代理记录</div>
      ${body}
    </section>`;
  }

  function inspectorBody() {
    const r = route.current;
    const taskId = r.get("task") || lastShownTask;
    const d = detail.taskOf(taskId);
    if (!d) return placeholderBody(taskId);
    const node = detail.nodeData(r.get("node"));
    const list = store.taskList.length ? store.taskList : [d];
    const dispatches = d.dispatches || [];
    const activeDispatch =
      dispatches.find((x) => String(x.dispatch) === String(r.get("dispatch") || "")) ||
      dispatches[dispatches.length - 1] ||
      null;
    const orderText = (activeDispatch && activeDispatch.order_md) || d.order_md || "";
    const deliverables = d.deliverables || [];
    const changed = d.changed_files || [];
    return `${inspectorHead(`<span class="insp-name">${esc(views.taskLabel(d))}</span><span class="insp-id mono">${esc(d.task_id)}</span>`, d.status)}
      <div class="insp-body">
        ${nodeCard(node)}
        ${tasksStripSection(list, d.task_id)}
        ${factsSection(d)}
        ${resultSection(d)}
        <section class="insp-sec">
          <div class="insp-sec-t">工单</div>
          ${dispatchStrip(dispatches, activeDispatch)}
          ${orderEntry(orderText, activeDispatch)}
        </section>
        <section class="insp-sec">
          <div class="insp-sec-t">交付文件<span class="sec-n">${deliverables.length ? `${deliverables.length} 个` : ""}</span></div>
          ${deliverablesList(deliverables)}
        </section>
        <section class="insp-sec">
          <div class="insp-sec-t">改动文件<span class="sec-n">${changed.length ? `${changed.length} 个` : ""}</span></div>
          ${changedFilesList(d, deliverables)}
        </section>
        ${d.kind === "script" ? scriptLogSection(d) : agentRecordSection(dispatches, activeDispatch)}
      </div>
      <div class="insp-resize" data-insp-resize role="separator" aria-orientation="vertical" title="拖动调整宽度"></div>`;
  }

  function inspectorHTML() {
    const open = detail.isOpen();
    const taskId = route.current.get("task");
    if (open) lastShownTask = taskId;
    const show = open || lastShownTask;
    return `<aside id="inspector" class="inspector" style="--panel-width:${ui.inspWidth}px"${open ? "" : " hidden inert"} aria-label="任务详情"${show ? ` aria-hidden="${open ? "false" : "true"}"` : ""}>${
      show ? region(inspectorBody(), 'data-key="insp"') : ""
    }</aside>`;
  }
  views.inspector = inspectorHTML;

  // The page answers at once: the panel slides out of the edge showing the name and the status the run's own
  // data carries, and the detail is filled in when it has been read
  detail.setPanelOpen = function setPanelOpen(open, taskId) {
    const panel = document.getElementById("inspector");
    if (!panel) return;
    if (open) {
      if (!taskId) return;
      const body = document.querySelector("#inspector .insp-body");
      if (!body || panel.hidden) {
        const html = region(placeholderBody(taskId), 'data-key="insp"');
        const tpl = document.createElement("template");
        tpl.innerHTML = html;
        panel.replaceChildren(tpl.content.cloneNode(true));
      }
      panel.hidden = false;
      panel.removeAttribute("inert");
      panel.setAttribute("aria-hidden", "false");
    } else {
      panel.hidden = true;
      panel.setAttribute("inert", "inert");
      panel.setAttribute("aria-hidden", "true");
    }
    const split = document.querySelector(".body-split");
    if (split) split.classList.toggle("is-insp", open);
  };

  // ---------- what a click on the page's own markup opens ----------

  // A node of the canvas, a step or a group of tasks: it opens the tasks it points at
  async function openCanvasItem(el) {
    let ref = {};
    try {
      ref = JSON.parse(el.getAttribute("data-ref") || "{}");
    } catch {
      /* not JSON: there is nothing to match */
    }
    const matched = detail.matchTasksByRef(ref);
    const nodeId =
      el.getAttribute("data-node-id") || el.getAttribute("data-step-id") || el.getAttribute("data-group-name") || "";
    const hint = el.getAttribute("data-step-status") || el.getAttribute("data-node-state") || null;
    if (matched.length) await detail.openInspectorForTasks(matched, hint, nodeId);
    else {
      // Nothing to inspect (a task that is not in this run): say so, briefly
      const name = el.getAttribute("data-node-name") || el.getAttribute("aria-label") || nodeId;
      G.toast(`“${name}”在这次运行里还没有任务`);
    }
  }

  async function gotoNode(el) {
    const id = el.getAttribute("data-goto-node");
    const node = detail.nodeData(id);
    const tasks = node && node.ref ? detail.matchTasksByRef(node.ref) : [];
    if (tasks.length) await detail.openInspectorForTasks(tasks, node.state, id);
  }

  // A row or a card that names a task opens it in the inspector
  function openTaskRow(el) {
    const taskId = el.getAttribute("data-open-task");
    if (!taskId) return;
    const row = ((store.run && store.run.all_tasks) || []).find((x) => x.task_id === taskId);
    if (!store.taskList.some((x) => x.task_id === taskId)) store.taskList = row ? [row] : store.taskList;
    else if (row) store.taskList = store.taskList.map((x) => (x.task_id === taskId ? row : x));
    const node = route.current.get("node") && store.taskList.length > 1 ? route.current.get("node") : null;
    detail.showTask(taskId, node);
  }

  function selectDispatch(el) {
    route.go(route.with({ dispatch: el.getAttribute("data-select-dispatch"), ...detail.clearView() }), {
      replace: true,
    });
  }

  // What a click does on a run's page, before what the reading views handle (the dispatcher is in the core)
  for (const [selector, action] of [
    [".cv-scale [data-ref]", openCanvasItem],
    ["[data-goto-node]", gotoNode],
    ["[data-open-task]", openTaskRow],
    ["[data-close-inspector]", () => detail.closeInspector()],
    ["[data-select-dispatch]", selectDispatch],
  ]) {
    G.onClick(selector, action);
  }

  // The edge of the inspector is dragged to make it wider or narrower
  document.addEventListener("pointerdown", (ev) => {
    const handle = ev.target instanceof Element ? ev.target.closest("[data-insp-resize]") : null;
    if (!handle) return;
    ev.preventDefault();
    const panel = document.getElementById("inspector");
    const startX = ev.clientX;
    const startW = panel ? panel.getBoundingClientRect().width : ui.inspWidth;
    const move = (e) => {
      const w = Math.min(760, Math.max(320, startW + (startX - e.clientX)));
      ui.inspWidth = w;
      if (panel) panel.style.setProperty("--panel-width", `${w}px`);
      document.body.classList.add("is-resizing");
    };
    const up = () => {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      document.body.classList.remove("is-resizing");
      try {
        localStorage.setItem("grove-insp-width", String(ui.inspWidth));
      } catch {
        /* no storage */
      }
      const panelNow = document.getElementById("inspector");
      if (panelNow) panelNow.style.width = "";
    };
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", up);
  });
})(window.Grove);
