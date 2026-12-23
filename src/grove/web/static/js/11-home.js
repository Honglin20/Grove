/* Grove dashboard: the home table.
   All the runs of all the projects as one table: filtered by state, searched, sorted by its headers, paged,
   picked for a comparison, and saved as a file a spreadsheet opens. What is chosen lives in the address. */
(function (G) {
  "use strict";
  const { esc, route, store, icon, chip, fmtDateTime, fmtScore, LIVE_STATUSES } = G;
  const views = (G.views = G.views || {});
  const shell = G.shell;
  const kit = G.tableKit;

  const HOME_PAGE = 25;
  // The columns of the home table, for the file a spreadsheet opens
  const HOME_CSV_HEAD = [
    "项目",
    "项目路径",
    "运行编号",
    "方法",
    "目标",
    "状态",
    "状态说明",
    "进展",
    "预算",
    "当前最佳",
    "更新时间",
  ];
  // How many runs the comparison puts side by side
  const COMPARE_MAX = 4;

  const HOME_FILTERS = [
    ["all", "全部"],
    ["running", "运行中"],
    ["attention", "等人确认"],
    ["stalled", "停滞"],
    ["done", "已结束"],
  ];

  // The columns of the home table and how each sorts: the same keys the headers' buttons carry. Progress is in
  // the method's own units (how many of the planned are done), the best only where the method says which
  // number it is; a run without either stands last. The trend does not sort.
  const STATUS_ORDER_FOR_SORT = { running: 0, attention: 1, stalled: 2, failed: 3, finished: 4, stopped: 5 };
  const bestValue = (x) => (x.best && typeof x.best.value === "number" ? x.best.value : NaN);
  const progressValue = (x) => {
    if (!x.progress || typeof x.progress.done !== "number") return NaN;
    return typeof x.progress.total === "number" && x.progress.total > 0 ? x.progress.done / x.progress.total : 0;
  };
  const HOME_COLS = [
    { k: "project", label: "项目", first: "asc", sort: (x) => String(x.project_name || "").toLowerCase() },
    { k: "method", label: "方法与目标", first: "asc", sort: (x) => String(x.method_name || "").toLowerCase() },
    { k: "status", label: "状态", first: "asc", sort: (x) => STATUS_ORDER_FOR_SORT[x.status] ?? 9 },
    { k: "progress", label: "进展", first: "desc", sort: progressValue },
    { k: "trend", label: "趋势" },
    { k: "best", label: "当前最佳", first: "desc", sort: bestValue },
    { k: "updated", label: "更新时间", align: "r", first: "desc", sort: (x) => Number(G.lastChange(x) || 0) },
  ];

  function homeRows() {
    const r = route.current;
    const q = (r.get("q") || "").trim().toLowerCase();
    const filter = r.get("filter") || "all";
    const project = r.get("project");
    let rows = store.runs.slice();
    if (project)
      rows = rows.filter((x) => x.project_id === project || x.project_dir === project || x.project_name === project);
    if (filter !== "all")
      rows = rows.filter((x) => (filter === "done" ? !LIVE_STATUSES.has(x.status) : x.status === filter));
    if (q) {
      rows = rows.filter((x) =>
        [
          x.project_name,
          x.project_dir,
          x.run_id,
          x.method_name,
          x.goal,
          x.best_text,
          x.progress_text,
          x.status_sentence,
        ].some((v) =>
          String(v || "")
            .toLowerCase()
            .includes(q),
        ),
      );
    }
    return kit.sortedRows(rows, HOME_COLS);
  }

  // How many runs a state of the filter has, among all of them (the chips keep their counts while the table is
  // filtered another way)
  function filterCount(key) {
    if (key === "all") return store.runs.length;
    if (key === "done") return store.runs.filter((x) => !LIVE_STATUSES.has(x.status)).length;
    return store.runs.filter((x) => x.status === key).length;
  }

  function homeToolbar(q, filter, picked, total) {
    const ready = picked.size >= 2;
    const said = ready ? "把选中的运行放在一起对比" : "先选两次运行";
    return `<div class="toolbar">
            ${kit.searchBox("data-home-q", q, "搜索运行、方法或目标", "搜索运行、方法或目标")}
            ${kit.statusSeg(
              HOME_FILTERS.map(([key, label]) => [key, label, filterCount(key)]),
              filter,
              "data-home-filter",
              "按状态筛选",
            )}
            <button type="button" class="btn" data-compare-go${ready ? "" : " disabled"} title="${said}">${icon("columns", 15)}对比${picked.size ? `（${picked.size}）` : ""}</button>
            ${total ? `<button type="button" class="btn" data-home-csv title="把这张表存成 CSV">${icon("download", 15)}导出 CSV</button>` : ""}
          </div>`;
  }

  // The best a run reached: a number the way the pinned cards write it (1.0 is 1), anything else as it was written
  function bestShown(text) {
    const number = fmtScore(text);
    return number === "—" ? esc(text || "") : number;
  }

  // How far a run is, in its method's own units, with what it has used of its limits under it where it has any
  function progressCell(x) {
    const text = (x.progress && x.progress.text) || x.progress_text || "尚无进展";
    const budget = x.budget && x.budget.text ? `<span class="budget">${esc(x.budget.text)}</span>` : "";
    return `<td class="wrap-cell"><div class="prog"><span>${esc(text)}</span>${budget}</div></td>`;
  }

  // The best a run reached as a sentence: the metric, its reading and how far it is from the baseline; what the
  // method says when nobody holds it yet; nothing when the method does not say which number is the best. The
  // text sits in a span of its own: in a narrow window a sentence is kept to one line (styles.css) and the
  // span's tooltip says all of it
  function bestCell(x) {
    const best = x.best;
    if (!best) return `<td class="nowrap best none">—</td>`;
    const measured = typeof best.value === "number";
    const said = best.text || (measured ? best.number : "—");
    const metric = measured && best.metric ? ` title="${esc(best.metric)}"` : "";
    const cls = measured ? "nowrap num best" : "nowrap best none";
    return `<td class="${cls}"${metric}><span class="best-text" title="${esc(said)}">${esc(said)}</span></td>`;
  }

  function homeRow(x, picked) {
    const key = shell.runKeyOf(x);
    const checked = picked.has(key);
    const said = `${x.project_name} · ${x.method_name || ""} · ${G.statusName(x)}`;
    const goal = x.goal_short || x.goal || "";
    return `<tr class="clickable" data-key="row:run:${esc(key)}" data-goto-run="${esc(x.run_id)}" data-goto-proj="${esc(x.project_id || "")}" tabindex="0" aria-label="${esc(said)}">
          <td class="wrap-cell">
            <label class="row-check${checked || picked.size ? " is-shown" : ""}" data-compare-pick="${esc(key)}"><input type="checkbox" aria-label="选择这次运行用于对比"${checked ? " checked" : ""}></label>
            <span class="pname" title="${esc(x.project_dir)}">${esc(x.project_name)}</span>
            <span class="ppath" title="${esc(x.project_dir)}">${esc(x.project_dir)}</span>
          </td>
          <td class="wrap-cell"><span class="method-badge">${esc(x.method_name || "")}</span><div class="goal"${goal !== x.goal ? ` title="${esc(x.goal || "")}"` : ""}>${esc(goal || "—")}</div></td>
          <td class="nowrap">${chip(x.status, G.engineGone(x) ? { label: "运行已中断", tone: "bad" } : undefined)}</td>
          ${progressCell(x)}
          <td class="nowrap trend">${shell.sparkline(x.spark) || `<span class="none">—</span>`}</td>
          ${bestCell(x)}
          <td class="r nowrap time">${shell.relTime(G.lastChange(x))}</td>
        </tr>`;
  }

  function homeTable(rows, picked) {
    return `<div class="tbl-scroll"><table class="bt home-table"><thead><tr>
            ${HOME_COLS.map(kit.sortHead).join("")}
          </tr></thead><tbody>${rows.map((x) => homeRow(x, picked)).join("")}</tbody></table></div>`;
  }

  function homeFooter(total, page, pages, q, project) {
    const scope = `${q ? `（搜索 “${esc(q)}”）` : ""}${project ? "，只看一个项目" : ""}`;
    return `<div class="tbl-foot"><span>共 ${total} 条${scope}</span>${G.pager(page, pages)}</div>`;
  }

  function noRunsHTML() {
    return `<div class="state">${icon("inbox", 40)}<h2>还没有运行</h2><p>在一个项目里用 <code>/grove &lt;方法名&gt;</code> 开始一次运行，它就会出现在这里。<br>要看某个项目过去的运行，在项目目录里运行 <code>grove serve --project-dir .</code>。</p><div class="state-actions"><button type="button" class="btn" data-reload>${icon("refresh", 15)}重新加载</button></div></div>`;
  }

  function noMatchHTML() {
    return `<div class="state state-in-card">${icon("search", 32)}<h2>没有符合条件的运行</h2><p>换一个关键词，或者看全部状态。</p><div class="state-actions"><button type="button" class="btn" data-home-clear>清除筛选</button></div></div>`;
  }

  function homeBody() {
    const r = route.current;
    if (store.error && !store.loaded)
      return shell.stateHTML(
        "error",
        "连不上 Grove 服务",
        String(store.error.message || store.error),
        "重新加载",
        "data-reload",
      );
    if (!store.loaded) return shell.skeletonHTML(6);
    if (store.runs.length === 0) return noRunsHTML();
    const rows = homeRows();
    const total = rows.length;
    const { page, pages } = kit.pageOf(total, HOME_PAGE);
    const q = r.get("q") || "";
    const project = r.get("project");
    const picked = new Set((r.get("pick") || "").split(",").filter(Boolean));
    const table = rows.length
      ? homeTable(rows.slice((page - 1) * HOME_PAGE, page * HOME_PAGE), picked) +
        homeFooter(total, page, pages, q, project)
      : noMatchHTML();
    return `<div class="container wide">
      ${G.net.online ? "" : shell.netBanner()}
      <section class="card">
        <div class="card-h">
          <h1 class="card-title">运行</h1>
          ${homeToolbar(q, r.get("filter") || "all", picked, total)}
        </div>
        ${table}
      </section>
    </div>`;
  }

  function homeColumn() {
    return `<div class="col" data-key="col">
      ${shell.topHTML(null)}
      <div class="body-split">
        <main class="main">${homeBody()}</main>
      </div>
    </div>`;
  }
  views.homeColumn = homeColumn;

  // ---------- what the table does ----------

  // The runs of the home table as a file a spreadsheet opens
  function exportHomeCsv() {
    const rows = homeRows().map((x) => [
      x.project_name,
      x.project_dir,
      x.run_id,
      x.method_name,
      x.goal,
      G.statusName(x),
      x.status_sentence,
      x.progress_text,
      x.budget ? x.budget.text : "",
      x.best_text,
      fmtDateTime(G.lastChange(x)),
    ]);
    shell.downloadCsv("grove-runs.csv", [HOME_CSV_HEAD, ...rows]);
  }

  function setFilter(el) {
    const key = el.getAttribute("data-home-filter");
    route.go(route.with({ filter: key === "all" ? null : key, page: null }), { replace: true });
  }

  function openComparison() {
    const picked = String(route.current.get("pick") || "")
      .split(",")
      .filter(Boolean);
    if (picked.length >= 2) route.go(`#/compare?runs=${encodeURIComponent(picked.slice(0, COMPARE_MAX).join(","))}`);
  }

  // The address says which runs are picked and the box is drawn from it. On the checkbox the browser has ticked
  // it before this runs: cancelling that would tick it back after the drawing, so its tick is kept. On the box
  // around the checkbox the click is not passed on to the checkbox, and the pick follows from the address
  function pickForCompare(el, t, ev) {
    const picked = String(route.current.get("pick") || "")
      .split(",")
      .filter(Boolean);
    const key = el.getAttribute("data-compare-pick");
    const onBox = !(t instanceof HTMLInputElement);
    const on = onBox ? !picked.includes(key) : t.checked;
    if (onBox) ev.preventDefault();
    const next = on ? [...picked, key] : picked.filter((k) => k !== key);
    route.go(route.with({ pick: next.join(",") || null }), { replace: true });
  }

  // A row of the home table opens its run; with a modifier key, in a new tab
  function openRun(el, t, ev) {
    if (t.closest("input, button, a")) return;
    const url = rowUrl(el);
    if (!url) return;
    if (ev.ctrlKey || ev.metaKey || ev.shiftKey) window.open(url, "_blank");
    else route.go(url);
  }

  function rowUrl(el) {
    const rid = el.getAttribute("data-goto-run");
    const pid = el.getAttribute("data-goto-proj");
    return rid ? shell.runHref(rid, "overview", { project: pid || null }) : "";
  }

  for (const [selector, action] of [
    ["[data-home-filter]", setFilter],
    ["[data-home-clear]", () => route.go("#/home", { replace: true })],
    ["[data-home-csv]", exportHomeCsv],
    ["[data-compare-go]", openComparison],
    ["[data-compare-pick]", pickForCompare],
    ["[data-goto-run]", openRun],
  ]) {
    G.onClick(selector, action);
  }

  // Middle click on a row opens it in its own tab, as a link would
  document.addEventListener("auxclick", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element) || ev.button !== 1) return;
    const el = t.closest("[data-goto-run]");
    if (el && !t.closest("input, button, a")) {
      const url = rowUrl(el);
      if (url) window.open(url, "_blank");
    }
  });

  // Enter on a focused row opens it
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const el = t.closest("[data-goto-run]");
    if (el && t === el) {
      ev.preventDefault();
      const url = rowUrl(el);
      if (url) route.go(url);
    }
  });

  // What the person types into the table's search box filters as they type, and the address keeps it
  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement)) return;
    if (t.hasAttribute("data-home-q")) {
      const q = t.value.trim();
      if (q !== (route.current.get("q") || "")) route.patch({ q: q || null, page: null });
    }
  });

  G.home = { bestShown, homeRows };
})(window.Grove);
