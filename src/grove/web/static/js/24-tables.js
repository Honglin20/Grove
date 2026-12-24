/* Grove dashboard: the tables tab of a run.
   Every task of the run as one table, filtered by its state and searched; failure and waste are seen in one
   place. Below it, the tables the method pushed. */
(function (G) {
  "use strict";
  const { esc, region, route, chip, fmtScore, fmtShortDuration, STATUS_LABEL } = G;
  const views = G.views;
  const kit = G.tableKit;

  // Whether a task is shown: by its status, and by whether anything of it says what was searched for
  function taskMatches(status, q) {
    return (t) =>
      (status === "all" || t.status === status) &&
      (!q ||
        [t.task_id, t.display_title, t.name, t.role, t.summary, t.error_text, t.error_message].some((v) =>
          String(v || "")
            .toLowerCase()
            .includes(q),
        ));
  }

  // A task as the table shows it: what it is for (its role and number are the small label under that), its
  // status, how many times it ran, how long, and what came of it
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

  function tablesTab(run) {
    const r = route.current;
    const tasks = run.all_tasks || [];
    const status = r.get("status") || "all";
    const q = (r.get("q") || "").trim().toLowerCase();
    const count = (s) => tasks.filter((t) => t.status === s).length;
    const nothing = q ? "没有匹配的任务" : status === "all" ? "这次运行还没有任务" : "没有这个状态的任务";
    const table = views.dataTable({
      id: "tasks",
      cols: views.withCsv("tasks", taskColumns()),
      extraCsv: views.extraCsv.tasks,
      rows: tasks.filter(taskMatches(status, q)),
      key: (t) => `t:${t.task_id}`,
      rowAttrs: (t) => `data-open-task="${esc(t.task_id)}" tabindex="0"`,
      empty: `<span class="empty">${nothing}</span>`,
      csvName: "tasks.csv",
    });
    const methodTables = (run.table_panels || []).join("");
    return `<div class="container wide" data-key="tab:tables">
      <section class="card">
        <div class="card-h">
          <h2 class="card-title">任务</h2>
          <div class="toolbar">
            ${kit.searchBox("data-table-q", r.get("q") || "", "搜索任务名、编号或摘要", "搜索任务")}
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
      </section>
      ${methodTables ? `<h2 class="sec-title">方法推来的表</h2>${region(`<div class="ggrid">${methodTables}</div>`)}` : ""}
    </div>`;
  }

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.tables = tablesTab;

  // What the task table's columns write to a file, one value for each column in its order; then what the table
  // keeps in small print under the task's name, each a column of its own in the file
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

  // A filter of the tasks starts its table again from the first page, unsorted
  function setFilter(el) {
    const key = el.getAttribute("data-task-filter");
    route.go(route.with({ status: key === "all" ? null : key, page: null, sort: null, dir: null }), {
      replace: true,
    });
  }

  for (const [selector, action] of [["[data-task-filter]", setFilter]]) {
    G.onClick(selector, action);
  }

  // The search box of the table writes what is typed into the address
  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement)) return;
    if (t.hasAttribute("data-table-q")) {
      const q = t.value.trim();
      if (q !== (route.current.get("q") || "")) route.patch({ q: q || null, page: null });
    }
  });
})(window.Grove);
