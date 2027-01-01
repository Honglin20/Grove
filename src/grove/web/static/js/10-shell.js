/* Grove dashboard: the frame.
   The sidebar (projects and their runs), the top bar (where the page is, the run's status and its controls),
   the empty and broken states, and how an address is loaded and the page kept current: one read of what the
   address needs, then the quiet tick. */
(function (G) {
  "use strict";
  const { esc, route, store, net, api, icon, fmtRel, fmtDateTime, fmtDuration, TONE, TAB_LABEL, ARCHIVE } = G;

  G.views = G.views || {};
  G.detail = G.detail || {};

  // What the person chose for the page itself, kept between visits of the same browser
  function saved(name, fallback) {
    try {
      const v = localStorage.getItem(name);
      return v === null ? fallback : v;
    } catch {
      return fallback;
    }
  }
  function keep(name, value) {
    try {
      localStorage.setItem(name, value);
    } catch {
      /* no storage */
    }
  }

  const ui = {
    // "open", "closed", or "pinned": open and stays so even where the width would otherwise fold it
    sidebar: saved("grove-side", "open"),
    navQuery: "",
    // Legend layers switched off, as "<run>|<panel>|<layer>"; and the view on in each multi-view chart card,
    // as "<run>|<panel>" -> "<idx>". Both are the address's (``02-route.js``: the person's choices), read from
    // it again at every drawing — never kept apart from it, which is what lost them at a reload or a new tab
    legendOff: new Set(),
    panelViews: new Map(),
    autoRefresh: true,
  };
  G.ui = ui;

  const STATUS_RANK = { running: 0, attention: 1, stalled: 2, finished: 3, stopped: 4, failed: 5 };

  const runKeyOf = (run) => `${run.run_id}@${run.project_id || ""}`;
  const currentRunKey = () => {
    const r = route.current;
    return G.isRunPage(r) ? `${r.runId}@${r.project || ""}` : "";
  };

  // The address of a tab of a run. The person's choices on this run's page (which view of a card, how a table
  // is sorted, …) go along from the address of the page they are on when it is a tab of the same run: the
  // other tab is the same run seen another way, and coming back should find the choices where they were left
  function runHref(runId, tab, params) {
    const r = route.current;
    const project = params && params.project ? params.project : null;
    const sameRun = G.isRunPage(r) && r.runId === runId && (!r.project || !project || r.project === project);
    const carry = {};
    if (sameRun)
      G.CHOICE_PARAMS.forEach((name) => {
        const v = r.get(name);
        if (v !== null) carry[name] = v;
      });
    return route.build({ runId, tab }, { params: { ...carry, ...params } });
  }

  // ---------- once a second: what counts by itself ----------

  G.tockers.push((now) => {
    document.querySelectorAll("time[data-rel]").forEach((el) => {
      const s = fmtRel(Number(el.getAttribute("data-rel")), now);
      if (el.textContent !== s) el.textContent = s;
    });
    document.querySelectorAll("[data-elapsed]").forEach((el) => {
      const from = Number(el.getAttribute("data-elapsed"));
      const until = Number(el.getAttribute("data-until")) || now / 1000;
      const s = fmtDuration(until - from);
      if (el.textContent !== s) el.textContent = s;
    });
  });

  function relTime(ts, cls) {
    return `<time${cls ? ` class="${cls}"` : ""} data-rel="${Number(ts) || 0}" title="${esc(fmtDateTime(ts))}">${esc(fmtRel(ts))}</time>`;
  }

  // ---------- sidebar ----------

  // The sidebar leaves the page its room below 1100 px. The sidebar pinned open by hand stays open. (The same
  // width as the stylesheet's breakpoint.)
  const FOLD_ALWAYS = 1100;
  function sidebarFolds() {
    return window.innerWidth <= FOLD_ALWAYS;
  }

  function isCurrentRun(run) {
    const r = route.current;
    return G.isRunPage(r) && r.runId === run.run_id && (r.project || "") === (run.project_id || "");
  }

  function runNavItem(run) {
    const on = isCurrentRun(run);
    const when = fmtDateTime(run.created_at || run.updated_at).slice(5, 16);
    const label = `${run.project_name} · ${run.run_id}`;
    return (
      `<a class="nav-item run-item${on ? " on" : ""}" data-key="nav:run:${esc(runKeyOf(run))}" href="${esc(runHref(run.run_id, "overview", { project: run.project_id || null }))}" title="${esc(label)}"${on ? ' aria-current="page"' : ""}>` +
      `<i class="dot" data-tone="${TONE[run.status] || "neutral"}"></i>` +
      `<span class="nav-stack hide-col"><span class="grow" title="${esc(run.method_name || "")} · ${esc(when)}">${esc(run.method_name || "运行")} · ${esc(when)}</span>` +
      `<span class="meta" title="${esc(run.run_id)}">${esc(run.run_id)}</span></span></a>`
    );
  }

  function runMatches(run, query) {
    return (
      !query ||
      [run.project_name, run.project_dir, run.run_id, run.method_name, run.goal].some((v) =>
        String(v || "")
          .toLowerCase()
          .includes(query),
      )
    );
  }

  // A project with the runs of it that match the search; nothing for a project none of whose runs match
  function projectGroupHtml(group, query) {
    const first = group.run;
    const items = group.items.filter((run) => runMatches(run, query));
    if (query && items.length === 0) return "";
    // The project is shown in the state that asks for attention first among its runs
    const tone = items.reduce(
      (best, run) => (STATUS_RANK[run.status] < STATUS_RANK[best] ? run.status : best),
      items[0].status,
    );
    const home = route.build({ view: "home" }, { params: { project: first.project_id || null } });
    return `<div class="nav-grp-wrap" data-key="proj:${esc(first.project_id || first.project_dir)}">
      <a class="nav-proj hide-col" href="${esc(home)}" title="${esc(first.project_dir || first.project_name)}"><i class="dot" data-tone="${TONE[tone] || "neutral"}"></i><span class="grow">${esc(first.project_name)}</span><span class="count">${group.items.length}</span></a>${items.map(runNavItem).join("")}</div>`;
  }

  // Runs come active first, then newest first: a project stands where its first run does
  function projectGroups(runs) {
    const groups = new Map();
    runs.forEach((run) => {
      const key = run.project_id || run.project_dir;
      if (!groups.has(key)) groups.set(key, { run, items: [] });
      groups.get(key).items.push(run);
    });
    return [...groups.values()];
  }

  // Whether the sidebar is drawn as a narrow rail: closed by the person, or not pinned open where the width folds it
  function sidebarFolded() {
    return ui.sidebar === "closed" || (ui.sidebar !== "pinned" && sidebarFolds());
  }

  function sidebarHTML() {
    const r = route.current;
    const folded = sidebarFolded();
    const runs = store.runs;
    const query = ui.navQuery.trim().toLowerCase();
    const homeOn = r.view === "home" ? " on" : "";
    const groupsHtml = projectGroups(runs)
      .map((group) => projectGroupHtml(group, query))
      .join("");
    const toggleText = folded ? "展开侧栏" : "收起侧栏";
    return `<aside class="side${folded ? " is-folded" : ""}" data-key="side" aria-label="项目与运行">
      <div class="brand">
        <span class="mark" aria-hidden="true">G</span>
        <span class="brand-name hide-col">Grove</span>
        <button type="button" class="btn-ic" data-toggle-side title="${toggleText}" aria-label="${toggleText}" aria-expanded="${folded ? "false" : "true"}">${icon("sidebar", 18)}</button>
      </div>
      ${ARCHIVE ? "" : `<label class="side-search hide-col">${icon("search", 15)}<input type="search" data-nav-search placeholder="搜索项目或运行" value="${esc(ui.navQuery)}" aria-label="搜索项目或运行"></label>`}
      <nav class="side-scroll">
        ${ARCHIVE ? "" : `<a class="nav-item${homeOn}" href="#/home" data-nav-home${homeOn ? ' aria-current="page"' : ""}>${icon("home", 16)}<span class="grow hide-col">所有项目</span><span class="count hide-col" title="共 ${runs.length} 次运行">${runs.length}</span></a>`}
        ${groupsHtml || `<div class="side-empty hide-col">${runs.length ? "没有匹配的项目或运行" : "还没有运行"}</div>`}
      </nav>
      ${ARCHIVE ? '<div class="side-foot hide-col">离线归档</div>' : ""}
    </aside>`;
  }

  // ---------- top bar ----------

  function sentenceDetail(sentence, label) {
    const s = String(sentence || "").trim();
    return s.startsWith(label) ? s.slice(label.length).trim() : s;
  }

  function themeButton() {
    const to = G.theme() === "dark" ? "浅色" : "深色";
    const said = `切换到${to}主题`;
    return `<button type="button" class="btn-ic" data-toggle-theme title="${said}" aria-label="${said}">${icon(to === "深色" ? "moon" : "sun", 16)}</button>`;
  }

  // While the daemon answers, the top bar says nothing about the connection: only a break is news
  function offlineNotice() {
    return net.online
      ? ""
      : `<span class="net is-off" data-net="offline" role="status" title="${esc(net.error || "连接断开")}">${icon("alert", 14)}连接断开，正在重试</span>`;
  }

  function controlsHTML(run) {
    if (ARCHIVE) {
      return `<span class="chip" data-tone="neutral"><i class="dot"></i>离线归档</span><span class="top-time">生成于 ${esc(fmtDateTime(ARCHIVE.generated_at))}</span>${themeButton()}`;
    }
    return `${offlineNotice()}
      <button type="button" class="switch" role="switch" aria-checked="${ui.autoRefresh}" data-toggle-refresh title="每 4 秒读取一次最新状态"><span class="sw" aria-hidden="true"></span>自动刷新</button>
      ${run && G.archive ? G.archive.control(run) : ""}
      ${themeButton()}`;
  }

  // Where the page is: the project (a link to its runs), then the run, with its number to copy, and the method
  function runCrumb(run, home) {
    return `<span class="crumb"><a class="crumb-link" href="${esc(home)}" title="${esc(run.project_dir || "")}">${esc(run.project_name)}</a><span class="sep" aria-hidden="true">›</span><b class="mono">${esc(run.run_id)}</b><button type="button" class="btn-ic btn-copy" data-copy="${esc(run.run_id)}" title="复制运行编号" aria-label="复制运行编号">${icon("copy", 14)}</button></span>
        <span class="method-badge" title="方法">${esc(run.method_name || "")}</span>`;
  }

  function docPill(run, doc) {
    const href = route.build(
      { view: "goal", runId: run.run_id },
      { params: { project: run.project_id || null, doc: doc.id } },
    );
    return `<a class="doc-pill mono" href="${esc(href)}" data-open-doc="${esc(doc.id)}" title="${esc(doc.label || doc.name)}：${esc(doc.name)}">${esc(doc.name)}</a>`;
  }

  // What the run is for, in one sentence (the whole of it, and what the run was started from, in the goal view),
  // with direct document pills, how long the run has taken and the controls
  function runGoal(run) {
    const goal = run.goal || "";
    const docs = run.docs || [];
    const fileDocs = docs.filter((d) => d && d.id !== "goal");
    const toGoal = route.build({ view: "goal", runId: run.run_id }, { params: { project: run.project_id || null } });
    const entry =
      goal || docs.length
        ? `<a class="btn-ctl" href="${esc(toGoal)}" data-open-goal title="目标的全文，和这次运行据以开始的研究说明、规格、评测脚本、配置">${icon("file", 14)}目标与输入</a>`
        : "";
    const pills = fileDocs.length
      ? `<span class="doc-pills" aria-label="输入文档直链">${fileDocs.map((d) => docPill(run, d)).join("")}</span>`
      : "";
    return `<div class="top-row top-goal">
        ${goal ? `<span class="goal-text" title="${esc(goal)}">${esc(run.goal_short || goal)}</span>` : ""}
        ${entry}
        ${pills}
        ${runClock(run)}
        ${controlsHTML(run)}
      </div>`;
  }

  // Why a run is interrupted: the engine that advanced it is gone, and when the run last changed (said
  // relative to now, the clock time where ``exact`` asks for it)
  function engineGoneDetail(run, exact) {
    const at = G.lastChange(run);
    return `推进它的引擎进程已不在（最后活动 ${exact ? G.fmtDateTimeSeconds(at) : fmtRel(at)}）`;
  }

  // The run's status, and what the status sentence says about it
  function runStatusChip(run, label) {
    const gone = G.engineGone(run);
    const detail = gone
      ? engineGoneDetail(run, false)
      : sentenceDetail(run.status_sentence, `${label}：`) || run.headline || "";
    const said = gone ? `${label}：${engineGoneDetail(run, true)}` : run.status_sentence || label;
    return `<span class="chip top-status" data-tone="${gone ? "bad" : TONE[run.status] || "neutral"}" title="${esc(said)}"><i class="dot"></i><span class="chip-txt">${esc(label)}</span>${detail ? `<span class="chip-detail">${esc(detail)}</span>` : ""}</span>`;
  }

  // How long the run has taken (counting while it runs), and when it last changed. A run whose engine is
  // gone does not count: its time stands where it last changed
  function runClock(run) {
    const live = !G.TERMINAL_STATUSES.has(run.status);
    const gone = G.engineGone(run);
    const changedAt = G.lastChange(run);
    const said = gone
      ? `从开始到最后活动：${esc(G.fmtDateTimeSeconds(changedAt))}`
      : `${live ? "从开始到现在" : "从开始到结束"}：${esc(fmtDateTime(run.finished_at || run.created_at))}`;
    const counting = live && !gone && run.created_at ? ` data-elapsed="${Number(run.created_at)}"` : "";
    const until = gone ? changedAt || Date.now() / 1000 : run.finished_at || Date.now() / 1000;
    const took = fmtDuration(until - (run.created_at || 0));
    return `<span class="top-time" title="${said}">${icon("clock", 14)}<span${counting}>${esc(took)}</span></span>
        <span class="top-time" title="最后一次变化：${esc(fmtDateTime(changedAt))}">更新于 ${relTime(changedAt)}</span>`;
  }

  // A run that is not over and whose engine is gone: said across the top of its pages, with how it goes on
  function engineGoneBanner(run) {
    return `<div class="banner banner-bad" data-key="engine-gone" role="alert">${icon("alert", 16)}<div class="banner-body"><b>运行已中断</b><span>${esc(engineGoneDetail(run, false))}。引擎回来之前这次运行不会往前走：回到推进它的会话，或在项目目录运行 <code>grove start ${esc(run.run_id)}</code> 接着推进。</span></div></div>`;
  }

  function topHTML(run) {
    const crumb = route.current.view === "compare" ? "运行对比" : "所有项目";
    if (!run) {
      return `<header class="top" data-key="top"><div class="top-row"><div class="top-left"><span class="crumb"><b>${crumb}</b></span></div><div class="top-right">${controlsHTML(null)}</div></div></header>`;
    }
    const r = route.current;
    const home = route.build({ view: "home" }, { params: { project: run.project_id || r.project || null } });
    const label = G.statusName(run);
    return `<header class="top" data-key="top">
      <div class="top-row">
        <div class="top-left">
          ${runCrumb(run, home)}
        </div>
        <div class="top-right">
          ${runStatusChip(run, label)}
        </div>
      </div>
      ${runGoal(run)}
      ${G.engineGone(run) ? engineGoneBanner(run) : ""}
    </header>`;
  }

  // The trend of a run: a small line through its points, drawn from the data itself
  function sparkline(spark) {
    const pts = (spark && spark.points) || [];
    if (pts.length < 2) return "";
    const w = 132;
    const h = 30;
    const pad = 3;
    const xs = pts.map((p) => p[0]);
    const ys = pts.map((p) => p[1]);
    const min = Math.min(...ys);
    const max = Math.max(...ys);
    const span = xs[xs.length - 1] - xs[0] || 1;
    const sx = (x) => pad + ((x - xs[0]) / span) * (w - 2 * pad);
    const sy = (y) => (max === min ? h / 2 : pad + (1 - (y - min) / (max - min)) * (h - 2 * pad));
    const line = pts.map((p, i) => `${i ? "L" : "M"}${sx(p[0]).toFixed(1)},${sy(p[1]).toFixed(1)}`).join("");
    const area = `${line}L${(w - pad).toFixed(1)},${h - pad}L${pad},${h - pad}Z`;
    const last = pts[pts.length - 1];
    const name = spark.label || "最优值";
    return (
      `<svg class="spark" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(name)}从 ${esc(G.fmtScore(ys[0]))} 到 ${esc(G.fmtScore(last[1]))}">` +
      `<path class="spark-area" d="${area}"/><path class="spark-line" d="${line}"/>` +
      `<circle class="spark-end" cx="${sx(last[0]).toFixed(1)}" cy="${sy(last[1]).toFixed(1)}" r="3"/></svg>`
    );
  }

  // ---------- states ----------

  function stateHTML(kind, title, body, action, actionAttr) {
    return `<div class="state state-${kind}" role="${kind === "error" ? "alert" : "status"}">${icon(kind === "error" ? "alert" : "inbox", 40)}<h2>${esc(title)}</h2><p>${esc(body)}</p><div class="state-actions"><button type="button" class="btn" ${actionAttr}>${icon("refresh", 15)}${esc(action)}</button></div></div>`;
  }

  function skeletonHTML(rows) {
    let out = "";
    for (let i = 0; i < rows; i++)
      out += `<div class="sk-row"><span class="sk" style="width:18%"></span><span class="sk" style="width:26%"></span><span class="sk sk-pill"></span><span class="sk" style="width:12%"></span><span class="sk" style="width:10%"></span><span class="sk" style="width:12%"></span></div>`;
    return `<div class="container wide"><div class="sk-wrap" aria-busy="true" aria-label="正在读取">${out}</div></div>`;
  }

  function netBanner() {
    return `<div class="banner banner-bad is-net" role="alert">${icon("alert", 16)}<div class="banner-body"><b>连不上 Grove 服务</b><span>页面显示的是断开之前的内容，连接恢复后会自动更新。</span></div><button type="button" class="btn" data-retry>${icon("refresh", 15)}立即重试</button></div>`;
  }

  // ---------- the page ----------

  function pageHTML() {
    const r = route.current;
    if (r.view === "home") return sidebarHTML() + G.views.homeColumn();
    if (r.view === "compare") return sidebarHTML() + G.views.compareColumn();
    return sidebarHTML() + G.views.runColumn();
  }

  function setTitle() {
    const r = route.current;
    if (ARCHIVE) return;
    if (r.view === "compare") document.title = "Grove · 运行对比";
    else if (r.view === "home") document.title = "Grove · 所有项目";
    else {
      const run = store.run;
      const page = { node: "节点", task: "任务", goal: "目标与输入" }[r.view] || TAB_LABEL[r.tab] || "";
      document.title = run ? `Grove · ${run.project_name} · ${run.run_id} · ${page}` : "Grove";
    }
  }

  let loadSeq = 0;

  function applyList(data) {
    store.projects = data.projects || [];
    store.runs = data.runs || [];
    store.loaded = true;
  }

  // A run stays while the person moves between its pages. When the address names another one it is put out of
  // the way at once, so that nothing of it is drawn under the other's address while that is read.
  function forgetOtherRun(r) {
    const key = `${r.runId}@${r.project || ""}`;
    if (store.runKey === key) return;
    store.run = null;
    store.runKey = key;
  }

  // The run the page is on, then whatever of it is open. A run id can exist in two projects: where the address
  // did not say which one, it is written in.
  async function loadRun(r, seq) {
    forgetOtherRun(r);
    G.measureLayout();
    if (!store.run) {
      const run = await api.run();
      if (seq !== loadSeq) return false;
      store.run = run;
      store.runKey = `${r.runId}@${r.project || ""}`;
      if (!ARCHIVE && !r.project && run.project_id) {
        history.replaceState(
          history.state,
          "",
          route.build(r, { params: { ...G.currentParams(), project: run.project_id } }),
        );
        route.current = route.parse();
        store.runKey = `${r.runId}@${run.project_id}`;
      }
    }
    // The page is drawn as soon as the run is at hand (a node's page needs nothing else for what it says);
    // what the open page reads besides the run — a task's detail, a conversation, a log, a document — comes
    // after. Whether any of that was read, to draw it when it has come
    if (seq === loadSeq) G.redraw();
    return seq === loadSeq ? G.detail.load(seq) : false;
  }

  // What belongs to the address before is put out of the way before a line is drawn for this one: the run of
  // another address, the comparison, an error; and the number of this loading, which every late answer is
  // held against. ``renderRoute`` calls it, draws the page as it stands (its placeholders, at the width the
  // column really has), and only then asks for the data — so the drawings are asked for once, at that width.
  function prepareRoute() {
    const r = route.current;
    const seq = ++loadSeq;
    store.loadSeq = seq;
    store.error = null;
    if (r.view === "compare") store.compare = null;
    else if (G.isRunPage(r)) forgetOtherRun(r);
    return seq;
  }

  // What the address needs, in the order it needs it. The page is drawn for this address meanwhile
  // (``renderRoute``), and again at the end only if something was read that the page on screen does not show
  // yet. ``seq`` is the number ``prepareRoute`` gave for this address; without one it is prepared here
  async function loadRoute(seq) {
    const r = route.current;
    seq = seq || prepareRoute();
    let more = false;
    try {
      if (r.view === "compare") {
        const specs = String(r.get("runs") || "")
          .split(",")
          .filter(Boolean);
        store.compare = specs.length ? await api.compare(specs) : { runs: [] };
        more = true;
      } else {
        if (!store.loaded) {
          applyList(await api.projects());
          // a run's page is drawn when its run has come (``loadRun``), the list with it
          more = !G.isRunPage(r);
        }
        if (G.isRunPage(r)) more = (await loadRun(r, seq)) || more;
      }
    } catch (err) {
      if (seq !== loadSeq) return;
      store.error = err;
      more = true;
    }
    if (seq !== loadSeq) return;
    G.measureLayout();
    setTitle();
    if (more) G.redraw();
  }

  // What a tick does: read the list and, on a page of a run, the run and whatever detail is open; draw only if
  // something changed. Returns whether anything on the page has to be drawn again.
  //
  // A tick that was on its way when the person moved to another address is dropped at its next step: its
  // answer is about the page it began on. Written anyway, a run's slow answer put the run of the page before
  // on the page after, under the after's address, until the next tick put it right — the page 「bounced」.
  async function pollTick() {
    const seq = loadSeq;
    const r = route.current;
    const list = await api.projects();
    if (seq !== loadSeq) return false;
    const listChanged = list.runs !== store.runs || list.projects !== store.projects;
    applyList(list);
    let changed = listChanged;
    if (G.isRunPage(r)) {
      const haveCanvas = (store.run && store.run.process_canvas && store.run.process_canvas.canvas_sig) || "";
      const run = await api.run({ haveCanvas });
      if (seq !== loadSeq) return false;
      if (run !== store.run) {
        store.run = run;
        changed = true;
      }
      if ((await G.detail.refresh()) && seq === loadSeq) changed = true;
      if (seq !== loadSeq) return false;
    }
    if (changed) {
      setTitle();
      G.redraw();
    }
    return changed;
  }

  // ---------- the frame's own events ----------

  // The button does what it says on it: a folded sidebar opens (pinned open where the width would fold it
  // again), an open one closes
  function toggleSidebar() {
    ui.sidebar = sidebarFolded() ? (sidebarFolds() ? "pinned" : "open") : "closed";
    keep("grove-side", ui.sidebar);
    G.redraw();
  }

  function toggleTheme() {
    G.setTheme(G.theme() === "dark" ? "light" : "dark");
    G.redraw();
  }

  function toggleRefresh() {
    ui.autoRefresh = !ui.autoRefresh;
    G.redraw();
    if (ui.autoRefresh) G.poll.kick();
  }

  async function loadAgain() {
    net.online = true;
    G.redraw();
    await loadRoute();
  }

  async function copyRunId(el) {
    const ok = await G.copyText(el.getAttribute("data-copy") || "");
    toast(ok ? "已复制" : "没有复制成功");
  }

  function toast(message) {
    let el = document.getElementById("toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "toast";
      el.className = "toast";
      el.setAttribute("role", "status");
      document.body.appendChild(el);
    }
    el.textContent = message;
    el.hidden = false;
    clearTimeout(toast.timer);
    toast.timer = setTimeout(() => {
      el.hidden = true;
    }, 1800);
  }
  G.toast = toast;

  function downloadCsv(name, rows) {
    const cell = (v) => `"${String(v === null || v === undefined ? "" : v).replace(/"/g, '""')}"`;
    const text = rows.map((r) => r.map(cell).join(",")).join("\r\n");
    const blob = new Blob([`\ufeff${text}`], { type: "text/csv;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(a.href);
      a.remove();
    }, 1000);
  }

  for (const [selector, action] of [
    ["[data-toggle-side]", toggleSidebar],
    ["[data-toggle-theme]", toggleTheme],
    ["[data-toggle-refresh]", toggleRefresh],
    ["[data-retry], [data-reload]", loadAgain],
    ["[data-copy]", copyRunId],
    ["[data-go-home], [data-nav-home]", () => route.go("#/home")],
  ]) {
    G.onClick(selector, action);
  }

  // What the person types into the sidebar's search box filters the sidebar as they type
  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement)) return;
    if (t.hasAttribute("data-nav-search")) {
      ui.navQuery = t.value;
      G.redraw();
    }
  });

  window.addEventListener("hashchange", () => {
    G.renderRoute();
  });

  G.on("net", () => G.redraw());

  // The widths a drawing is laid out for follow the window
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (!G.isRunPage(route.current) || ARCHIVE || !store.run) {
        G.redraw();
        return;
      }
      G.measureLayout();
      // The drawings were laid out for another width: ask for them again at this one
      if (G.layout.used !== `${G.layout.full}x${G.layout.half}`) G.renderRoute();
      else G.redraw();
    }, 180);
  });

  G.setDrawPage(pageHTML);
  G.setLoadRoute(loadRoute);
  G.setPrepareRoute(prepareRoute);
  G.poll.tick = pollTick;

  G.shell = {
    ui,
    runHref,
    runKeyOf,
    currentRunKey,
    netBanner,
    stateHTML,
    skeletonHTML,
    relTime,
    downloadCsv,
    sparkline,
    sentenceDetail,
    topHTML,
  };
})(window.Grove);
