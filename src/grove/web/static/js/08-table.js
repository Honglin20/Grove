/* Grove dashboard: the table kit.
   What every table on the page shares: the header cell that sorts a column, the sort itself over the address's
   ``sort`` and ``dir``, the page to show, and the two toolbar pieces (a segmented filter, a search box). Sort
   and page live in the address, so they survive a refresh and are undone by Back. */
(function (G) {
  "use strict";
  const { esc, route, icon } = G;

  // What comes before what: a value that is not there (and a number that is not one) stands last, the rest
  // compare as they do. Rows that compare equal keep the order they came in.
  function compare(a, b) {
    const empty = (v) => v === null || v === undefined || (typeof v === "number" && Number.isNaN(v));
    if (empty(a) && empty(b)) return 0;
    if (empty(a)) return 1;
    if (empty(b)) return -1;
    return a < b ? -1 : a > b ? 1 : 0;
  }

  // The header cell of one column: a button that sorts it when the column says how, its arrow showing what is
  // sorted now and which way the next press goes
  function sortHead(col) {
    const r = route.current;
    const on = r.get("sort") === col.k;
    const dir = r.get("dir") || col.first || "asc";
    const arrow = on ? (dir === "asc" ? "arrow-up" : "arrow-down") : "sort";
    const button = col.sort
      ? `<button type="button" class="th-sort${on ? " on" : ""}" data-sort="${col.k}" data-first="${esc(col.first || "asc")}" title="按${esc(col.label)}排序">${esc(col.label)}${icon(arrow, 13)}</button>`
      : esc(col.label);
    return `<th${col.align ? ` class="${col.align}"` : ""} aria-sort="${on ? (dir === "asc" ? "ascending" : "descending") : "none"}">${button}</th>`;
  }

  // The rows in the order the address asks for; ones that compare equal keep the order they came in
  function sortedRows(rows, cols) {
    const col = cols.find((c) => c.k === route.current.get("sort"));
    if (!col || !col.sort) return rows;
    const dir = (route.current.get("dir") || col.first || "asc") === "asc" ? 1 : -1;
    return rows
      .map((row, i) => ({ row, i }))
      .sort((a, b) => compare(col.sort(a.row), col.sort(b.row)) * dir || a.i - b.i)
      .map((x) => x.row);
  }

  // Which page of a table the address names, and how many there are
  function pageOf(total, size) {
    const pages = Math.max(1, Math.ceil(total / size));
    return { page: Math.min(pages, Math.max(1, Number(route.current.get("page")) || 1)), pages };
  }

  // A row of segmented buttons that filters what a table shows, each with its count
  function statusSeg(items, current, attr, label) {
    return `<div class="segc" role="group"${label ? ` aria-label="${esc(label)}"` : ""}>${items
      .map(
        ([k, segLabel, n]) =>
          `<button type="button" class="segc-btn${current === k ? " on" : ""}" ${attr}="${esc(k)}" aria-pressed="${current === k}">${esc(segLabel)}<span class="seg-n">${n}</span></button>`,
      )
      .join("")}</div>`;
  }

  function searchBox(attr, value, placeholder, label) {
    return `<label class="search">${icon("search", 15)}<input type="search" ${attr} placeholder="${esc(placeholder)}" value="${esc(value || "")}" aria-label="${esc(label)}"></label>`;
  }

  // A sorted column sorts the other way round when its header is pressed again
  function setSort(el) {
    const col = el.getAttribute("data-sort");
    const first = el.getAttribute("data-first") || "asc";
    const now = route.current.get("sort") === col ? route.current.get("dir") || first : first;
    route.go(route.with({ sort: col, dir: now === "asc" ? "desc" : "asc", page: null }), { replace: true });
  }

  function setPage(el) {
    route.go(route.with({ page: el.getAttribute("data-page") }), { replace: true });
  }

  for (const [selector, action] of [
    ["[data-sort]", setSort],
    ["[data-page]", setPage],
  ]) {
    G.onClick(selector, action);
  }

  G.tableKit = { compare, sortHead, sortedRows, pageOf, statusSeg, searchBox };
})(window.Grove);
