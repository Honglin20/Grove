/* Grove dashboard: the archive download.
   The control in the top bar that saves a run as one page to open offline. Building that page takes the daemon
   a moment (it reads every task of the run), so the control says how far along it is, cannot be asked twice for
   the same build, and says so when the build failed. */
(function (G) {
  "use strict";
  const { esc, route, store, api, icon, ARCHIVE } = G;

  // What the download of a run's archive is doing, by run. The daemon builds a run's page once however many ask
  // for it; kept apart from the page, so that the refreshes while the page is built find it, and so does the
  // person coming back to the run.
  // ``phase``: "building" (the daemon is reading the run), "saving" (the file is on its way), "failed"
  const jobs = new Map();
  const POLL_MS = 400;
  const SAVED_MS = 1500;

  const said = (job) => (job.total ? `正在归档 ${job.done}/${job.total} 个任务` : "正在生成归档…");

  // The control as the top bar draws it for ``run``
  const IDLE = `<button type="button" class="btn-ctl" data-archive-start title="把这次运行存成一个可以离线打开的网页">${icon("download", 15)}下载归档</button>`;

  function control(run) {
    const job = jobs.get(G.shell.runKeyOf(run));
    if (!job) return IDLE;
    if (job.phase === "building") {
      const part = job.total ? Math.min(100, Math.round((100 * job.done) / job.total)) : 0;
      return `<button type="button" class="btn-ctl is-busy" data-archive-busy aria-live="polite" disabled title="归档生成后自动保存"><i class="spin" aria-hidden="true"></i><span data-archive-said">${said(job)}</span><span class="ctl-bar" aria-hidden="true"><i data-archive-bar style="width:${part}%"></i></span></button>`;
    }
    if (job.phase === "saving") {
      return `<button type="button" class="btn-ctl" disabled>${icon("check", 15)}归档已生成，正在保存</button>`;
    }
    if (job.phase === "failed") {
      return `<button type="button" class="btn-ctl" data-archive-start title="${esc(job.error)}">${icon("alert", 15)}归档失败，重试</button>`;
    }
    return IDLE;
  }

  // How far along the build is goes onto the control where it stands; the page is not drawn again for it (it is
  // drawn again at every refresh, and reads the same)
  function paint(job) {
    const el = document.querySelector("[data-archive-busy]");
    if (!el) return;
    const label = el.querySelector("[data-archive-said]");
    if (label && label.textContent !== said(job)) label.textContent = said(job);
    const bar = el.querySelector("[data-archive-bar]");
    if (bar && job.total) bar.style.width = `${Math.min(100, Math.round((100 * job.done) / job.total))}%`;
  }

  function save(url) {
    const a = document.createElement("a");
    a.href = url;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }

  // The daemon starts building the page at the first ask; the page asks how far along it is until the page is
  // built, then asks for the download itself, which is answered from the page built. A second click while the
  // build is under way changes nothing
  async function start() {
    const run = store.run;
    if (!run || ARCHIVE) return;
    const key = G.shell.runKeyOf(run);
    if ((jobs.get(key) || {}).phase === "building") return;
    const project = route.current.project || run.project_id || null;
    const runId = run.run_id;
    const job = { phase: "building", done: 0, total: 0, error: "" };
    jobs.set(key, job);
    G.redraw();
    try {
      let state = await api.archiveStatus(runId, project, true);
      while (state.state === "building") {
        job.done = Number(state.done) || 0;
        job.total = Number(state.total) || 0;
        paint(job);
        await new Promise((resolve) => setTimeout(resolve, POLL_MS));
        state = await api.archiveStatus(runId, project);
      }
      if (state.state !== "ready") throw new Error("原因在启动看板的 Grove 进程的输出里");
      job.phase = "saving";
      G.redraw();
      save(api.archiveUrl(runId, project));
      // The browser does not say when it has saved a file: the control rests a moment, then offers the download
      // again, as if nothing had been asked
      setTimeout(() => {
        if (job.phase !== "saving") return;
        jobs.delete(key);
        G.redraw();
      }, SAVED_MS);
    } catch (err) {
      job.phase = "failed";
      job.error = `归档没有生成：${(err && err.message) || "未知原因"}。再点一次重试。`;
      G.redraw();
    }
  }

  G.onClick("[data-archive-start]", start);
  G.archive = { control, start, jobs };
})(window.Grove);
