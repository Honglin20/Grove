/* Grove dashboard: true deliverables of a node, inline structured/media previews, node custom panels,
   and zero-navigation inline step readers (summary / transcript / order / diff / silent-json scripts). */
(function (G) {
  "use strict";
  const { esc, route, store, icon, chip, fmtBytes, fmtShortDuration, fmtScore, TONE } = G;
  const views = G.views;
  const detail = G.detail;

  // What the person opened or chose on this node's page is the address's (``02-route.js``: the person's
  // choices), by the step's task id: the file preview that is open (``preview``, ``<task>|<path>``), the tab of
  // each step that is on (``st``), the dispatch of it that is read (``sd``), and how a previewed table is sorted
  // (``psort``, ``<task>|<path>`` -> ``<column>:<asc|desc>``). Read again at every drawing, so it lasts through
  // a refresh, a reload and a new tab; kept in one place per address while one is drawn
  let read = { at: null, st: new Map(), sd: new Map(), psort: new Map() };

  function choices() {
    const at = location.hash;
    if (read.at !== at) {
      const lists = { st: new Map(), sd: new Map(), psort: new Map() };
      [
        ["st", lists.st],
        ["sd", lists.sd],
        ["psort", lists.psort],
      ].forEach(([name, into]) => route.choices(name).forEach(([id, v]) => into.set(id, v)));
      read = { at, ...lists };
    }
    return read;
  }

  const stepTabOf = (taskId) => choices().st.get(taskId) || "summary";
  // The dispatch of a step that is read: the one chosen, else the latest
  const dispatchOf = (taskId, disps) =>
    Number(choices().sd.get(taskId)) || (disps.length ? disps[disps.length - 1].dispatch : 1);
  const previewOf = () => String(route.current.get("preview") || "");
  // How a previewed table is sorted: nothing, or a column and a way
  const psortKey = (taskId, path) => `${taskId}|${encodeURIComponent(path)}`;
  const previewSortOf = (taskId, path) => {
    const [col, way] = String(choices().psort.get(psortKey(taskId, path)) || "").split(":");
    return Number.isFinite(Number(col)) ? { col: Number(col), dir: way === "asc" ? 1 : -1 } : { col: -1, dir: 1 };
  };
  const isStructured = (p) => /\.(csv|tsv|jsonl|json)$/i.test(String(p || ""));

  // ---------- structured table & JSON tree previews ----------

  function compareCell(a, b) {
    const na = a !== "" && a !== null && a !== undefined && Number.isFinite(Number(a));
    const nb = b !== "" && b !== null && b !== undefined && Number.isFinite(Number(b));
    if (na && nb) return Number(a) - Number(b);
    return String(a ?? "").localeCompare(String(b ?? ""));
  }

  function renderStructuredTable(taskId, path, data) {
    const cols = Array.isArray(data.columns) ? data.columns : [];
    const rawRows = Array.isArray(data.rows) ? data.rows : [];
    const sKey = `${taskId}|${path}`;
    const st = previewSortOf(taskId, path);
    const rows = st.col >= 0 ? [...rawRows].sort((a, b) => compareCell(a[st.col], b[st.col]) * st.dir) : rawRows;
    const head = cols
      .map((c, i) => {
        const arrow = st.col === i ? (st.dir === 1 ? " ↑" : " ↓") : "";
        return `<th class="clickable" data-prev-sort="${esc(sKey)}" data-prev-col="${i}">${esc(c)}${arrow}</th>`;
      })
      .join("");
    const body = rows.map((r) => `<tr>${cols.map((_, i) => `<td>${esc(r[i] ?? "")}</td>`).join("")}</tr>`).join("");
    const note = data.truncated
      ? `<div class="sec-empty">仅展示前 ${rows.length} 行，共 ${esc(data.total_rows || rows.length)} 行</div>`
      : "";
    return `<div class="tbl-scroll nd-preview-tbl"><table class="bt"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>${note}`;
  }

  function renderJsonTree(val, depth) {
    if (val === null || val === undefined || typeof val !== "object") {
      return `<span class="jt-val mono">${esc(JSON.stringify(val))}</span>`;
    }
    const entries = Array.isArray(val) ? val.map((v, i) => [String(i), v]) : Object.entries(val);
    if (!entries.length) return `<span class="jt-val mono">${Array.isArray(val) ? "[]" : "{}"}</span>`;
    const open = depth < 2 ? " open" : "";
    const label = Array.isArray(val) ? `[${entries.length}]` : `{${entries.length}}`;
    const kids = entries
      .slice(0, 80)
      .map(
        ([k, v]) =>
          `<div class="jt-row"><span class="jt-k mono">${esc(k)}:</span> ${renderJsonTree(v, depth + 1)}</div>`,
      )
      .join("");
    const more = entries.length > 80 ? `<div class="jt-row dim">… 其余 ${entries.length - 80} 项</div>` : "";
    return `<details class="jt-node"${open}><summary class="mono">${label}</summary><div class="jt-kids">${kids}${more}</div></details>`;
  }

  function renderPreviewContent(path, raw) {
    const text = String(raw ?? "");
    const lower = String(path || "").toLowerCase();
    if (lower.endsWith(".md") || lower.endsWith(".markdown")) {
      return `<div class="nd-preview-doc">${detail.markdownDocument(text)}</div>`;
    }
    if (lower.endsWith(".json")) {
      try {
        return `<div class="jt-root">${renderJsonTree(JSON.parse(text), 0)}</div>`;
      } catch {
        return `<pre class="code-box nd-preview-code">${detail.highlight(text, "json")}</pre>`;
      }
    }
    return `<pre class="code-box nd-preview-code">${detail.highlight(text, detail.langOf(path))}</pre>`;
  }

  function inlinePreviewBox(taskId, path) {
    if (isStructured(path) && detail.previewOf) {
      const pData = detail.previewOf(taskId, path);
      if (pData && pData.kind === "table") {
        return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}">${renderStructuredTable(taskId, path, pData)}</div>`;
      }
      if (pData && pData.kind === "json") {
        return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}"><div class="jt-root">${renderJsonTree(pData.content, 0)}</div></div>`;
      }
      if (pData && pData.kind === "text") {
        return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}">${renderPreviewContent(path, pData.content)}</div>`;
      }
      if (!pData) {
        return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}">${detail.skeleton(3, [70, 45])}</div>`;
      }
    }
    const loaded = detail.fullFileOf ? detail.fullFileOf(taskId, path, "deliverable") : undefined;
    if (loaded === undefined) {
      return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}">${detail.skeleton(3, [70, 45])}</div>`;
    }
    return `<div class="nd-preview" data-key="nd-preview:${esc(taskId)}:${esc(path)}">${renderPreviewContent(path, loaded)}</div>`;
  }

  // ---------- deliverables card ----------

  // The download of one file of this node's. The file is saved under the node's id and the step's, then its own
  // name, so that a file in the Downloads folder says which node it came from
  function nodeDownload(node, task, relPath, opts = {}) {
    return G.fileDownloadLink(task.task_id, relPath, {
      source: opts.source,
      cls: opts.cls,
      iconOnly: opts.iconOnly,
      name: G.nodeFileName(node.id, task.task_id, relPath),
      title: opts.title || `下载 ${relPath}（节点 ${node.id} · ${task.task_id}）`,
    });
  }

  function codeChangeItem(node, t) {
    const files = Array.isArray(t.changed_files) ? t.changed_files : [];
    const sha = t.head_commit ? `<span class="mono dim">${esc(String(t.head_commit).slice(0, 7))}</span>` : "";
    const stat = t.diff_stat ? `<span class="nd-stat mono">${esc(t.diff_stat)}</span>` : "";
    const patchUrl = G.api.patchDownloadUrl(t.task_id);
    const patchLink = patchUrl
      ? `<a class="btn-ctl nd-act-btn" href="${esc(patchUrl)}" download="${esc(`${node.id}_${t.task_id}.patch`)}" title="下载 ${esc(t.task_id)} 的 Git 差异补丁">${icon("download", 13)}下载补丁</a>`
      : "";
    // Each file: the pill opens its diff, the button beside it saves the file as this step changed it
    const pills = files
      .slice(0, 8)
      .map(
        (f) =>
          `<span class="nd-file-group"><button type="button" class="nd-file-pill mono" data-open-diff="${esc(t.task_id)}" data-diff-file="${esc(f)}" title="查看 ${esc(f)} 的差异">${icon("file", 12)}<span title="${esc(f)}">${esc(f)}</span></button>${nodeDownload(node, t, f, { cls: "nd-file-dl", iconOnly: true, title: `下载改动后的 ${f}（节点 ${node.id} · ${t.task_id}）` })}</span>`,
      );
    const more = files.length > 8 ? `<span class="dim mono">+${files.length - 8} 个文件</span>` : "";
    return `<div class="nd-item" data-key="deliv-code:${esc(t.task_id)}">
      <div class="nd-item-head">
        <span class="nd-item-title">${esc(views.taskLabel(t))}</span>${sha}${stat}
        <div class="nd-acts">${patchLink}<button type="button" class="btn-ctl nd-act-btn" data-open-diff="${esc(t.task_id)}">查看差异</button></div>
      </div>
      ${pills.length ? `<div class="nd-pills">${pills.join("")}${more}</div>` : ""}
    </div>`;
  }

  function imageGalleryBlock(node, imgEntries) {
    const cards = imgEntries
      .map(({ task, doc }) => {
        const cap = doc.caption || doc.label || doc.path;
        const dl = nodeDownload(node, task, doc.path, { source: "deliverable", cls: "btn-ctl nd-act-btn" });
        const foot = `<figcaption><span class="nd-img-cap" title="${esc(cap)}">${esc(cap)}</span><span class="nd-img-meta"><span class="dim mono">${esc(fmtBytes(doc.size_bytes))}</span>${dl}</span></figcaption>`;
        if (doc.too_large) {
          return `<figure class="nd-img-card is-too-large" data-key="deliv-img:${esc(task.task_id)}:${esc(doc.path)}"><div class="nd-img-ph dim">图片过大（${esc(fmtBytes(doc.size_bytes))}）</div>${foot}</figure>`;
        }
        const src = G.api.mediaSrc(task.task_id, doc.path);
        return `<figure class="nd-img-card" data-key="deliv-img:${esc(task.task_id)}:${esc(doc.path)}">
          <button type="button" class="img-thumb-btn" data-lightbox-open="${esc(src)}" data-lightbox-caption="${esc(cap)}" data-lightbox-task="${esc(task.task_id)}" data-lightbox-path="${esc(doc.path)}" title="点击放大 ${esc(cap)}">
            <img class="img-thumb" src="${esc(src)}" data-media-task="${esc(task.task_id)}" data-media-path="${esc(doc.path)}" alt="${esc(cap)}">
          </button>
          ${foot}
        </figure>`;
      })
      .join("");
    return `<div class="nd-img-grid">${cards}</div>`;
  }

  function deliverableDocRow(node, t, d, activePair) {
    const pair = `${t.task_id}|${d.path}`;
    const isOpen = activePair === pair;
    const name = d.label || d.path;
    const from = views.taskLabel(t);
    const dl = nodeDownload(node, t, d.path, { source: "deliverable", cls: "btn-ctl nd-act-btn" });
    return `<div class="nd-doc-wrap" data-key="deliv-doc:${esc(t.task_id)}:${esc(d.path)}">
      <div class="file-row-wrap">
        <button type="button" class="file-row nd-doc-btn${isOpen ? " on" : ""}" data-node-preview="${esc(pair)}" aria-expanded="${isOpen}" title="${esc(d.path)}">
          <span class="file-ic">${icon("file", 14)}</span>
          <span class="file-name" title="${esc(name)}">${esc(name)}</span>
          <span class="nd-doc-from" title="${esc(from)}">${esc(from)}</span>
          <span class="file-meta">${esc(fmtBytes(d.size_bytes))} · ${isOpen ? "收起预览" : "预览"}</span>
        </button>
        ${dl}
      </div>
      ${isOpen ? inlinePreviewBox(t.task_id, d.path) : ""}
    </div>`;
  }

  function logOutputRow(node, t) {
    const readings = (t.result || [])
      .slice(0, 3)
      .map((r) => `${r.label || r.id}=${fmtScore(r.value)}`)
      .join(" · ");
    const logUrl = G.api.logDownloadUrl(t.task_id);
    const logDl = logUrl
      ? `<a class="btn-ctl nd-act-btn" href="${esc(logUrl)}" download="${esc(`${node.id}_${t.task_id}.log`)}" title="下载完整日志文件（节点 ${esc(node.id)} · ${esc(t.task_id)}）">${icon("download", 13)}下载</a>`
      : "";
    return `<div class="nd-item" data-key="deliv-log:${esc(t.task_id)}">
      <div class="nd-item-head">
        <span class="nd-item-title">${esc(views.taskLabel(t))}</span>
        ${readings ? `<span class="nd-stat mono">${esc(readings)}</span>` : ""}
        ${chip(t.status)}
        <div class="nd-acts">${logDl}<button type="button" class="btn-ctl nd-act-btn" data-open-log="${esc(t.task_id)}">查看日志</button></div>
      </div>
    </div>`;
  }

  function groupBlock(title, count, body) {
    return `<div class="page-sec"><div class="page-sec-t">${esc(title)}<span class="sec-n">${esc(count)}</span></div>${body}</div>`;
  }

  detail.nodePanelsSection = function nodePanelsSection(node) {
    if (!node || !detail.nodePanelsOf) return "";
    const data = detail.nodePanelsOf(node.id);
    if (!data || !data.found || !(data.panels || []).length) return "";
    const cards = data.panels.map((p) => String(p.html || "")).join("");
    return `<section class="page-sec" data-key="node-custom-panels"><h2 class="sec-title">节点视图</h2><div class="ggrid">${cards}</div></section>`;
  };

  detail.nodeArtifactsCard = function nodeArtifactsCard(node, tasks) {
    const codeTasks = tasks.filter((t) => Boolean(t.head_commit) || (t.changed_files && t.changed_files.length > 0));
    const imgEntries = [];
    const docEntries = [];
    tasks.forEach((t) => {
      (t.deliverables || []).forEach((d) => {
        if (!d || !d.exists) return;
        if (d.is_image) imgEntries.push({ task: t, doc: d });
        else docEntries.push({ task: t, doc: d });
      });
    });
    const logTasks = tasks.filter((t) => t.kind === "script" || Boolean(t.has_job_log));
    if (!codeTasks.length && !imgEntries.length && !docEntries.length && !logTasks.length) {
      const legacy = tasks.filter((t) => t.has_artifact);
      if (!legacy.length) return "";
      const rows = legacy
        .map(
          (t) =>
            `<tr class="clickable" data-key="artifact:${esc(t.task_id)}" data-open-task="${esc(t.task_id)}" tabindex="0"><td>${esc(views.taskLabel(t))}</td><td class="nowrap">${chip(t.status)}</td></tr>`,
        )
        .join("");
      return `<section class="card" data-key="node-artifacts"><div class="card-h"><h2 class="card-title">主要交付件</h2><span class="sec-n">${legacy.length} 个</span></div><div class="tbl-scroll"><table class="bt"><thead><tr><th>任务</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table></div></section>`;
    }
    const activePair = previewOf();
    const parts = [];
    if (imgEntries.length)
      parts.push(groupBlock("图片交付件", `${imgEntries.length} 张`, imageGalleryBlock(node, imgEntries)));
    if (codeTasks.length)
      parts.push(
        groupBlock(
          "代码改动",
          `${codeTasks.length} 项`,
          `<div class="nd-list">${codeTasks.map((t) => codeChangeItem(node, t)).join("")}</div>`,
        ),
      );
    if (docEntries.length) {
      parts.push(
        groupBlock(
          "方案与交付文档",
          `${docEntries.length} 个`,
          `<div class="file-list">${docEntries.map(({ task, doc }) => deliverableDocRow(node, task, doc, activePair)).join("")}</div>`,
        ),
      );
    }
    if (logTasks.length)
      parts.push(
        groupBlock(
          "评测与训练日志",
          `${logTasks.length} 项`,
          `<div class="nd-list">${logTasks.map((t) => logOutputRow(node, t)).join("")}</div>`,
        ),
      );
    const total = imgEntries.length + codeTasks.length + docEntries.length + logTasks.length;
    return `<section class="card" data-key="node-artifacts"><div class="card-h"><h2 class="card-title">主要交付件</h2><span class="sec-n">${total} 项</span></div><div class="page-secs">${parts.join("")}</div></section>`;
  };

  // ---------- zero-navigation inline step cards ----------

  function silentJsonBlock(t, d) {
    const cmd = d.command_text || "";
    const kv = Array.isArray(d.output_kv) ? d.output_kv : [];
    const exit = d.exit_code !== undefined && d.exit_code !== null ? `退出码 ${esc(d.exit_code)}` : "";
    const dur = t.duration !== undefined && t.duration !== null ? `耗时 ${esc(fmtShortDuration(t.duration))}` : "";
    const meta = [exit, dur].filter(Boolean).join(" · ");
    const rows = kv
      .map(
        (item) =>
          `<tr><th scope="row" class="mono">${esc(item.key)}</th><td class="mono">${esc(typeof item.value === "object" ? JSON.stringify(item.value) : item.value)}</td></tr>`,
      )
      .join("");
    return `<div class="silent-json" data-key="step-sjson:${esc(t.task_id)}">
      ${cmd ? `<div class="sj-cmd"><span class="sj-k">执行命令</span><code class="mono">${esc(cmd)}</code></div>` : ""}
      ${meta ? `<div class="sj-meta dim mono">${meta}</div>` : ""}
      ${rows ? `<div class="tbl-scroll"><table class="bt sj-kv"><thead><tr><th>输出字段</th><th>值</th></tr></thead><tbody>${rows}</tbody></table></div>` : `<div class="sec-empty">${esc(d.summary || "脚本执行完成（无标准输出）")}</div>`}
    </div>`;
  }

  function stepDiffBody(nodeId, d) {
    const files = Array.isArray(d.parsed_diff) ? d.parsed_diff : [];
    if (!files.length) return '<div class="sec-empty">没有记录到代码改动。</div>';
    return files
      .slice(0, 6)
      .map(
        (f) =>
          `<div class="nd-item"><div class="nd-item-head"><span class="mono nd-diff-path" title="${esc(f.path)}">${esc(f.path)}</span><span class="add-num">+${esc(f.additions)}</span><span class="del-num">−${esc(f.deletions)}</span><div class="nd-acts">${G.fileDownloadLink(d.task_id, f.path, { cls: "btn-ctl nd-act-btn", name: G.nodeFileName(nodeId, d.task_id, f.path) })}<button type="button" class="btn-ctl nd-act-btn" data-open-diff="${esc(d.task_id)}" data-diff-file="${esc(f.path)}">全屏查看</button></div></div></div>`,
      )
      .join("");
  }

  function activeDispatchOf(nodeId, taskId, d) {
    const disps = (d && d.dispatches) || [];
    return dispatchOf(taskId, disps);
  }

  function orderTabBody(d, activeNo) {
    const disp = (d.dispatches || []).find((x) => x.dispatch === activeNo) || (d.dispatches || [])[0] || null;
    const md = (disp && disp.order_md) || d.order_md || "";
    return md
      ? `<div class="nd-preview-doc">${detail.markdownDocument(md)}</div>`
      : '<div class="sec-empty">暂无工单文本。</div>';
  }

  function transcriptTabBody(taskId, activeNo) {
    const tr = detail.transcriptOf(taskId, activeNo);
    if (!tr) return detail.skeleton(4, [70, 50]);
    if (!tr.found) return '<div class="sec-empty">没有找到这次执行的代理会话记录。</div>';
    return `<div class="nd-preview-doc">${detail.transcriptDoc ? detail.transcriptDoc(tr) : ""}</div>`;
  }

  function agentTabBody(nodeId, t, tab) {
    const d = detail.taskOf(t.task_id);
    if (!d) return detail.skeleton(3, [65, 45]);
    const activeNo = activeDispatchOf(nodeId, t.task_id, d);
    if (tab === "order") return orderTabBody(d, activeNo);
    if (tab === "transcript") return transcriptTabBody(t.task_id, activeNo);
    if (tab === "diff") return stepDiffBody(nodeId, d);
    return `<div class="activity-text">${esc(d.summary || t.summary || "已完成")}</div>`;
  }

  function dispatchPills(nodeId, t, d) {
    const disps = (d && d.dispatches) || [];
    if (disps.length <= 1) return "";
    const cur = dispatchOf(t.task_id, disps);
    return `<div class="step-disps" role="group" aria-label="派发次数">${disps
      .map(
        (x) =>
          `<button type="button" class="stage-pill${x.dispatch === cur ? " on" : ""}" data-step-dispatch="${esc(t.task_id)}" data-dispatch-no="${esc(x.dispatch)}">#${esc(x.dispatch)}</button>`,
      )
      .join("")}</div>`;
  }

  function stepCard(node, t) {
    const isAgent = t.kind === "agent";
    const tab = stepTabOf(t.task_id);
    const d = detail.taskOf(t.task_id);
    const durText = t.status === "running" ? "进行中" : fmtShortDuration(t.duration);
    const seg = isAgent
      ? `<div class="node-step-tabs" role="tablist" aria-label="步骤视图">
          ${[
            ["summary", "交付摘要"],
            ["transcript", "代理对话"],
            ["order", "派发工单"],
            ["diff", "代码改动"],
          ]
            .map(
              ([k, lbl]) =>
                `<button type="button" class="segc-btn${tab === k ? " on" : ""}" data-step-tab="${esc(k)}" data-step-task="${esc(t.task_id)}" aria-pressed="${tab === k}">${lbl}</button>`,
            )
            .join("")}
        </div>`
      : "";
    let body = "";
    if (isAgent) {
      body = `${dispatchPills(node.id, t, d)}${tab === "summary" && !d ? `<div class="activity-text">${esc(t.summary || "—")}</div>` : agentTabBody(node.id, t, tab)}`;
    } else if (d && d.is_silent_json) {
      body = silentJsonBlock(t, d);
    } else {
      body = `<div class="activity-text">${esc(t.summary || (t.status === "failed" ? t.error_text || t.error_message || "失败" : "—"))}</div>`;
    }
    return `<article class="step-card" data-key="step:${esc(t.task_id)}">
      <header class="step-card-h">
        <i class="dot" data-tone="${TONE[t.status] || "neutral"}"></i>
        <div class="step-card-title">${views.taskName(t)}</div>
        <span class="mono dim nowrap">${esc(durText)}</span>
        <button type="button" class="btn-ctl" data-open-task="${esc(t.task_id)}" title="在独立任务页打开">独立页</button>
      </header>
      ${seg}
      <div class="step-card-b">${body}</div>
    </article>`;
  }

  detail.expandedStepsCard = function expandedStepsCard(node, tasks) {
    if (!tasks.length) {
      return `<section class="card" data-key="node-steps"><div class="card-h"><h2 class="card-title">步骤</h2></div><div class="activity"><div class="sec-empty">这个节点还没有任务</div></div></section>`;
    }
    return `<section class="card" data-key="node-steps">
      <div class="card-h"><h2 class="card-title">步骤与执行记录</h2><span class="sec-n">${tasks.length} 步，按时间排 · 原位展开</span></div>
      <div class="step-cards">${tasks.map((t) => stepCard(node, t)).join("")}</div>
    </section>`;
  };

  // ---------- click handlers ----------

  async function toggleNodePreview(el) {
    const raw = el.getAttribute("data-node-preview") || "";
    const sep = raw.indexOf("|");
    if (sep <= 0 || route.current.view !== "node") return;
    const taskId = raw.slice(0, sep);
    const path = raw.slice(sep + 1);
    if (previewOf() === raw) {
      route.patch({ preview: null });
      return;
    }
    route.patch({ preview: raw });
    const seq = store.loadSeq;
    if (isStructured(path) && detail.ensurePreview) await detail.ensurePreview(taskId, path, seq);
    else if (detail.loadFullFile) await detail.loadFullFile(taskId, path, seq, "deliverable");
    if (store.loadSeq === seq) G.redraw();
  }

  async function onStepTab(el) {
    if (route.current.view !== "node") return;
    const taskId = el.getAttribute("data-step-task");
    const tab = el.getAttribute("data-step-tab");
    if (!taskId || !tab) return;
    route.setChoices("st", [...route.withoutChoice("st", taskId), [taskId, tab]]);
    const seq = store.loadSeq;
    const d = detail.ensureTask ? await detail.ensureTask(taskId, seq) : null;
    if (tab === "transcript" && d && detail.ensureTranscript) {
      await detail.ensureTranscript(taskId, dispatchOf(taskId, d.dispatches || []), seq);
    }
    if (store.loadSeq === seq) G.redraw();
  }

  async function onStepDispatch(el) {
    if (route.current.view !== "node") return;
    const taskId = el.getAttribute("data-step-dispatch");
    const no = Number(el.getAttribute("data-dispatch-no") || 1);
    route.setChoices("sd", [...route.withoutChoice("sd", taskId), [taskId, String(no)]]);
    const seq = store.loadSeq;
    if (stepTabOf(taskId) === "transcript" && detail.ensureTranscript) {
      await detail.ensureTranscript(taskId, no, seq);
      if (store.loadSeq === seq) G.redraw();
    }
  }

  function onPrevSort(el) {
    const [taskId, path] = String(el.getAttribute("data-prev-sort") || "").split("|", 2);
    const col = Number(el.getAttribute("data-prev-col") || 0);
    const cur = previewSortOf(taskId, path);
    const dir = cur.col === col ? -cur.dir : 1;
    route.setChoices("psort", [
      ...route.withoutChoice("psort", psortKey(taskId, path)),
      [psortKey(taskId, path), `${col}:${dir === 1 ? "asc" : "desc"}`],
    ]);
  }

  function openTaskViewFromNode(taskId, viewName, extraParams) {
    if (!taskId) return;
    const r = route.current;
    const nodeId = r.view === "node" ? r.nodeId : r.get("node");
    const project = r.project || (store.run && store.run.project_id) || null;
    route.go(
      route.build(
        { view: "task", runId: r.runId, taskId },
        { params: { project, node: nodeId || null, view: viewName, ...(extraParams || {}) } },
      ),
    );
  }

  detail.stageSwitcher = function stageSwitcher(stages, activeId) {
    if (!stages || stages.length <= 1) return "";
    const pills = stages
      .map((t) => {
        const on = t.task_id === activeId;
        const tone = TONE[t.status] || "neutral";
        return `<button type="button" class="stage-pill${on ? " on" : ""}" data-node-stage="${esc(t.task_id)}" aria-pressed="${on}"><i class="dot" data-tone="${tone}"></i><span>${esc(views.taskLabel(t))}</span></button>`;
      })
      .join("");
    return `<div class="stage-tabs" role="tablist" aria-label="阶段曲线切换">${pills}</div>`;
  };

  detail.openTaskView = openTaskViewFromNode;
  detail.silentJsonBlock = silentJsonBlock;

  for (const [selector, action] of [
    ["[data-node-preview]", toggleNodePreview],
    ["[data-step-tab]", onStepTab],
    ["[data-step-dispatch]", onStepDispatch],
    ["[data-prev-sort]", onPrevSort],
    ["[data-open-log]", (el) => openTaskViewFromNode(el.getAttribute("data-open-log"), "log")],
    [
      "[data-node-stage]",
      (el) => {
        const stageId = el.getAttribute("data-node-stage");
        if (stageId && route.current.view === "node") route.go(route.with({ stage: stageId }), { replace: true });
      },
    ],
  ]) {
    G.onClick(selector, action);
  }
})(window.Grove);
