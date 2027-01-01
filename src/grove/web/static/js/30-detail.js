/* Grove dashboard: the open pages.
   Which node, task or view of a run the page has open (the node page, the task page and the reading views all
   follow the address), what has been read about them and when that is read again, and how a page opens and how
   「← 返回」 closes it: it is the browser's Back. */
(function (G) {
  "use strict";
  const { route, store, api, icon, TASK_TERMINAL } = G;
  const detail = (G.detail = G.detail || {});

  // Every reading is kept under the run it belongs to, so one run's page never shows another run's readings
  const k = (id) => `${store.runKey}|${id}`;

  // ---------- the tasks a canvas item, a node or an address names ----------

  const allTasks = () => (store.run && store.run.all_tasks) || [];

  function matchTasksByRef(refObj) {
    if (!refObj || typeof refObj !== "object") return [];
    return allTasks().filter((t) => {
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

  // A node of the run as ``/api/run`` lists its nodes: what it did, what it measured, what it is doing
  function nodeData(id) {
    return id ? ((store.run && store.run.nodes) || []).find((n) => n.id === id) || null : null;
  }

  function taskChronoKey(t) {
    const ts = Number(t.created_at || t.started_at || 0);
    const m = /(\d+)/.exec(String(t.task_id || ""));
    return [Number.isFinite(ts) ? ts : 0, m ? Number(m[1]) : 0, String(t.task_id || "")];
  }

  const byTime = (a, b) => {
    const ka = taskChronoKey(a);
    const kb = taskChronoKey(b);
    return ka[0] - kb[0] || ka[1] - kb[1] || (ka[2] < kb[2] ? -1 : ka[2] > kb[2] ? 1 : 0);
  };

  // The tasks of a node, oldest first
  function tasksOfNode(node) {
    if (!node) return [];
    const ids = new Set(node.task_ids || []);
    return allTasks()
      .filter((t) => ids.has(t.task_id))
      .sort(byTime);
  }

  // The task whose numbers are a node's evaluation: of its script tasks that finished and reported numbers, the
  // last one.
  function evaluationOf(node) {
    const done = tasksOfNode(node).filter((t) => t.kind === "script" && t.status === "done" && (t.result || []).length);
    return done.length ? done[done.length - 1] : null;
  }

  // Every task of a node that can print a job log with metric curves (a script task or an agent task watching a job)
  function curveTasksOf(node) {
    return tasksOfNode(node).filter((t) => t.kind === "script" || Boolean(t.has_job_log));
  }

  // Which task's curves the node page displays: the chosen stage if requested, else a live running job, else the
  // node's evaluation or latest finished job
  function activeCurveTaskOf(node, stageId) {
    const candidates = curveTasksOf(node);
    if (!candidates.length) return null;
    if (stageId) {
      const chosen = candidates.find((t) => t.task_id === stageId);
      if (chosen) return chosen;
    }
    const live = candidates.filter((t) => t.status === "running");
    if (live.length) return live[live.length - 1];
    const evalTask = evaluationOf(node);
    if (evalTask) return evalTask;
    const finished = candidates.filter((t) => t.status === "done");
    return finished.length ? finished[finished.length - 1] : candidates[candidates.length - 1];
  }

  // The task a group of tasks opens on: what is under way or broken, else the latest agent task (its order, its
  // files and its diff are what a person comes for)
  function chooseTask(tasks, preferredStatus) {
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
    let tr = null;
    try {
      tr = await api.transcript(taskId, dispatch);
    } catch (err) {
      // The server answered that there is no such conversation: said so on the page, not waited for. A read
      // that failed on the way is left to the next reading (the page says the connection is out)
      if (!(err && err.status && err.status < 500)) throw err;
      if (store.loadSeq !== seq) return null;
      store.transcripts.set(key, { found: false, messages: [], missing: true });
      return null;
    }
    if (store.loadSeq !== seq) return null;
    store.transcripts.set(key, tr || { found: false, messages: [] });
    return tr;
  }

  // Which dispatch of a task is read: the one the address names, else the latest one the task has. (An
  // address without one used to ask for 「第 null 次执行」, which the server refuses: the pane stayed a
  // skeleton.)
  detail.dispatchRead = (r, d) => {
    const named = r.get("dispatch");
    if (named) return Number(named);
    const list = (d && d.dispatches) || [];
    return list.length ? Number(list[list.length - 1].dispatch) || 1 : 1;
  };
  async function ensureLog(taskId, seq) {
    const key = k(`${taskId}#log`);
    if (store.logs.has(key)) return store.logs.get(key);
    const log = await api.log(taskId);
    if (store.loadSeq !== seq) return null;
    store.logs.set(key, log || { log: "", total_lines: 0, start_line: 1 });
    return log;
  }
  async function ensureDoc(docId, seq) {
    if (store.docs.has(k(docId))) return store.docs.get(k(docId));
    const doc = await api.runDoc(docId);
    if (store.loadSeq !== seq) return null;
    if (doc) store.docs.set(k(docId), doc);
    return doc;
  }
  async function ensureNodePanels(nodeId, seq, refresh = false) {
    const key = k(nodeId);
    if (!refresh && store.nodePanels.has(key)) return store.nodePanels.get(key);
    let data = null;
    try {
      data = await api.nodePanels(nodeId);
    } catch {
      return null;
    }
    if (store.loadSeq !== seq) return null;
    store.nodePanels.set(key, data || { node_id: nodeId, found: false, panels: [], issues: [] });
    return data;
  }
  async function ensurePreview(taskId, relPath, seq) {
    const key = k(`${taskId}|${relPath}`);
    if (store.previews.has(key)) return store.previews.get(key);
    let data = null;
    try {
      data = await api.taskPreview(taskId, relPath);
    } catch {
      data = null;
    }
    if (store.loadSeq !== seq) return null;
    store.previews.set(key, data || { kind: "missing", path: relPath });
    return data;
  }

  const VIEWS = ["order", "transcript", "log", "diff"];

  // A reading view (a work order, a conversation, the log, the diff) covers the page of the task it belongs to
  detail.covered = () => route.current.view === "task" && VIEWS.includes(route.current.get("view"));

  // The task whose detail the page reads: the task of a task's page, or the active curve stage of a node's page
  function taskRead(r) {
    if (r.view === "task") return r.taskId;
    if (r.view === "node") return (activeCurveTaskOf(nodeData(r.nodeId), r.get("stage")) || {}).task_id || null;
    return null;
  }

  // Which document the goal view shows: the one the address names, else what the run is for, else the first
  function docShown(r) {
    const docs = (store.run && store.run.docs) || [];
    return docs.find((d) => d.id === r.get("doc")) || docs[0] || null;
  }

  // How many readings the page holds. Compared before and after a load, it says whether anything was read.
  const readings = () =>
    store.tasks.size +
    store.transcripts.size +
    store.logs.size +
    store.docs.size +
    store.nodePanels.size +
    store.previews.size +
    detail.filesRead();

  // Reads what the open page reads besides the run. Whether anything was read, for the page to be drawn then.
  // A node's page is drawn from the run's data the page already has; the curves of its evaluation are read
  // after that first drawing (``readAfterPaint``): opening a node's page waits on nothing from the server.
  detail.load = async function load(seq) {
    const before = readings();
    const r = route.current;
    if (r.view === "goal") {
      const doc = docShown(r);
      if (doc) await ensureDoc(doc.id, seq);
    } else if (r.view === "node") {
      const curvesOf = taskRead(r);
      readAfterPaint(seq, curvesOf, r);
      return false;
    } else {
      const taskId = taskRead(r);
      if (taskId) await loadTask(taskId, r, seq);
    }
    return readings() > before;
  };

  // The curves of a node's evaluation, read once the page is on screen and drawn when they have come: the
  // page is not held as loading for them, and a page that was left meanwhile is not drawn
  function readAfterPaint(seq, taskId, r) {
    requestAnimationFrame(() =>
      setTimeout(async () => {
        if (store.loadSeq !== seq) return;
        const before = readings();
        const jobs = [];
        if (taskId) jobs.push(loadTask(taskId, r, seq));
        const nd = r.view === "node" && r.nodeId ? nodeData(r.nodeId) : null;
        if (nd) {
          if (nd.has_node_panels && api.nodePanels) jobs.push(ensureNodePanels(r.nodeId, seq));
          tasksOfNode(nd)
            .filter((t) => t.kind === "script" && t.status === "done" && t.task_id !== taskId)
            .slice(0, 8)
            .forEach((t) => jobs.push(ensureTask(t.task_id, seq)));
        }
        await Promise.all(jobs);
        if (store.loadSeq === seq && readings() > before) G.redraw();
      }, 0),
    );
  }

  // What the page of a task reads: its detail, and what the view open over it shows
  async function loadTask(taskId, r, seq) {
    const d = await ensureTask(taskId, seq);
    if (!d || r.view !== "task") return;
    const view = r.get("view");
    if (view === "transcript") await ensureTranscript(taskId, detail.dispatchRead(r, d), seq);
    else if (view === "log") await ensureLog(taskId, seq);
    else if (view === "diff" && r.get("diff") && (r.get("file") === "1" || r.get("full") === "1"))
      await detail.loadFullFile(taskId, r.get("diff"), seq, r.get("file") === "1" ? "deliverable" : null);
  }

  // Reads a source again and keeps what it says. Whether that is new: an answer the server did not change is
  // the object the page already has (``getJSON`` hands back its cache on ``304``).
  async function refreshEntry(map, key, read) {
    const fresh = await read();
    if (!fresh || fresh === map.get(key)) return false;
    map.set(key, fresh);
    return true;
  }

  // How the run's data described a task the last time its detail was read, by task
  const lastRowSig = new Map();

  // The task's detail reads its source again while the task has not finished, and once more when its row in
  // the run's data changed. Returns whether what it shows changed.
  async function refreshTask(taskId) {
    const row = allTasks().find((t) => t.task_id === taskId);
    if (!row) return false;
    const rowSig = JSON.stringify(row);
    // A task that has not finished keeps changing; one that has ends changes when its row does
    const unread = !store.tasks.has(k(taskId)) || rowSig !== lastRowSig.get(k(taskId));
    if (!(unread || !TASK_TERMINAL.has(row.status))) return false;
    const changed = await refreshEntry(store.tasks, k(taskId), () => api.task(taskId));
    lastRowSig.set(k(taskId), rowSig);
    return changed;
  }

  // The conversation or the log a reading view shows reads its source again
  async function refreshView(taskId, r) {
    if (r.get("view") === "transcript") {
      const dispatch = detail.dispatchRead(r, detail.taskOf(taskId));
      return refreshEntry(store.transcripts, k(`${taskId}#${dispatch}`), () => api.transcript(taskId, dispatch));
    }
    if (r.get("view") === "log") return refreshEntry(store.logs, k(`${taskId}#log`), () => api.log(taskId));
    return false;
  }

  detail.refresh = async function refresh() {
    const r = route.current;
    const taskId = taskRead(r);
    const seq = store.loadSeq;
    if (r.view === "node" && nodeData(r.nodeId)?.has_node_panels && api.nodePanels) {
      const previous = store.nodePanels.get(k(r.nodeId));
      const [fresh, taskChanged] = await Promise.all([
        ensureNodePanels(r.nodeId, seq, true),
        taskId ? refreshTask(taskId) : false,
      ]);
      return store.loadSeq === seq && (taskChanged || Boolean(fresh && fresh !== previous));
    }
    if (!taskId) return false;
    const changed = await refreshTask(taskId);
    if (r.view !== "task") return changed;
    return (await refreshView(taskId, r)) || changed;
  };

  // ---------- opening and closing: 「← 返回」 is the browser's Back ----------

  // The project of the page the person is on, for the address of a page opened from it
  const projectOf = (r) => r.project || (store.run && store.run.project_id) || null;

  // The address of a node's page and of a task's page, opened from the page the person is on; ``nodeId`` of a
  // task's page is the node whose page it is opened from, which the address keeps
  detail.nodeHref = (nodeId) => {
    const r = route.current;
    return route.build({ view: "node", runId: r.runId, nodeId }, { params: { project: projectOf(r) } });
  };
  detail.taskHref = (taskId, nodeId) => {
    const r = route.current;
    return route.build(
      { view: "task", runId: r.runId, taskId },
      { params: { project: projectOf(r), node: nodeId || null } },
    );
  };

  // A node's page
  function openNode(nodeId) {
    const r = route.current;
    if (!G.isRunPage(r)) return;
    if (r.view === "run" && r.get("inspect")) {
      history.replaceState(history.state, "", route.with({ inspect: null }));
    }
    route.go(detail.nodeHref(nodeId));
  }

  // A task's page
  function openTask(taskId, nodeId) {
    const r = route.current;
    if (G.isRunPage(r)) route.go(detail.taskHref(taskId, nodeId));
  }

  // Where a page opened by its address goes back to: a node's or a task's page to the procedure, the goal to
  // the overview
  function homeOfPage(r) {
    const tab = r.view === "goal" ? "overview" : "process";
    return route.build({ runId: r.runId, tab }, { params: { project: projectOf(r) } });
  }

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

  // A reading view over the task's page: opened, it adds an entry to the history; while one is open, choosing
  // another view replaces it, so that one Back closes them all
  function openView(change) {
    route.go(route.with(change), { replace: detail.covered() });
  }

  // 「← 返回」: on a node's page, a task's page or the goal, and on a reading view over a task's page
  function back() {
    const r = route.current;
    if (!G.isRunPage(r) || r.view === "run") return;
    // Arrived at from another page of this app: the entry before it is that page, as it was left
    if (route.cameFromApp()) {
      history.back();
      return;
    }
    // Opened by its address: a reading view gives way to the task's page under it, and a page goes to where
    // it is opened from. Either takes the entry's place: the browser's Back does not lead into it again.
    if (detail.covered()) route.go(route.with(clearView()), { replace: true });
    else route.go(homeOfPage(r), { replace: true });
  }

  // The button itself, the first thing on the bar of every page that has one
  detail.backButton = () =>
    `<button type="button" class="btn-back" data-back title="返回（Esc）" aria-label="返回">${icon("chevron-left", 16)}<span>返回</span></button>`;

  // ---------- after each drawing: where the page has to be scrolled ----------

  // What was drawn the time before, to tell what changed
  const last = { view: "" };

  // A reading view newly opened starts at the top of its pane; a file chosen in the diff's tree is brought into
  // view
  function backToTop(r) {
    const view = ["task", "view", "dispatch", "raw", "diff", "mode", "full", "all", "file"]
      .map((key) => (key === "task" ? r.taskId : r.get(key)))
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

  // Esc closes lightbox first, then drawer, then calls back()
  function onEscape() {
    if (G.drawer && G.drawer.isLightboxOpen && G.drawer.isLightboxOpen()) {
      G.drawer.closeLightbox();
      return;
    }
    if (route.current && route.current.view === "run" && route.current.get("inspect") && G.drawer) {
      G.drawer.close();
      return;
    }
    back();
  }

  // Rows, entry cards and file rows that are not buttons by nature are pressed with the keyboard the same way
  function pressWithKeyboard(ev) {
    const el = ev.target.closest(
      '[data-open-task][tabindex="0"], [data-open-node][tabindex="0"], .doc-entry[role="button"]',
    );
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
  detail.allTasks = allTasks;
  detail.taskOf = (taskId) => store.tasks.get(k(taskId));
  detail.transcriptOf = (taskId, dispatch) => store.transcripts.get(k(`${taskId}#${dispatch}`));
  detail.logOf = (taskId) => store.logs.get(k(`${taskId}#log`));
  detail.docOf = (docId) => store.docs.get(k(docId));
  detail.nodePanelsOf = (nodeId) => store.nodePanels.get(k(nodeId));
  detail.previewOf = (taskId, relPath) => store.previews.get(k(`${taskId}|${relPath}`));
  detail.ensureTask = ensureTask;
  detail.ensureTranscript = ensureTranscript;
  detail.ensureNodePanels = ensureNodePanels;
  detail.ensurePreview = ensurePreview;
  detail.docShown = docShown;
  detail.skeleton = skeleton;
  detail.matchTasksByRef = matchTasksByRef;
  detail.nodeData = nodeData;
  detail.tasksOfNode = tasksOfNode;
  detail.evaluationOf = evaluationOf;
  detail.curveTasksOf = curveTasksOf;
  detail.activeCurveTaskOf = activeCurveTaskOf;
  detail.chooseTask = chooseTask;
  detail.byTime = byTime;
  detail.clearView = clearView;
  detail.openNode = openNode;
  detail.openTask = openTask;
  detail.openView = openView;
  detail.back = back;

  // Internal SPA hash links inside Markdown panels navigate in-place (preserving project) instead of opening a new tab
  function openMarkdownHash(el, _t, ev) {
    const raw = el.getAttribute("href") || "";
    if (!raw.startsWith("#/")) return;
    const parsed = route.parse(raw);
    if (!parsed || parsed.view === "home") return;
    ev.preventDefault();
    const project = parsed.project || (route.current && projectOf(route.current));
    const params = {};
    parsed.params.forEach((v, key) => {
      params[key] = v;
    });
    if (project && !params.project) params.project = project;
    route.go(route.build(parsed, { params }));
  }

  G.onClick('.md a[href^="#/"]', openMarkdownHash);

  // Once the page is on screen: back to the top on another task or view
  G.afterDraw(() => backToTop(route.current));
})(window.Grove);
