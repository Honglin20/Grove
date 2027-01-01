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

  // Where the run is in its procedure: its latest steps, each jumping to process tab (and highlighting its node)
  function processStrip(strip, run, project) {
    const shown = strip.slice(0, 6);
    const more = Math.max(0, strip.length - shown.length);
    if (!shown.length) return `<span class="empty">流程页上还没有节点</span>`;
    const pills = shown
      .map((st) => {
        const nid = st.node_id || st.id || "";
        const inner = `<i class="dot"></i><span class="pill-text">${esc(st.label)}</span>`;
        if (run && nid && detail.nodeData(nid)) {
          const href = shell.runHref(run.run_id, "process", { project, inspect: nid });
          return `<a class="pstep-pill" data-tone="${TONE[st.status] || "neutral"}" href="${esc(href)}" title="${esc(st.title || st.label)}">${inner}</a>`;
        }
        return `<button type="button" class="pstep-pill" data-tone="${TONE[st.status] || "neutral"}" data-switch-tab="process" title="${esc(st.title || st.label)}">${inner}</button>`;
      })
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

  function progressKpi(run, tc) {
    const p = run.progress;
    const doneTasks = Number(tc.done || 0);
    const totalTasks = Number(tc.total || 0);
    const runningTasks = Number(tc.running || 0);
    const failedTasks = Number(tc.failed || 0);
    let valHtml = esc(run.progress_text || "尚无进展");
    let bar = "";
    if (p && Number.isFinite(Number(p.done))) {
      const hasTotal = Number(p.total) > 0;
      const totalPart = hasTotal ? ` / ${fmtScore(p.total)}` : "";
      const unitPart = p.unit ? `<span class="unit">${esc(p.unit)}</span>` : "";
      valHtml = `<b>${fmtScore(p.done)}</b>${totalPart}${unitPart}`;
      if (hasTotal) {
        const pct = Math.min(100, Math.max(0, Math.round((Number(p.done) / Number(p.total)) * 100)));
        bar = `<div class="kpi-bar"><i style="width:${pct}%"></i></div>`;
      }
    }
    const failPart = failedTasks ? ` · 失败 ${fmtScore(failedTasks)}` : "";
    const sub = `任务 ${fmtScore(doneTasks)} / ${fmtScore(totalTasks)} · 进行中 ${fmtScore(runningTasks)}${failPart}`;
    return `<div class="kpi" data-key="kpi:progress"><div class="kpi-k">进展</div><div class="kpi-v">${valHtml}</div>${bar}<div class="kpi-s">${sub}</div></div>`;
  }

  function bestKpi(run) {
    const b = run.best;
    if (!b) return "";
    const hasVal = b.value !== null && b.value !== undefined && b.number;
    const num = hasVal ? esc(b.number) : "—";
    const metric = b.metric ? `<span class="unit">${esc(b.metric)}</span>` : "";
    const sub = b.compare ? `<div class="kpi-s">${esc(b.compare)}</div>` : "";
    return `<div class="kpi" data-key="kpi:best"><div class="kpi-k">当前最佳</div><div class="kpi-v">${num}${metric}</div>${sub}</div>`;
  }

  // The numbers the base KPIs show, written as a pin writes them (no spaces): a pin showing one of them is
  // the same number over again (「当前最优 0.0271」 beside 「当前最佳 0.0271」)
  function shownNumbers(run) {
    const out = [];
    const p = run.progress;
    if (p && Number.isFinite(Number(p.done)) && Number(p.total) > 0) {
      const done = fmtScore(p.done);
      out.push(done, `${done}/${fmtScore(p.total)}`, `${done}/${fmtScore(p.total)}${p.unit || ""}`);
    }
    const b = run.best;
    if (b && b.number !== null && b.number !== undefined) out.push(`${b.number}`, `${b.number}${b.metric || ""}`);
    return out.map((s) => String(s).replace(/\s+/g, ""));
  }

  function extraPinnedStats(run) {
    let skippedProgress = Boolean(run.progress);
    let skippedBest = Boolean(run.best);
    const shown = shownNumbers(run);
    const out = [];
    for (const it of run.pinned_stats || []) {
      if (skippedProgress && it.progress) {
        skippedProgress = false;
        continue;
      }
      if (skippedBest && it.best) {
        skippedBest = false;
        continue;
      }
      const pin = G.pinnedValue(it).replace(/\s+/g, "");
      if (shown.includes(pin) || shown.includes(pin + (it.unit || ""))) continue;
      out.push(it);
      if (out.length >= 2) break;
    }
    return out;
  }

  // Primary key numbers of the run: method-unit progress, current best, elapsed time, budget, and extra method pins
  function baseKpis(run) {
    const tc = run.task_counts || {};
    const m = run.metrics || {};
    const best = bestKpi(run);
    const extra = extraPinnedStats(run);
    const count = 3 + (best ? 1 : 0) + extra.length;
    return `<section class="base-kpis" aria-label="关键数字" style="--n:${kpiColumns(count)}">
        ${progressKpi(run, tc)}
        ${best}
        <div class="kpi"><div class="kpi-k">用时</div>${wallOf(run)}<div class="kpi-s">活跃 ${esc(fmtDuration(m.active_seconds))} · 子代理 ${esc(fmtDuration(m.agent_seconds))}</div></div>
        <div class="kpi"><div class="kpi-k">预算</div>${budgetHTML(run.budget || { unset: true, items: [] })}</div>
        ${extra.map(pinnedCard).join("")}
      </section>`;
  }

  // Main chart area: side-by-side progress + scatter when overview_split exists on wide screens
  function progressCard(run) {
    const split = run.overview_split;
    if (split && split.progress_html && split.scatter_html && G.layout.width >= 960) {
      return region(
        `<div class="ov-split"><div class="ov-split-pane">${String(split.progress_html)}</div><div class="ov-split-pane">${String(split.scatter_html)}</div></div>`,
        'class="full-span" data-key="ov-split"',
      );
    }
    const idx = (run.chart_meta || []).findIndex((c) => c.type === "progress");
    return idx >= 0 ? region(String(run.chart_panels[idx]), 'class="full-span"') : "";
  }

  function processStripCard(run, project) {
    const strip = run.process_strip || [];
    if (!strip.length) return "";
    return `<section class="card pstrip-card" data-key="ov-strip">${region(processStrip(strip, run, project), 'class="pstrip"')}</section>`;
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

  function nodeBadges(node) {
    const out = [];
    if (node.best) out.push(`<span class="ov-badge" data-tone="good">当前最佳</span>`);
    const lead = (node.metrics || []).find((m) => m && m.delta_text);
    if (lead)
      out.push(
        `<span class="ov-badge mono" data-tone="${esc(lead.delta_tone || lead.tone || "neutral")}">${esc(lead.delta_text)}</span>`,
      );
    return out.join("");
  }

  function nodeLine(node, said, badges = "") {
    const head = badges
      ? `<span class="ov-row-head"><span class="ov-row-t">${esc(nodeTitle(node))}</span>${badges}</span>`
      : `<span class="ov-row-t">${esc(nodeTitle(node))}</span>`;
    return `<a class="ov-row" href="${esc(detail.nodeHref(node.id))}" data-inspect-node="${esc(node.id)}">${head}<span class="ov-row-s">${said}</span></a>`;
  }

  const resultLine = (node) => nodeLine(node, esc(node.summary || "—"), nodeBadges(node));

  function activeLine(node) {
    const stage = (node.stage && node.stage.label) || node.activity || "";
    return nodeLine(node, `${esc(stage)}${stage ? " · " : ""}已用 ${nodeElapsed(node)}`);
  }

  const unfinishedLine = (node) =>
    nodeLine(node, `没有做完 · 已用 ${nodeElapsed(node, (store.run && store.run.finished_at) || 0)}`);

  function rankOfNode(node) {
    if (node.best) return 0;
    const outcome = String(node.outcome || "").toLowerCase();
    const badges = (node.badges || []).join(" ").toLowerCase();
    if (
      outcome === "accepted" ||
      node.front === true ||
      badges.includes("pf") ||
      badges.includes("前沿") ||
      badges.includes("最佳")
    )
      return 1;
    return 2;
  }

  function primaryMetricKey(node) {
    const m = (node.metrics || [])[0];
    if (!m || m.value === null || m.value === undefined || !Number.isFinite(Number(m.value))) return null;
    const val = Number(m.value);
    return m.direction === "min" ? val : m.direction === "max" ? -val : null;
  }

  function sortResultNodes(nodes, mode) {
    const copy = [...nodes];
    if (mode === "latest") {
      return copy.sort((a, b) => Number(b.evaluated_at || 0) - Number(a.evaluated_at || 0));
    }
    return copy.sort((a, b) => {
      const ra = rankOfNode(a);
      const rb = rankOfNode(b);
      if (ra !== rb) return ra - rb;
      const ma = primaryMetricKey(a);
      const mb = primaryMetricKey(b);
      if (ma !== null && mb !== null && ma !== mb) return ma - mb;
      return Number(b.evaluated_at || 0) - Number(a.evaluated_at || 0);
    });
  }

  function twoCard({ key, title, link, to, lines = "", empty, controls = "" }) {
    return `<section class="card ov-card" data-key="${key}">
          <div class="card-h"><h2 class="card-title">${title}</h2><div class="card-h-right">${controls}<a class="link" href="${esc(to)}">${link}${icon("arrow-right", 13)}</a></div></div>
          <div class="card-scroll">${lines || `<div class="sec-empty">${empty}</div>`}</div>
        </section>`;
  }

  function activeCard(lines, to, empty, title = "进行中") {
    return twoCard({ key: "ov-active", title, link: "打开流程", to, lines, empty });
  }

  function ovSortToggleHTML(sortMode) {
    const btn = (mode, label) =>
      `<button type="button" class="segc-btn${sortMode === mode ? " on" : ""}" data-ov-sort="${mode}" aria-pressed="${sortMode === mode}">${label}</button>`;
    return `<div class="segc seg-views" role="group" aria-label="结果排序">${btn("best", "最优优先")}${btn("latest", "最新")}</div>`;
  }

  function cardsOfNodes(run, project) {
    const has = (n) => (n.metrics || []).length > 0;
    const sortMode = route.current.get("ovsort") === "latest" ? "latest" : "best";
    const results = sortResultNodes((run.nodes || []).filter(has), sortMode);
    const active = (run.nodes || []).filter((n) => n.state === "running" && !has(n));
    const unfinished = active.length ? [] : (run.nodes || []).filter((n) => n.state === "unfinished");
    const over = G.TERMINAL_STATUSES.has(run.status);
    const to = shell.runHref(run.run_id, "process", { project });
    const list = unfinished.length ? unfinished : active;
    const lines = list.map(unfinished.length ? unfinishedLine : activeLine);
    const isOverQuiet = over && !active.length;
    const rightTitle = unfinished.length ? "未完成" : isOverQuiet ? "已完成" : "进行中";
    const rightEmpty = isOverQuiet && !unfinished.length ? "运行已结束，全部节点均已完成" : "现在没有进行中的节点";
    return `<div class="ov-two-col">
        ${twoCard({
          key: "ov-results",
          title: "已出结果",
          link: "全部结果",
          to,
          controls: ovSortToggleHTML(sortMode),
          lines: results.map(resultLine).join(""),
          empty: "还没有出结果的节点",
        })}
        ${activeCard(lines.join(""), to, rightEmpty, rightTitle)}
      </div>`;
  }

  function soFar(t) {
    if (!(Number(t.started_at) > 0)) return "—";
    return `<span data-elapsed="${Number(t.started_at)}">${esc(fmtDuration(Date.now() / 1000 - t.started_at))}</span>`;
  }

  function taskLine(t, said) {
    return `<a class="ov-row" href="${esc(detail.taskHref(t.task_id))}" data-open-task="${esc(t.task_id)}"><span class="ov-row-t">${esc(views.taskLabel(t))}</span><span class="ov-row-s">${said}</span></a>`;
  }

  function cardsOfTasks(run, project) {
    const done = run.recent_done_tasks || [];
    const active = run.active_tasks || [];
    const over = G.TERMINAL_STATUSES.has(run.status);
    const doneLines = done.map((t) => taskLine(t, `用时 ${esc(fmtShortDuration(t.duration))}`)).join("");
    const activeLines = active.map((t) => taskLine(t, `${chip(t.status)} 已用 ${soFar(t)}`)).join("");
    const rightTitle = over && !active.length ? "未完成" : "进行中";
    const rightEmpty = over && !active.length ? "运行已结束，全部任务均已完成" : "现在没有进行中的任务";
    return `<div class="ov-two-col">
        ${twoCard({
          key: "ov-results",
          title: "已出结果",
          link: "全部任务",
          to: shell.runHref(run.run_id, "records", { project, status: "done" }),
          lines: doneLines,
          empty: "还没有完成的任务",
        })}
        ${activeCard(activeLines, shell.runHref(run.run_id, "process", { project }), rightEmpty, rightTitle)}
      </div>`;
  }

  function trialTable(run) {
    const nodes = (run.nodes || []).filter((n) => n.trials);
    if (!nodes.length) return "";
    nodes.sort((a, b) => Number(b.state === "running") - Number(a.state === "running"));
    const rows = nodes.map((n) => {
      const t = n.trials;
      const unit = esc(t.unit);
      const mark = (v) => (v == null ? "—" : `${fmtScore(v)} ${unit}`);
      const note = t.error ? "验证失败" : t.review && n.state === "running" ? "建议复盘" : "";
      return `<tr data-key="trial:${esc(n.id)}">
        <td><a href="${esc(detail.nodeHref(n.id))}" data-open-node="${esc(n.id)}">${esc(n.id)}</a> ${chip(n.state)}</td>
        <td>${esc(t.label)}</td><td>${esc(t.train_count)} / ${esc(t.valid_count)}</td>
          <td>${esc(t.measured)} / ${esc(t.count)}</td>
        <td>${esc(t.latest_split)} ${mark(t.latest)}</td><td>${mark(t.best)}${t.best_trial ? ` · #${esc(t.best_trial)}` : ""}</td>
        <td>${mark(t.gain)}</td><td>${esc(fmtShortDuration(t.seconds))}</td>
        <td>${note ? `${note} · ` : ""}${esc(t.change)}</td></tr>`;
    });
    return `<section class="page-sec" data-key="node-trials"><h2 class="sec-title">节点内部验证</h2>
      <div class="tbl-scroll"><table class="bt"><thead><tr><th>节点</th><th>验证指标</th><th>Train / 验证次数</th><th>成功 / 尝试</th>
      <th>最近</th><th>验证最优</th><th>相对前最佳改善</th><th>验证用时</th><th>最近改动</th></tr></thead>
      <tbody>${rows.join("")}</tbody></table></div></section>`;
  }

  function overviewTab(run) {
    const project = route.current.project || run.project_id || null;
    return `<div class="container" data-key="tab:overview">
      ${latestErrorBanner(run.latest_error)}
      ${baseKpis(run)}
      ${progressCard(run)}
      ${processStripCard(run, project)}
      ${trialTable(run)}
      ${(run.nodes || []).length ? cardsOfNodes(run, project) : cardsOfTasks(run, project)}
      ${(run.overview_markdown || []).join("")}
    </div>`;
  }

  function setOvSort(el) {
    const mode = el.getAttribute("data-ov-sort");
    route.go(route.with({ ovsort: mode === "latest" ? "latest" : null }), { replace: true });
  }

  for (const [selector, action] of [["[data-ov-sort]", setOvSort]]) {
    G.onClick(selector, action);
  }

  views.runTab.overview = overviewTab;
})(window.Grove);
