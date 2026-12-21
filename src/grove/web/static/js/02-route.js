/* Grove dashboard: where the page is.
   The state the page holds (the runs, the run on show, what has been read) and the address that carries the
   page's situation: how an address is read, built and changed, with Back undoing what was opened. */
(function (G) {
  "use strict";

  const store = {
    projects: [],
    runs: [],
    run: null,
    runKey: "",
    // What one task's inspector shows; the run's own numbers change under it while the task is under way
    tasks: new Map(),
    transcripts: new Map(),
    logs: new Map(),
    taskList: [],
    error: null,
    loading: false,
  };

  const route = {
    current: null,
    parse: parseRoute,
    build: buildHash,
    with: withParams,
    // ``push`` adds an entry to history, so Back undoes it (closing what was opened); ``replace`` does not
    go(hash, { replace } = {}) {
      if (replace) {
        history.replaceState(null, "", hash);
        G.renderRoute();
        return;
      }
      if (hash === location.hash) G.renderRoute();
      else location.hash = hash;
    },
    // Some parameters replaced in the address, and the page drawn again for it, without asking for data again:
    // for a change the page settles on its own (a filter typed, a file chosen in a list, a line pointed at)
    patch(change) {
      history.replaceState(null, "", withParams(change));
      route.current = parseRoute();
      G.redraw();
    },
  };

  function splitHash(hash) {
    const raw = String(hash || "").replace(/^#/, "");
    const q = raw.indexOf("?");
    return q < 0 ? [raw, ""] : [raw.slice(0, q), raw.slice(q + 1)];
  }

  // A tab is named in the address only when the name is one of the run's pages; anything else is the overview
  const tabOf = (name) => (G.TAB_KEYS.includes(name) ? name : "overview");

  // The run a tab on its own in the address (``#/overview``) means: the one the page is on, or else the first
  function runShown() {
    const current = route.current;
    if (current && current.view === "run") return { runId: current.runId, project: current.project };
    const first = store.runs[0];
    return first ? { runId: first.run_id, project: first.project_id || null } : null;
  }

  function parseRoute(hash) {
    const [path, query] = splitHash(hash === undefined ? location.hash : hash);
    const params = new URLSearchParams(query);
    const parts = path
      .split("/")
      .filter(Boolean)
      .map((p) => decodeURIComponent(p));
    const get = (k) => (params.has(k) ? params.get(k) : null);
    const page = (view, fields) => ({ view, parts, params, get, ...fields });
    if (G.ARCHIVE) {
      // The page's own tabs are written ``#/run/<id>/<tab>``; a bare ``#/<tab>`` is taken to mean the same
      return page("run", { runId: G.ARCHIVE.run.run_id, project: null, tab: tabOf(parts[parts.length - 1]) });
    }
    if (parts[0] === "compare") return page("compare");
    if (parts[0] === "run" && parts[1])
      return page("run", { runId: parts[1], project: get("project"), tab: tabOf(parts[2]) });
    if (G.TAB_KEYS.includes(parts[0])) {
      const shown = runShown();
      if (shown) return page("run", { ...shown, tab: parts[0] });
    }
    return page("home");
  }

  // Build the address of a run tab from the parameters that should stay; empty ones are left out
  function buildHash(view, a) {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(a.params || {})) {
      if (v === undefined || v === null || v === "" || v === false) continue;
      p.set(k, String(v));
    }
    const q = p.toString();
    const base = view.view === "home" ? "/home" : `/run/${encodeURIComponent(view.runId)}/${view.tab || "overview"}`;
    return `#${base}${q ? `?${q}` : ""}`;
  }

  // The parameters of the current address as a plain object, to change one of them
  function currentParams() {
    const out = {};
    route.current.params.forEach((v, k) => {
      out[k] = v;
    });
    return out;
  }

  // A copy of the current address with some parameters replaced (``null`` removes one)
  function withParams(change) {
    const r = route.current;
    const params = currentParams();
    for (const [k, v] of Object.entries(change)) {
      if (v === null || v === undefined || v === "" || v === false) delete params[k];
      else params[k] = String(v);
    }
    return buildHash(r, { params });
  }

  G.store = store;
  G.currentParams = currentParams;
  G.route = route;
})(window.Grove);
