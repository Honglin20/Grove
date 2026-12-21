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

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.charts = chartsTab;
})(window.Grove);
