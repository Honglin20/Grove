/* Grove dashboard: the comparison.
   Two to four runs side by side in one table: method and goal, when they started and how long they took, their
   tasks and progress, what each pinned as its best, and each one's trend. */
(function (G) {
  "use strict";
  const { esc, store, icon, chip, fmtDateTimeSeconds, fmtDuration, fmtScore } = G;
  const views = (G.views = G.views || {});
  const shell = G.shell;

  // The wall time of a run in the comparison: of one still going, counted from its start on the page, second
  // by second (as the overview and the records count it); else from its start to its end
  function wallTime(x) {
    const from = Number(x.created_at) || 0;
    const until = Number(x.finished_at) || 0;
    if (until && from) return esc(fmtDuration(until - from));
    if (from && !G.TERMINAL_STATUSES.has(x.status))
      return `<span data-elapsed="${from}">${esc(fmtDuration(Date.now() / 1000 - from))}</span>`;
    return esc(fmtDuration(x.wall_seconds));
  }

  function compareBody() {
    const runs = (store.compare && store.compare.runs) || [];
    if (store.error)
      return shell.stateHTML(
        "error",
        "读不到要对比的运行",
        String(store.error.message || store.error),
        "回到所有项目",
        "data-go-home",
      );
    if (!store.compare) return shell.skeletonHTML(6);
    if (runs.length < 2) {
      return `<div class="state">${icon("columns", 40)}<h2>至少选两次运行</h2><p>在“所有项目”的表里勾选两到四次运行，再点“对比”。</p><div class="state-actions"><a class="btn" href="#/home">${icon("arrow-right", 15)}去选择</a></div></div>`;
    }
    const head = runs
      .map((x) => {
        const href = shell.runHref(x.run_id, "overview", { project: x.project_id || null });
        return `<th data-key="cmp:${esc(x.run_id)}@${esc(x.project_id || "")}"><a class="cmp-run" href="${esc(href)}">${esc(x.project_name)} · ${esc(x.run_id)}${icon("external", 13)}</a>${chip(x.status)}</th>`;
      })
      .join("");
    const cell = (run, fn) => `<td>${fn(run)}</td>`;
    const row = (label, fn, key) =>
      `<tr${key ? ` data-key="${esc(key)}"` : ""}><th scope="row">${esc(label)}</th>${runs.map((x) => cell(x, fn)).join("")}</tr>`;
    const captions = Array.from(new Set(runs.flatMap((x) => (x.pinned || []).map((p) => p.caption || p.id))));
    const pinnedOf = (run, caption) => {
      const hit = (run.pinned || []).find((p) => (p.caption || p.id) === caption);
      return hit ? `${esc(G.pinnedValue(hit))}${hit.unit ? `<span class="unit">${esc(hit.unit)}</span>` : ""}` : "—";
    };
    return `<div class="container wide">
      <div class="page-h"><a class="btn" href="#/home">${icon("arrow-right", 15)}再选别的运行</a></div>
      <section class="card">
        <div class="tbl-scroll"><table class="bt cmp-table"><thead><tr><th scope="col"></th>${head}</tr></thead><tbody>
          ${row("方法", (x) => `<span class="method-badge">${esc(x.method_name || "")}</span>`)}
          ${row("目标", (x) => `<span class="wrap">${esc(x.goal || "—")}</span>`, "goal")}
          ${row("开始于", (x) => esc(fmtDateTimeSeconds(x.created_at)))}
          ${row("总时长", wallTime)}
          ${row("任务", (x) => {
            const c = x.task_counts || {};
            return `${fmtScore(c.done || 0)} / ${fmtScore(c.total || 0)} 完成${Number(c.failed) > 0 ? `，<span class="neg">${fmtScore(c.failed)} 失败</span>` : ""}`;
          })}
          ${row("进展", (x) => esc(x.progress_text || "—"))}
          ${captions.length ? "" : row("当前最佳", (x) => `<span class="num">${G.home.bestShown(x.best_text)}</span>`)}
          ${captions.map((cap) => row(cap, (x) => `<span class="num">${pinnedOf(x, cap)}</span>`, `pin:${cap}`)).join("")}
          ${runs.some((x) => x.spark && x.spark.points && x.spark.points.length > 1) ? row("趋势", (x) => shell.sparkline(x.spark)) : ""}
        </tbody></table></div>
      </section>
    </div>`;
  }

  function compareColumn() {
    return `<div class="col" data-key="col">
      ${shell.topHTML(null)}
      <div class="body-split">
        <main class="main">${compareBody()}</main>
      </div>
    </div>`;
  }
  views.compareColumn = compareColumn;
})(window.Grove);
