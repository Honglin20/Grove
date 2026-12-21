/* Grove dashboard: the overview tab of a run.
   The five questions of a run answered on one page: the run's own numbers with what the method pinned, the
   progress drawing, the latest failure, the procedure in short, the tasks just done and the ones in flight,
   and the method's own explanation. */
(function (G) {
  "use strict";
  const { esc, region, route, icon, chip, fmtShortDuration, fmtDuration, fmtScore, TONE } = G;
  const views = G.views;
  const shell = G.shell;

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

  function activeTaskRow(t) {
    const soFar = t.started_at
      ? `<span data-elapsed="${Number(t.started_at)}">${esc(fmtShortDuration(Date.now() / 1000 - t.started_at))}</span>`
      : "—";
    return `<tr class="clickable" data-key="a:${esc(t.task_id)}" data-open-task="${esc(t.task_id)}" tabindex="0"><td>${views.taskName(t)}</td><td class="nowrap">${chip(t.status)}</td><td class="nowrap dim">${esc(t.role || t.kind || "")}</td><td class="r nowrap mono">${soFar}</td></tr>`;
  }

  function doneTaskRow(t) {
    return `<tr class="clickable" data-key="d:${esc(t.task_id)}" data-open-task="${esc(t.task_id)}" tabindex="0"><td>${views.taskName(t)}</td><td class="wrap-cell">${esc(t.summary || "—")}</td><td class="r nowrap mono">${esc(fmtShortDuration(t.duration))}</td></tr>`;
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
        <div class="kpi"><div class="kpi-k">用时</div><div class="kpi-v">${esc(fmtDuration(m.wall_seconds))}</div><div class="kpi-s">活跃 ${esc(fmtDuration(m.active_seconds))} · 子代理 ${esc(fmtDuration(m.agent_seconds))}</div></div>
        <div class="kpi"><div class="kpi-k">进行中的任务</div><div class="kpi-v">${fmtScore(tc.running || 0)}</div><div class="kpi-s">排队中 ${fmtScore(tc.ready || 0)} 个</div></div>
        <div class="kpi"><div class="kpi-k">预算</div>${budgetHTML(run.budget || { unset: true, items: [] })}</div>
        ${pinned.map(pinnedCard).join("")}
      </section>`;
  }

  // The run's progress chart, across the whole width
  function progressCard(run) {
    const idx = (run.chart_meta || []).findIndex((c) => c.type === "progress");
    return idx >= 0 ? region(String(run.chart_panels[idx]), 'class="full-span"') : "";
  }

  function recentDoneCard(tasks, href) {
    const rows = tasks.length ? tasks.map(doneTaskRow).join("") : views.emptyRow(3, "还没有完成的任务");
    return `<section class="card">
          <div class="card-h"><h2 class="card-title">最近完成的任务</h2><a class="link" href="${esc(href)}">全部任务${icon("arrow-right", 13)}</a></div>
          <div class="tbl-scroll"><table class="bt"><thead><tr><th>任务</th><th>结果摘要</th><th class="r">用时</th></tr></thead><tbody>${rows}</tbody></table></div>
        </section>`;
  }

  function activeTasksCard(tasks, strip, href) {
    // Nothing in hand: the sentence on its own, not a table's header over it
    const table = tasks.length
      ? `<div class="tbl-scroll"><table class="bt"><thead><tr><th>任务</th><th>状态</th><th>角色</th><th class="r">已用时间</th></tr></thead><tbody>${tasks.map(activeTaskRow).join("")}</tbody></table></div>`
      : `<span class="empty">现在没有进行中的任务</span>`;
    return `<section class="card">
          <div class="card-h"><h2 class="card-title">进行中与排队中</h2><a class="link" href="${esc(href)}">打开流程${icon("arrow-right", 13)}</a></div>
          <div class="pstrip">${processStrip(strip)}</div>
          ${table}
        </section>`;
  }

  function overviewTab(run) {
    const project = route.current.project || run.project_id || null;
    return `<div class="container" data-key="tab:overview">
      ${latestErrorBanner(run.latest_error)}
      ${baseKpis(run)}
      ${progressCard(run)}
      <div class="ov-two-col">
        ${recentDoneCard((run.recent_done_tasks || []).slice(0, 8), shell.runHref(run.run_id, "tables", { project, status: "done" }))}
        ${activeTasksCard((run.active_tasks || []).slice(0, 8), run.process_strip || [], shell.runHref(run.run_id, "process", { project }))}
      </div>
      ${(run.overview_markdown || []).join("")}
    </div>`;
  }

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.overview = overviewTab;
})(window.Grove);
