/* Grove dashboard: a run's column.
   The five tabs of a run and the column they stand in (the pages opened from them share it), the table a tab
   asks for (searched, sorted, paged, and saved as a file), and the legend that switches a drawing's layers.
   The tabs themselves are the parts after this one. */
(function (G) {
  "use strict";
  const { esc, route, store, icon } = G;
  const views = (G.views = G.views || {});
  const shell = G.shell;
  const kit = G.tableKit;
  const ui = G.ui;
  const runKey = () => shell.runKeyOf(store.run || { run_id: route.current.runId, project_id: route.current.project });

  // ---------- a table that can be searched, sorted, paged and saved ----------

  // ``cfg``: ``id``, ``cols`` (``k``, ``label``, ``sort`` function or null, ``render``, ``align``, ``first`` sort
  // direction), ``rows`` (already filtered), ``key``, ``rowAttrs``, ``empty``, ``csvName``, ``pageSize``,
  // ``extraCsv`` (``[{label, value}]``: what the table keeps in small print, a column each in the file). Sort and
  // page live in the address (``sort``, ``dir``, ``page``).
  function tableBodyHtml(cfg, rows) {
    if (!rows.length)
      return `<tr class="dt-empty"><td colspan="${cfg.cols.length}">${cfg.empty || '<span class="empty">暂无记录</span>'}</td></tr>`;
    return rows
      .map(
        (row) =>
          `<tr class="clickable" data-key="${esc(cfg.key(row))}" ${cfg.rowAttrs ? cfg.rowAttrs(row) : ""}>${cfg.cols.map((c) => `<td${c.align ? ` class="${c.align}"` : ""}>${c.render(row)}</td>`).join("")}</tr>`,
      )
      .join("");
  }

  // How many rows there are, the pages to walk through them, and the button that saves the table as a file
  function tableFootHtml(cfg, rows, page, pages) {
    const count = `<div class="tbl-foot"><span>共 ${rows.length} 条</span>${pages > 1 ? G.pager(page, pages) : ""}</div>`;
    const csv = cfg.csvName
      ? `<button type="button" class="btn" data-dt-csv="${esc(cfg.id)}" title="把这张表存成 CSV">${icon("download", 15)}导出 CSV</button>`
      : "";
    return `<div class="tbl-foot-row">${count}${csv}</div>`;
  }

  // The tables as last drawn, by id: the CSV button saves what is on screen
  const tables = {};

  function dataTable(cfg) {
    const rows = kit.sortedRows(cfg.rows, cfg.cols);
    const size = cfg.pageSize || 50;
    const { page, pages } = kit.pageOf(rows.length, size);
    tables[cfg.id] = { cfg, rows };
    const body = tableBodyHtml(cfg, rows.slice((page - 1) * size, page * size));
    const foot = rows.length > size || cfg.csvName ? tableFootHtml(cfg, rows, page, pages) : "";
    return `<div class="tbl-scroll"><table class="bt data-table" data-table="${esc(cfg.id)}"><thead><tr>${cfg.cols.map(kit.sortHead).join("")}</tr></thead><tbody>${body}</tbody></table></div>${foot}`;
  }

  // A task as a table cell says it: what it is for, and its role and id below in smaller type
  const taskLabel = (t) => t.display_title || t.name || t.task_id;

  function taskName(t) {
    const tag = [t.role || (t.kind === "script" ? "脚本" : ""), t.task_id].filter(Boolean).join(" · ");
    return `<span class="nowrap"><span class="cell-main">${esc(taskLabel(t))}</span><span class="cell-sub mono" title="${esc(t.task_id)}">${esc(tag)}</span></span>`;
  }

  function emptyRow(span, text) {
    return `<tr class="dt-empty"><td colspan="${span}"><span class="empty">${esc(text)}</span></td></tr>`;
  }

  // CSV of a data table: each column says what it writes to a file (markup is not for a file); a tab of this
  // column brings its own columns when it loads
  const csvOf = (views.csv = views.csv || {});
  function withCsv(id, cols) {
    return cols.map((c, i) => ({ ...c, csv: (row) => csvOf[id](row)[i] }));
  }

  // ---------- the column ----------

  function tabLinks(r, run, project) {
    return G.TABS.map(([key, label]) => {
      const on = r.tab === key;
      return `<a class="tab-link${on ? " on" : ""}" href="${esc(shell.runHref(run.run_id, key, { project }))}" data-tab-key="${key}" role="tab" aria-selected="${on}"${on ? ' aria-current="page"' : ""}>${label}</a>`;
    }).join("");
  }

  function applyActionBtn(run) {
    if (!run.finish_task_id || !run.apply_command) return "";
    return `<button type="button" class="btn-ctl" style="margin-left:auto;align-self:center" data-open-task="${esc(run.finish_task_id)}" title="${esc(run.apply_command)}">优选结果落地${icon("arrow-right", 13)}</button>`;
  }

  // The column of a page of the run: the top bar; the tabs, on a tab's page; and the page itself. A page that
  // was opened from another one (a node's, a task's, the goal) carries a bar of its own over it, in place of
  // the tabs. What covers the page (a reading view, the diff) covers the bar with it. ``full`` is a page laid
  // out edge to edge in its own panes (the goal view).
  function columnShell(run, bar, body, full) {
    const covered = G.detail.covered();
    const quiet = covered ? ' inert="inert"' : "";
    const tabs = bar
      ? ""
      : `<nav class="tabs" role="tablist" aria-label="这次运行的页面">${tabLinks(route.current, run, route.current.project || run.project_id || null)}${applyActionBtn(run)}</nav>`;
    const hasDrawer = Boolean(G.drawer && route.current.view === "run" && route.current.get("inspect"));
    return `<div class="col" data-key="col">
      ${shell.topHTML(run)}
      ${tabs}
      <div class="body-split${covered ? " is-read" : ""}${hasDrawer ? " has-drawer" : ""}">
        ${bar ? `<div class="pagebar"${quiet}>${bar}</div>` : ""}
        <main class="main${full ? " main-flush" : ""}"${quiet}>${body}</main>
        ${G.drawer ? G.drawer.html() : ""}
        ${views.readOverlay()}
        ${views.diffOverlay()}
        ${G.drawer ? G.drawer.lightboxHTML() : ""}
      </div>
    </div>`;
  }

  // A tab registers itself as ``views.runTab.<name>`` when its part loads; an unknown name is the overview
  const runTab = (views.runTab = views.runTab || {});
  // A page of the run that is not a tab (a node's page, a task's page, the goal) registers itself as
  // ``views.opened.<view>``: its bar and its body
  const opened = () => views.opened[route.current.view];

  function runColumn() {
    const run = store.run;
    const bare = (inner) =>
      `<div class="col" data-key="col">${shell.topHTML(null)}<div class="body-split"><main class="main">${inner}</main></div></div>`;
    if (store.error && !run) {
      const notFound = store.error.status === 404;
      return bare(
        `<div class="state state-error" role="alert">${icon("alert", 40)}<h2>${notFound ? "找不到这次运行" : "这次运行读不出来"}</h2><p>${esc(String(store.error.message || store.error))}</p><div class="state-actions"><a class="btn" href="#/home">${icon("home", 15)}回到所有项目</a><button type="button" class="btn" data-reload>${icon("refresh", 15)}重新加载</button></div></div>`,
      );
    }
    if (!run) {
      const rows =
        '<div class="sk-row"><span class="sk" style="width:22%"></span><span class="sk" style="width:30%"></span><span class="sk" style="width:14%"></span></div>'.repeat(
          5,
        );
      return bare(
        `<div class="sk-wrap" aria-busy="true" aria-label="正在读取"><div class="sk sk-title"></div>${rows}</div>`,
      );
    }
    const page = opened();
    if (page) return columnShell(run, page.bar(), page.body(), Boolean(page.flush));
    return columnShell(run, "", (runTab[route.current.tab] || runTab.overview)(run), false);
  }
  views.runColumn = runColumn;

  // ---------- the legend, and the method tables' rows ----------

  const layerKey = (card, target) => `${runKey()}|${card.getAttribute("data-panel-id") || ""}|${target}`;

  // The layers switched off are the address's (``loff``: ``<panel>:<layer>``, the layer's name as a parameter
  // is written), read again at every drawing
  function syncLayersOff() {
    ui.legendOff.clear();
    const run = runKey();
    route.choices("loff").forEach(([pid, target]) => {
      let name = target;
      try {
        name = decodeURIComponent(target);
      } catch {
        /* not a written name: as it is */
      }
      ui.legendOff.add(`${run}|${pid}|${name}`);
    });
  }

  // Draw what the legend says: a layer switched off from a legend is faint and out of the pointer's way.
  // Goes over the markup before it is drawn (``finishMarkup``), so the page never shows the layer on for a
  // moment after a refresh
  function applyLayers(root) {
    syncLayersOff();
    const scope = root && typeof root.querySelectorAll === "function" ? root : document;
    if (!scope || typeof scope.querySelectorAll !== "function") return;
    scope.querySelectorAll(".gcard, .canvas-card").forEach((card) => {
      const layers = card.querySelectorAll("[data-layer], [data-layer-ref]");
      card.querySelectorAll(".glegend [data-target]").forEach((btn) => {
        const target = btn.getAttribute("data-target");
        const off = ui.legendOff.has(layerKey(card, target));
        btn.classList.toggle("is-off", off);
        // Written only where it differs: a drawing that changed nothing should touch nothing
        const pressed = off ? "false" : "true";
        if (btn.getAttribute("aria-pressed") !== pressed) btn.setAttribute("aria-pressed", pressed);
        layers.forEach((layer) => {
          if (layer.getAttribute("data-layer") === target || layer.getAttribute("data-layer-ref") === target) {
            layer.classList.toggle("layer-off", off);
            const hidden = off ? "true" : "false";
            if (layer.getAttribute("aria-hidden") !== hidden) layer.setAttribute("aria-hidden", hidden);
          }
        });
      });
    });
  }

  // A legend button switches its layer off and on: written in the address, which lasts as long as the person
  // looks at this run (through refreshes, a reload, a new tab) and goes along to its other tabs
  function toggleLayer(el) {
    const card = el.closest(".gcard, .canvas-card");
    if (!card) return;
    const pid = card.getAttribute("data-panel-id") || "";
    const target = encodeURIComponent(el.getAttribute("data-target") || "");
    const before = route.choices("loff");
    const rest = before.filter(([id, name]) => id !== pid || name !== target);
    const off = rest.length === before.length;
    route.setChoices("loff", off ? [...before, [pid, target]] : rest);
  }

  // The method's table shows its first rows; the button brings the rest, in both places it stands. Which tables
  // show all their rows is the address's (``open``), applied to the markup by ``24-tables.js``
  function toggleRows(el) {
    const card = el.closest(".gcard[data-panel-id]");
    const pid = card ? card.getAttribute("data-panel-id") : "";
    if (!pid) return;
    route.setChoices(
      "open",
      route.hasChoice("open", pid) ? route.withoutChoice("open", pid) : [...route.choices("open"), [pid, "1"]],
    );
  }

  function exportTableCsv(el) {
    const entry = tables[el.getAttribute("data-dt-csv")];
    if (!entry) return;
    const name = `${(store.run && store.run.run_id) || "run"}-${entry.cfg.id}.csv`;
    const extra = entry.cfg.extraCsv || [];
    const head = [...entry.cfg.cols.map((col) => col.label), ...extra.map((col) => col.label)];
    const lines = entry.rows.map((row) => [
      ...entry.cfg.cols.map((col) => (col.csv ? col.csv(row) : "")),
      ...extra.map((col) => col.value(row)),
    ]);
    shell.downloadCsv(name, [head, ...lines]);
  }

  // A button on a tab that leads to another tab of the run
  function switchTab(el, _t, ev) {
    ev.preventDefault();
    route.go(
      shell.runHref(route.current.runId, el.getAttribute("data-switch-tab"), {
        project: route.current.project,
      }),
    );
  }

  for (const [selector, action] of [
    ["[data-switch-tab]", switchTab],
    [".glegend [data-target]", toggleLayer],
    ["[data-toggle-rows]", toggleRows],
    ["[data-dt-csv]", exportTableCsv],
  ]) {
    G.onClick(selector, action);
  }

  // Once the page is on screen, the legend buttons say what is drawn
  G.finishMarkup(applyLayers);

  views.taskName = taskName;
  views.taskLabel = taskLabel;
  views.emptyRow = emptyRow;
  views.dataTable = dataTable;
  views.withCsv = withCsv;
})(window.Grove);
