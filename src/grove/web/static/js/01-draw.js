/* Grove dashboard: bringing the page on screen.
   How new markup is made and morphed into the page in place (morphdom, regions with a fingerprint), what a
   part adds to markup before it is drawn, the one table a click is dispatched by, what runs after every
   drawing, and how the page for the current address is (re)drawn. */
/* global morphdom */
(function (G) {
  "use strict";

  // ---------- regions, and morphing the page on screen into the new one ----------

  // A cheap fingerprint of a piece of markup: a region whose fingerprint did not change is not walked again
  function sig(s) {
    let h = 5381;
    for (let i = 0; i < s.length; i++) h = ((h << 5) + h + s.charCodeAt(i)) | 0;
    return `${h.toString(36)}:${s.length}`;
  }

  // Wrap markup in an element that carries its fingerprint. ``attrs``: extra attributes such as ``data-key``
  function region(html, attrs) {
    return `<div${attrs ? ` ${attrs}` : ""} data-sig="${sig(html)}">${html}</div>`;
  }

  // morphdom (``vendor/``) brings the page on screen to the shape of the new markup while keeping every element
  // that can stay: scroll positions, focus, a fold the person opened and a running transition all belong to
  // elements, so they survive a redraw.
  const morphOptions = {
    childrenOnly: true, // the page's own root keeps its attributes
    // Rows, files, nodes and cards that carry a ``data-key`` are matched by it wherever they moved to
    getNodeKey: (node) => (node.nodeType === 1 ? node.getAttribute("data-key") || undefined : undefined),
    onBeforeElUpdated(fromEl, toEl) {
      // Nothing changed inside a region whose fingerprint is the same
      if (fromEl.hasAttribute("data-sig") && fromEl.getAttribute("data-sig") === toEl.getAttribute("data-sig"))
        return false;
      // A fold is the person's: the page opens and closes folds itself when it means to (``setFolds``)
      if (fromEl.tagName === "DETAILS") {
        if (fromEl.open) toEl.setAttribute("open", "");
        else toEl.removeAttribute("open");
      }
      return true;
    },
  };

  // What a part of the page adds to the markup of every redraw before the markup is drawn. It goes over the
  // element that holds the new markup (``box``), and what it adds once it adds every time: the page on screen
  // holds what the last redraw added, and the new markup is made the same way for the two to compare equal.
  const markupFinishes = [];
  G.finishMarkup = (fn) => {
    markupFinishes.push(fn);
  };

  // Redraw ``root`` to the markup ``html`` in place
  function morph(root, html) {
    const box = document.createElement("div");
    box.innerHTML = html;
    for (const fn of markupFinishes) fn(box);
    morphdom(root, box, morphOptions);
  }

  // Open or close every fold under ``root``; only when the page decides to, never as part of a redraw
  function setFolds(root, open) {
    root.querySelectorAll("details").forEach((d) => {
      d.open = open;
    });
  }

  // ---------- clicks ----------

  // What a click does, by what was clicked. Each part of the page registers its entries with ``G.onClick``, in
  // the order the parts load; for a click, the first entry whose selector matches the clicked element or one
  // above it is the one that acts, and nothing after it. An attribute of the page's markup names at most one
  // entry, so the order the parts load in cannot change what a click does.
  const clickActions = [];
  G.onClick = (selector, action) => {
    clickActions.push([selector, action]);
  };
  document.addEventListener("click", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    for (const [selector, action] of clickActions) {
      const el = t.closest(selector);
      if (el) {
        action(el, t, ev);
        return;
      }
    }
  });

  // ---------- the whole page is drawn from the address ----------

  // Set by the shell part: draws sidebar, top bar and body for the address
  let drawPage = () => {};
  // Set by the shell part: loads what the address needs before the page is drawn
  let loadRoute = () => Promise.resolve();

  // The page for the address the person is on. It is drawn at once, with what is already at hand and a
  // placeholder for the rest, and drawn again when the rest has come: a page that stays white while it waits
  // for its data looks broken. ``loadRoute`` runs up to its first wait before anything is awaited here, so it
  // has already put out of the way whatever belonged to the address before. While the rest is on its way the
  // root carries ``data-loading``: the tests wait for it to go before they look at the page.
  async function renderRoute() {
    G.route.current = G.route.parse();
    document.documentElement.setAttribute("data-loading", "");
    if (G.ARCHIVE) {
      // Everything is in the page already: there is nothing to put a placeholder in place of
      await loadRoute();
    } else {
      document.title = G.route.current.view === "run" ? "Grove" : "Grove · 所有项目";
      const loading = loadRoute();
      redraw();
      await loading;
    }
    document.documentElement.removeAttribute("data-loading");
  }

  // Which page is under the address: the list with what it is filtered and sorted by, or a run's tab
  function pageKey() {
    const r = G.route.current;
    if (r.view === "home")
      return ["home", r.get("project"), r.get("filter"), r.get("q"), r.get("sort"), r.get("dir"), r.get("page")].join(
        "|",
      );
    if (r.view === "compare") return "compare";
    return `run|${r.runId}|${r.project || ""}|${r.tab}`;
  }
  let pageShown = null;

  // What follows from the address once the page is on screen: legend buttons applied, scroll positions set.
  // Each part of the page adds what it needs done after every redraw.
  const afterDraws = [];
  G.afterDraw = (fn) => {
    afterDraws.push(fn);
  };

  function redraw() {
    const root = document.getElementById("app");
    if (root) morph(root, drawPage());
    // Another page starts at its top; reading on through a refresh keeps the place, as does opening the inspector
    const key = pageKey();
    if (key !== pageShown) {
      pageShown = key;
      document.querySelectorAll("main.main").forEach((m) => {
        if (m.scrollTop) m.scrollTop = 0;
      });
    }
    for (const fn of afterDraws) fn();
  }

  G.region = region;
  G.setFolds = setFolds;
  G.renderRoute = renderRoute;
  G.redraw = redraw;
  G.setDrawPage = (fn) => {
    drawPage = fn;
  };
  G.setLoadRoute = (fn) => {
    loadRoute = fn;
  };
})(window.Grove);
