/* Grove dashboard: the records tab of a run.
   The run's records: the events as one table, filtered by their kind and searched, the summary of the run, the
   notes the person left that the method has not been given, and the configuration the run started with. */
(function (G) {
  "use strict";
  const { esc, route, icon, chip, fmtDateTimeSeconds, fmtDuration, fmtScore } = G;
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
  // Starting and resuming are shown as one group
  const SYSTEM_EVENTS = new Set(["started", "resumed"]);
  const eventGroup = (e) => (SYSTEM_EVENTS.has(e.kind) ? "system" : e.kind);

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
      // A task the run still lists is called by what it is for; otherwise only its number is known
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
      {
        k: "task",
        label: "任务",
        first: "asc",
        sort: taskName,
        render: taskCell,
      },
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

  // Notes the person left for the method that the method has not been given yet
  function undeliveredNotes(notes) {
    if (!notes.length) return "";
    return `<section class="card"><div class="card-h"><h2 class="card-title">还没有送到方法的插话</h2></div><ul class="note-list">${notes.map((n) => `<li data-key="n:${esc(n.seq)}"><span class="mono dim">#${esc(n.seq)}</span>${esc(n.text)}</li>`).join("")}</ul></section>`;
  }

  function recordsTab(run) {
    const r = route.current;
    const events = run.events || [];
    const filter = r.get("events") || "all";
    const q = (r.get("q") || "").trim().toLowerCase();
    const count = (k) => events.filter((e) => eventGroup(e) === k).length;
    const table = views.dataTable({
      id: "events",
      pageSize: 50,
      cols: views.withCsv("events", eventColumns(run)),
      rows: events.filter(eventMatches(filter, q)),
      key: (e) => `e:${e.seq}`,
      empty: `<span class="empty">没有这样的事件</span>`,
      csvName: "events.csv",
    });
    return `<div class="container" data-key="tab:records">
      ${G.net.online ? "" : shell.netBanner()}
      ${runSummary(run)}
      ${undeliveredNotes(run.unused_notes || [])}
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
        ${table}
      </section>
      <details class="card cfg-card" data-key="cfg">
        <summary>${icon("file", 16)}配置快照</summary>
        <pre class="json">${esc(JSON.stringify(run.config_snapshot || {}, null, 2))}</pre>
      </details>
    </div>`;
  }

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.records = recordsTab;

  // What the events table's columns write to a file
  views.csv.events = (e) => [
    fmtDateTimeSeconds(e.created_at),
    EVENT_LABEL[e.kind] || e.kind,
    e.task_id,
    e.summary,
    e.seq,
  ];

  // A filter of the events starts its table again from the first page, unsorted
  function setFilter(el) {
    const key = el.getAttribute("data-event-filter");
    route.go(route.with({ events: key === "all" ? null : key, page: null, sort: null, dir: null }), {
      replace: true,
    });
  }

  for (const [selector, action] of [["[data-event-filter]", setFilter]]) {
    G.onClick(selector, action);
  }

  // The search box of the events writes what is typed into the address
  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement)) return;
    if (t.hasAttribute("data-events-q")) {
      const q = t.value.trim();
      if (q !== (route.current.get("q") || "")) route.patch({ q: q || null, page: null });
    }
  });
})(window.Grove);
