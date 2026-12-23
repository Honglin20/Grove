/* Grove dashboard: the overview tab of a run.
   The five questions of a run answered on one page: the run's own numbers with what the method pinned, the
   progress drawing, the latest failure, the procedure in short, the nodes that have a result and the nodes at
   work now, and the method's own explanation. */
(function (G) {
  "use strict";
  const { esc, region, route, icon, chip, fmtShortDuration, fmtDuration, fmtScore, TONE, store } = G;
  const views = G.views;
  const shell = G.shell;
  const detail = G.detail;

  function budgetBar(it) {
    const pct = Math.min(100, Math.max(0, Number(it.percent || 0))).toFixed(0);
    return `<div class="bbar-row" title="${esc(it.said || it.label)}"><span class="bbar-k">${esc(it.label)}</span><span class="bbar-track"><i class="bbar-fill${it.exceeded ? " over" : ""}" style="width:${pct}%"></i></span><span class="bbar-v">${esc(it.display)}</span></div>`;
  }

  function budgetHTML(budget) {
    if (budget.unset) return `<div class="kpi-v">不限</div>`;
    return `<div class="bbar-list">${(budget.items || []).map(budgetBar).join("")}</div>`;
  }

  // The top bar carries the status and its sentence on every tab. What it does not carry is the last failure,
  // which stands at the top of the overview for as long as it is the run's latest event.
  function latestErrorBanner(error) {
    if (!error || !error.is_latest) return "";
    const said = `${error.task_name || error.task_id}：${error.text || error.message || ""}`;
    return `<div class="banner banner-bad" role="alert">${icon("alert", 16)}<div class="banner-body"><b>最近一次事件是任务失败</b><span>${esc(said)}</span></div><button type="button" class="btn" data-open-task="${esc(error.task_id)}">查看任务${icon("arrow-right", 14)}</button></div>`;
  }

  // Where the run is in its procedure: its latest steps, each a button to the process tab
  function processStrip(strip) {
    const shown = strip.slice(0, 6);
    const more = Math.max(0, strip.length - shown.length);
    if (!shown.length) return `<span class="empty">流程页上还没有节点</span>`;
    const pills = shown
      .map(
        (st) =>
          `<button type="button" class="pstep-pill" data-tone="${TONE[st.status] || "neutral"}" data-switch-tab="process" title="${esc(st.title || st.label)}"><i class="dot"></i><span class="pill-text">${esc(st.label)}</span></button>`,
      )
      .join("");
    return (
      pills +
      (more
        ? `<button type="button" class="pstep-pill pstep-more" data-switch-tab="process">还有 ${more} 项</button>`
        : "")
    );
  }

  // What the method pinned, drawn the way the base's numbers are
  function pinnedCard(it) {
    const compareLine = it.compare ? `<div class="kpi-s">${esc(it.compare)}</div>` : "";
    const unit = it.unit ? `<span class="unit">${esc(it.unit)}</span>` : "";
    return `<div class="kpi" data-stat-id="${esc(it.id || "")}"><div class="kpi-k">${esc(it.caption || it.id || "")}</div><div class="kpi-v">${esc(G.pinnedValue(it))}${unit}</div>${compareLine}</div>`;
  }

  // Four numbers or fewer stand in one row; more make two even rows, unless the column is wide enough for all
  function kpiColumns(count) {
    return count <= 4 || G.layout.width >= 1180 ? count : Math.ceil(count / 2);
  }

  // How long the run has taken, counted the way the top bar counts it: from its start while it runs, the
  // whole of it once it is over. A run whose engine is gone stops where it last changed
  function wallOf(run) {
    const from = Number(run.created_at);
    const until = Number(run.finished_at);
    const gone = G.engineGone(run);
    if (!G.TERMINAL_STATUSES.has(run.status) && from > 0 && !gone)
      return `<div class="kpi-v" data-elapsed="${from}">${esc(fmtDuration(Date.now() / 1000 - from))}</div>`;
    if (gone) {
      const stood = Number(G.lastChange(run)) || Date.now() / 1000;
      return `<div class="kpi-v" title="推进它的引擎进程已不在：用时停在最后活动">${esc(fmtDuration(stood - from))}</div>`;
    }
    return `<div class="kpi-v">${esc(fmtDuration((until > 0 ? until : from + Number((run.metrics || {}).wall_seconds || 0)) - from))}</div>`;
  }

  // The base's own numbers: how far the run is, how long it took, how much is under way, what is left of the budget
  function baseKpis(run) {
    const tc = run.task_counts || {};
    const m = run.metrics || {};
    const done = Number(tc.done || 0);
    const total = Number(tc.total || 0);
    const pct = total ? Math.min(100, Math.round((done / total) * 100)) : 0;
    const pinned = (run.pinned_stats || []).slice(0, 4);
    return `<section class="base-kpis" aria-label="关键数字" style="--n:${kpiColumns(4 + pinned.length)}">
        <div class="kpi"><div class="kpi-k">已完成的任务</div><div class="kpi-v"><b>${fmtScore(done)}</b> / ${fmtScore(total)}</div><div class="kpi-bar"><i style="width:${pct}%"></i></div><div class="kpi-s">失败 ${fmtScore(tc.failed || 0)} · 作废 ${fmtScore(tc.cancelled || 0)}</div></div>
        <div class="kpi"><div class="kpi-k">用时</div>${wallOf(run)}<div class="kpi-s">活跃 ${esc(fmtDuration(m.active_seconds))} · 子代理 ${esc(fmtDuration(m.agent_seconds))}</div></div>
        <div class="kpi"><div class="kpi-k">进行中的任务</div><div class="kpi-v">${fmtScore(tc.running || 0)}</div><div class="kpi-s">排队中 ${fmtScore(tc.ready || 0)} 个</div></div>
        <div class="kpi"><div class="kpi-k">预算</div>${budgetHTML(run.budget || { unset: true, items: [] })}</div>
        ${pinned.map(pinnedCard).join("")}
      </section>`;
  }

  // The run's progress chart, across the whole width. The base's trend of the best so far comes first where
  // there is one; the trade-off and the method's other charts are on the charts tab (the overview stays within
  // two screens)
  function progressCard(run) {
    const idx = (run.chart_meta || []).findIndex((c) => c.type === "progress");
    return idx >= 0 ? region(String(run.chart_panels[idx]), 'class="full-span"') : "";
  }

  // ---------- the two cards: what came out, and what is going on ----------

  const nodeTitle = (node) => node.title || node.label || node.id;

  // How long a node has been at it: from when the first of its tasks started, counting while it runs; where
  // it stopped (``until``), from then to then
  function nodeElapsed(node, until) {
    const ids = new Set(node.task_ids || []);
    const starts = detail
      .allTasks()
      .filter((t) => ids.has(t.task_id))
      .map((t) => Number(t.started_at))
      .filter((n) => n > 0);
    if (!starts.length) return "—";
    const from = Math.min(...starts);
    if (Number(until) > 0) return esc(fmtDuration(Number(until) - from));
    return `<span data-elapsed="${from}">${esc(fmtDuration(Date.now() / 1000 - from))}</span>`;
  }

  // A line of one of the two cards: what it is called on top, one thing more under it. The whole line opens
  // the page of the node
  function nodeLine(node, said) {
    return `<a class="ov-row" href="${esc(detail.nodeHref(node.id))}" data-open-node="${esc(node.id)}"><span class="ov-row-t">${esc(nodeTitle(node))}</span><span class="ov-row-s">${said}</span></a>`;
  }

  // A node that has a result says what it measured
  const resultLine = (node) => nodeLine(node, esc(node.summary || "—"));

  // A node at work says where it is in the procedure, or what it is doing, and for how long
  function activeLine(node) {
    const stage = (node.stage && node.stage.label) || node.activity || "";
    return nodeLine(node, `${esc(stage)}${stage ? " · " : ""}已用 ${nodeElapsed(node)}`);
  }

  // A node the method left running where the run is over: nothing is at work any more, and it stopped when
  // the run did
  const unfinishedLine = (node) =>
    nodeLine(node, `没有做完 · 已用 ${nodeElapsed(node, (store.run && store.run.finished_at) || 0)}`);

  // One of the two cards: its title, a way out of it, what stands fixed above its lines, and the lines inside
  // a region that scrolls when there are many
  function twoCard({ key, title, link, to, fixed = "", lines = "", empty }) {
    return `<section class="card ov-card" data-key="${key}">
          <div class="card-h"><h2 class="card-title">${title}</h2><a class="link" href="${esc(to)}">${link}${icon("arrow-right", 13)}</a></div>
          ${fixed}
          <div class="card-scroll">${lines || `<div class="sec-empty">${empty}</div>`}</div>
        </section>`;
  }

  // The card of what is at work: the procedure in short stands fixed above the lines
  function activeCard(strip, lines, to, empty, title = "进行中") {
    return twoCard({
      key: "ov-active",
      title,
      link: "打开流程",
      to,
      fixed: region(processStrip(strip), 'class="pstrip"'),
      lines,
      empty,
    });
  }

  // The nodes that have a result, and the nodes at work now (those that have no result yet: their pages say
  // what they are doing)
  function cardsOfNodes(run, project) {
    // A node has a result where it measured something or, in a run recorded before nodes carried readings,
    // where it is done and the method said what came of it
    const resulted = (n) =>
      (n.metrics || []).length > 0 || (n.state === "done" && n.clickable !== false && !!n.summary);
    const has = (n) => (n.metrics || []).length > 0;
    const results = (run.nodes || []).filter(resulted);
    const active = (run.nodes || []).filter((n) => n.state === "running" && !has(n));
    // A run that is over has nothing at work: the card says what was left unfinished instead
    const unfinished = active.length ? [] : (run.nodes || []).filter((n) => n.state === "unfinished");
    const to = shell.runHref(run.run_id, "process", { project });
    const lines = (unfinished.length ? unfinished : active).map(unfinished.length ? unfinishedLine : activeLine);
    return `<div class="ov-two-col">
        ${twoCard({ key: "ov-results", title: "已出结果", link: "全部结果", to, lines: results.map(resultLine).join(""), empty: "还没有出结果的节点" })}
        ${activeCard(run.process_strip || [], lines.join(""), to, "现在没有进行中的节点", unfinished.length ? "未完成" : "进行中")}
      </div>`;
  }

  // How long a task has been at it, counting while it runs
  function soFar(t) {
    if (!(Number(t.started_at) > 0)) return "—";
    return `<span data-elapsed="${Number(t.started_at)}">${esc(fmtDuration(Date.now() / 1000 - t.started_at))}</span>`;
  }

  // A line of one of the two cards of a run without nodes: the task by what it is for, and one thing more
  function taskLine(t, said) {
    return `<a class="ov-row" href="${esc(detail.taskHref(t.task_id))}" data-open-task="${esc(t.task_id)}"><span class="ov-row-t">${esc(views.taskLabel(t))}</span><span class="ov-row-s">${said}</span></a>`;
  }

  // A run whose method says nothing of its nodes: the same two cards by task. A task is called by what it is
  // for, never by the summary it wrote of itself
  function cardsOfTasks(run, project) {
    const done = run.recent_done_tasks || [];
    const active = run.active_tasks || [];
    const doneLines = done.map((t) => taskLine(t, `用时 ${esc(fmtShortDuration(t.duration))}`)).join("");
    const activeLines = active.map((t) => taskLine(t, `${chip(t.status)} 已用 ${soFar(t)}`)).join("");
    return `<div class="ov-two-col">
        ${twoCard({ key: "ov-results", title: "已出结果", link: "全部任务", to: shell.runHref(run.run_id, "tables", { project, status: "done" }), lines: doneLines, empty: "还没有完成的任务" })}
        ${activeCard(run.process_strip || [], activeLines, shell.runHref(run.run_id, "process", { project }), "现在没有进行中的任务")}
      </div>`;
  }

  function overviewTab(run) {
    const project = route.current.project || run.project_id || null;
    return `<div class="container" data-key="tab:overview">
      ${latestErrorBanner(run.latest_error)}
      ${baseKpis(run)}
      ${progressCard(run)}
      ${(run.nodes || []).length ? cardsOfNodes(run, project) : cardsOfTasks(run, project)}
      ${(run.overview_markdown || []).join("")}
    </div>`;
  }

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.overview = overviewTab;
})(window.Grove);
