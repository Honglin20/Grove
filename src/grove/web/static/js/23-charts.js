/* Grove dashboard: the charts tab of a run.
   The panels the method pushed, laid out as the drawing suite laid them out; and a note of the ones whose data
   did not pass the panel contract, with why, while the rest show as usual. */
(function (G) {
  "use strict";
  const { esc, region, icon } = G;
  const views = G.views;

  // Panels the validator dropped, each with why; the rest of the page shows as usual
  function droppedPanelsBanner(issues) {
    if (!issues.length) return "";
    const items = issues
      .map(
        (it) =>
          `<li><code>${esc(it.panel_id || `#${it.panel_index}`)}</code>${it.field || it.reason ? `：${esc(it.field || "")} ${esc(it.reason || "")}` : ""}</li>`,
      )
      .join("");
    return `<div class="banner warn-banner" role="status">${icon("alert", 16)}<div class="banner-body"><b>有 ${issues.length} 张面板没有画出来</b><span>它们的数据不符合面板约定，其余面板照常显示。</span></div><ul class="banner-list">${items}</ul></div>`;
  }

  function chartsTab(run) {
    const cards = (run.chart_panels || []).join("");
    const body = cards
      ? region(`<div class="ggrid">${cards}</div>`)
      : `<div class="state">${icon("chart", 40)}<h2>这个方法还没有推图表</h2><p>方法用 <code>ctx.publish</code> 推来进度、散点、条形等面板后，会画在这里。</p></div>`;
    return `<div class="container wide" data-key="tab:charts">
      ${droppedPanelsBanner(run.dropped_panel_issues || [])}
      ${body}
    </div>`;
  }

  // Switch between static pre-rendered sub-views inside the same .gcard
  function switchPanelView(el) {
    const card = el.closest(".gcard");
    if (!card) return;
    const idx = el.getAttribute("data-panel-view");
    card.querySelectorAll("[data-panel-view]").forEach((btn) => {
      const on = btn.getAttribute("data-panel-view") === idx;
      btn.classList.toggle("on", on);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
    });
    card.querySelectorAll("[data-view-panel]").forEach((pane) => {
      if (pane.getAttribute("data-view-panel") === idx) pane.removeAttribute("hidden");
      else pane.setAttribute("hidden", "");
    });
  }

  // Toggle collapsed group expansion hint in graph canvas and remember in URL
  function toggleGraphGroup(el) {
    const gid = el.getAttribute("data-toggle-group");
    if (!gid) return;
    const raw = (G.route.current && G.route.current.get("groups")) || "";
    const set = new Set(raw.split(",").filter(Boolean));
    const expanded = set.has(gid);
    if (expanded) set.delete(gid);
    else set.add(gid);
    el.classList.toggle("is-expanded", !expanded);
    const next = [...set].join(",");
    G.route.go(G.route.with({ groups: next || null }), { replace: true });
    if (G.toast) G.toast(expanded ? "已收起分组" : "已展开分组标记");
  }

  for (const [selector, action] of [
    ["[data-panel-view]", switchPanelView],
    ["[data-toggle-group]", toggleGraphGroup],
  ]) {
    G.onClick(selector, action);
  }

  // Exported helper for unit tests
  G.switchPanelView = switchPanelView;

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.charts = chartsTab;
})(window.Grove);
