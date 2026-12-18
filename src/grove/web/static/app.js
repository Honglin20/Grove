/* Grove v3.1 Read-Only Dashboard & Offline Archive Frontend
   Zero external libraries. Works both against /api/* and offline file:// run-page.html. */
(() => {
  "use strict";

  const ARCHIVE_EL = document.getElementById("grove-archive-data");
  const ARCHIVE = ARCHIVE_EL ? JSON.parse(ARCHIVE_EL.textContent) : null;

  const TABS = [
    ["overview", "总览"],
    ["process", "流程"],
    ["charts", "图表"],
    ["tables", "表格"],
    ["records", "记录"],
  ];

  const STATUS_LABEL = {
    running: "运行中",
    attention: "等人确认",
    stalled: "停滞",
    finished: "已结束",
    stopped: "已叫停",
    failed: "已失败",
    done: "已完成",
    ready: "等认领",
    cancelled: "已取消",
    pending: "未开始",
  };

  const state = {
    projects: [],
    runs: [],
    homeFilter: "all",
    currentRunId: null,
    currentProject: null,
    currentTab: "overview",
    runData: null,
    taskFilter: "all",
    eventFilter: "all",
    inspectorTasks: [],
    selectedTaskId: null,
    selectedDispatch: null,
    inspectorNode: null, // { id, name, summary } of the tree node the inspector was opened from
    taskDetailCache: {},
    agentRecords: {}, // transcript of a dispatch, keyed `<task_id>#<dispatch>`
    diffState: null, // { taskId, data, selectedFile, mode: "unified" | "split", fullFileContent: null }
    readState: null, // the reading view: { kind: "order" | "transcript" | "log", taskId, dispatch, raw, expandAll }
    behind: null, // scroll positions of the page while the diff or the reading view covers it
    runsSig: "", // the run list as last drawn
    runSig: "", // the run payload as last drawn
    taskRowSig: "", // the open task's row in the run payload as last drawn
    pointerHeld: false, // a button is down: a scrollbar drag or a text selection is under way
    renderPending: false, // a refresh found something new while the pointer was held
    autoRefresh: !ARCHIVE,
    sidebarCollapsed: false,
    refreshTimer: null,
  };

  function esc(val) {
    return String(val === null || val === undefined ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtDuration(sec) {
    if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "—";
    const s = Math.max(0, Math.round(Number(sec)));
    if (s < 60) return `${s}s`;
    if (s < 3600) return `${Math.floor(s / 60)}m${String(s % 60).padStart(2, "0")}s`;
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    return `${h}h${String(m).padStart(2, "0")}m`;
  }

  function fmtTime(ts) {
    if (!ts) return "—";
    const d = new Date(Number(ts) * 1000);
    if (Number.isNaN(d.getTime())) return "—";
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function fmtClock(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const pad = (n) => String(n).padStart(2, "0");
    return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }

  function fmtBytes(n) {
    const v = Number(n) || 0;
    if (v >= 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(1)} MB`;
    if (v >= 1024) return `${(v / 1024).toFixed(1)} KB`;
    return `${v} B`;
  }

  function initTheme() {
    let saved = null;
    try {
      saved = localStorage.getItem("grove-theme");
    } catch (_) {}
    if (!saved) {
      saved = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }
    if (!document.documentElement.getAttribute("data-theme")) {
      document.documentElement.setAttribute("data-theme", saved);
    }
  }

  function toggleTheme() {
    const cur = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    const next = cur === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try {
      localStorage.setItem("grove-theme", next);
    } catch (_) {}
    renderChrome();
  }

  async function apiGet(path) {
    const resp = await fetch(path, { cache: "no-store" });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    return await resp.json();
  }

  function syncRunCacheScope(projectId, runId) {
    const nextScope = `${projectId || ""}::${runId || ""}`;
    if (state.cacheRunScope && state.cacheRunScope !== nextScope) {
      state.taskDetailCache = {};
      state.agentRecords = {};
    }
    state.cacheRunScope = nextScope;
  }

  function parseRoute() {
    const raw = (location.hash || "").replace(/^#/, "").trim();
    if (ARCHIVE) {
      state.currentRunId = ARCHIVE.run.run_id;
      const parts = raw.split("/").filter(Boolean);
      const maybeTab = parts[parts.length - 1];
      state.currentTab = TABS.some(([k]) => k === maybeTab) ? maybeTab : "overview";
      return { view: "run" };
    }
    if (!raw || raw === "/" || raw.startsWith("/home")) {
      return { view: "home" };
    }
    const clean = raw.startsWith("/") ? raw.slice(1) : raw;
    const parts = clean.split("/").filter(Boolean);
    // Support both #/overview (direct tab link) and #/run/<run_id>/<tab>
    if (parts.length === 1 && TABS.some(([k]) => k === parts[0])) {
      state.currentTab = parts[0];
      if (!state.currentRunId && state.runs.length > 0) {
        state.currentRunId = state.runs[0].run_id;
        state.currentProject = state.runs[0].project_id;
        syncRunCacheScope(state.currentProject, state.currentRunId);
      }
      return state.currentRunId ? { view: "run" } : { view: "home" };
    }
    if (parts[0] === "run" && parts.length >= 2) {
      const qIdx = parts[parts.length - 1].indexOf("?");
      let lastSeg = parts[parts.length - 1];
      let queryStr = "";
      if (qIdx >= 0) {
        queryStr = lastSeg.slice(qIdx + 1);
        lastSeg = lastSeg.slice(0, qIdx);
      }
      const params = new URLSearchParams(queryStr);
      const newRunId = decodeURIComponent(parts[1]);
      const explicitProject = params.get("project");
      let nextProject = state.currentProject;
      if (explicitProject) {
        nextProject = explicitProject;
      } else if (newRunId !== state.currentRunId) {
        // Navigated to another run without ?project=: never carry over a stale project filter
        const hit = state.runs.find((r) => r.run_id === newRunId);
        nextProject = hit ? hit.project_id || null : null;
      }
      if (newRunId !== state.currentRunId || nextProject !== state.currentProject) {
        state.selectedTaskId = null;
        state.inspectorTasks = [];
        state.inspectorNode = null;
      }
      state.currentProject = nextProject;
      state.currentRunId = newRunId;
      syncRunCacheScope(state.currentProject, state.currentRunId);
      state.currentTab = TABS.some(([k]) => k === lastSeg) ? lastSeg : "overview";
      return { view: "run" };
    }
    return { view: "home" };
  }

  // The query every run-scoped endpoint takes
  function runQuery(extra) {
    const q = new URLSearchParams({ run_id: state.currentRunId, ...extra });
    if (state.currentProject) q.set("project", state.currentProject);
    return q.toString();
  }

  function resolveActiveRunKey() {
    if (!state.currentRunId) return -1;
    if (ARCHIVE) return state.runs.findIndex((r) => r.run_id === state.currentRunId);
    const exact = state.runs.findIndex(
      (r) => r.run_id === state.currentRunId && state.currentProject && r.project_id === state.currentProject
    );
    if (exact >= 0) return exact;
    return state.currentProject ? -1 : state.runs.findIndex((r) => r.run_id === state.currentRunId);
  }

  async function loadProjects() {
    if (ARCHIVE) {
      state.runs = [ARCHIVE.home_row];
      state.projects = [{ project_id: "archive", project_name: ARCHIVE.run.project_name }];
      state.runData = ARCHIVE.run;
      return;
    }
    const payload = await apiGet("/api/projects");
    state.projects = payload.projects || [];
    state.runs = payload.runs || [];
  }

  async function loadCurrentRun() {
    if (ARCHIVE) {
      state.runData = ARCHIVE.run;
      return;
    }
    if (!state.currentRunId) return;
    const q = new URLSearchParams({ run_id: state.currentRunId });
    if (state.currentProject) q.set("project", state.currentProject);
    state.runData = await apiGet(`/api/run?${q.toString()}`);
    if (state.runData && state.runData.project_id) {
      state.currentProject = state.runData.project_id;
    }
    syncRunCacheScope(state.currentProject, state.currentRunId);
  }

  async function fetchTaskDetail(taskId) {
    if (ARCHIVE) {
      return (ARCHIVE.tasks_detail && ARCHIVE.tasks_detail[taskId]) || null;
    }
    const q = new URLSearchParams({ run_id: state.currentRunId, task_id: taskId });
    if (state.currentProject) q.set("project", state.currentProject);
    const detail = await apiGet(`/api/task?${q.toString()}`);
    state.taskDetailCache[taskId] = detail;
    return detail;
  }

  async function fetchTaskDiff(taskId) {
    if (ARCHIVE) {
      return (ARCHIVE.diffs && ARCHIVE.diffs[taskId]) || { files: [], raw_diff: "" };
    }
    const q = new URLSearchParams({ run_id: state.currentRunId, task_id: taskId });
    if (state.currentProject) q.set("project", state.currentProject);
    return await apiGet(`/api/diff?${q.toString()}`);
  }

  function renderSidebar(routeView) {
    const runningCnt = state.runs.filter((r) => ["running", "attention", "stalled"].includes(r.status)).length;
    const doneCnt = state.runs.length - runningCnt;

    const filterBtns = ARCHIVE
      ? ""
      : `
      <div class="nav-grp hide-col">查看</div>
      <button type="button" class="nav-item ${routeView === "home" && state.homeFilter === "all" ? "on" : ""}" data-home-filter="all" title="所有项目">
        <span class="dot running"></span><span class="grow hide-col" title="所有项目">所有项目</span><span class="meta hide-col" title="${state.runs.length}">${state.runs.length}</span>
      </button>
      <button type="button" class="nav-item ${routeView === "home" && state.homeFilter === "active" ? "on" : ""}" data-home-filter="active" title="进行中">
        <span class="dot attention"></span><span class="grow hide-col" title="进行中">进行中</span><span class="meta hide-col" title="${runningCnt}">${runningCnt}</span>
      </button>
      <button type="button" class="nav-item ${routeView === "home" && state.homeFilter === "done" ? "on" : ""}" data-home-filter="done" title="已结束">
        <span class="dot finished"></span><span class="grow hide-col" title="已结束">已结束</span><span class="meta hide-col" title="${doneCnt}">${doneCnt}</span>
      </button>`;

    // Exactly one active entry: match on (project_id, run_id); the current project is always resolved
    // (from ?project=, from the run list, or from the loaded run payload) before rendering.
    const activeKey = resolveActiveRunKey();
    const runItems = state.runs
      .map((r, idx) => {
        const isOn = routeView === "run" && activeKey === idx;
        const label = `${r.project_name} / ${r.run_id}`;
        return `
        <button type="button" class="nav-item run-item ${isOn ? "on" : ""}" data-goto-run="${esc(r.run_id)}" data-goto-proj="${esc(r.project_id || "")}" title="${esc(label)}">
          <span class="dot ${esc(r.status)}"></span>
          <span class="nav-stack hide-col">
            <span class="grow" title="${esc(r.project_name)}">${esc(r.project_name)}</span>
            <span class="meta" title="${esc(r.run_id)}">${esc(r.run_id)}</span>
          </span>
        </button>`;
      })
      .join("");

    const footLabel = ARCHIVE ? "离线自包含归档" : location.host || "本地只读服务";
    return `
      <aside class="side ${state.sidebarCollapsed ? "collapsed" : ""}">
        <div class="brand">
          <span class="mark">G</span>
          <span class="hide-col">grove</span>
          <span class="r">
            <button type="button" class="btn-ic" data-toggle-side="1" title="收起或展开侧栏">≡</button>
          </span>
        </div>
        <div class="side-scroll">
          ${filterBtns}
          <div class="nav-grp hide-col">项目与运行</div>
          ${runItems || '<div class="empty hide-col">暂无运行</div>'}
        </div>
        <div class="side-foot">
          <span class="dot finished"></span>
          <span class="hide-col">${esc(footLabel)}</span>
        </div>
      </aside>`;
  }

  function renderHomeView() {
    const theme = document.documentElement.getAttribute("data-theme") === "dark" ? "深色" : "浅色";
    const activeCnt = state.runs.filter((r) => ["running", "attention", "stalled"].includes(r.status)).length;
    const filtered = state.runs.filter((r) => {
      const isAct = ["running", "attention", "stalled"].includes(r.status);
      if (state.homeFilter === "active") return isAct;
      if (state.homeFilter === "done") return !isAct;
      return true;
    });

    const rowsHtml = filtered
      .map(
        (r) => `
        <tr class="clickable" data-goto-run="${esc(r.run_id)}" data-goto-proj="${esc(r.project_id || "")}">
          <td class="wrap-cell">
            <span class="pname">${esc(r.project_name)}</span>
            <span class="method-badge">${esc(r.run_id)}</span>
            <span class="ppath">${esc(r.project_dir)}</span>
          </td>
          <td class="wrap-cell">
            <div><span class="method-badge">${esc(r.method_name)}</span></div>
            <div style="margin-top:4px;color:var(--dim)">${esc(r.goal || "—")}</div>
          </td>
          <td class="nowrap"><span class="chip ${esc(r.status)}"><span class="dot ${esc(r.status)}"></span>${esc(STATUS_LABEL[r.status] || r.status)}</span></td>
          <td class="wrap-cell mono">${esc(r.progress_text || "—")}</td>
          <td class="nowrap mono" style="font-weight:600;color:var(--ink)">${esc(r.best_text || "")}</td>
          <td class="r nowrap mono" style="color:var(--dim-2)">${esc(fmtTime(r.updated_at))}</td>
        </tr>`
      )
      .join("");

    return `
      <div class="col">
        <header class="top">
          <div class="top-left">
            <span class="crumb"><b>所有项目</b></span>
            <span class="goal-text">${state.projects.length} 个项目 · ${activeCnt} 个运行中 · 运行中的排在前面</span>
          </div>
          <div class="top-right">
            <button type="button" class="btn-ctl ${state.autoRefresh ? "on" : ""}" data-toggle-refresh="1">自动刷新：${state.autoRefresh ? "开" : "关"}</button>
            <button type="button" class="btn-ctl" data-toggle-theme="1">主题：${theme}</button>
          </div>
        </header>
        <div class="body-split">
          <main class="main">
            <div class="container wide">
              <section class="scard">
                <div class="tbl-scroll">
                  <table class="bt">
                    <thead>
                      <tr>
                        <th>项目</th>
                        <th>方法与目标</th>
                        <th>状态</th>
                        <th>进展</th>
                        <th>当前最佳</th>
                        <th class="r">更新时间</th>
                      </tr>
                    </thead>
                    <tbody>
                      ${rowsHtml || '<tr><td colspan="6" class="empty">当前尚无已登记的运行记录</td></tr>'}
                    </tbody>
                  </table>
                </div>
              </section>
            </div>
          </main>
        </div>
      </div>`;
  }

  // Topbar chip: compact label for terminal runs or long sentences; the full sentence stays in
  // the Overview status banner and in the chip's title tooltip.
  function compactStatusText(run) {
    const label = STATUS_LABEL[run.status] || run.status || "";
    const sentence = String(run.status_sentence || "").trim();
    const terminal = ["finished", "stopped", "failed"].includes(run.status);
    if (!sentence || terminal) return label;
    if (sentence.length > 32) return `${sentence.slice(0, 31)}…`;
    return sentence;
  }

  function normText(s) {
    return String(s || "").replace(/\s+/g, "").replace(/[。．.，,；;：:！!]+$/g, "");
  }

  function showHeadline(run) {
    const head = normText(run.headline);
    if (!head) return false;
    const sentence = normText(run.status_sentence);
    const fin = normText(run.finish_summary);
    if (sentence && (sentence.includes(head) || head.includes(sentence))) return false;
    if (fin && sentence.includes(fin) && head.includes(fin)) return false;
    return true;
  }

  function renderOverviewTab(run) {
    const b = run.budget || { unset: true, items: [] };
    let budgetInner = '<div class="bkpi-v">不限</div><div class="bkpi-s">未设预算护栏</div>';
    if (!b.unset && b.items && b.items.length > 0) {
      const bars = b.items
        .map((it) => {
          const pct = Math.min(100, Math.max(0, Number(it.percent || 0)));
          return `<div class="bbar-row"><span>${esc(it.label)}</span><span class="bbar-track"><i class="bbar-fill ${it.exceeded ? "over" : ""}" style="width:${pct.toFixed(0)}%"></i></span><span>${esc(it.display)}</span></div>`;
        })
        .join("");
      budgetInner = `<div class="bbar-list">${bars}</div>`;
    }

    const tc = run.task_counts || {};
    const m = run.metrics || {};
    const resParts = Object.entries(m.resource_seconds || {}).map(([k, v]) => `${k} ${fmtDuration(v)}`);
    const resCaption = resParts.length > 0 ? ` · ${resParts.join(" / ")}` : "";

    const pinnedHtml = run.pinned_stats_html || "";

    const errHtml = run.latest_error
      ? `<div class="err-banner" data-switch-tab="records">
           <span><b>最新错误</b> · ${esc(run.latest_error.task_id || "")} ${esc(run.latest_error.reason || "")}：${esc(run.latest_error.message || "")}</span>
           <span style="color:var(--accent);font-weight:600">查看记录 ›</span>
         </div>`
      : "";

    const stripItems = (run.process_strip || [])
      .slice(0, 10)
      .map(
        (st) =>
          `<span class="pstep-pill ${esc(st.status)}" data-switch-tab="process" title="${esc(st.title || st.label)}"><span class="dot ${esc(st.status)}"></span>${esc(st.label)}</span>`
      )
      .join("");

    const mdHtml = (run.overview_markdown || []).join("");

    const doneRows = (run.recent_done_tasks || [])
      .slice(0, 8)
      .map(
        (t) => `
        <tr class="clickable" data-open-task="${esc(t.task_id)}">
          <td class="nowrap mono">${esc(t.task_id)} · ${esc(t.name)}</td>
          <td class="nowrap">${esc(t.role || t.kind)}</td>
          <td class="r nowrap mono">${esc(fmtDuration(t.duration))}</td>
          <td class="wrap-cell">${esc(t.summary || "—")}</td>
        </tr>`
      )
      .join("");

    const activeRows = (run.active_tasks || [])
      .map(
        (t) => `
        <tr class="clickable" data-open-task="${esc(t.task_id)}">
          <td class="nowrap mono">${esc(t.task_id)} · ${esc(t.name)}</td>
          <td class="nowrap"><span class="chip ${esc(t.status)}">${esc(STATUS_LABEL[t.status] || t.status)}</span></td>
          <td class="nowrap">${esc(t.role || t.kind)}</td>
          <td class="r nowrap mono">#${esc(t.dispatch_count || 0)}</td>
        </tr>`
      )
      .join("");

    return `
      <div class="container">
        <section class="status-banner">
          <div class="status-main">
            <span class="chip ${esc(run.status)}"><span class="dot ${esc(run.status)}"></span>${esc(STATUS_LABEL[run.status] || run.status)}</span>
            <span class="status-sentence">${esc(run.status_sentence)}</span>
          </div>
          ${showHeadline(run) ? `<span class="status-headline">${esc(run.headline)}</span>` : ""}
        </section>
        ${
          run.apply_command
            ? `<section class="scard" style="padding:12px 16px;margin-bottom:14px">
                 <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap">
                   <div style="font-size:13px;color:var(--ink-2);overflow-wrap:anywhere">
                     <b>优选结果落地</b>（任务 <code class="mono">${esc(run.finish_task_id || "")}</code>）：<code class="mono">${esc(run.apply_command)}</code>
                   </div>
                   ${
                     run.finish_task_id
                       ? `<button type="button" class="btn-ctl" data-open-task="${esc(run.finish_task_id)}">查看产物 ›</button>`
                       : ""
                   }
                 </div>
               </section>`
            : ""
        }
        ${errHtml}
        <section class="base-kpis">
          <div class="bkpi"><div class="bkpi-k">预算</div>${budgetInner}</div>
          <div class="bkpi">
            <div class="bkpi-k">任务数</div>
            <div class="bkpi-v">${esc(tc.done || 0)} <small style="font-size:13px;color:var(--dim)">/ ${esc(tc.total || 0)}</small></div>
            <div class="bkpi-s">失败 ${esc(tc.failed || 0)} · 已取消 ${esc(tc.cancelled || 0)}</div>
          </div>
          <div class="bkpi">
            <div class="bkpi-k">活跃用时</div>
            <div class="bkpi-v">${esc(fmtDuration(m.active_seconds))}</div>
            <div class="bkpi-s">墙钟 ${esc(fmtDuration(m.wall_seconds))} · 子代理 ${esc(fmtDuration(m.agent_seconds))}${esc(resCaption)}</div>
          </div>
          <div class="bkpi">
            <div class="bkpi-k">在飞数</div>
            <div class="bkpi-v">${esc(tc.in_flight || 0)}</div>
            <div class="bkpi-s">${esc(tc.running || 0)} 运行中 · ${esc(tc.ready || 0)} 等认领</div>
          </div>
        </section>
        ${pinnedHtml}
        <section class="scard">
          <div class="scard-h">
            <span class="scard-t">当前流程 · ${esc(run.process_canvas.now_label || "现状")}</span>
            <a href="#/run/${encodeURIComponent(run.run_id)}/process${state.currentProject && !ARCHIVE ? `?project=${encodeURIComponent(state.currentProject)}` : ""}" data-switch-tab="process">打开流程页 ›</a>
          </div>
          <div class="pstrip">${stripItems || '<span style="color:var(--dim-2)">暂无流程项</span>'}</div>
        </section>
        ${mdHtml}
        <div class="ov-two-col">
          <section class="scard">
            <div class="scard-h"><span class="scard-t">最近完成的任务（前 8 项）</span></div>
            <div class="tbl-scroll">
              <table class="bt">
                <thead><tr><th>任务</th><th>角色</th><th class="r">用时</th><th>结果摘要</th></tr></thead>
                <tbody>${doneRows || '<tr><td colspan="4" class="empty">暂无已完成任务</td></tr>'}</tbody>
              </table>
            </div>
          </section>
          <section class="scard">
            <div class="scard-h"><span class="scard-t">在飞与待领的任务</span></div>
            <div class="tbl-scroll">
              <table class="bt">
                <thead><tr><th>任务</th><th>状态</th><th>角色</th><th class="r">派发</th></tr></thead>
                <tbody>${activeRows || '<tr><td colspan="4" class="empty">当前无在途任务</td></tr>'}</tbody>
              </table>
            </div>
          </section>
        </div>
      </div>`;
  }

  function renderProcessTab(run) {
    const cv = run.process_canvas || {};
    return `
      <div class="container wide">
        <section class="canvas-card">
          <div class="cv-head">
            <div class="cv-head-left">
              <span class="scard-t">${esc(cv.title || "流程现状")}</span>
              <span class="chip running"><span class="dot ${esc(run.status)}"></span>现在在哪：${esc(cv.now_label || "—")}</span>
            </div>
            <span style="font-size:12px;color:var(--dim-2)">点击任意节点打开右侧任务检查器</span>
          </div>
          <div class="cv-body">${cv.svg_html || '<div class="empty">暂无流程画布</div>'}</div>
          ${cv.legend_html ? `<div class="cv-foot">${cv.legend_html}</div>` : ""}
        </section>
      </div>`;
  }

  function renderChartsTab(run) {
    const issues = run.dropped_panel_issues || [];
    const warnHtml =
      issues.length > 0
        ? `<div class="warn-banner"><b>已忽略 ${issues.length} 张格式不合规面板</b>：${issues
            .map((it) => `${esc(it.panel_id || `#${it.panel_index}`)}（${esc(it.field)}: ${esc(it.reason)}）`)
            .join("；")}</div>`
        : "";
    const cards = (run.chart_panels || []).join("");
    return `
      <div class="container wide">
        ${warnHtml}
        ${cards ? `<div class="ggrid">${cards}</div>` : '<section class="scard"><div class="empty">方法尚未推送图表类型面板</div></section>'}
      </div>`;
  }

  function renderTablesTab(run) {
    const filters = [
      ["all", "全部"],
      ["running", "运行中"],
      ["ready", "等认领"],
      ["done", "已完成"],
      ["failed", "失败"],
      ["cancelled", "已取消"],
    ];
    const segHtml = filters
      .map(
        ([k, lbl]) =>
          `<button type="button" class="${state.taskFilter === k ? "on" : ""}" data-task-filter="${k}">${lbl}</button>`
      )
      .join("");

    const tasks = (run.all_tasks || []).filter((t) => state.taskFilter === "all" || t.status === state.taskFilter);
    const taskRows = tasks
      .map(
        (t) => `
        <tr class="clickable" data-open-task="${esc(t.task_id)}">
          <td class="nowrap mono">${esc(t.task_id)}</td>
          <td class="nowrap">${esc(t.name)}</td>
          <td class="nowrap">${esc(t.role || t.kind)}</td>
          <td class="nowrap"><span class="chip ${esc(t.status)}">${esc(STATUS_LABEL[t.status] || t.status)}</span></td>
          <td class="r nowrap mono">#${esc(t.dispatch_count || 0)}</td>
          <td class="r nowrap mono">${esc(fmtDuration(t.duration))}</td>
          <td class="wrap-cell">${esc(t.error_message || t.summary || "—")}</td>
        </tr>`
      )
      .join("");

    const methodTables = (run.table_panels || []).join("");

    return `
      <div class="container">
        <section class="scard">
          <div class="scard-h">
            <span class="scard-t">任务表（共 ${(run.all_tasks || []).length} 项）</span>
            <span class="seg">${segHtml}</span>
          </div>
          <div class="tbl-scroll">
            <table class="bt">
              <thead><tr><th>编号</th><th>任务名</th><th>角色 / 类型</th><th>状态</th><th class="r">派发</th><th class="r">用时</th><th>摘要 / 失败原因</th></tr></thead>
              <tbody>${taskRows || '<tr><td colspan="7" class="empty">该筛选条件下无任务</td></tr>'}</tbody>
            </table>
          </div>
        </section>
        ${methodTables ? `<div class="ggrid">${methodTables}</div>` : ""}
      </div>`;
  }

  function renderRecordsTab(run) {
    const evFilters = [
      ["all", "全部"],
      ["task_done", "任务完成"],
      ["task_failed", "任务失败"],
      ["note", "人工插话"],
      ["system", "启动与恢复"],
    ];
    const segHtml = evFilters
      .map(
        ([k, lbl]) =>
          `<button type="button" class="${state.eventFilter === k ? "on" : ""}" data-event-filter="${k}">${lbl}</button>`
      )
      .join("");

    const events = (run.events || []).filter((e) => {
      if (state.eventFilter === "all") return true;
      if (state.eventFilter === "system") return ["started", "resumed"].includes(e.kind);
      return e.kind === state.eventFilter;
    });

    const evRows = events
      .map(
        (ev) => `
        <tr>
          <td class="nowrap mono" style="color:var(--dim-2)">${esc(fmtTime(ev.created_at))}</td>
          <td class="nowrap mono">${esc(ev.kind)}</td>
          <td class="nowrap mono">${esc(ev.task_id || "—")}</td>
          <td class="wrap-cell">${esc(ev.summary || "")}</td>
          <td class="r nowrap mono" style="color:var(--faint)">#${esc(ev.seq)}</td>
        </tr>`
      )
      .join("");

    const unusedNotes = run.unused_notes || [];
    const notesCard =
      unusedNotes.length > 0
        ? `<section class="scard">
             <div class="scard-h"><span class="scard-t">待消费的人工插话（${unusedNotes.length} 条）</span></div>
             <ul>${unusedNotes.map((n) => `<li>#${esc(n.seq)}：${esc(n.text)}</li>`).join("")}</ul>
           </section>`
        : "";

    const m = run.metrics || {};
    const resJson = Object.entries(m.resource_seconds || {})
      .map(([k, v]) => `${k}: ${fmtDuration(v)}`)
      .join(" · ") || "无";

    return `
      <div class="container">
        <section class="scard">
          <div class="scard-h"><span class="scard-t">运行摘要与四维计量</span></div>
          <div class="kv-grid">
            <span class="k">运行结论</span><span class="v">${esc(run.status_sentence)}</span>
            <span class="k">四维耗时</span>
            <span class="v mono">墙钟 ${esc(fmtDuration(m.wall_seconds))} · 活跃 ${esc(fmtDuration(m.active_seconds))} · 子代理 ${esc(fmtDuration(m.agent_seconds))} · 资源 ${esc(resJson)}</span>
          </div>
        </section>
        ${notesCard}
        <section class="scard">
          <div class="scard-h">
            <span class="scard-t">事件流（共 ${(run.events || []).length} 条）</span>
            <span class="seg">${segHtml}</span>
          </div>
          <div class="tbl-scroll">
            <table class="bt">
              <thead><tr><th>时间</th><th>类型</th><th>关联任务</th><th>详情</th><th class="r">序号</th></tr></thead>
              <tbody>${evRows || '<tr><td colspan="5" class="empty">无匹配事件记录</td></tr>'}</tbody>
            </table>
          </div>
        </section>
        <details class="scard cfg-card">
          <summary>配置快照（点击展开）</summary>
          <pre class="json" style="margin-top:12px">${esc(JSON.stringify(run.config_snapshot || {}, null, 2))}</pre>
        </details>
      </div>`;
  }

  function renderDiffOverlay() {
    if (!state.diffState) return '<div id="diff-Overlay" class="diff-view" hidden></div>';
    const ds = state.diffState;
    const files = (ds.data && ds.data.files) || [];
    const curFile = files.find((f) => f.path === ds.selectedFile) || files[0] || null;

    const fileBtns = files
      .map(
        (f) => `
        <button type="button" class="diff-file-btn ${curFile && f.path === curFile.path ? "on" : ""}" data-select-diff-file="${esc(f.path)}" title="${esc(f.path)}">
          <span class="fname" title="${esc(f.path)}">${esc(f.path)}</span>
          ${ds.fileOnly
            ? ""
            : `<span><span class="add-num">+${f.additions}</span> <span class="del-num">−${f.deletions}</span></span>`}
        </button>`
      )
      .join("");

    let paneInner = '<div class="empty">该任务无代码改动差异</div>';
    if (ds.fullFileContent !== null && curFile) {
      paneInner = `
        <div class="diff-pane-h">
          <span>${esc(curFile.path)}（${ds.fileOnly ? "交付文件全文" : "完整快照文件"}）</span>
          ${ds.fileOnly
            ? ""
            : '<button type="button" class="btn-ctl" data-close-full-file="1">返回差异视图</button>'}
        </div>
        <pre class="code-box expanded" style="margin:12px 16px">${esc(ds.fullFileContent)}</pre>`;
    } else if (curFile) {
      const hunksHtml = (curFile.hunks || [])
        .map((h) => {
          if (ds.mode === "split") {
            const sbsRows = [];
            for (const ln of h.lines || []) {
              if (ln.kind === "add") {
                sbsRows.push(
                  `<div class="sbs-row"><span class="sbs-ln"></span><div class="sbs-cell"></div><span class="sbs-ln">${esc(ln.new_no || "")}</span><div class="sbs-cell add">+ ${esc(ln.text)}</div></div>`
                );
              } else if (ln.kind === "del") {
                sbsRows.push(
                  `<div class="sbs-row"><span class="sbs-ln">${esc(ln.old_no || "")}</span><div class="sbs-cell del">− ${esc(ln.text)}</div><span class="sbs-ln"></span><div class="sbs-cell"></div></div>`
                );
              } else {
                sbsRows.push(
                  `<div class="sbs-row"><span class="sbs-ln">${esc(ln.old_no || "")}</span><div class="sbs-cell">  ${esc(ln.text)}</div><span class="sbs-ln">${esc(ln.new_no || "")}</span><div class="sbs-cell">  ${esc(ln.text)}</div></div>`
                );
              }
            }
            return `<div class="dl-u hunk"><span class="ln"></span><span class="ln"></span><span class="sg"></span><code>${esc(h.header)}</code></div>${sbsRows.join("")}`;
          }
          const uLines = (h.lines || [])
            .map((ln) => {
              const cls = ln.kind === "add" ? "add" : ln.kind === "del" ? "del" : "";
              const sg = ln.kind === "add" ? "+" : ln.kind === "del" ? "−" : " ";
              return `<div class="dl-u ${cls}"><span class="ln">${esc(ln.old_no || "")}</span><span class="ln">${esc(ln.new_no || "")}</span><span class="sg">${sg}</span><code>${esc(ln.text)}</code></div>`;
            })
            .join("");
          return `<div class="dl-u hunk"><span class="ln"></span><span class="ln"></span><span class="sg"></span><code>${esc(h.header)}</code></div>${uLines}`;
        })
        .join("");

      paneInner = `
        <div class="diff-pane-h">
          <span>${esc(curFile.path)}</span>
          <button type="button" class="btn-ctl" data-open-full-file="${esc(curFile.path)}">打开完整文件</button>
        </div>
        <div>${hunksHtml}</div>`;
    }

    return `
      <div id="diff-Overlay" class="diff-view">
        <div class="diff-top">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
            <b class="mono">${esc(ds.taskId)}</b>
            <span style="color:var(--dim-2);font-size:12px">${
              ds.fileOnly ? "交付文件全文（单文件模式没有 Git 差异）" : `代码改动差异 · 共 ${files.length} 个文件`
            }</span>
          </div>
          <div style="display:flex;align-items:center;gap:10px">
            ${
              ds.fileOnly
                ? ""
                : `<span class="seg">
                     <button type="button" class="${ds.mode === "unified" ? "on" : ""}" data-diff-mode="unified">统一</button>
                     <button type="button" class="${ds.mode === "split" ? "on" : ""}" data-diff-mode="split">并排</button>
                   </span>`
            }
            <button type="button" class="btn-ctl" data-close-diff="1">收起</button>
          </div>
        </div>
        <div class="diff-body">
          <aside class="diff-files">${fileBtns || '<div class="empty">无变更文件</div>'}</aside>
          <div class="diff-pane">${paneInner}</div>
        </div>
      </div>`;
  }

  // ---- The reading view: a work order, the subagent's conversation or a job log, at the width of the page ----

  const AGENT_HINT =
    "Grove 只读宿主自己的会话目录：Claude Code 在 ~/.claude/projects/，CAC 在 ~/.cac/projects/（CLAUDE_CONFIG_DIR / CAC_CONFIG_DIR 可以改位置），按工单路径对上号。由脚本扮演代理的任务没有会话。";

  // What can be read in full for a task, in the order the left column lists it
  function readItems(detail) {
    const items = [];
    const dispatches = detail.dispatches || [];
    for (const d of dispatches) {
      items.push({ kind: "order", dispatch: d.dispatch, note: `${(d.order_md || "").split("\n").length} 行` });
    }
    if (detail.kind === "agent") {
      for (const d of dispatches) {
        if (d.transcript && d.transcript.found) items.push({ kind: "transcript", dispatch: d.dispatch, note: "" });
      }
    } else if (detail.log_total_lines > 0) {
      items.push({ kind: "log", dispatch: null, note: `${detail.log_total_lines} 行` });
    }
    if (items.length === 0 && detail.order_md) items.push({ kind: "order", dispatch: null, note: "" });
    return items;
  }

  // A tool call's input as a person reads it: JSON becomes `key: value` lines, a long string keeps its lines
  function formatToolInput(raw) {
    const text = String(raw || "");
    let obj = null;
    try {
      obj = JSON.parse(text);
    } catch (_) {}
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) return text;
    return Object.entries(obj)
      .map(([k, v]) => {
        if (typeof v !== "string") return `${k}: ${JSON.stringify(v)}`;
        const lines = v.replace(/\r/g, "").split("\n");
        return lines.length > 1 || v.length > 80 ? `${k}:\n${lines.map((ln) => `  ${ln}`).join("\n")}` : `${k}: ${v}`;
      })
      .join("\n");
  }

  // The conversation itself: the agent's words in the open, tool calls, their results and the thinking folded.
  // ``expandAll`` is undefined to keep each item's default, true to open every fold, false to close them.
  function renderTranscriptDoc(tr, expandAll) {
    const msgs = (tr && tr.messages) || [];
    const fold = (byDefault) => (expandAll === undefined ? byDefault : expandAll);
    const items = msgs
      .map((m, i) => {
        const ts = fmtClock(m.at);
        const tsHtml = ts ? `<span class="ag-ts">${esc(ts)}</span>` : "";
        const id = ` id="ag-${i}"`;
        if (m.kind === "tool_use") {
          return `<details class="ag-item ag-tool"${id}${fold(false) ? " open" : ""}><summary>${tsHtml}<b>${esc(m.tool || "工具")}</b><code>${esc(m.brief || "")}</code></summary><pre class="ag-pre">${esc(formatToolInput(m.input))}</pre></details>`;
        }
        if (m.kind === "tool_result") {
          const len = (m.text || "").length;
          return `<details class="ag-item ag-result${m.is_error ? " err" : ""}"${id}${fold(len <= 300) ? " open" : ""}><summary>${tsHtml}结果${m.is_error ? "（出错）" : ""} · ${len} 字</summary><pre class="ag-pre">${esc(m.text || "")}</pre></details>`;
        }
        if (m.kind === "thinking") {
          return `<details class="ag-item ag-think"${id}${fold(false) ? " open" : ""}><summary>${tsHtml}思考</summary><pre class="ag-pre">${esc(m.text || "")}</pre></details>`;
        }
        if (m.role === "assistant") {
          return `<div class="ag-item ag-assistant"${id}><div class="ag-lab">${tsHtml}代理</div><div class="ag-text">${esc(m.text || "")}</div></div>`;
        }
        return `<div class="ag-item ag-user"${id}><div class="ag-lab">${tsHtml}下达的指令</div><div class="ag-text">${esc(m.text || "")}</div></div>`;
      })
      .join("");
    return `<div class="ag-list">${items || '<div class="ag-empty">会话记录是空的</div>'}</div>`;
  }

  // One line per step of the conversation; a click brings the reading pane to that step
  function renderTranscriptOutline(tr) {
    const msgs = (tr && tr.messages) || [];
    const shown = msgs.slice(0, 800);
    const steps = shown
      .map((m, i) => {
        let kind = "ask";
        let text = m.text || "";
        if (m.kind === "tool_use") {
          kind = "tool";
          text = `${m.tool || "工具"} ${m.brief || ""}`;
        } else if (m.kind === "tool_result") {
          kind = "result";
          text = `结果 · ${(m.text || "").length} 字`;
        } else if (m.kind === "thinking") {
          kind = "think";
          text = "思考";
        } else if (m.role === "assistant") {
          kind = "say";
        }
        // The tooltip sits on the line that is clipped, where the pointer rests
        return `<button type="button" class="read-step k-${kind}${m.is_error ? " err" : ""}" data-read-jump="${i}"><i></i><span title="${esc(text)}">${esc(text.replace(/\s+/g, " ").slice(0, 70))}</span></button>`;
      })
      .join("");
    const more = msgs.length > shown.length ? `<div class="read-more">之后的 ${msgs.length - shown.length} 步不在目录里</div>` : "";
    return `<div class="read-steps">${steps}${more}</div>`;
  }

  function renderReadOverlay() {
    const rs = state.readState;
    if (!rs) return '<div id="read-Overlay" class="read-view" hidden></div>';
    const detail = state.taskDetailCache[rs.taskId] || null;
    const items = detail ? readItems(detail) : [];
    const listHtml = items
      .map((it) => {
        const on = it.kind === rs.kind && it.dispatch === rs.dispatch;
        const name = it.kind === "order" ? "工单" : it.kind === "transcript" ? "代理会话" : "日志";
        const outline =
          on && it.kind === "transcript" ? renderTranscriptOutline(state.agentRecords[`${rs.taskId}#${it.dispatch}`]) : "";
        return `<button type="button" class="read-item${on ? " on" : ""}" data-read-open="${it.kind}" data-read-dispatch="${it.dispatch === null ? "" : it.dispatch}"><span class="ri-name">${name}</span>${it.dispatch !== null ? `<span class="ri-no">#${it.dispatch}</span>` : ""}${it.note ? `<span class="ri-note">${esc(it.note)}</span>` : ""}</button>${outline}`;
      })
      .join("");

    let title = "";
    let controls = "";
    let pane = '<div class="read-pad"><div class="empty">没有可读的内容</div></div>';
    if (!detail) {
      pane = '<div class="read-pad"><div class="empty">正在读取…</div></div>';
    } else if (rs.kind === "order") {
      const d = (detail.dispatches || []).find((x) => x.dispatch === rs.dispatch) || null;
      const md = (d ? d.order_md : "") || detail.order_md || "";
      title = `工单${d ? ` · 派发 #${d.dispatch}` : ""} · ${(md.split("\n").find((ln) => ln.trim()) || "").replace(/^#+\s*/, "")}`;
      const setOut = Boolean(d && d.order_html);
      controls = setOut
        ? `<span class="seg"><button type="button" class="${rs.raw ? "" : "on"}" data-read-raw="0">排版</button><button type="button" class="${rs.raw ? "on" : ""}" data-read-raw="1">原文</button></span>`
        : "";
      pane = !setOut || rs.raw ? `<pre class="doc-raw">${esc(md || "（无工单文本）")}</pre>` : d.order_html;
    } else if (rs.kind === "transcript") {
      title = `代理会话 · 派发 #${rs.dispatch}`;
      const tr = state.agentRecords[`${rs.taskId}#${rs.dispatch}`];
      if (!tr) {
        pane = '<div class="read-pad"><div class="empty">读取中…</div></div>';
      } else if (!tr.found) {
        pane = `<div class="read-pad"><div class="ag-empty">没有找到这次派发的代理会话。</div><div class="ag-hint">${AGENT_HINT}</div></div>`;
      } else if (tr.omitted) {
        pane = '<div class="read-pad"><div class="ag-empty">这份会话记录太大，离线归档没有带上它。</div></div>';
      } else {
        const span = tr.started_at ? `${fmtClock(tr.started_at)} → ${fmtClock(tr.ended_at)}` : "";
        const meta = `${tr.model || tr.host || ""} · ${tr.messages.length} 条${span ? ` · ${span}` : ""}${tr.truncated ? " · 已截断" : ""} · ${tr.host || ""} · ${
          tr.matched_by === "agent_id" ? "按代理 id" : "按工单路径"
        } 对上`;
        controls = `<button type="button" class="btn-ctl" data-read-expand="${rs.expandAll === true ? 0 : 1}">${
          rs.expandAll === true ? "全部折叠" : "全部展开"
        }</button>`;
        pane = `<div class="read-pad"><div class="ag-head">${esc(meta)}</div>${renderTranscriptDoc(tr, rs.expandAll)}</div>`;
      }
    } else if (rs.kind === "log") {
      title = `日志 · ${detail.log_total_lines} 行`;
      const full = Boolean(detail.full_log_loaded && detail.full_log);
      controls = full ? "" : '<span style="font-size:12px;color:var(--dim-2)">归档只带最后 40 行</span>';
      pane = `<pre class="doc-raw">${esc((full ? detail.full_log : detail.log_tail) || "（暂无输出）")}</pre>`;
    }

    return `
      <div id="read-Overlay" class="read-view">
        <div class="read-top">
          <div class="read-crumb"><b class="mono">${esc(rs.taskId)}</b>${detail ? ` · ${esc(detail.name)}` : ""}<span class="read-title" title="${esc(title)}">${esc(title)}</span></div>
          <div class="read-ctl">${controls}<button type="button" class="btn-ctl" data-close-read="1">收起</button></div>
        </div>
        <div class="read-body">
          <aside class="read-files">${listHtml || '<div class="empty">没有可读的内容</div>'}</aside>
          <div class="read-pane" id="read-pane">${pane}</div>
        </div>
      </div>`;
  }

  // The inspector's pointer to the conversation of the subagent behind a dispatch; the reading view shows it
  function renderAgentRecord(detail, disp) {
    const info = (disp && disp.transcript) || {};
    const dispatchNo = disp ? disp.dispatch : null;
    if (!info.found) {
      return `<section class="insp-sec">
      <div class="insp-sec-t">代理记录（派发 #${esc(dispatchNo)}）</div>
      <div class="ag-empty">没有找到这次派发的代理会话。</div>
      <div class="ag-hint">${AGENT_HINT}</div>
    </section>`;
    }
    const meta = `${info.host} · ${info.matched_by === "agent_id" ? "按代理 id" : "按工单路径"} 对上 · ${fmtBytes(info.size_bytes)}`;
    return `<section class="insp-sec">
      <div class="insp-sec-t">代理记录（派发 #${esc(dispatchNo)}）</div>
      <div class="doc-entry" data-read-open="transcript" data-read-dispatch="${esc(dispatchNo)}" title="在阅读视图中打开">
        <div class="de-t">代理会话</div>
        <div class="de-s">${esc(meta)}</div>
        <div class="de-go">打开 ›</div>
      </div>
    </section>`;
  }

  function renderInspector() {
    return `<aside id="inspector" class="inspector"${state.selectedTaskId ? "" : " hidden inert"}>
      ${state.selectedTaskId ? inspectorContent() : ""}
    </aside>`;
  }

  function inspectorContent() {
    const detail = state.taskDetailCache[state.selectedTaskId];
    if (!detail) {
      // Which task it is, is known from the run payload at once; its detail takes a moment
      const row = ((state.runData && state.runData.all_tasks) || []).find((t) => t.task_id === state.selectedTaskId);
      const title = row
        ? `${esc(row.task_id)} · ${esc(row.name)} <span class="chip ${esc(row.status)}">${esc(STATUS_LABEL[row.status] || row.status)}</span>`
        : "加载中…";
      return `
        <div class="insp-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap"><span class="insp-title">${title}</span></div>
          <button type="button" class="btn-ic" data-close-inspector="1" title="关闭检查器">✕</button>
        </div>
        <div class="insp-body"><div class="empty">加载中…</div></div>`;
    }

    const multiTaskStrip =
      state.inspectorTasks.length > 1
        ? `<div class="insp-sec">
             <div class="insp-sec-t">关联任务列表（按时间排序）</div>
             <div style="display:flex;gap:6px;flex-wrap:wrap">
               ${state.inspectorTasks
                 .map(
                   (t) =>
                     `<button type="button" class="btn-ctl ${t.task_id === detail.task_id ? "on" : ""}" data-open-task="${esc(t.task_id)}">${esc(t.task_id)} · ${esc(t.name)}</button>`
                 )
                 .join("")}
             </div>
           </div>`
        : "";

    const openedFromNode = state.inspectorNode;
    const nodeHtml = openedFromNode
      ? `<section class="insp-node">
          <div class="insp-node-t">节点</div>
          <div class="insp-node-name">${esc(openedFromNode.name || openedFromNode.id)}</div>
          ${openedFromNode.summary ? `<div class="insp-node-sum">${esc(openedFromNode.summary)}</div>` : ""}
        </section>`
      : "";

    const dispatches = detail.dispatches || [];
    const activeDisp = dispatches.find((d) => d.dispatch === state.selectedDispatch) || dispatches[dispatches.length - 1] || null;
    const dispStrip =
      dispatches.length > 0
        ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">
             ${dispatches
               .map(
                 (d) =>
                   `<button type="button" class="btn-ctl ${activeDisp && d.dispatch === activeDisp.dispatch ? "on" : ""}" data-select-dispatch="${d.dispatch}">派发 #${d.dispatch} (${esc(d.status)})</button>`
               )
               .join("")}
           </div>`
        : "";

    // The order stays in the reading view; the inspector shows what it is and where to open it
    const orderText = (activeDisp && activeDisp.order_md) || detail.order_md || "";
    const orderLines = orderText.split("\n");
    const orderEntry = orderText
      ? `<div class="doc-entry" data-read-open="order" data-read-dispatch="${activeDisp ? esc(activeDisp.dispatch) : ""}" title="在阅读视图中打开">
           <div class="de-t">${esc((orderLines.find((ln) => ln.trim()) || "").replace(/^#+\s*/, ""))}</div>
           <div class="de-s">${orderLines.length} 行${activeDisp ? ` · 派发 #${activeDisp.dispatch} · ${esc(STATUS_LABEL[activeDisp.status] || activeDisp.status)}` : ""}</div>
           <pre class="de-p">${esc(orderLines.slice(1).filter((ln) => ln.trim()).slice(0, 4).join("\n"))}</pre>
           <div class="de-go">打开全文 ›</div>
         </div>`
      : '<div class="ag-empty">（无工单文本）</div>';
    const delivs = detail.deliverables || [];
    const delivHtml =
      delivs.length > 0
        ? `<div class="file-pill-list">${delivs
            .map(
              (d) =>
                `<div class="file-row" ${
                  d.exists
                    ? `data-open-file="${esc(d.path)}" style="cursor:pointer" title="查看全文"`
                    : 'style="cursor:default"'
                }><span>${esc(d.path)}</span><span style="color:var(--dim-2)">${d.exists ? `${d.size_bytes} B · 查看全文` : "缺失"}</span></div>`
            )
            .join("")}</div>`
        : '<div style="color:var(--dim-2);font-size:12.5px">无独立文件交付项</div>';

    const changed = detail.changed_files || [];
    const changedHtml =
      changed.length > 0
        ? `<div class="file-pill-list">${changed
            .map(
              (f) => `
              <div class="file-row" data-open-diff="${esc(detail.task_id)}" data-diff-file="${esc(f.path)}">
                <span>${esc(f.path)}</span>
                <span><span class="add-num">+${f.additions}</span> <span class="del-num">−${f.deletions}</span> · 查看差异</span>
              </div>`
            )
            .join("")}</div>`
        : `<div style="color:var(--dim-2);font-size:12.5px">${
            detail.kind === "agent" && delivs.some((d) => d.exists)
              ? "单文件模式不产生 Git 差异：这一步的改动就是上面这些交付文件，点开可以看全文"
              : "没有记录到代码改动"
          }</div>`;

    const logText = detail.log_tail || "";
    const moreLogBtn = detail.has_more_log
      ? `<button type="button" class="btn-ctl" style="margin-top:8px" data-read-open="log" data-read-dispatch="">看全部（共 ${detail.log_total_lines} 行）</button>`
      : "";

    return `
        <div class="insp-head">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span class="insp-title">${esc(detail.task_id)} · ${esc(detail.name)}</span>
            <span class="chip ${esc(detail.status)}">${esc(STATUS_LABEL[detail.status] || detail.status)}</span>
          </div>
          <button type="button" class="btn-ic" data-close-inspector="1" title="关闭检查器">✕</button>
        </div>
        <div class="insp-body">
          ${nodeHtml}
          ${multiTaskStrip}
          <section class="insp-sec">
            <div class="kv-grid">
              <span class="k">角色 / 类型</span><span class="v">${esc(detail.role || detail.kind)}</span>
              <span class="k">派发次数</span><span class="v mono">#${esc(detail.dispatch_count || 0)}</span>
              <span class="k">开始时间</span><span class="v mono">${esc(fmtTime(detail.started_at))}</span>
              <span class="k">执行耗时</span><span class="v mono">${esc(fmtDuration(detail.duration))}</span>
            </div>
          </section>
          <section class="insp-sec">
            <div class="insp-sec-t">结果摘要</div>
            <div style="font-size:13px;color:var(--ink-2);overflow-wrap:anywhere">${esc(detail.error_message || detail.summary || "—")}</div>
            ${detail.matched_line ? `<pre class="code-box" style="margin-top:6px">${esc(detail.matched_line)}</pre>` : ""}
          </section>
          <section class="insp-sec">
            <div class="insp-sec-t">工单</div>
            ${dispStrip}
            ${orderEntry}
          </section>
          <section class="insp-sec">
            <div class="insp-sec-t">交付文件清单</div>
            ${delivHtml}
          </section>
          <section class="insp-sec">
            <div class="insp-sec-t">改动文件与代码差异</div>
            ${changedHtml}
            ${
              detail.apply_command
                ? `<div style="margin-top:8px;font-size:12px;color:var(--ink-2);overflow-wrap:anywhere">落地命令：<code class="mono">${esc(detail.apply_command)}</code></div>`
                : ""
            }
          </section>
          ${detail.kind === "script"
            ? `<section class="insp-sec">
                <div class="insp-sec-t">日志输出（最后 40 行）</div>
                <pre class="code-box">${esc(logText || "（暂无输出）")}</pre>
                ${moreLogBtn}
              </section>`
            : renderAgentRecord(detail, activeDisp)}
        </div>`;
  }

  function renderRunView() {
    const run = state.runData;
    if (!run) {
      return '<div class="col"><div class="empty">正在读取运行数据…</div></div>';
    }
    const theme = document.documentElement.getAttribute("data-theme") === "dark" ? "深色" : "浅色";
    const tabsHtml = TABS.map(([key, label]) => {
      const q = state.currentProject && !ARCHIVE ? `?project=${encodeURIComponent(state.currentProject)}` : "";
      const href = `#/run/${encodeURIComponent(run.run_id)}/${key}${q}`;
      return `<a class="tab-link ${state.currentTab === key ? "on" : ""}" href="${href}" data-tab-key="${key}">${label}</a>`;
    }).join("");

    let tabBody = "";
    if (state.currentTab === "overview") tabBody = renderOverviewTab(run);
    else if (state.currentTab === "process") tabBody = renderProcessTab(run);
    else if (state.currentTab === "charts") tabBody = renderChartsTab(run);
    else if (state.currentTab === "tables") tabBody = renderTablesTab(run);
    else tabBody = renderRecordsTab(run);

    let centerContent;
    if (state.diffState) centerContent = renderDiffOverlay();
    else if (state.readState) centerContent = renderReadOverlay();
    else centerContent = `<main class="main">${tabBody}</main>${renderInspector()}`;

    return `
      <div class="col">
        <header class="top">
          <div class="top-left">
            <span class="crumb"><b>${esc(run.project_name)}</b><span class="sep">›</span><b class="mono">${esc(run.run_id)}</b></span>
            <span class="method-badge">${esc(run.method_name)}</span>
            <span class="goal-text">${esc(run.goal || "")}</span>
          </div>
          <div class="top-right">
            <span class="chip top-status ${esc(run.status)}" title="${esc(run.status_sentence || STATUS_LABEL[run.status] || run.status)}"><span class="dot ${esc(run.status)}"></span><span class="chip-txt" title="${esc(run.status_sentence || STATUS_LABEL[run.status] || run.status)}">${esc(compactStatusText(run))}</span></span>
            <span class="mono">更新于 ${esc(fmtTime(run.updated_at))}</span>
            ${ARCHIVE ? "" : `<button type="button" class="btn-ctl ${state.autoRefresh ? "on" : ""}" data-toggle-refresh="1">自动刷新：${state.autoRefresh ? "开" : "关"}</button>`}
            <button type="button" class="btn-ctl" data-toggle-theme="1">主题：${theme}</button>
          </div>
        </header>
        <nav class="tabs">${tabsHtml}</nav>
        <div class="body-split">${centerContent}</div>
      </div>`;
  }

  // ---- What the user did to the page outlives a re-render ----
  // The page is drawn as one string. An element is found again after a redraw by its path from #app: its tag
  // and its position among its like-tagged siblings, which stays the same while the layout stays the same.
  function indexView(root) {
    const keys = new Map();
    const walk = (el, prefix) => {
      const seen = new Map();
      for (const child of el.children) {
        const n = seen.get(child.tagName) || 0;
        seen.set(child.tagName, n + 1);
        const key = `${prefix}/${child.tagName}:${n}`;
        keys.set(child, key);
        walk(child, key);
      }
    };
    walk(root, "");
    return keys;
  }

  // Where every scrolled element stands and whether every fold is open
  function captureView() {
    const root = document.getElementById("app");
    const view = { scrolls: [], opens: [] };
    if (!root) return view;
    const keys = indexView(root);
    for (const el of root.querySelectorAll("*")) {
      const key = keys.get(el);
      if (el.scrollTop || el.scrollLeft) view.scrolls.push([key, el.scrollTop, el.scrollLeft]);
      if (el.tagName === "DETAILS") view.opens.push([key, el.open]);
    }
    return view;
  }

  function restoreView(saved, only) {
    const root = document.getElementById("app");
    if (!root || !saved) return;
    const byKey = new Map();
    indexView(root).forEach((key, el) => byKey.set(key, el));
    for (const [key, top, left] of saved.scrolls) {
      if (only && !only.has(key)) continue;
      const el = byKey.get(key);
      if (el) {
        el.scrollTop = top;
        el.scrollLeft = left;
      }
    }
    for (const [key, open] of saved.opens) {
      if (only && !only.has(key)) continue;
      const el = byKey.get(key);
      if (el && el.tagName === "DETAILS") el.open = open;
    }
  }

  function taskRowSignature() {
    const row = ((state.runData && state.runData.all_tasks) || []).find((t) => t.task_id === state.selectedTaskId);
    return row ? JSON.stringify(row) : "";
  }

  // ``keep``: the same page again with new data, scroll positions and folds carried over. ``reset``: another
  // page, drawn from the top. ``return``: the diff or the reading view was closed; the page that was behind it
  // (``state.behind``) comes back where it was, while what stayed on screen, the sidebar, keeps where it is now.
  function renderChrome(mode = "keep", { folds = true } = {}) {
    const route = parseRoute();
    const root = document.getElementById("app");
    if (!root) return;
    const saved = mode === "reset" ? null : captureView();
    const behind = mode === "return" ? state.behind : null;
    state.behind = mode === "return" ? null : state.behind;
    if (behind) {
      // Only what the overlay had covered comes back from ``behind``: keys that are not on screen right now
      const onScreen = new Set(indexView(root).values());
      for (const list of [behind.scrolls, behind.opens]) {
        for (let i = list.length - 1; i >= 0; i--) {
          if (onScreen.has(list[i][0])) list.splice(i, 1);
        }
      }
    }
    root.innerHTML = renderSidebar(route.view) + (route.view === "run" ? renderRunView() : renderHomeView());
    restoreView(saved && folds ? saved : { scrolls: saved ? saved.scrolls : [], opens: [] });
    restoreView(behind);
    // Remember what is drawn, so a refresh can tell whether anything changed since
    state.runsSig = JSON.stringify(state.runs);
    state.runSig = route.view === "run" ? JSON.stringify(state.runData) : "";
    state.taskRowSig = route.view === "run" && state.selectedTaskId ? taskRowSignature() : "";
  }

  // The diff and the reading view cover the page; remember where that page was scrolled when the first opens
  function overlayOpening() {
    if (!state.diffState && !state.readState) state.behind = captureView();
  }

  // Leaving the page an overlay was opened on: nothing to come back to
  function forgetOverlays() {
    state.diffState = null;
    state.readState = null;
    state.behind = null;
  }

  // What is on screen that can still change while the run's own numbers do not: a task that has not finished
  // (the inspector shows its detail), the conversation or the job log open in the reading view
  function liveTargets() {
    const rs = state.readState;
    const row = ((state.runData && state.runData.all_tasks) || []).find((t) => t.task_id === state.selectedTaskId);
    const detail = rs ? state.taskDetailCache[rs.taskId] : null;
    return {
      task: Boolean(row) && !["done", "failed", "cancelled"].includes(row.status),
      transcript:
        rs && rs.kind === "transcript" && !ARCHIVE && state.agentRecords[`${rs.taskId}#${rs.dispatch}`]
          ? `${rs.taskId}#${rs.dispatch}`
          : "",
      log: Boolean(rs && rs.kind === "log" && !ARCHIVE && detail && detail.full_log_loaded),
    };
  }

  // Each of the three reads its source again and tells whether what it shows changed
  async function refreshOpenTask() {
    const tid = state.selectedTaskId;
    const old = state.taskDetailCache[tid];
    const fresh = await fetchTaskDetail(tid);
    if (!fresh) return false;
    if (old && old.full_log_loaded && !ARCHIVE) {
      const payload = await apiGet(`/api/job-log?${runQuery({ task_id: tid })}`);
      fresh.full_log = payload.log || "";
      fresh.full_log_loaded = true;
    }
    const rows = (state.runData && state.runData.all_tasks) || [];
    state.inspectorTasks = state.inspectorTasks.map((t) => rows.find((r) => r.task_id === t.task_id) || t);
    return JSON.stringify(old) !== JSON.stringify(fresh);
  }

  async function refreshOpenTranscript(key) {
    const [tid, dispatch] = key.split("#");
    const old = state.agentRecords[key];
    const fresh = await apiGet(`/api/agent-transcript?${runQuery({ task_id: tid, dispatch })}`);
    state.agentRecords[key] = fresh;
    return JSON.stringify(old) !== JSON.stringify(fresh);
  }

  async function refreshOpenLog() {
    const detail = state.taskDetailCache[state.readState.taskId];
    const payload = await apiGet(`/api/job-log?${runQuery({ task_id: state.readState.taskId })}`);
    if ((payload.log || "") === (detail.full_log || "")) return false;
    detail.full_log = payload.log || "";
    return true;
  }

  function matchTasksByRef(refObj) {
    const all = (state.runData && state.runData.all_tasks) || [];
    if (!refObj || typeof refObj !== "object") return all;
    return all.filter((t) => {
      if (refObj.name && t.name !== refObj.name) return false;
      if (refObj.meta && typeof refObj.meta === "object") {
        const tm = t.meta || {};
        for (const [k, v] of Object.entries(refObj.meta)) {
          if (String(tm[k]) !== String(v)) return false;
        }
      }
      return true;
    });
  }

  function taskChronoKey(t) {
    const ts = Number(t.created_at || t.started_at || 0);
    const m = /(\d+)/.exec(String(t.task_id || ""));
    return [Number.isFinite(ts) ? ts : 0, m ? Number(m[1]) : 0, String(t.task_id || "")];
  }

  function chooseInspectorTask(tasks, preferredStatus) {
    // running / failed hints point at the active or broken task itself (script or agent)
    if (preferredStatus === "running" || preferredStatus === "failed") {
      const hit = tasks.filter((x) => x.status === preferredStatus);
      if (hit.length > 0) return hit[hit.length - 1];
    }
    // Otherwise prefer the latest agent task so its order, deliverables and worktree diff show immediately
    const agents = tasks.filter((x) => x.kind === "agent");
    if (agents.length > 0) {
      const doneAgents = agents.filter((x) => x.status === "done");
      return (doneAgents.length > 0 ? doneAgents : agents)[(doneAgents.length > 0 ? doneAgents : agents).length - 1];
    }
    const statusMatched = preferredStatus ? tasks.filter((x) => x.status === preferredStatus) : [];
    return statusMatched.length > 0 ? statusMatched[statusMatched.length - 1] : tasks[tasks.length - 1];
  }

  // Keep the canvas and the sliding aside mounted while the task's detail loads.
  function updateInspector() {
    const panel = document.getElementById("inspector");
    if (!panel) return;
    panel.hidden = panel.inert = !state.selectedTaskId;
    if (state.selectedTaskId) panel.innerHTML = inspectorContent();
    state.taskRowSig = state.selectedTaskId ? taskRowSignature() : "";
  }

  async function showInspectorTask(tid, node) {
    state.selectedTaskId = tid;
    state.selectedDispatch = null;
    state.inspectorNode = node;
    forgetOverlays();
    updateInspector();
    const row = ((state.runData && state.runData.all_tasks) || []).find((t) => t.task_id === tid);
    const cached = state.taskDetailCache[tid];
    if (
      cached &&
      (ARCHIVE ||
        !row ||
        (cached.status === row.status && Number(cached.dispatch_count || 0) === Number(row.dispatch_count || 0)))
    ) {
      return;
    }
    const detail = await fetchTaskDetail(tid);
    if (ARCHIVE && detail) state.taskDetailCache[tid] = detail;
    if (detail && state.selectedTaskId === tid) updateInspector();
  }

  async function openInspectorForTasks(rawTasks, preferredStatus, node = null) {
    if (!rawTasks || rawTasks.length === 0) return;
    const tasks = rawTasks.slice().sort((a, b) => {
      const ka = taskChronoKey(a);
      const kb = taskChronoKey(b);
      return ka[0] - kb[0] || ka[1] - kb[1] || (ka[2] < kb[2] ? -1 : ka[2] > kb[2] ? 1 : 0);
    });
    state.inspectorTasks = tasks;
    const chosen = chooseInspectorTask(tasks, preferredStatus);
    await showInspectorTask(chosen.task_id, node);
  }

  document.addEventListener("click", async (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;

    // 1. Clickable chart legend toggle
    const lgSpan = t.closest(".glegend span[data-target]");
    if (lgSpan) {
      const targetLayer = lgSpan.getAttribute("data-target");
      const card = lgSpan.closest(".gcard, .canvas-card");
      if (card && targetLayer) {
        lgSpan.classList.toggle("is-off");
        card.querySelectorAll(`[data-layer="${targetLayer}"]`).forEach((g) => g.classList.toggle("layer-off"));
      }
      return;
    }

    // 2. Method table "看全部" row toggle
    const moreRowsBtn = t.closest("[data-toggle-rows]");
    if (moreRowsBtn) {
      const scope = moreRowsBtn.closest(".gcard") || moreRowsBtn.closest(".twrap");
      if (scope) {
        const extras = scope.querySelectorAll('[data-extra-row="1"]');
        const expanding = extras.length > 0 && extras[0].hasAttribute("hidden");
        extras.forEach((tr) => {
          if (expanding) tr.removeAttribute("hidden");
          else tr.setAttribute("hidden", "");
        });
        const total = moreRowsBtn.getAttribute("data-total") || extras.length + 10;
        const nextText = expanding ? "收起多余行" : `看全部（共 ${total} 行）`;
        scope.querySelectorAll("[data-toggle-rows]").forEach((btn) => {
          btn.textContent = nextText;
        });
      }
      return;
    }

    // 3. Process SVG node click (data-ref)
    const refNode = t.closest("[data-ref]");
    if (refNode) {
      try {
        const refObj = JSON.parse(refNode.getAttribute("data-ref") || "{}");
        const statusHint =
          refNode.getAttribute("data-step-status") || refNode.getAttribute("data-node-state") || null;
        const matched = matchTasksByRef(refObj);
        if (matched.length > 0) {
          await openInspectorForTasks(matched, statusHint, {
            id: refNode.getAttribute("data-node-id") || "",
            name: refNode.getAttribute("data-node-name") || "",
            summary: refNode.getAttribute("data-node-summary") || "",
          });
        }
      } catch (_) {}
      return;
    }

    // 4. Open single task in Inspector
    const openTaskEl = t.closest("[data-open-task]");
    if (openTaskEl) {
      const tid = openTaskEl.getAttribute("data-open-task");
      if (tid) {
        if (!state.inspectorTasks.some((x) => x.task_id === tid)) {
          const found = ((state.runData && state.runData.all_tasks) || []).filter((x) => x.task_id === tid);
          state.inspectorTasks = found;
        }
        await showInspectorTask(tid, null);
      }
      return;
    }

    if (t.closest("[data-close-inspector]")) {
      state.selectedTaskId = null;
      state.inspectorTasks = [];
      state.inspectorNode = null;
      updateInspector();
      return;
    }

    const dispBtn = t.closest("[data-select-dispatch]");
    if (dispBtn) {
      state.selectedDispatch = Number(dispBtn.getAttribute("data-select-dispatch"));
      renderChrome();
      return;
    }

    // 5. Open something of the open task in the reading view: a work order, the agent's conversation, the job log
    const readTrigger = t.closest("[data-read-open]");
    if (readTrigger) {
      const kind = readTrigger.getAttribute("data-read-open");
      const rawNo = readTrigger.getAttribute("data-read-dispatch");
      const dispatch = rawNo ? Number(rawNo) : null;
      const tid = state.selectedTaskId;
      const cur = state.readState;
      if (
        kind &&
        tid &&
        !(cur && cur.kind === kind && cur.dispatch === dispatch && cur.taskId === tid && t.closest(".read-files"))
      ) {
        overlayOpening();
        state.readState = { kind, taskId: tid, dispatch, raw: false, expandAll: undefined };
        if (kind === "transcript" && !state.agentRecords[`${tid}#${dispatch}`]) {
          if (ARCHIVE) {
            const byTask = (ARCHIVE.transcripts && ARCHIVE.transcripts[tid]) || {};
            state.agentRecords[`${tid}#${dispatch}`] = byTask[String(dispatch)] || { found: false, messages: [] };
          } else {
            state.agentRecords[`${tid}#${dispatch}`] = await apiGet(
              `/api/agent-transcript?${runQuery({ task_id: tid, dispatch: String(dispatch) })}`
            );
          }
        }
        if (kind === "log") {
          const detail = state.taskDetailCache[tid];
          if (detail && !detail.full_log_loaded) {
            if (ARCHIVE) {
              detail.full_log_loaded = Boolean(detail.full_log);
            } else {
              const payload = await apiGet(`/api/job-log?${runQuery({ task_id: tid })}`);
              detail.full_log = payload.log || "";
              detail.full_log_loaded = true;
            }
          }
        }
        renderChrome(); // another document: its pane starts at the top, the rest of the page stays where it is
        const pane = document.getElementById("read-pane");
        if (pane) pane.scrollTop = 0;
      }
      return;
    }

    if (t.closest("[data-close-read]")) {
      state.readState = null;
      renderChrome("return");
      return;
    }

    const rawBtn = t.closest("[data-read-raw]");
    if (rawBtn && state.readState) {
      state.readState.raw = rawBtn.getAttribute("data-read-raw") === "1";
      renderChrome();
      return;
    }

    const expandBtn = t.closest("[data-read-expand]");
    if (expandBtn && state.readState) {
      state.readState.expandAll = expandBtn.getAttribute("data-read-expand") === "1";
      renderChrome("keep", { folds: false });
      return;
    }

    const jumpBtn = t.closest("[data-read-jump]");
    if (jumpBtn) {
      const target = document.getElementById(`ag-${jumpBtn.getAttribute("data-read-jump")}`);
      if (target) {
        if (target.tagName === "DETAILS") target.open = true;
        target.scrollIntoView({ block: "start" });
        target.classList.remove("flash");
        void target.offsetWidth; // start the highlight again
        target.classList.add("flash");
      }
      return;
    }

    // 5b. Open one delivered file in full (a task without a Git diff)
    const fileTrigger = t.closest("[data-open-file]");
    if (fileTrigger) {
      const relPath = fileTrigger.getAttribute("data-open-file");
      const tid = state.selectedTaskId;
      if (relPath && tid) {
        let content = "";
        if (ARCHIVE) {
          const byTask = (ARCHIVE.files && ARCHIVE.files[tid]) || {};
          content = byTask[relPath] || "（离线归档中未包含该文件）";
        } else {
          const res = await apiGet(`/api/file?${runQuery({ task_id: tid, path: relPath })}`);
          content = res.content || "";
        }
        overlayOpening();
        state.diffState = {
          taskId: tid,
          data: { files: [{ path: relPath, additions: 0, deletions: 0, hunks: [] }] },
          selectedFile: relPath,
          mode: "unified",
          fullFileContent: content,
          fileOnly: true,
        };
        renderChrome();
      }
      return;
    }

    // 6. Open Code Diff View
    const diffTrigger = t.closest("[data-open-diff]");
    if (diffTrigger) {
      const tid = diffTrigger.getAttribute("data-open-diff");
      const fileHint = diffTrigger.getAttribute("data-diff-file");
      if (tid) {
        const diffData = await fetchTaskDiff(tid);
        const firstPath = fileHint || (diffData.files && diffData.files[0] && diffData.files[0].path) || null;
        overlayOpening();
        state.diffState = {
          taskId: tid,
          data: diffData,
          selectedFile: firstPath,
          mode: "unified",
          fullFileContent: null,
        };
        renderChrome();
      }
      return;
    }

    const selDiffFile = t.closest("[data-select-diff-file]");
    if (selDiffFile && state.diffState) {
      const nextFile = selDiffFile.getAttribute("data-select-diff-file");
      state.diffState.selectedFile = nextFile;
      if (state.diffState.fileOnly) {
        if (nextFile) {
          if (ARCHIVE) {
            const byTask = (ARCHIVE.files && ARCHIVE.files[state.diffState.taskId]) || {};
            state.diffState.fullFileContent = byTask[nextFile] || "（离线归档中未包含该文件）";
          } else {
            const res = await apiGet(`/api/file?${runQuery({ task_id: state.diffState.taskId, path: nextFile })}`);
            state.diffState.fullFileContent = res.content || "";
          }
        }
      } else {
        state.diffState.fullFileContent = null;
      }
      renderChrome();
      return;
    }

    const diffModeBtn = t.closest("[data-diff-mode]");
    if (diffModeBtn && state.diffState) {
      if (!state.diffState.fileOnly) {
        state.diffState.mode = diffModeBtn.getAttribute("data-diff-mode") || "unified";
        state.diffState.fullFileContent = null;
      }
      renderChrome();
      return;
    }

    const openFullFileBtn = t.closest("[data-open-full-file]");
    if (openFullFileBtn && state.diffState) {
      const relPath = openFullFileBtn.getAttribute("data-open-full-file");
      if (relPath) {
        if (ARCHIVE) {
          const byTask = (ARCHIVE.files && ARCHIVE.files[state.diffState.taskId]) || {};
          state.diffState.fullFileContent = byTask[relPath] || "（离线归档中未包含该完整文件文本）";
        } else {
          const q = new URLSearchParams({
            run_id: state.currentRunId,
            task_id: state.diffState.taskId,
            path: relPath,
          });
          if (state.currentProject) q.set("project", state.currentProject);
          const res = await apiGet(`/api/file?${q.toString()}`);
          state.diffState.fullFileContent = res.content || "";
        }
        renderChrome();
      }
      return;
    }

    if (t.closest("[data-close-full-file]") && state.diffState) {
      state.diffState.fullFileContent = null;
      renderChrome();
      return;
    }

    if (t.closest("[data-close-diff]")) {
      state.diffState = null;
      renderChrome("return");
      return;
    }

    // 7. Navigation & Controls
    if (t.closest("[data-toggle-theme]")) {
      toggleTheme();
      return;
    }
    if (t.closest("[data-toggle-side]")) {
      state.sidebarCollapsed = !state.sidebarCollapsed;
      renderChrome();
      return;
    }
    if (t.closest("[data-toggle-refresh]")) {
      state.autoRefresh = !state.autoRefresh;
      renderChrome();
      return;
    }

    const homeFilterBtn = t.closest("[data-home-filter]");
    if (homeFilterBtn) {
      state.homeFilter = homeFilterBtn.getAttribute("data-home-filter") || "all";
      forgetOverlays();
      location.hash = "#/home";
      renderChrome();
      return;
    }

    const gotoRunEl = t.closest("[data-goto-run]");
    if (gotoRunEl) {
      const rid = gotoRunEl.getAttribute("data-goto-run");
      const pid = gotoRunEl.getAttribute("data-goto-proj");
      if (rid) {
        state.currentRunId = rid;
        state.currentProject = pid || null;
        state.selectedTaskId = null;
        syncRunCacheScope(state.currentProject, state.currentRunId);
        forgetOverlays();
        const q = pid && !ARCHIVE ? `?project=${encodeURIComponent(pid)}` : "";
        location.hash = `#/run/${encodeURIComponent(rid)}/overview${q}`;
      }
      return;
    }

    const switchTabEl = t.closest("[data-switch-tab]");
    if (switchTabEl && state.currentRunId) {
      ev.preventDefault();
      const tab = switchTabEl.getAttribute("data-switch-tab") || "overview";
      forgetOverlays();
      const q = state.currentProject && !ARCHIVE ? `?project=${encodeURIComponent(state.currentProject)}` : "";
      location.hash = `#/run/${encodeURIComponent(state.currentRunId)}/${tab}${q}`;
      return;
    }

    const tfBtn = t.closest("[data-task-filter]");
    if (tfBtn) {
      state.taskFilter = tfBtn.getAttribute("data-task-filter") || "all";
      renderChrome();
      return;
    }

    const efBtn = t.closest("[data-event-filter]");
    if (efBtn) {
      state.eventFilter = efBtn.getAttribute("data-event-filter") || "all";
      renderChrome();
    }
  });

  async function syncRouteAndRender() {
    const route = parseRoute();
    if (route.view === "run") {
      await loadCurrentRun();
    }
    renderChrome("reset"); // another page or tab: it starts at the top
  }

  window.addEventListener("hashchange", () => {
    forgetOverlays();
    syncRouteAndRender();
  });

  // A held pointer button is a scrollbar drag or a text selection. A refresh that has something new waits for it
  // to be released instead of replacing the page under the user's hand.
  const pointerReleased = () => {
    state.pointerHeld = false;
    if (!state.renderPending) return;
    state.renderPending = false;
    renderChrome();
  };
  document.addEventListener("pointerdown", () => {
    state.pointerHeld = true;
  }, true);
  document.addEventListener("pointerup", pointerReleased, true);
  document.addEventListener("pointercancel", pointerReleased, true);
  window.addEventListener("blur", pointerReleased);
  // A release that happened outside the window is seen at the next movement over the page
  document.addEventListener("pointermove", (ev) => {
    if (state.pointerHeld && ev.buttons === 0) pointerReleased();
  }, true);

  // Esc closes the reading view or the diff and brings back the page behind it
  document.addEventListener("keydown", (ev) => {
    if (ev.key !== "Escape") return;
    if (state.readState) {
      state.readState = null;
      renderChrome("return");
    } else if (state.diffState) {
      state.diffState = null;
      renderChrome("return");
    }
  });

  async function boot() {
    initTheme();
    await loadProjects();
    await syncRouteAndRender();
    if (!ARCHIVE) {
      state.refreshTimer = setInterval(async () => {
        if (!state.autoRefresh || state.diffState) return;
        try {
          await loadProjects();
          const route = parseRoute();
          if (route.view === "run") {
            await loadCurrentRun();
          }
          // Nothing new since the page was drawn, and nothing on screen that can still change: leave it alone,
          // scroll positions and folds included
          const runsChanged = JSON.stringify(state.runs) !== state.runsSig;
          const runChanged = route.view === "run" && JSON.stringify(state.runData) !== state.runSig;
          const taskChanged = route.view === "run" && state.selectedTaskId && taskRowSignature() !== state.taskRowSig;
          const live = route.view === "run" ? liveTargets() : { task: false, transcript: "", log: false };
          if (!runsChanged && !runChanged && !taskChanged && !live.task && !live.transcript && !live.log) return;
          if (state.pointerHeld) {
            state.renderPending = true;
            return;
          }
          let changed = runsChanged || runChanged || taskChanged;
          if (taskChanged || live.task) changed = (await refreshOpenTask()) || changed;
          if (live.transcript) changed = (await refreshOpenTranscript(live.transcript)) || changed;
          if (live.log) changed = (await refreshOpenLog()) || changed;
          if (changed) renderChrome();
        } catch (_) {}
      }, 4000);
    }
  }

  boot();
})();
