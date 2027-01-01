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
      // Nothing changed inside a region whose fingerprint is the same, and on which the person's choices are
      // the same (``stampChoices``)
      if (
        fromEl.hasAttribute("data-sig") &&
        fromEl.getAttribute("data-sig") === toEl.getAttribute("data-sig") &&
        (fromEl.getAttribute("data-choices") || "") === (toEl.getAttribute("data-choices") || "")
      )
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

  // The person's choices on the page (``02-route.js``: which view of a card, how a table is sorted, …) are
  // applied to the new markup by the finishes above, and say nothing in a region's fingerprint, which is of the
  // markup as it came. So every region carries them too, as one word, and a region is walked again when the
  // word changed: else a table sorted by its header stayed as it was on screen until data moved it.
  function stampChoices(box) {
    const stamp = G.route.choiceStamp();
    if (!stamp || typeof box.querySelectorAll !== "function") return;
    box.querySelectorAll("[data-sig]").forEach((el) => el.setAttribute("data-choices", stamp));
  }

  // Redraw ``root`` to the markup ``html`` in place
  function morph(root, html) {
    const box = document.createElement("div");
    box.innerHTML = html;
    for (const fn of markupFinishes) fn(box);
    stampChoices(box);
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

  // ---------- where the page was scrolled to, for when the person comes back ----------

  // Each entry of the browser's history has a number (``02-route.js``). When the person leaves an entry, where
  // its page was scrolled to is kept under that number; coming back to the entry (Back, Forward) brings the
  // place back, while a page opened anew starts at its top.
  const SCROLLERS = ["main.main", "[data-canvas]", "#read-pane", "[data-diff-pane]", "[data-log-scroll]"];
  const places = new Map();
  // The entry's place was put back on a page drawn before it was tall enough to scroll there: it is put back
  // again at every redraw until it is reached, for a few seconds at most, or until the person scrolls
  let placePending = false;
  let placeUntil = 0;
  const SCROLL_KEYS = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "]);
  ["wheel", "touchstart", "pointerdown"].forEach((type) =>
    window.addEventListener(
      type,
      () => {
        placePending = false;
      },
      { passive: true },
    ),
  );
  window.addEventListener("keydown", (event) => {
    if (SCROLL_KEYS.has(event.key)) placePending = false;
  });

  function entryShown() {
    const state = history.state;
    return state && typeof state === "object" && Number.isInteger(state.groveEntry) ? state.groveEntry : 0;
  }

  // The entry whose page is on screen. By the time the address has changed, the browser is on the new entry
  // already while the page on screen is still the old one: the place of the page being left is kept under the
  // entry that was drawn, not under the entry the browser is on
  let drawnEntry = 0;

  // Keeps where the page on screen is scrolled to, for the entry it belongs to
  function rememberScroll() {
    if (drawnEntry)
      places.set(
        drawnEntry,
        SCROLLERS.map((selector) => scrolledOf(document.querySelector(selector))),
      );
  }

  function scrolledOf(el) {
    return el ? [el.scrollLeft || 0, el.scrollTop || 0] : null;
  }

  // Puts back where the entry's page was scrolled to. Whether the entry had a place kept for it, and the page
  // is scrolled to every place kept for it.
  function restoreScroll() {
    const kept = places.get(entryShown());
    if (!kept) return false;
    let reached = true;
    SCROLLERS.forEach((selector, i) => {
      const el = document.querySelector(selector);
      if (!el || !kept[i]) return;
      [el.scrollLeft, el.scrollTop] = kept[i];
      if (Math.abs(el.scrollTop - kept[i][1]) > 1) reached = false;
    });
    return reached;
  }

  // A redraw of the page a place is still being put back on
  function placeAgain() {
    if (!placePending || Date.now() > placeUntil) return false;
    return restoreScroll();
  }

  // ---------- the whole page is drawn from the address ----------

  // Set by the shell part: draws sidebar, top bar and body for the address
  let drawPage = () => {};
  // Set by the shell part: loads what the address needs before the page is drawn
  let loadRoute = () => Promise.resolve();
  // Set by the shell part: puts away what belonged to the address before the page is drawn for this one
  let prepareRoute = () => undefined;

  // The page for the address the person is on. It is drawn at once, with what is already at hand and a
  // placeholder for the rest, and drawn again when the rest has come: a page that stays white while it waits
  // for its data looks broken. ``loadRoute`` runs up to its first wait before anything is awaited here, so it
  // has already put out of the way whatever belonged to the address before. While the rest is on its way the
  // root carries ``data-loading``: the tests wait for it to go before they look at the page.
  async function renderRoute() {
    // Where the page being left was scrolled to is kept for its entry, and an address of the old form is
    // changed into the new one, so that no old form stays in the browser's history
    rememberScroll();
    const legacy = G.route.legacy(location.hash);
    if (legacy) history.replaceState(history.state, "", legacy);
    G.route.current = G.route.parse();
    G.route.entry();
    document.documentElement.setAttribute("data-loading", "");
    if (G.ARCHIVE) {
      // Everything is in the page already: there is nothing to put a placeholder in place of
      await loadRoute();
    } else {
      document.title = G.isRunPage(G.route.current) ? "Grove" : "Grove · 所有项目";
      // First what belonged to the address before is put out of the way (nothing of it is drawn under the new
      // one), then the page is drawn as it stands, and then the data is asked for: the placeholder has the
      // column at its real width, so the drawings are asked for at it once (asked for from an estimate before,
      // they were asked for again at the real width: every load read the run twice)
      const seq = prepareRoute();
      redraw();
      await loadRoute(seq);
    }
    document.documentElement.removeAttribute("data-loading");
    // The page was drawn at once and again with its data: the place comes back once it is all there
    if (placePending) placePending = placeAgain();
  }

  // Which page is under the address: the list with what it is filtered and sorted by, a run's tab, or the page
  // of one of its nodes, of one of its tasks, or of what it is for. A reading view over a task's page is the
  // same page: it does not move the page under it.
  function pageKey() {
    const r = G.route.current;
    if (r.view === "home")
      return ["home", r.get("project"), r.get("filter"), r.get("q"), r.get("sort"), r.get("dir"), r.get("page")].join(
        "|",
      );
    if (r.view === "compare") return "compare";
    if (r.view === "node") return `node|${r.runId}|${r.project || ""}|${r.nodeId}`;
    if (r.view === "task") return `task|${r.runId}|${r.project || ""}|${r.taskId}`;
    if (r.view === "goal") return `goal|${r.runId}|${r.project || ""}`;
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
    // Another page starts at its top, unless the person is coming back to it; reading on through a refresh
    // keeps the place, as does opening a reading view over a task's page
    const key = pageKey();
    if (key !== pageShown) {
      pageShown = key;
      placeUntil = Date.now() + 4000;
      placePending = restoreScroll();
      if (!placePending)
        document.querySelectorAll("main.main").forEach((m) => {
          if (m.scrollTop) m.scrollTop = 0;
        });
    } else placePending = placeAgain();
    for (const fn of afterDraws) fn();
    drawnEntry = entryShown();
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
  G.setPrepareRoute = (fn) => {
    prepareRoute = fn;
  };
})(window.Grove);
