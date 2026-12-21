/* Grove dashboard: the frame.
   The sidebar (projects and their runs), the top bar (where the page is, the run's status and its controls),
   the empty and broken states, and how an address is loaded and the page kept current: one read of what the
   address needs, then the quiet tick. */
(function (G) {
  "use strict";
  const {
    esc,
    route,
    store,
    net,
    api,
    icon,
    fmtRel,
    fmtDateTime,
    fmtDuration,
    STATUS_LABEL,
    TONE,
    TAB_LABEL,
    ARCHIVE,
  } = G;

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
    // "open", "closed", or "pinned": open and stays so even where the inspector would otherwise fold it
    sidebar: saved("grove-side", "open"),
    navQuery: "",
    inspWidth: Math.min(720, Math.max(320, Number(saved("grove-insp-width", "460")) || 460)),
    // Legend layers switched off, as "<run>|<panel>|<layer>": they last for the tab's session
    legendOff: new Set(),
    autoRefresh: true,
  };
  try {
    (sessionStorage.getItem("grove-layers") || "")
      .split("\n")
      .filter(Boolean)
      .forEach((k) => ui.legendOff.add(k));
  } catch {
    /* no storage */
  }
  G.ui = ui;

  const STATUS_RANK = { running: 0, attention: 1, stalled: 2, finished: 3, stopped: 4, failed: 5 };

  const runKeyOf = (run) => `${run.run_id}@${run.project_id || ""}`;
  const currentRunKey = () => {
    const r = route.current;
    return r.view === "run" ? `${r.runId}@${r.project || ""}` : "";
  };

  // The address of a tab of a run
  function runHref(runId, tab, params) {
    return route.build({ runId, tab }, { params });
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

  // The sidebar leaves the page its room: while the inspector is open below 1440, and below 1100 always. The
  // sidebar pinned open by hand stays open. (The same widths as the stylesheet's breakpoints.)
  const FOLD_BESIDE_INSPECTOR = 1440;
  const FOLD_ALWAYS = 1100;
  function sidebarFolds() {
    const inspOpen = G.detail.isOpen ? G.detail.isOpen() : false;
    return window.innerWidth <= (inspOpen ? FOLD_BESIDE_INSPECTOR : FOLD_ALWAYS);
  }

  function isCurrentRun(run) {
    const r = route.current;
    return r.view === "run" && r.runId === run.run_id && (r.project || "") === (run.project_id || "");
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
    const archive = run
      ? `<a class="btn-ctl" href="${esc(api.archiveUrl(run.run_id, route.current.project))}" download data-archive-link title="把这次运行存成一个可以离线打开的网页">${icon("download", 15)}下载归档</a>`
      : "";
    return `${offlineNotice()}
      <button type="button" class="switch" role="switch" aria-checked="${ui.autoRefresh}" data-toggle-refresh title="每 4 秒读取一次最新状态"><span class="sw" aria-hidden="true"></span>自动刷新</button>
      ${archive}
      ${themeButton()}`;
  }

  // Where the page is: the project (a link to its runs), then the run, with its number to copy
  function runCrumb(run, home) {
    return `<span class="crumb"><a class="crumb-link" href="${esc(home)}" title="${esc(run.project_dir || "")}">${esc(run.project_name)}</a><span class="sep" aria-hidden="true">›</span><b class="mono">${esc(run.run_id)}</b><button type="button" class="btn-ic btn-copy" data-copy="${esc(run.run_id)}" title="复制运行编号" aria-label="复制运行编号">${icon("copy", 14)}</button></span>
        <span class="method-badge" title="方法">${esc(run.method_name || "")}</span>
        ${run.goal ? `<span class="goal-text" title="${esc(run.goal)}">${esc(run.goal)}</span>` : ""}`;
  }

  // The run's status, and what the status sentence says about it
  function runStatusChip(run, label) {
    const detail = sentenceDetail(run.status_sentence, `${label}：`) || run.headline || "";
    return `<span class="chip top-status" data-tone="${TONE[run.status] || "neutral"}" title="${esc(run.status_sentence || label)}"><i class="dot"></i><span class="chip-txt">${esc(label)}</span>${detail ? `<span class="chip-detail">${esc(detail)}</span>` : ""}</span>`;
  }

  // How long the run has taken (counting while it runs), and when it last changed
  function runClock(run) {
    const live = !G.TERMINAL_STATUSES.has(run.status);
    const said = `${live ? "从开始到现在" : "从开始到结束"}：${esc(fmtDateTime(run.finished_at || run.created_at))}`;
    const counting = live && run.created_at ? ` data-elapsed="${Number(run.created_at)}"` : "";
    const took = fmtDuration((run.finished_at || Date.now() / 1000) - (run.created_at || 0));
    return `<span class="top-time" title="${said}">${icon("clock", 14)}<span${counting}>${esc(took)}</span></span>
        <span class="top-time" title="最后一次变化：${esc(fmtDateTime(run.updated_at))}">更新于 ${relTime(run.updated_at)}</span>`;
  }

  function topHTML(run) {
    const crumb = route.current.view === "compare" ? "运行对比" : "所有项目";
    if (!run) {
      return `<header class="top" data-key="top"><div class="top-left"><span class="crumb"><b>${crumb}</b></span></div><div class="top-right">${controlsHTML(null)}</div></header>`;
    }
    const r = route.current;
    const home = route.build({ view: "home" }, { params: { project: run.project_id || r.project || null } });
    const label = STATUS_LABEL[run.status] || run.status;
    return `<header class="top" data-key="top">
      <div class="top-left">
        ${runCrumb(run, home)}
      </div>
      <div class="top-right">
        ${runStatusChip(run, label)}
        ${runClock(run)}
        ${controlsHTML(run)}
      </div>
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
      document.title = run ? `Grove · ${run.project_name} · ${run.run_id} · ${TAB_LABEL[r.tab] || ""}` : "Grove";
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
    store.taskList = [];
  }

  // The run the page is on, then whatever of it is open. A run id can exist in two projects: where the address
  // did not say which one, it is written in.
  async function loadRun(r, seq) {
    forgetOtherRun(r);
    G.measureLayout();
    if (!store.run) {
      const run = await api.run();
      if (seq !== loadSeq) return;
      store.run = run;
      store.runKey = `${r.runId}@${r.project || ""}`;
      if (!ARCHIVE && !r.project && run.project_id) {
        history.replaceState(null, "", route.build(r, { params: { ...G.currentParams(), project: run.project_id } }));
        route.current = route.parse();
        store.runKey = `${r.runId}@${run.project_id}`;
      }
    }
    await G.detail.load(seq);
  }

  // What the address needs, in the order it needs it. Nothing is waited for before what belonged to the address
  // before is put out of the way: the page is drawn for this address in the meantime (``renderRoute``).
  async function loadRoute() {
    const r = route.current;
    const seq = ++loadSeq;
    store.loadSeq = seq;
    store.error = null;
    if (r.view === "compare") store.compare = null;
    else if (r.view === "run") forgetOtherRun(r);
    try {
      if (r.view === "compare") {
        const specs = String(r.get("runs") || "")
          .split(",")
          .filter(Boolean);
        store.compare = specs.length ? await api.compare(specs) : { runs: [] };
      } else {
        if (!store.loaded) applyList(await api.projects());
        if (r.view === "run") await loadRun(r, seq);
      }
    } catch (err) {
      if (seq !== loadSeq) return;
      store.error = err;
    }
    if (seq !== loadSeq) return;
    G.measureLayout();
    setTitle();
    G.redraw();
  }

  // What a tick does: read the list and, on a run's page, the run and whatever detail is open; draw only if something changed
  // Returns whether anything on the page has to be drawn again
  async function pollTick() {
    const r = route.current;
    const list = await api.projects();
    const listChanged = list.runs !== store.runs || list.projects !== store.projects;
    applyList(list);
    let changed = listChanged;
    if (r.view === "run") {
      const run = await api.run();
      if (run !== store.run) {
        store.run = run;
        changed = true;
      }
      if (await G.detail.refresh()) changed = true;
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
    G.detail.forgetOnLeave();
    G.renderRoute();
  });

  G.on("net", () => G.redraw());

  // The widths a drawing is laid out for follow the window
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (route.current.view !== "run" || ARCHIVE || !store.run) {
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
