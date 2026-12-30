/* Grove dashboard: the records tab of a run.
   Run summary, undelivered human notes, the complete underlying Tasks table (moved from Tables tab under Plan A),
   the Events table, and the configuration snapshot. */
(function (G) {
  "use strict";
  const {
    esc,
    route,
    icon,
    chip,
    fmtBytes,
    fmtDateTimeSeconds,
    fmtDuration,
    fmtScore,
    fmtShortDuration,
    STATUS_LABEL,
  } = G;
  const views = G.views;
  const shell = G.shell;
  const kit = G.tableKit;

  const EVENT_LABEL = {
    task_done: "任务完成",
    task_failed: "任务失败",
    note: "人工插话",
    started: "启动",
    resumed: "恢复",
  };
  const SYSTEM_EVENTS = new Set(["started", "resumed"]);
  const eventGroup = (e) => (SYSTEM_EVENTS.has(e.kind) ? "system" : e.kind);

  function taskMatches(status, tq) {
    return (t) =>
      (status === "all" || t.status === status) &&
      (!tq ||
        [t.task_id, t.display_title, t.name, t.role, t.summary, t.error_text, t.error_message].some((v) =>
          String(v || "")
            .toLowerCase()
            .includes(tq),
        ));
  }

  function taskColumns() {
    const outcome = (t) =>
      esc(t.status === "failed" ? t.error_text || t.error_message || t.summary || "失败" : t.summary || "—");
    return [
      {
        k: "task",
        label: "任务",
        first: "asc",
        sort: (t) => String(t.display_title || t.task_id || "").toLowerCase(),
        render: views.taskName,
      },
      {
        k: "status",
        label: "状态",
        sort: (t) => Object.keys(STATUS_LABEL).indexOf(t.status),
        render: (t) => chip(t.status),
      },
      {
        k: "dispatch",
        label: "执行",
        align: "r",
        first: "desc",
        sort: (t) => Number(t.dispatch_count || 0),
        render: (t) => `第 ${fmtScore(Math.max(1, Number(t.dispatch_count || 0)))} 次`,
      },
      {
        k: "duration",
        label: "用时",
        align: "r",
        first: "desc",
        sort: (t) => (t.duration === null || t.duration === undefined ? null : Number(t.duration)),
        render: (t) => esc(fmtShortDuration(t.duration)),
      },
      {
        k: "summary",
        label: "结果",
        render: (t) => `<span class="wrap-cell${t.status === "failed" ? " neg" : ""}">${outcome(t)}</span>`,
      },
    ];
  }

  function tasksCard(run, r) {
    const tasks = run.all_tasks || [];
    const status = r.get("status") || "all";
    const tq = (r.get("tq") || "").trim().toLowerCase();
    const count = (s) => tasks.filter((t) => t.status === s).length;
    const nothing = tq ? "没有匹配的任务" : status === "all" ? "这次运行还没有任务" : "没有这个状态的任务";
    const table = views.dataTable({
      id: "tasks",
      cols: views.withCsv("tasks", taskColumns()),
      extraCsv: views.extraCsv.tasks,
      rows: tasks.filter(taskMatches(status, tq)),
      key: (t) => `t:${t.task_id}`,
      rowAttrs: (t) => `data-open-task="${esc(t.task_id)}" tabindex="0"`,
      empty: `<span class="empty">${nothing}</span>`,
      csvName: "tasks.csv",
    });
    return `<section class="card" data-key="records-tasks">
      <div class="card-h">
        <h2 class="card-title">任务</h2>
        <div class="toolbar">
          ${kit.searchBox("data-task-q", r.get("tq") || "", "搜索任务名、编号或摘要", "搜索任务")}
          ${kit.statusSeg(
            [
              ["all", "全部", tasks.length],
              ["running", "运行中", count("running")],
              ["ready", "排队中", count("ready")],
              ["done", "完成", count("done")],
              ["failed", "失败", count("failed")],
              ["cancelled", "作废", count("cancelled")],
            ],
            status,
            "data-task-filter",
          )}
        </div>
      </div>
      ${table}
    </section>`;
  }

  function eventMatches(filter, q) {
    return (e) => {
      if (filter !== "all" && eventGroup(e) !== filter) return false;
      return (
        !q ||
        [e.summary, e.task_id, e.kind, EVENT_LABEL[e.kind]].some((v) =>
          String(v || "")
            .toLowerCase()
            .includes(q),
        )
      );
    };
  }

  function eventColumns(run) {
    const taskOf = (id) => (run.all_tasks || []).find((x) => x.task_id === id);
    const taskName = (e) => String((taskOf(e.task_id) || {}).display_title || e.task_id || "");
    const taskCell = (e) => {
      if (!e.task_id) return `<span class="dim">—</span>`;
      const task = taskOf(e.task_id);
      return task ? views.taskName(task) : `<span class="cell-sub mono">${esc(e.task_id)}</span>`;
    };
    return [
      {
        k: "time",
        label: "时间",
        first: "desc",
        sort: (e) => Number(e.created_at || 0),
        render: (e) => `<span class="nowrap mono">${esc(fmtDateTimeSeconds(e.created_at))}</span>`,
      },
      {
        k: "kind",
        label: "类型",
        first: "asc",
        sort: (e) => EVENT_LABEL[e.kind] || e.kind,
        render: (e) =>
          `<span class="ev-kind" data-kind="${esc(e.kind)}"><i class="dot"></i>${esc(EVENT_LABEL[e.kind] || e.kind)}</span>`,
      },
      { k: "task", label: "任务", first: "asc", sort: taskName, render: taskCell },
      { k: "summary", label: "详情", render: (e) => `<span class="wrap-cell">${esc(e.summary || "")}</span>` },
      {
        k: "seq",
        label: "序号",
        align: "r",
        first: "desc",
        sort: (e) => Number(e.seq || 0),
        render: (e) => `<span class="mono dim">${esc(e.seq)}</span>`,
      },
    ];
  }

  function runSummary(run) {
    const m = run.metrics || {};
    const tc = run.task_counts || {};
    const res = Object.entries(m.resource_seconds || {});
    const verdict = shell.sentenceDetail(run.status_sentence, `${G.statusName(run)}：`);
    return `<section class="card">
        <div class="card-h"><h2 class="card-title">运行摘要</h2></div>
        <dl class="kv-grid">
          <dt>结论</dt><dd>${chip(run.status, G.engineGone(run) ? { label: "运行已中断", tone: "bad" } : undefined)}<span>${esc(verdict)}</span></dd>
          <dt>开始</dt><dd class="mono">${esc(fmtDateTimeSeconds(run.created_at))}</dd>
          ${run.finished_at ? `<dt>结束</dt><dd class="mono">${esc(fmtDateTimeSeconds(run.finished_at))}</dd>` : ""}
          <dt>耗时</dt><dd><span class="kv-num">总时长 ${esc(fmtDuration(m.wall_seconds))}</span><span class="kv-num">活跃 ${esc(fmtDuration(m.active_seconds))}</span><span class="kv-num">子代理 ${esc(fmtDuration(m.agent_seconds))}</span>${res.map(([k, v]) => `<span class="kv-num">${esc(k)} ${esc(fmtDuration(v))}</span>`).join("")}</dd>
          <dt>任务</dt><dd>${fmtScore(tc.done || 0)} 完成，${fmtScore(tc.failed || 0)} 失败，${fmtScore(tc.cancelled || 0)} 作废，共 ${fmtScore(tc.total || 0)}</dd>
          ${run.finish_summary ? `<dt>结束原因</dt><dd>${esc(run.finish_summary)}</dd>` : ""}
          ${run.apply_command ? `<dt>优选落地</dt><dd><code class="mono">${esc(run.apply_command)}</code>${run.finish_task_id ? `<button type="button" class="btn-ctl" data-open-task="${esc(run.finish_task_id)}">查看产物${icon("arrow-right", 13)}</button>` : ""}</dd>` : ""}
        </dl>
      </section>`;
  }

  function undeliveredNotes(notes) {
    if (!notes.length) return "";
    return `<section class="card"><div class="card-h"><h2 class="card-title">还没有送到方法的插话</h2></div><ul class="note-list">${notes.map((n) => `<li data-key="n:${esc(n.seq)}"><span class="mono dim">#${esc(n.seq)}</span>${esc(n.text)}</li>`).join("")}</ul></section>`;
  }

  function runDeliverablesCard(run) {
    const items = [];
    const sorted = [...(run.all_tasks || [])].sort(
      (a, b) => Number(b.finished_at || b.created_at || 0) - Number(a.finished_at || a.created_at || 0),
    );
    for (const t of sorted) {
      for (const d of t.deliverables || []) {
        if (d && d.exists) items.push({ task: t, doc: d });
      }
    }
    if (!items.length) return "";
    const rows = items
      .map(({ task, doc }) => {
        const name = doc.label && doc.label !== doc.path ? `${doc.label} (${doc.path})` : doc.path;
        const from = views.taskLabel(task);
        const dl = G.fileDownloadLink(task.task_id, doc.path, { source: "deliverable", cls: "btn-ctl nd-act-btn" });
        const openAttr = doc.is_image
          ? `data-open-task="${esc(task.task_id)}"`
          : `data-open-record-file="${esc(`${task.task_id}|${doc.path}`)}"`;
        return `<div class="file-row-wrap" data-key="rec-deliv:${esc(task.task_id)}:${esc(doc.path)}">
          <button type="button" class="file-row" ${openAttr} title="${esc(doc.path)}">
            <span class="file-ic">${icon("file", 14)}</span>
            <span class="file-name" title="${esc(name)}">${esc(name)}</span>
            <span class="nd-doc-from" title="${esc(from)}">${esc(from)}</span>
            <span class="file-meta">${esc(fmtBytes(doc.size_bytes))}</span>
          </button>
          ${dl}
        </div>`;
      })
      .join("");
    return `<section class="card" data-key="records-deliverables">
      <div class="card-h"><h2 class="card-title">交付文件</h2><span class="sec-n">${items.length} 个</span></div>
      <div class="file-list rec-file-list">${rows}</div>
    </section>`;
  }

  function recordsTab(run) {
    const r = route.current;
    const events = run.events || [];
    const filter = r.get("events") || "all";
    const q = (r.get("q") || "").trim().toLowerCase();
    const count = (k) => events.filter((e) => eventGroup(e) === k).length;
    const eventTable = views.dataTable({
      id: "events",
      pageSize: 50,
      cols: views.withCsv("events", eventColumns(run)),
      rows: events.filter(eventMatches(filter, q)),
      key: (e) => `e:${e.seq}`,
      empty: `<span class="empty">没有这样的事件</span>`,
      csvName: "events.csv",
    });
    return `<div class="container wide" data-key="tab:records">
      ${G.net.online ? "" : shell.netBanner()}
      ${runSummary(run)}
      ${runDeliverablesCard(run)}
      ${undeliveredNotes(run.unused_notes || [])}
      ${tasksCard(run, r)}
      <section class="card">
        <div class="card-h">
          <h2 class="card-title">事件</h2>
          <div class="toolbar">
            ${kit.searchBox("data-events-q", r.get("q") || "", "搜索事件", "搜索事件")}
            ${kit.statusSeg(
              [
                ["all", "全部", events.length],
                ["task_done", "任务完成", count("task_done")],
                ["task_failed", "任务失败", count("task_failed")],
                ["note", "人工插话", count("note")],
                ["system", "启动与恢复", count("system")],
              ],
              filter,
              "data-event-filter",
            )}
          </div>
        </div>
        ${eventTable}
      </section>
      <details class="card cfg-card" data-key="cfg">
        <summary>${icon("file", 16)}配置快照</summary>
        <pre class="json">${esc(JSON.stringify(run.config_snapshot || {}, null, 2))}</pre>
      </details>
    </div>`;
  }

  views.runTab.records = recordsTab;

  views.csv.tasks = (t) => [
    t.display_title || t.task_id,
    STATUS_LABEL[t.status] || t.status,
    t.dispatch_count,
    t.duration,
    t.status === "failed" ? t.error_text || t.error_message : t.summary,
  ];
  (views.extraCsv = views.extraCsv || {}).tasks = [
    { label: "编号", value: (t) => t.task_id },
    { label: "角色", value: (t) => t.role || t.kind },
  ];
  views.csv.events = (e) => [
    fmtDateTimeSeconds(e.created_at),
    EVENT_LABEL[e.kind] || e.kind,
    e.task_id,
    e.summary,
    e.seq,
  ];

  function setTaskFilter(el) {
    const key = el.getAttribute("data-task-filter");
    route.go(route.with({ status: key === "all" ? null : key, page: null, sort: null, dir: null }), { replace: true });
  }

  function setEventFilter(el) {
    const key = el.getAttribute("data-event-filter");
    route.go(route.with({ events: key === "all" ? null : key, page: null, sort: null, dir: null }), { replace: true });
  }

  function openRecordFile(el) {
    const raw = el.getAttribute("data-open-record-file") || "";
    const sep = raw.indexOf("|");
    if (sep <= 0) return;
    const taskId = raw.slice(0, sep);
    const path = raw.slice(sep + 1);
    const r = route.current;
    const project = r.project || (G.store.run && G.store.run.project_id) || null;
    route.go(
      route.build(
        { view: "task", runId: r.runId, taskId },
        { params: { project, view: "diff", diff: path, file: "1" } },
      ),
    );
  }

  for (const [selector, action] of [
    ["[data-task-filter]", setTaskFilter],
    ["[data-event-filter]", setEventFilter],
    ["[data-open-record-file]", openRecordFile],
  ]) {
    G.onClick(selector, action);
  }

  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement)) return;
    if (t.hasAttribute("data-task-q")) {
      const tq = t.value.trim();
      if (tq !== (route.current.get("tq") || "")) route.patch({ tq: tq || null, page: null });
    } else if (t.hasAttribute("data-events-q")) {
      const q = t.value.trim();
      if (q !== (route.current.get("q") || "")) route.patch({ q: q || null, page: null });
    }
  });
})(window.Grove);
