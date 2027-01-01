/* Grove dashboard: where the page is.
   The state the page holds (the runs, the run on show, what has been read) and the address that carries the
   page's situation: how an address is read, built and changed; the address of before node and task pages had
   their own, changed into the new one; the number every entry of the browser's history carries; and Back
   undoing what was opened. */
(function (G) {
  "use strict";

  const store = {
    projects: [],
    runs: [],
    run: null,
    runKey: "",
    // What an open page reads besides the run (a task's detail, a conversation, a log, the run's documents).
    // The run's own numbers change under it while a task is under way
    tasks: new Map(),
    transcripts: new Map(),
    logs: new Map(),
    docs: new Map(),
    nodePanels: new Map(),
    previews: new Map(),
    error: null,
    loading: false,
  };

  // The pages that are about one run: one of its tabs, a node of it, a task of it, or what it is for
  const RUN_VIEWS = new Set(["run", "node", "task", "goal"]);
  const isRunPage = (r) => Boolean(r) && RUN_VIEWS.has(r.view);

  // ---------- the person's choices, kept in the address ----------

  // What the person chose on a run's page that should last as long as they look at it: which view of a chart
  // card is on (``pv``), which method tables show all their rows (``open``), how each table is sorted
  // (``tsort``) and what it is filtered by (``tq``), which legend layers are switched off (``loff``). Each is a
  // parameter of the address, read from there at every drawing: so it lasts through the page's own refresh, a
  // reload, and a tab opened anew on the same address, and a link to another tab of the run carries it along
  // (``shell.runHref``). A card that was switched by hand only on the page (a class set, a row hidden) lost its
  // switch at the next of those: the card 「bounced back」.
  const CHOICE_PARAMS = ["pv", "open", "tsort", "tq", "loff"];
  // The same, for a node's page, each by the step's task id: which tab of which step is on (``st``), which
  // dispatch of it is read (``sd``), which file preview is open (``preview``), how a previewed table is sorted
  // (``psort``)
  const NODE_CHOICE_PARAMS = ["st", "sd", "preview", "psort"];

  // An id written into the address, read back as it was written (left as it is when it was not so written)
  const decoded = (text) => {
    try {
      return decodeURIComponent(text);
    } catch {
      return text;
    }
  };

  const route = {
    current: null,
    parse: parseRoute,
    build: buildHash,
    with: withParams,
    // ``push`` adds an entry to history, so Back undoes it (closing what was opened); ``replace`` does not
    go(hash, { replace } = {}) {
      if (replace) {
        // The entry stays the one it is, and keeps its number (``entry``)
        history.replaceState(history.state, "", hash);
        G.renderRoute();
        return;
      }
      if (hash === location.hash) G.renderRoute();
      else location.hash = hash;
    },
    // Some parameters replaced in the address, and the page drawn again for it, without asking for data again:
    // for a change the page settles on its own (a filter typed, a file chosen in a list, a line pointed at)
    patch(change) {
      history.replaceState(history.state, "", withParams(change));
      route.current = parseRoute();
      G.redraw();
    },
    // The address changed and nothing else: for what the page applies itself as the person goes (a filter
    // typed, applied to the rows as they type), so that the next drawing is made for it
    remember(change) {
      history.replaceState(history.state, "", withParams(change));
      route.current = parseRoute();
    },
    // The entries of a choice list in the address (``<what>:<choice>,…``), each split at its first ``:``;
    // ``what`` is written as a parameter value is, so a ``:`` or ``,`` in an id does not split the list
    choices(name) {
      const out = [];
      String((route.current && route.current.get(name)) || "")
        .split(",")
        .forEach((part) => {
          const at = part.indexOf(":");
          if (at > 0) out.push([decoded(part.slice(0, at)), part.slice(at + 1)]);
        });
      return out;
    },
    // The address with a choice list replaced (none left removes the parameter), and the page drawn for it
    setChoices(name, entries) {
      const text = entries.map(([what, choice]) => `${encodeURIComponent(what)}:${choice}`).join(",");
      route.patch({ [name]: text || null });
    },
    // Whether the entry ``what`` is in a choice list, and the list without it
    hasChoice(name, what) {
      return route.choices(name).some(([id]) => id === what);
    },
    withoutChoice(name, what) {
      return route.choices(name).filter(([id]) => id !== what);
    },
    // All the choices of the address as one word, for a region of the page to know when they changed
    choiceStamp() {
      const r = route.current;
      return CHOICE_PARAMS.concat(NODE_CHOICE_PARAMS)
        .map((name) => `${name}=${(r && r.get(name)) || ""}`)
        .join("&");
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
    if (current && isRunPage(current)) return { runId: current.runId, project: current.project };
    const first = store.runs[0];
    return first ? { runId: first.run_id, project: first.project_id || null } : null;
  }

  // ``run/<id>/<tab>``, ``run/<id>/node/<node>``, ``run/<id>/task/<task>`` or ``run/<id>/goal``
  function runPage(at, get, page) {
    const runId = at[1];
    const project = get("project");
    if (at[2] === "node" && at[3]) return page("node", { runId, project, nodeId: at[3] });
    if (at[2] === "task" && at[3]) return page("task", { runId, project, taskId: at[3] });
    if (at[2] === "goal") return page("goal", { runId, project });
    return page("run", { runId, project, tab: tabOf(at[2]) });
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
    // The offline page carries one run: ``#/charts`` and ``#/task/t-1`` are its own, as ``#/run/<id>/…`` says
    const at = G.ARCHIVE && parts[0] !== "run" ? ["run", G.ARCHIVE.run.run_id, ...parts] : parts;
    if (at[0] === "compare") return page("compare");
    if (at[0] === "run" && at[1]) return runPage(at, get, page);
    if (G.TAB_KEYS.includes(at[0])) {
      const shown = runShown();
      if (shown) return page("run", { ...shown, tab: at[0] });
    }
    return page("home");
  }

  // Build the address of a run's page from the parameters that should stay; empty ones are left out
  function buildHash(view, a) {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(a.params || {})) {
      if (v === undefined || v === null || v === "" || v === false) continue;
      p.set(k, String(v));
    }
    const q = p.toString();
    const base = view.view === "home" ? "/home" : view.view === "compare" ? "/compare" : runBase(view);
    return `#${base}${q ? `?${q}` : ""}`;
  }

  // The part of the address after ``#/`` that says which page of the run it is
  function runBase(v) {
    const run = `/run/${encodeURIComponent(v.runId)}`;
    if (v.view === "node") return `${run}/node/${encodeURIComponent(v.nodeId)}`;
    if (v.view === "task") return `${run}/task/${encodeURIComponent(v.taskId)}`;
    if (v.view === "goal") return `${run}/goal`;
    return `${run}/${v.tab || "overview"}`;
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

  // ---------- the address of before node and task pages had their own ----------

  // What a tab's address carries for the tab alone: it does not go along to a task's or a node's page
  const TAB_PARAMS = ["zoom", "lane", "status", "q", "page", "sort", "dir", "events", ...CHOICE_PARAMS];
  // What a reading view carries: a node's page has none
  const VIEW_PARAMS = ["view", "dispatch", "raw", "line", "logq", "diff", "mode", "full", "all", "file", "expand"];

  // The address an old one means now, or ``""`` for one that is in the form of now. A tab's address that names
  // a task (``…/tables?task=t-0001``, with or without a node and a view) is the page of that task; one that
  // names a node alone is the page of that node. What the address carried for what was open goes along. (The
  // page of a task names the node it was opened from too: only a tab's address can be of the old form.)
  function legacyPage(hash) {
    const [path, query] = splitHash(hash === undefined ? location.hash : hash);
    const parts = path.split("/").filter(Boolean);
    if (["node", "task", "goal"].includes(parts[2])) return "";
    const params = new URLSearchParams(query);
    const task = params.get("task");
    const node = params.get("node");
    if (!task && !node) return "";
    const runAt = parts.indexOf("run");
    // The run a tab on its own means: the one shown, or (offline) the one the page carries
    const shown = runShown();
    const own = G.ARCHIVE ? G.ARCHIVE.run.run_id : shown ? shown.runId : "";
    const runId = runAt >= 0 ? parts[runAt + 1] : encodeURIComponent(own);
    if (!runId) return "";
    TAB_PARAMS.forEach((name) => params.delete(name));
    params.delete("task");
    let inner = `node/${encodeURIComponent(node)}`;
    if (task) inner = `task/${encodeURIComponent(task)}`;
    else {
      // a node's page has no reading view, and names no node besides its own
      VIEW_PARAMS.forEach((name) => params.delete(name));
      params.delete("node");
    }
    const rest = params.toString();
    return `#/run/${runId}/${inner}${rest ? `?${rest}` : ""}`;
  }

  // ---------- the entries of the browser's history ----------

  // Each entry carries a number of its own, in the entry's state: ``01-draw.js`` remembers where the page was
  // scrolled to under it, so that coming back to the entry (Back, Forward) brings the place back.
  //
  // The entries are also told apart by how the page arrived at them. An entry arrived at from another page of
  // this app (a link, a button, Back or Forward) has a page of this app before it, and 「← 返回」 is the
  // browser's Back. The entry the page is opened on by its address (typed, bookmarked, reloaded, a link from
  // another page) has none: 返回 then goes to where the page is opened from.
  let entrySeq = 0;
  let movedInside = false;
  const arrived = new Map();
  window.addEventListener("hashchange", () => {
    movedInside = true;
  });

  // The number of the entry the page is on; an entry that has none is given one
  function entry() {
    const state = history.state;
    const kept = state && typeof state === "object" ? state : {};
    if (Number.isInteger(kept.groveEntry)) return kept.groveEntry;
    const given = ++entrySeq;
    history.replaceState({ ...kept, groveEntry: given }, "");
    arrived.set(given, movedInside);
    return given;
  }

  // Whether the entry the page is on was arrived at from another page of this app
  const cameFromApp = () => arrived.get(entry()) === true;

  G.isRunPage = isRunPage;
  G.store = store;
  G.currentParams = currentParams;
  G.route = route;
  G.CHOICE_PARAMS = CHOICE_PARAMS;
  G.NODE_CHOICE_PARAMS = NODE_CHOICE_PARAMS;
  route.legacy = legacyPage;
  route.entry = entry;
  route.cameFromApp = cameFromApp;
})(window.Grove);
