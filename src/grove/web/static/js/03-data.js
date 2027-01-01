/* Grove dashboard: reading the data.
   The connection to the server and its state, the reads themselves (with ETags, so an unchanged answer costs
   nothing), the widths the drawings are laid out for, and the quiet polling that keeps the page current while
   it is visible. */
(function (G) {
  "use strict";

  const { store } = G;

  // ---------- the connection ----------

  const net = { online: true, lastOk: 0, error: "", status: 0 };

  const etagCache = new Map();

  // How long one read may take. A read the server never answers (it is busy for minutes with something else,
  // the connection went without a word) must not keep the quiet polling waiting on it for good: the read is
  // given up, the page says so, and the next tick asks again
  const READ_TIMEOUT_MS = 45000;

  // One read, answered with the data; the errors are thrown after the page was told what kind it was
  async function readJSON(url, hit, signal) {
    let res;
    try {
      res = await fetch(url, {
        cache: "no-store",
        signal,
        headers: hit && hit.etag ? { "If-None-Match": hit.etag } : {},
      });
    } catch (err) {
      if (!signal.aborted) netOffline(err && err.message ? err.message : "网络错误");
      throw err;
    }
    if (res.status === 304 && hit) {
      netOk();
      return hit.data;
    }
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      const err = new Error((body && body.error) || `HTTP ${res.status}`);
      err.status = res.status;
      // A run that is not there is an answer, not a broken connection; the server failing to answer is both
      if (res.status >= 500) netOffline(err.message);
      else netOk();
      throw err;
    }
    const data = await res.json();
    etagCache.set(url, { etag: res.headers.get("ETag") || "", data });
    netOk();
    return data;
  }

  async function getJSON(url) {
    const hit = etagCache.get(url);
    const guard = new AbortController();
    const timer = setTimeout(() => guard.abort(), READ_TIMEOUT_MS);
    try {
      return await readJSON(url, hit, guard.signal);
    } catch (err) {
      if (guard.signal.aborted && !(err && err.status)) {
        const late = new Error(`服务器 ${READ_TIMEOUT_MS / 1000} 秒没有回答`);
        netOffline(late.message);
        throw late;
      }
      throw err;
    } finally {
      clearTimeout(timer);
    }
  }

  function netOk() {
    net.status = 0;
    net.error = "";
    const was = net.online;
    net.online = true;
    net.lastOk = Date.now();
    if (!was) G.emit("net");
  }

  function netOffline(message) {
    const was = net.online;
    net.online = false;
    net.error = String(message || "");
    if (was || !net.error) G.emit("net");
  }

  function qs(obj) {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(obj)) {
      if (v === undefined || v === null || v === "" || v === false) continue;
      p.set(k, String(v));
    }
    return p.toString();
  }

  // The address of a read about the run the page is on
  function runParams(extra) {
    const r = G.route.current || G.route.parse();
    return qs({ run_id: r.runId, project: r.project, ...extra });
  }

  // ---------- the widths the drawings are laid out for ----------

  // A drawing is laid out in units and shown at 12/11 px per unit (``grove.plot.charts.TEXT_SCALE``): 11 units
  // of text are 12 px on the page.
  const CARD_PAD_X = 48; // a chart card's left and right padding together, in px
  const GRID_GAP = 16; // between two half-width cards, in px

  const CARD_CHROME_X = CARD_PAD_X + 2; // 48px horizontal padding + 2px border per .gcard
  const layout = { full: 1000, half: 460, page: 860, used: "", width: 1000 };
  function measureLayout() {
    const main = document.querySelector("main.main");
    let width = main ? main.clientWidth - 48 : window.innerWidth - 300;
    if (!(width > 480)) width = 1000;
    width = Math.min(width, 1760); // the content column is not laid out wider than this
    const half = Math.max(240, Math.floor(((width - GRID_GAP) / 2 - CARD_CHROME_X) / G.TEXT_SCALE));
    const full = Math.max(480, Math.floor((width - CARD_CHROME_X) / G.TEXT_SCALE));
    layout.full = Math.min(full, 2600);
    layout.half = Math.min(half, 1300);
    // A node's or a task's page is laid out no wider than 1280 px (``.container.page``), its one chart a card
    // spanning all of it
    const page = Math.max(480, Math.floor((Math.min(width, 1280) - CARD_PAD_X - 2) / G.TEXT_SCALE));
    layout.page = Math.min(page, 2600);
    layout.width = width; // how many pixels the content column has inside its padding
  }

  // ---------- the reads ----------

  // The run as the server last gave it, and what was made of it for the page. A read that is answered 「not
  // changed」 gives the very object the page already holds, so a tick that found nothing moved has the page
  // see nothing moved and draw nothing. (Before, the canvas put back in made a new object every time: every
  // tick drew the whole page again for a change there was not.)
  const runRead = { data: null, result: null };

  // The server left the canvas out when the page said it has one: it is put back from the run on screen
  function withCanvasOf(data, prev) {
    if (
      data &&
      data.process_canvas &&
      data.process_canvas.unchanged &&
      prev &&
      prev.process_canvas &&
      prev.process_canvas.svg_html
    ) {
      return {
        ...data,
        process_canvas: {
          ...data.process_canvas,
          svg_html: prev.process_canvas.svg_html,
          lane_views: data.process_canvas.lane_views || prev.process_canvas.lane_views,
          unchanged: false,
        },
      };
    }
    return data;
  }

  async function readRun(opts) {
    if (G.ARCHIVE) return G.ARCHIVE.run;
    layout.used = `${layout.full}x${layout.half}`;
    const haveCanvas = opts && opts.haveCanvas ? String(opts.haveCanvas) : "";
    const prev = store.run;
    const data = await getJSON(`/api/run?${runParams({ w: layout.full, hw: layout.half, have_canvas: haveCanvas })}`);
    if (data !== runRead.data) runRead.result = withCanvasOf(data, prev);
    runRead.data = data;
    return runRead.result;
  }

  const api = {
    projects() {
      if (G.ARCHIVE)
        return Promise.resolve({
          projects: [{ project_id: "archive", project_name: G.ARCHIVE.run.project_name }],
          runs: [G.ARCHIVE.home_row],
        });
      return getJSON("/api/projects");
    },
    run: readRun,
    // One of the documents a run was started from: what it is for, its research note, spec, evaluator, config
    runDoc(docId) {
      if (G.ARCHIVE) return Promise.resolve((G.ARCHIVE.run_docs || {})[docId] || null);
      return getJSON(`/api/run-doc?${runParams({ doc: docId })}`);
    },
    task(taskId) {
      if (G.ARCHIVE) return Promise.resolve((G.ARCHIVE.tasks_detail || {})[taskId] || null);
      return getJSON(`/api/task?${runParams({ task_id: taskId, w: layout.page })}`);
    },
    log(taskId) {
      if (G.ARCHIVE) {
        const detail = (G.ARCHIVE.tasks_detail || {})[taskId];
        return Promise.resolve(
          detail && detail.log_full
            ? detail.log_full
            : { log: detail ? detail.log_tail || "" : "", total_lines: 0, start_line: 1, truncated: false },
        );
      }
      return getJSON(`/api/job-log?${runParams({ task_id: taskId })}`);
    },
    transcript(taskId, dispatch) {
      if (G.ARCHIVE) {
        const byTask = (G.ARCHIVE.transcripts || {})[taskId] || {};
        return Promise.resolve(byTask[String(dispatch)] || { found: false, messages: [] });
      }
      return getJSON(`/api/agent-transcript?${runParams({ task_id: taskId, dispatch })}`);
    },
    file(taskId, path, source) {
      if (G.ARCHIVE) {
        const byTask = (G.ARCHIVE.files || {})[taskId] || {};
        return Promise.resolve({ path, content: byTask[path] || "", archived: path in byTask });
      }
      return getJSON(`/api/file?${runParams({ task_id: taskId, path, source: source || null })}`);
    },
    nodePanels(nodeId) {
      if (G.ARCHIVE) {
        const hit = (G.ARCHIVE.node_panels || {})[nodeId];
        return Promise.resolve(hit || { node_id: nodeId, found: false, panels: [], issues: [] });
      }
      const id = String(nodeId || "");
      if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(id) || id.includes("..")) {
        return Promise.resolve({ node_id: nodeId, found: false, panels: [], issues: [] });
      }
      return getJSON(`/api/node-panels?${runParams({ node_id: nodeId, w: layout.page, hw: layout.half })}`);
    },
    taskPreview(taskId, relPath) {
      if (G.ARCHIVE) {
        const byTask = (G.ARCHIVE.files || {})[taskId] || {};
        if (!(relPath in byTask)) return Promise.resolve({ kind: "missing", path: relPath });
        return Promise.resolve({ kind: "text", path: relPath, content: byTask[relPath] });
      }
      return getJSON(`/api/task-preview?${runParams({ task_id: taskId, path: relPath })}`);
    },
    mediaSrc(taskId, relPath) {
      if (!taskId || !relPath) return "";
      if (G.ARCHIVE) {
        const entry = (G.ARCHIVE.media_data || {})[`${taskId}|${relPath}`];
        return entry && entry.data_uri ? entry.data_uri : "";
      }
      return `/api/task-media?${runParams({ task_id: taskId, path: relPath })}`;
    },
    fileNameOf(relPath) {
      const parts = String(relPath || "")
        .replace(/\\/g, "/")
        .split("/")
        .filter(Boolean);
      return parts.length ? parts[parts.length - 1] : "download";
    },
    fileDownloadUrl(taskId, relPath, source) {
      if (!taskId || !relPath) return "";
      if (G.ARCHIVE) {
        const media = (G.ARCHIVE.media_data || {})[`${taskId}|${relPath}`];
        if (media && media.data_uri) return media.data_uri;
        const byTask = (G.ARCHIVE.files || {})[taskId] || {};
        return Object.hasOwn(byTask, relPath) ? "#archive-dl" : "";
      }
      return `/api/file?${runParams({ task_id: taskId, path: relPath, source: source || null, raw: 1 })}`;
    },
    workFileDownloadUrl(relPath) {
      if (!relPath || G.ARCHIVE) return "";
      return `/api/file?${runParams({ source: "work", path: relPath, raw: 1 })}`;
    },
    patchDownloadUrl(taskId) {
      if (!taskId || G.ARCHIVE) return "";
      return `/api/file?${runParams({ task_id: taskId, patch: 1, raw: 1 })}`;
    },
    runDocDownloadUrl(docId) {
      if (!docId) return "";
      if (G.ARCHIVE) return Object.hasOwn(G.ARCHIVE.run_docs || {}, docId) ? "#archive-doc-dl" : "";
      return `/api/run-doc?${runParams({ doc: docId, raw: 1 })}`;
    },
    compare(specs) {
      return getJSON(`/api/compare?${qs({ runs: specs.join(",") })}`);
    },
    archiveUrl(runId, project) {
      return G.ARCHIVE ? "" : `/api/archive?${qs({ run_id: runId, project })}`;
    },
    // How far along the daemon is with building the run's archive; the build is started by the first ask, and
    // made anew after a failure for an ask with ``retry``
    archiveStatus(runId, project, retry = false) {
      return getJSON(`/api/archive-build?${qs({ run_id: runId, project, retry: retry ? 1 : null })}`);
    },
    logDownloadUrl(taskId) {
      return G.ARCHIVE ? "" : `/api/job-log?${runParams({ task_id: taskId, raw: 1 })}`;
    },
  };

  // The name a file is saved under from a node's page: the node and the step it came from, then the file's own
  // name, so that the Downloads folder says where a file is from
  // An id keeps its letters, digits, dots, underscores and hyphens; anything else in it becomes one hyphen
  const safeIdPart = (part) =>
    String(part || "")
      .replace(/[^A-Za-z0-9._-]+/g, "-")
      .replace(/^-+|-+$/g, "");

  function nodeFileName(nodeId, taskId, relPath) {
    return [safeIdPart(nodeId), safeIdPart(taskId), api.fileNameOf(relPath)].filter(Boolean).join("_");
  }

  function fileDownloadLink(taskId, relPath, opts = {}) {
    const url = api.fileDownloadUrl(taskId, relPath, opts.source);
    if (!url) return "";
    const name = opts.name || api.fileNameOf(relPath);
    const tip = opts.title || `下载 ${relPath}`;
    const iconOnly = Boolean(opts.iconOnly);
    const label = opts.label === undefined ? "下载" : opts.label;
    const inner = iconOnly ? G.icon("download", 14) : `${G.icon("download", 13)}${G.esc(label)}`;
    const aria = iconOnly ? ` aria-label="${G.esc(tip)}"` : "";
    return `<a class="${opts.cls || "btn-ctl"}" href="${G.esc(url)}" download="${G.esc(name)}" data-file-dl="${G.esc(`${taskId}|${relPath}`)}" title="${G.esc(tip)}"${aria}>${inner}</a>`;
  }

  function triggerBlobDownload(name, text) {
    const blob = new Blob([String(text ?? "")], { type: "application/octet-stream" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = name || "download";
    document.body.appendChild(a);
    a.click();
    setTimeout(() => {
      URL.revokeObjectURL(a.href);
      a.remove();
    }, 1000);
  }

  function onArchiveFileDownload(el, _t, ev) {
    if (!G.ARCHIVE) return;
    const href = el.getAttribute("href") || "";
    if (href.startsWith("data:")) return;
    ev.preventDefault();
    const raw = el.getAttribute("data-file-dl") || "";
    const sep = raw.indexOf("|");
    if (sep <= 0) return;
    const taskId = raw.slice(0, sep);
    const relPath = raw.slice(sep + 1);
    const byTask = (G.ARCHIVE.files || {})[taskId] || {};
    if (!Object.hasOwn(byTask, relPath)) return;
    triggerBlobDownload(el.getAttribute("download") || api.fileNameOf(relPath), byTask[relPath]);
  }

  function onArchiveDocDownload(el, _t, ev) {
    if (!G.ARCHIVE) return;
    ev.preventDefault();
    const docId = el.getAttribute("data-doc-dl") || "";
    const doc = (G.ARCHIVE.run_docs || {})[docId];
    if (!doc) return;
    triggerBlobDownload(doc.name || `${docId}.txt`, doc.content || "");
  }

  // Normalize Markdown panel /api/file download links (injecting active project filter or hiding in offline archive)
  function resolveMarkdownDownloads(root) {
    const scope = root && root.querySelectorAll ? root : document;
    const cur = G.route.current || G.route.parse();
    const project = (cur && cur.project) || (store.run && store.run.project_id) || "";
    scope.querySelectorAll('.md a[href^="/api/file?"]').forEach((a) => {
      if (G.ARCHIVE) {
        a.removeAttribute("href");
        a.removeAttribute("target");
        a.classList.add("dim");
        a.setAttribute("aria-disabled", "true");
        a.setAttribute("title", "离线归档不支持服务端原始文件直链");
        return;
      }
      const href = a.getAttribute("href") || "";
      if (project && !/[?&]project=/.test(href)) {
        a.setAttribute("href", `${href}&project=${encodeURIComponent(project)}`);
      }
      a.removeAttribute("target");
      if (!a.hasAttribute("download")) a.setAttribute("download", "");
    });
  }

  // An image of a few pixels (a placeholder, an icon) shows at its own size: the browser gives an image of
  // hardly any size the whole width of its card, which read as an empty box
  function keepTinyImagesSmall(img) {
    const keep = () => {
      if (img.naturalWidth > 0 && img.naturalWidth <= 32 && img.naturalHeight <= 32)
        img.style.width = `${img.naturalWidth}px`;
    };
    if (img.complete) keep();
    else img.addEventListener("load", keep, { once: true });
  }

  // Resolve <img data-media-task data-media-path> sources in both live and offline archive modes
  function resolveMediaImages(root) {
    const scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll("img[data-media-task][data-media-path]").forEach((img) => {
      const tid = img.getAttribute("data-media-task") || "";
      const rel = img.getAttribute("data-media-path") || "";
      const src = api.mediaSrc(tid, rel);
      if (src) {
        if (img.getAttribute("src") !== src) img.setAttribute("src", src);
        img.removeAttribute("hidden");
        keepTinyImagesSmall(img);
        return;
      }
      img.setAttribute("hidden", "");
      const parent = img.parentElement;
      if (!parent || parent.querySelector(".media-fallback")) return;
      const entry = G.ARCHIVE && (G.ARCHIVE.media_data || {})[`${tid}|${rel}`];
      const msg =
        entry && entry.omitted === "file_too_large"
          ? "图片体积过大，离线归档未内嵌"
          : entry && entry.omitted === "budget_exceeded"
            ? "超出归档媒体预算，未内嵌"
            : "图片不可用";
      const note = document.createElement("div");
      note.className = "media-fallback dim";
      note.textContent = msg;
      parent.appendChild(note);
    });
  }
  G.finishMarkup((root) => {
    resolveMediaImages(root);
    resolveMarkdownDownloads(root);
  });
  G.afterDraw(() => {
    resolveMediaImages(document);
    resolveMarkdownDownloads(document);
  });

  for (const [selector, action] of [
    ["[data-file-dl]", onArchiveFileDownload],
    ["[data-doc-dl]", onArchiveDocDownload],
  ]) {
    G.onClick(selector, action);
  }
  G.fileDownloadLink = fileDownloadLink;
  G.nodeFileName = nodeFileName;
  G.resolveMarkdownDownloads = resolveMarkdownDownloads;

  // ---------- polling ----------

  // The page reads what changed every few seconds while the person watches. A run that is over hardly ever
  // changes, so its page asks more slowly; a hidden tab asks not at all, and catches up when it is back.
  const POLL_LIVE_MS = 4000;
  const POLL_SETTLED_MS = 20000;

  const poll = {
    enabled: !G.ARCHIVE,
    on: true,
    timer: null,
    tick: null,
    running: false,
    start() {
      if (this.timer || !this.enabled) return;
      const loop = () => {
        this.timer = setTimeout(async () => {
          this.timer = null;
          await this.kick();
          loop();
        }, this.delay());
      };
      loop();
    },
    stop() {
      clearTimeout(this.timer);
      this.timer = null;
    },
    // How long the wait before the next read: a run that is over gets a slower beat
    delay() {
      const r = G.route.current;
      const run = r && G.isRunPage(r) ? store.run : null;
      return run && G.TERMINAL_STATUSES.has(run.status) ? POLL_SETTLED_MS : POLL_LIVE_MS;
    },
    async kick() {
      if (!this.enabled || !this.on || document.hidden || this.running || !this.tick) return;
      this.running = true;
      try {
        await this.tick();
      } catch {
        // The page said so already (``net``); the next tick asks again
      } finally {
        // Whatever happened, the next tick is let in: a tick that failed must not stop the polling for good
        this.running = false;
      }
    },
  };
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) poll.stop();
    else {
      poll.start();
      poll.kick();
    }
  });

  // Once a second: what counts by itself (how long a run has been going, how long ago it last changed)
  const tockers = [];
  setInterval(() => {
    const now = Date.now();
    tockers.forEach((fn) => fn(now));
  }, 1000);

  G.net = net;
  G.api = api;
  G.layout = layout;
  G.measureLayout = measureLayout;
  G.poll = poll;
  G.tockers = tockers;
})(window.Grove);
