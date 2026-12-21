/* Grove dashboard: the open task.
   Which task of the run the page has open (the inspector and the reading views all follow the address), what
   has been read about it and when that is read again, and how the inspector and a reading view open and close. */
(function (G) {
  "use strict";
  const { route, store, api, TASK_TERMINAL } = G;
  const detail = (G.detail = G.detail || {});

  // Every reading is kept under the run it belongs to, so one run's page never shows another run's readings
  const k = (id) => `${store.runKey}|${id}`;

  // ---------- the tasks a canvas item or an address names ----------

  function matchTasksByRef(refObj) {
    const all = (store.run && store.run.all_tasks) || [];
    if (!refObj || typeof refObj !== "object") return [];
    return all.filter((t) => {
      if (refObj.name && t.name !== refObj.name) return false;
      if (refObj.meta && typeof refObj.meta === "object") {
        const tm = t.meta || {};
        for (const [key, v] of Object.entries(refObj.meta)) {
          if (String(tm[key]) !== String(v)) return false;
        }
      }
      return true;
    });
  }

  function nodeData(id) {
    const cv = (store.run && store.run.process_canvas) || {};
    return id ? (cv.nodes || []).find((n) => n.id === id) || null : null;
  }

  function taskChronoKey(t) {
    const ts = Number(t.created_at || t.started_at || 0);
    const m = /(\d+)/.exec(String(t.task_id || ""));
    return [Number.isFinite(ts) ? ts : 0, m ? Number(m[1]) : 0, String(t.task_id || "")];
  }

  // The task the inspector opens on: what is under way or broken, else the latest agent task (its order, its
  // files and its diff are what a person comes for)
  function chooseInspectorTask(tasks, preferredStatus) {
    if (preferredStatus === "running" || preferredStatus === "failed") {
      const hit = tasks.filter((x) => x.status === preferredStatus);
      if (hit.length > 0) return hit[hit.length - 1];
    }
    const agents = tasks.filter((x) => x.kind === "agent");
    if (agents.length > 0) {
      const doneAgents = agents.filter((x) => x.status === "done");
      const pool = doneAgents.length > 0 ? doneAgents : agents;
      return pool[pool.length - 1];
    }
    const matched = preferredStatus ? tasks.filter((x) => x.status === preferredStatus) : [];
    return matched.length > 0 ? matched[matched.length - 1] : tasks[tasks.length - 1];
  }

  // From the address alone: the tasks the inspector lists for the task and the node it names
  function rebuildTaskList(r) {
    const taskId = r.get("task");
    const all = (store.run && store.run.all_tasks) || [];
    if (!taskId) {
      store.taskList = [];
      return;
    }
    const node = nodeData(r.get("node"));
    if (node && node.ref) {
      const matched = matchTasksByRef(node.ref);
      if (matched.some((t) => t.task_id === taskId)) {
        store.taskList = matched.slice().sort((a, b) => {
          const ka = taskChronoKey(a);
          const kb = taskChronoKey(b);
          return ka[0] - kb[0] || ka[1] - kb[1] || (ka[2] < kb[2] ? -1 : ka[2] > kb[2] ? 1 : 0);
        });
        return;
      }
    }
    store.taskList = all.filter((t) => t.task_id === taskId);
  }

  // ---------- what has been read, and when it is read again ----------

  async function ensureTask(taskId, seq) {
    if (store.tasks.has(k(taskId))) return store.tasks.get(k(taskId));
    const d = await api.task(taskId);
    if (store.loadSeq !== seq) return null;
    if (d) store.tasks.set(k(taskId), d);
    return d;
  }
  async function ensureTranscript(taskId, dispatch, seq) {
    const key = k(`${taskId}#${dispatch}`);
    if (store.transcripts.has(key)) return store.transcripts.get(key);
    const tr = await api.transcript(taskId, dispatch);
    if (store.loadSeq !== seq) return null;
    store.transcripts.set(key, tr || { found: false, messages: [] });
    return tr;
  }
  async function ensureLog(taskId, seq) {
    const key = k(`${taskId}#log`);
    if (store.logs.has(key)) return store.logs.get(key);
    const log = await api.log(taskId);
    if (store.loadSeq !== seq) return null;
    store.logs.set(key, log || { log: "", total_lines: 0, start_line: 1 });
    return log;
  }

  detail.isOpen = () => route.current.view === "run" && Boolean(route.current.get("task"));
  detail.covered = () => detail.isOpen() && ["order", "transcript", "log", "diff"].includes(route.current.get("view"));

  detail.load = async function load(seq) {
    const r = route.current;
    rebuildTaskList(r);
    const taskId = r.get("task");
    if (!taskId) return;
    const d = await ensureTask(taskId, seq);
    if (!d) return;
    const view = r.get("view");
    if (view === "transcript") await ensureTranscript(taskId, r.get("dispatch"), seq);
    else if (view === "log") await ensureLog(taskId, seq);
    else if (view === "diff" && r.get("diff") && (r.get("file") === "1" || r.get("full") === "1"))
      await detail.loadFullFile(taskId, r.get("diff"), seq);
  };

  // Reads a source again and keeps what it says. Whether that is new: an answer the server did not change is
  // the object the page already has (``getJSON`` hands back its cache on ``304``).
  async function refreshEntry(map, key, read) {
    const fresh = await read();
    if (!fresh || fresh === map.get(key)) return false;
    map.set(key, fresh);
    return true;
  }

  const lastRowSig = new Map();

  // Once a tick: what is open reads its source again. Returns whether anything it shows changed.
  detail.refresh = async function refresh() {
    const r = route.current;
    let changed = false;
    const taskId = r.get("task");
    if (!taskId) return changed;
    const row = ((store.run && store.run.all_tasks) || []).find((t) => t.task_id === taskId);
    const rowSig = JSON.stringify(row || null);
    // A task that has not finished keeps changing; one that has ends changes when its row does
    const unread = !store.tasks.has(k(taskId)) || rowSig !== lastRowSig.get(k(taskId));
    if (unread || (row && !TASK_TERMINAL.has(row.status))) {
      changed = await refreshEntry(store.tasks, k(taskId), () => api.task(taskId));
      lastRowSig.set(k(taskId), rowSig);
    }
    rebuildTaskList(r);
    const view = r.get("view");
    if (view === "transcript") {
      const fresh = await refreshEntry(store.transcripts, k(`${taskId}#${r.get("dispatch")}`), () =>
        api.transcript(taskId, r.get("dispatch")),
      );
      changed = fresh || changed;
    } else if (view === "log") {
      const fresh = await refreshEntry(store.logs, k(`${taskId}#log`), () => api.log(taskId));
      changed = fresh || changed;
    }
    return changed;
  };

  // ---------- opening and closing: the page answers at once, the address follows ----------

  // Opening the inspector, or a reading view over the page, adds an entry to history, so Back closes it. These
  // say that entry is still there to go back from; ``forgetOnLeave`` drops them when the person moves on
  let pushedForInspector = false;
  let pushedForView = false;

  detail.forgetOnLeave = function forgetOnLeave() {
    const r = route.parse();
    if (!r.get("task")) pushedForInspector = false;
    if (!["order", "transcript", "log", "diff"].includes(r.get("view"))) pushedForView = false;
  };

  // Placeholder rows for something that is being read
  function skeleton(rows, widths = [60, 40]) {
    const bars = widths.map((w) => `<span class="sk" style="width:${w}%"></span>`).join("");
    return `<div class="sk-wrap" aria-busy="true" aria-label="正在读取">${`<div class="sk-row">${bars}</div>`.repeat(rows)}</div>`;
  }

  const VIEW_PARAMS = ["view", "dispatch", "raw", "line", "diff", "mode", "full", "file", "all"];

  function clearView() {
    const out = {};
    VIEW_PARAMS.forEach((p) => {
      out[p] = null;
    });
    return out;
  }

  async function openInspectorForTasks(rawTasks, preferredStatus, nodeId) {
    if (!rawTasks || rawTasks.length === 0) return;
    const tasks = rawTasks.slice().sort((a, b) => {
      const ka = taskChronoKey(a);
      const kb = taskChronoKey(b);
      return ka[0] - kb[0] || ka[1] - kb[1] || (ka[2] < kb[2] ? -1 : ka[2] > kb[2] ? 1 : 0);
    });
    store.taskList = tasks;
    const chosen = chooseInspectorTask(tasks, preferredStatus);
    showTask(chosen.task_id, nodeId);
  }

  function showTask(taskId, nodeId) {
    const was = detail.isOpen();
    detail.setPanelOpen(true, taskId);
    // Opening pushes a history entry, so Back closes it; choosing another task inside the panel replaces it
    if (!was) pushedForInspector = true;
    route.go(route.with({ task: taskId, node: nodeId || null, ...clearView() }), { replace: was });
  }

  function closeInspector() {
    detail.setPanelOpen(false);
    if (pushedForInspector) {
      pushedForInspector = false;
      history.back();
      return;
    }
    route.go(route.with({ task: null, node: null, dispatch: null, ...clearView() }), { replace: true });
  }

  // A reading view or the diff covers the page
  function openView(change) {
    if (!detail.covered()) pushedForView = true;
    route.go(route.with(change), { replace: detail.covered() && !change.__push });
  }

  function closeView() {
    if (pushedForView) {
      pushedForView = false;
      history.back();
      return;
    }
    route.go(route.with(clearView()), { replace: true });
  }

  // ---------- after each drawing: where the page has to be scrolled ----------

  // What was drawn the time before, to tell what changed
  const last = { task: null, view: "" };

  // A task newly opened starts at the top of the inspector, and a reading view newly opened at the top of its
  // pane; a file chosen in the diff's tree is brought into view
  function backToTop(r) {
    const taskId = r.get("task");
    if (taskId !== last.task) {
      const body = document.querySelector("#inspector .insp-body");
      if (body) body.scrollTop = 0;
      last.task = taskId;
    }
    const view = ["task", "view", "dispatch", "raw", "diff", "mode", "full", "all", "file"]
      .map((key) => r.get(key))
      .join("|");
    if (view !== last.view) {
      const pane = document.getElementById("read-pane") || document.querySelector("[data-diff-pane]");
      if (pane) pane.scrollTop = 0;
      last.view = view;
      const cur = document.querySelector(".dl-file.is-current");
      if (cur && r.get("diff")) cur.scrollIntoView({ block: "start" });
    }
  }

  // ---------- the keyboard ----------

  // Esc closes what covers the page first, then the inspector
  function onEscape() {
    if (detail.covered()) {
      closeView();
      return;
    }
    if (detail.isOpen()) closeInspector();
  }

  // Rows, entry cards and file rows that are not buttons by nature are pressed with the keyboard the same way
  function pressWithKeyboard(ev) {
    const el = ev.target.closest('[data-open-task][tabindex="0"], .doc-entry[role="button"]');
    if (!el || ev.target !== el) return false;
    ev.preventDefault();
    el.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    return true;
  }

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      onEscape();
      return;
    }
    const t = ev.target;
    if (!(t instanceof Element)) return;
    if (ev.key === "Enter" || ev.key === " ") pressWithKeyboard(ev);
  });

  // ---------- what the views share ----------

  detail.keyOf = k;
  detail.taskOf = (taskId) => store.tasks.get(k(taskId));
  detail.transcriptOf = (taskId, dispatch) => store.transcripts.get(k(`${taskId}#${dispatch}`));
  detail.logOf = (taskId) => store.logs.get(k(`${taskId}#log`));
  detail.skeleton = skeleton;
  detail.matchTasksByRef = matchTasksByRef;
  detail.nodeData = nodeData;
  detail.clearView = clearView;
  detail.showTask = showTask;
  detail.closeInspector = closeInspector;
  detail.openInspectorForTasks = openInspectorForTasks;
  detail.openView = openView;
  detail.closeView = closeView;

  // Once the page is on screen: back to the top on another task or view
  G.afterDraw(() => backToTop(route.current));
})(window.Grove);
