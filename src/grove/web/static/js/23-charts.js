/* Grove dashboard: the charts tab of a run.
   The panels the method pushed, laid out as the drawing suite laid them out; and a note of the ones whose data
   did not pass the panel contract, with why, while the rest show as usual. */
(function (G) {
  "use strict";
  const { esc, region, icon, route } = G;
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

  function panelViewKey(card) {
    const pid = typeof card.getAttribute === "function" ? card.getAttribute("data-panel-id") || "" : "";
    if (!pid || !G.shell) return "";
    return `${panelRunKey()}|${pid}`;
  }

  // The run the page is on, as the card keys name it
  function panelRunKey() {
    const cur = G.route.current || {};
    return G.shell.runKeyOf(G.store.run || { run_id: cur.runId || "", project_id: cur.project || "" });
  }

  const setPressed = (el, on) => {
    const value = on ? "true" : "false";
    if (el.getAttribute("aria-pressed") !== value) el.setAttribute("aria-pressed", value);
  };

  function applyCardView(card, idx) {
    const btns = [...card.querySelectorAll("[data-panel-view]")];
    if (!btns.some((btn) => btn.getAttribute("data-panel-view") === idx)) return;
    btns.forEach((btn) => {
      const on = btn.getAttribute("data-panel-view") === idx;
      btn.classList.toggle("on", on);
      setPressed(btn, on);
    });
    // Written only where it differs: a drawing that changed nothing should touch nothing
    card.querySelectorAll("[data-view-panel]").forEach((pane) => {
      const show = pane.getAttribute("data-view-panel") === idx;
      if (show && pane.hasAttribute("hidden")) pane.removeAttribute("hidden");
      else if (!show && !pane.hasAttribute("hidden")) pane.setAttribute("hidden", "");
    });
  }

  // What the map holds is the address's (``pv``: ``<panel>:<view>``), read again at every drawing
  function syncPanelViews() {
    const map = G.ui && G.ui.panelViews;
    if (!map) return;
    map.clear();
    const run = panelRunKey();
    route.choices("pv").forEach(([pid, idx]) => map.set(`${run}|${pid}`, idx));
  }

  function applyPanelViews(root) {
    syncPanelViews();
    const map = G.ui && G.ui.panelViews;
    if (!map || !map.size || !root || typeof root.querySelectorAll !== "function") return;
    root.querySelectorAll(".gcard[data-panel-id]").forEach((card) => {
      const idx = map.get(panelViewKey(card));
      if (idx != null) applyCardView(card, idx);
    });
  }

  // Switch between static pre-rendered sub-views inside the same .gcard: written in the address, which the
  // page is drawn from right away and keeps at every refresh, reload and new tab
  function switchPanelView(el) {
    const card = el.closest(".gcard");
    if (!card) return;
    const idx = el.getAttribute("data-panel-view");
    const pid = card.getAttribute("data-panel-id") || "";
    if (!pid) return;
    const rest = route.withoutChoice("pv", pid);
    route.setChoices("pv", idx === "0" ? rest : [...rest, [pid, idx]]);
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

  G.finishMarkup(applyPanelViews);
  G.afterDraw(() => applyPanelViews(document));

  // Exported helpers for unit tests
  G.switchPanelView = switchPanelView;
  G.applyPanelViews = applyPanelViews;

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.charts = chartsTab;
})(window.Grove);
