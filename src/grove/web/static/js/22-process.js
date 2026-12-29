/* Grove dashboard: the process tab of a run.
   The canvas the method pushes (a flow of steps, or a tree of candidates) as it is now: at the size it was
   drawn at unless the person asks otherwise, and what the pointer lights up. A node is pressed to open its page. */
(function (G) {
  "use strict";
  const { esc, route, store, icon, STATUS_LABEL, TEXT_SCALE, TONE } = G;
  const views = G.views;

  // How large the drawing is shown. ``fit`` would put its whole width in view. Nothing asked for, it is shown
  // as drawn (its text is 12 px) and scrolls; "适应宽度" is the person's own choice and may make it smaller.
  function zoomOf(cv) {
    const r = route.current;
    const w = (cv && cv.size ? cv.size[0] : 0) * TEXT_SCALE;
    const body = document.querySelector("[data-canvas]");
    const avail = body ? body.clientWidth - 32 : Math.max(480, window.innerWidth - 396); // inside the body's padding
    const fit = w > 0 ? Math.min(1, avail / w) : 1;
    const param = r.get("zoom");
    if (param === "fit") return { z: fit, mode: "fit" };
    if (param && Number.isFinite(Number(param))) return { z: Math.min(2.5, Math.max(0.2, Number(param))), mode: "set" };
    return { z: 1, mode: "auto" };
  }

  // The zoom the drawing is shown at, as a control of the canvas's header
  function zoomControls(z, mode) {
    const pct = `${Math.round(z * 100)}%`;
    return `<div class="zoom-ctl" role="group" aria-label="画布缩放">
            <button type="button" class="btn-ic" data-zoom="out" title="缩小" aria-label="缩小"${z <= 0.21 ? " disabled" : ""}>${icon("zoom-out", 16)}</button>
            <button type="button" class="zoom-val" data-zoom="reset" title="回到 100%"${mode === "set" && z === 1 ? ' aria-pressed="true"' : ""}>${pct}</button>
            <button type="button" class="btn-ic" data-zoom="in" title="放大" aria-label="放大"${z >= 2.49 ? " disabled" : ""}>${icon("zoom-in", 16)}</button>
            <button type="button" class="btn-ctl${mode === "fit" ? " on" : ""}" data-zoom="fit" title="整张图画布放进这一栏" aria-pressed="${mode === "fit"}">${icon("fit", 14)}适应宽度</button>
          </div>`;
  }

  // Active focused lane view (from URL `?lane=<id>`), or null when showing all lanes together
  function activeLaneView(cv) {
    const lanes = cv.lane_views || [];
    if (lanes.length < 2) return null;
    const picked = route.current.get("lane") || "";
    return picked ? lanes.find((ln) => ln.id === picked) || null : null;
  }

  function milestoneBar(cv) {
    const items = cv.milestones || [];
    if (!items.length) return "";
    const pills = items
      .map((ms) => {
        const tone = (TONE && TONE[ms.state]) || "neutral";
        const refJson = esc(JSON.stringify(ms.ref || { name: ms.id }));
        const det = ms.detail ? `<span class="cv-ms-det">${esc(ms.detail)}</span>` : "";
        return `<button type="button" class="cv-ms-pill" data-canvas-ref="${refJson}" data-node-state="${esc(ms.state || "done")}" data-node-name="${esc(ms.label)}" title="${esc(ms.title || ms.label)}"><i class="dot" data-tone="${tone}"></i><span class="cv-ms-lbl">${esc(ms.label)}</span>${det}</button>`;
      })
      .join("");
    return `<div class="cv-milestones" role="group" aria-label="编排里程碑"><span class="cv-ms-k">里程碑</span>${pills}</div>`;
  }

  function laneBar(cv, activeId) {
    const lanes = cv.lane_views || [];
    const msHtml = milestoneBar(cv);
    if (lanes.length < 2) {
      return msHtml ? `<div class="cv-lanes cv-lanes-ms">${msHtml}</div>` : "";
    }
    const total = lanes.reduce((acc, ln) => acc + Number(ln.count || 0), 0);
    const allOn = !activeId;
    const allText = cv.all_lanes_label || (cv.kind === "lineage" ? "全部方向" : "全部泳道");
    const allBtn = `<button type="button" class="cv-lane-btn${allOn ? " on" : ""}" data-canvas-lane="" aria-pressed="${allOn}"><span>${esc(allText)}</span><span class="cv-lane-cnt">${total}</span></button>`;
    const items = lanes
      .map((ln) => {
        const on = ln.id === activeId;
        const dot = ln.role ? `<i class="cv-lane-dot" data-role="${esc(ln.role)}"></i>` : "";
        return `<button type="button" class="cv-lane-btn${on ? " on" : ""}" data-canvas-lane="${esc(ln.id)}" aria-pressed="${on}" title="${esc(ln.label)}">${dot}<span>${esc(ln.label)}</span><span class="cv-lane-cnt">${Number(ln.count || 0)}</span></button>`;
      })
      .join("");
    return `<div class="cv-lanes" role="group" aria-label="泳道视图切换">${allBtn}${items}${msHtml}</div>`;
  }

  function processTab(run) {
    const cv = run.process_canvas || {};
    const lane = activeLaneView(cv);
    const view = lane || cv;
    const size = view.size || [0, 0];
    const w = size[0] * TEXT_SCALE;
    const h = size[1] * TEXT_SCALE;
    const { z, mode } = zoomOf(view);
    const canvas = view.svg_html
      ? `<div class="cv-zoom" style="width:${(w * z).toFixed(0)}px;height:${(h * z).toFixed(0)}px"><div class="cv-scale" style="width:${w.toFixed(0)}px;transform:scale(${z.toFixed(4)})">${view.svg_html}</div></div>`
      : `<div class="state state-in-card">${icon("branch", 32)}<h2>还没有可画的流程</h2><p>方法开始推送步骤或候选之后，这里会出现画布；在此之前，任务按分组显示。</p></div>`;
    const legend = view.legend_html || "";
    return `<div class="container wide" data-key="tab:process">
      <section class="card canvas-card">
        <div class="cv-head">
          <div class="cv-head-left">
            <h2 class="card-title">${esc(cv.title || "流程")}</h2>
            <span class="cv-now"><span class="cv-now-k">现在在哪</span><span class="cv-now-v">${esc(cv.now_label || "—")}</span></span>
          </div>
          ${zoomControls(z, mode)}
        </div>
        ${laneBar(cv, lane ? lane.id : "")}
        <div class="cv-body" data-canvas tabindex="0" aria-label="流程画布，可以滚动">${canvas}</div>
        ${legend ? `<div class="cv-foot">${legend}</div>` : ""}
      </section>
    </div>`;
  }

  // The tab of the run's column this part draws (``20-run.js`` looks the tab up by name)
  views.runTab.process = processTab;

  // ---------- what the pointer does on the canvas ----------

  const CANVAS_NODE =
    ".cv-scale .lineage-node, .cv-scale .step-node, .cv-scale .task-band-node, .cv-scale .graph-node, .cv-scale .summary-node";
  const nodeIdOf = (node) =>
    node.getAttribute("data-node-id") ||
    node.getAttribute("data-step-id") ||
    node.getAttribute("data-group-id") ||
    node.getAttribute("data-group-name");
  const litNode = () => document.querySelector(".cv-scale .is-hover");

  // Hovering lights a node and the edges that lead into it and out of it; the rest steps back
  function lightEdges(node, id) {
    const scale = node.closest(".cv-scale");
    if (!scale) return;
    const key = window.CSS && CSS.escape ? CSS.escape(id || "") : id;
    scale.querySelectorAll(`[data-from="${key}"], [data-to="${key}"]`).forEach((e) => e.classList.add("is-lit"));
  }

  // A node drawn as a circle carries its name and its result in the tooltip; a card already shows them
  function tipOfCircleNode(node, id, at) {
    if (!node.classList.contains("lineage-node") || node.hasAttribute("data-card") || node.hasAttribute("data-tip"))
      return;
    const cv = (store.run && store.run.process_canvas) || {};
    const data = (cv.nodes || []).find((n) => n.id === id);
    if (!data) return;
    node.setAttribute(
      "data-tip",
      [data.label, data.name, data.summary, STATUS_LABEL[data.state] || ""].filter(Boolean).join("\n"),
    );
    G.tipShow(node, at.clientX, at.clientY);
  }

  function unlight(node) {
    node.classList.remove("is-hover");
    const scale = node.closest(".cv-scale");
    if (scale) scale.querySelectorAll(".is-lit").forEach((e) => e.classList.remove("is-lit"));
    if (node.classList.contains("lineage-node") && !node.hasAttribute("data-card")) {
      node.removeAttribute("data-tip");
      G.tipHide();
    }
  }

  document.addEventListener("pointerover", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const node = t.closest(CANVAS_NODE);
    const before = litNode();
    if (before && before !== node) unlight(before);
    if (node && node !== before) {
      node.classList.add("is-hover");
      lightEdges(node, nodeIdOf(node));
      tipOfCircleNode(node, nodeIdOf(node), ev);
    }
  });
  document.addEventListener("pointerout", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const node = t.closest(CANVAS_NODE);
    if (node && !node.contains(ev.relatedTarget)) unlight(node);
  });

  // A node of the canvas is a button: Enter and the space bar press it
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" && ev.key !== " ") return;
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const node = t.closest(CANVAS_NODE);
    if (node && t === node) {
      ev.preventDefault();
      node.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    }
  });

  // In and out by a tenth; back to the size it was drawn at; or the whole width in view
  function setZoom(el) {
    const run = store.run;
    if (!run) return;
    const cv = run.process_canvas || {};
    const { z } = zoomOf(activeLaneView(cv) || cv);
    const kind = el.getAttribute("data-zoom");
    const next =
      kind === "in" ? Math.min(2.5, z + 0.1) : kind === "out" ? Math.max(0.2, z - 0.1) : kind === "fit" ? "fit" : 1;
    route.go(route.with({ zoom: next === 1 ? null : typeof next === "number" ? next.toFixed(2) : next }), {
      replace: true,
    });
  }

  function setCanvasLane(el) {
    const lane = el.getAttribute("data-canvas-lane") || "";
    route.go(route.with({ lane: lane || null }), { replace: true });
  }

  for (const [selector, action] of [
    ["[data-zoom]", setZoom],
    ["[data-canvas-lane]", setCanvasLane],
  ]) {
    G.onClick(selector, action);
  }
})(window.Grove);
