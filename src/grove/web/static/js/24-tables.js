/* Grove dashboard: the tables tab of a run.
   Research tables only (method-pushed tables plus a node-level fallback table), with client-side column
   sorting ([data-sort-col] / [data-num]), lightweight keyword search, and CSV export. Underlying execution
   tasks live under the Records tab. */
(function (G) {
  "use strict";
  const { esc, region, icon, chip, fmtScore, fmtDateTimeSeconds, STATUS_LABEL } = G;
  const views = G.views;
  const shell = G.shell;

  // Per-table client-side sort state: tableKey -> { col, dir }
  const sortState = new Map();
  let queryText = "";

  const tableKeyOf = (tbl, idx) => {
    const card = tbl.closest && tbl.closest(".gcard");
    return (card && card.getAttribute("data-panel-id")) || `tbl-${idx}`;
  };

  function cellSortVal(tr, colIdx) {
    const td = tr.children[colIdx];
    if (!td) return { num: NaN, str: "" };
    if (td.hasAttribute("data-num")) {
      const n = Number(td.getAttribute("data-num"));
      if (Number.isFinite(n)) return { num: n, str: "" };
    }
    const txt = (td.textContent || "").trim();
    const cleaned = txt.replace(/[,%\s]+/g, "");
    const parsed = cleaned !== "" && Number.isFinite(Number(cleaned)) ? Number(cleaned) : NaN;
    return { num: parsed, str: txt.toLowerCase() };
  }

  function isTableCollapsed(tbl) {
    const card = tbl.closest && tbl.closest(".gcard");
    const btn = card && card.querySelector ? card.querySelector("[data-toggle-rows]") : null;
    return Boolean(btn && (btn.textContent || "").trim() !== "收起");
  }

  function applyCollapsedRows(tbl) {
    if (!tbl.querySelectorAll || !isTableCollapsed(tbl)) return;
    const tbody = tbl.querySelector("tbody");
    if (!tbody) return;
    const dataRows = [...tbody.querySelectorAll("tr")].filter((tr) => !(tr.classList && tr.classList.contains("grp")));
    dataRows.forEach((tr, idx) => {
      if (idx >= 10) {
        tr.setAttribute("data-extra-row", "1");
        tr.setAttribute("hidden", "");
      } else {
        tr.removeAttribute("data-extra-row");
        tr.removeAttribute("hidden");
      }
    });
  }

  function sortInteractiveTable(tbl, colIdx, dir) {
    const tbody = tbl.querySelector("tbody");
    if (!tbody) return;
    const hadExtras = Boolean(tbody.querySelector && tbody.querySelector('[data-extra-row="1"]'));
    const rows = [...tbody.querySelectorAll("tr")].filter((tr) => !(tr.classList && tr.classList.contains("grp")));
    rows.sort((a, b) => {
      const va = cellSortVal(a, colIdx);
      const vb = cellSortVal(b, colIdx);
      if (Number.isFinite(va.num) && Number.isFinite(vb.num)) return (va.num - vb.num) * dir;
      if (va.str < vb.str) return -dir;
      if (va.str > vb.str) return dir;
      return 0;
    });
    rows.forEach((tr) => tbody.appendChild(tr));
    if (hadExtras && !queryText.trim()) applyCollapsedRows(tbl);
    tbl.querySelectorAll("th[data-sort-col]").forEach((th) => {
      const active = Number(th.getAttribute("data-sort-col")) === colIdx;
      th.classList.toggle("is-sorted", active);
      th.setAttribute("aria-sort", active ? (dir === 1 ? "ascending" : "descending") : "none");
      th.setAttribute("data-sort-dir", active ? (dir === 1 ? "asc" : "desc") : "");
    });
  }

  function filterInteractiveTables() {
    const q = queryText.trim().toLowerCase();
    document.querySelectorAll('[data-key="tab:tables"] table[data-interactive-table="1"]').forEach((tbl) => {
      const tbody = tbl.querySelector("tbody");
      if (!tbody) return;
      const collapsed = isTableCollapsed(tbl);
      tbody.querySelectorAll("tr").forEach((tr) => {
        const isExtra = tr.hasAttribute && tr.hasAttribute("data-extra-row");
        if (!q) {
          tr.classList.remove("is-filtered-out");
          if (isExtra && collapsed) tr.setAttribute("hidden", "");
          return;
        }
        const hay = (tr.textContent || "").toLowerCase();
        const hit = hay.includes(q);
        tr.classList.toggle("is-filtered-out", !hit);
        if (hit && isExtra) tr.removeAttribute("hidden");
        else if (!hit && isExtra && collapsed) tr.setAttribute("hidden", "");
      });
    });
  }

  function applySortStates() {
    document.querySelectorAll('[data-key="tab:tables"] table[data-interactive-table="1"]').forEach((tbl, idx) => {
      const st = sortState.get(tableKeyOf(tbl, idx));
      if (st) sortInteractiveTable(tbl, st.col, st.dir);
    });
    filterInteractiveTables();
  }

  function baseNodesTableHTML(nodes) {
    if (!nodes.length) return "";
    const metricCols = [];
    const seen = new Set();
    nodes.forEach((n) => {
      (n.metrics || []).forEach((m) => {
        const key = m.id || m.label;
        if (key && !seen.has(key) && metricCols.length < 4) {
          seen.add(key);
          metricCols.push({ id: key, label: m.label || key, unit: m.unit || "" });
        }
      });
    });
    const head = [
      `<th data-sort-col="0">方案</th>`,
      `<th data-sort-col="1">状态</th>`,
      ...metricCols.map((c, i) => `<th class="r" data-sort-col="${i + 2}">${esc(c.label)}</th>`),
      `<th data-sort-col="${metricCols.length + 2}">摘要</th>`,
      `<th class="r" data-sort-col="${metricCols.length + 3}">评测时间</th>`,
    ].join("");
    const rows = nodes
      .map((n) => {
        const byId = new Map((n.metrics || []).map((m) => [m.id || m.label, m]));
        const mCells = metricCols
          .map((c) => {
            const m = byId.get(c.id);
            const has =
              m && m.value !== null && m.value !== undefined && m.value !== "" && Number.isFinite(Number(m.value));
            const numAttr = has ? ` data-num="${esc(Number(m.value))}"` : "";
            const txt = has ? `${fmtScore(m.value)}${m.unit === "pct" ? "%" : ""}` : "—";
            return `<td class="r mono nowrap"${numAttr}>${esc(txt)}</td>`;
          })
          .join("");
        const at = Number(n.evaluated_at || 0);
        const bestMark = n.best ? '<span class="ov-badge" data-tone="good">最佳</span> ' : "";
        return `<tr class="clickable" data-key="node-row:${esc(n.id)}" data-inspect-node="${esc(n.id)}" tabindex="0">
          <td>${bestMark}<span class="cell-main">${esc(n.title || n.label || n.id)}</span><span class="cell-sub mono">${esc(n.id)}</span></td>
          <td class="nowrap">${chip(n.state)}</td>
          ${mCells}
          <td><span class="wrap-cell">${esc(n.summary || n.brief || "—")}</span></td>
          <td class="r mono nowrap" data-num="${at}">${at > 0 ? esc(fmtDateTimeSeconds(at)) : "—"}</td>
        </tr>`;
      })
      .join("");
    return `<section class="gcard" data-panel-id="base-nodes-table" data-panel-type="table" style="--span:2">
      <header class="gh"><div class="ght"><h3>候选方案对比</h3><p class="gsub">点击列头排序，点击行打开节点速览抽屉</p></div>
      <div class="gh-actions"><button type="button" class="btn-ctl" data-export-gt-csv="base-nodes-table">${icon("download", 14)}导出 CSV</button></div></header>
      <div class="twrap"><table class="gt" data-interactive-table="1"><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div>
    </section>`;
  }

  function tablesTab(run) {
    const methodTables = (run.table_panels || []).join("");
    const nodes = run.nodes || [];
    const fallback = !methodTables ? baseNodesTableHTML(nodes) : "";
    const content = methodTables
      ? `<div class="ggrid">${methodTables}</div>`
      : fallback
        ? `<div class="ggrid">${fallback}</div>`
        : `<div class="state">${icon("table", 40)}<h2>还没有研究对比表</h2><p>方法推送候选方案或对比表后会显示在这里；底层任务执行记录在「记录」页签。</p></div>`;
    const searchBar =
      methodTables || fallback
        ? `<div class="tbl-toolbar"><label class="search">${icon("search", 15)}<input type="search" data-node-table-q placeholder="筛选方案、指标或摘要…" value="${esc(queryText)}" aria-label="筛选表格"></label></div>`
        : "";
    return `<div class="container wide" data-key="tab:tables">
      ${searchBar}
      ${region(content)}
    </div>`;
  }

  views.runTab.tables = tablesTab;

  function onSortHeader(el) {
    const tbl = el.closest('table[data-interactive-table="1"]');
    if (!tbl) return;
    const col = Number(el.getAttribute("data-sort-col"));
    if (!Number.isFinite(col)) return;
    const all = [...document.querySelectorAll('[data-key="tab:tables"] table[data-interactive-table="1"]')];
    const key = tableKeyOf(tbl, Math.max(0, all.indexOf(tbl)));
    const prev = sortState.get(key);
    const dir = prev && prev.col === col ? -prev.dir : -1;
    sortState.set(key, { col, dir });
    sortInteractiveTable(tbl, col, dir);
  }

  function exportInteractiveCsv(el) {
    const pid = el.getAttribute("data-export-gt-csv");
    const safePid = pid && window.CSS && CSS.escape ? CSS.escape(pid) : pid;
    const card = safePid ? document.querySelector(`.gcard[data-panel-id="${safePid}"]`) : el.closest(".gcard");
    const tbl = card ? card.querySelector("table") : null;
    if (!tbl) return;
    const head = [...tbl.querySelectorAll("thead th")].map((th) =>
      (th.textContent || "").replace(/[▲▼↑↓]/g, "").trim(),
    );
    const rows = [...tbl.querySelectorAll("tbody tr")]
      .filter((tr) => !tr.classList.contains("is-filtered-out"))
      .map((tr) => [...tr.children].map((td) => (td.textContent || "").trim()));
    shell.downloadCsv(`${(G.store.run && G.store.run.run_id) || "run"}-${pid || "table"}.csv`, [head, ...rows]);
  }

  // Exported helper for unit tests
  G.tableSort = { sortInteractiveTable, cellSortVal };

  for (const [selector, action] of [
    ["table[data-interactive-table='1'] th[data-sort-col]", onSortHeader],
    ["[data-export-gt-csv]", exportInteractiveCsv],
  ]) {
    G.onClick(selector, action);
  }

  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement)) return;
    if (t.hasAttribute("data-node-table-q")) {
      queryText = t.value;
      filterInteractiveTables();
    }
  });

  // Expose status labels usage so linter is happy
  G.nodeStateLabel = (s) => STATUS_LABEL[s] || s;

  G.afterDraw(applySortStates);
})(window.Grove);
