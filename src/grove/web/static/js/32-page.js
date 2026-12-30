/* Grove dashboard: the node page and the task page.
   A node of the run on a page of its own: what it did, what it measured or what it is doing now, the curves of
   its evaluation, what it delivered and its steps, each opening the page of that task. A task's page is the
   same page with one step: what came of it, its curves, how it ran, and what there is to read of it. Both are
   opened from another page and left by 「← 返回」. */
(function (G) {
  "use strict";
  const {
    esc,
    region,
    route,
    store,
    icon,
    chip,
    fmtDuration,
    fmtDateTimeSeconds,
    fmtBytes,
    fmtNum,
    fmtScore,
    fmtShortDuration,
    TONE,
  } = G;
  const views = G.views;
  const detail = G.detail;

  // ---------- the bar over the page ----------

  // 「← 返回」 at the left, what the page is about in the middle, its status at the right
  function pageBar(title, sub, right) {
    return `${detail.backButton()}
      <div class="pagebar-main"><h1 class="page-title" title="${esc(title)}">${esc(title)}</h1>${sub || ""}</div>
      ${right ? `<div class="pagebar-side">${right}</div>` : ""}`;
  }

  const idTag = (id) => `<span class="page-sub mono">${esc(id)}</span>`;

  // ---------- the result, or what is being done now ----------

  // How a unit is written after a number, as the server writes it
  const UNITS = { pct: "%", percent: "%", usec: "µs", µs: "µs" };

  // A number with its unit after it: ``1.354 ms``, ``98.99%``; 「—」 where there is none
  function withUnit(value, unit) {
    const number = fmtScore(value);
    if (!number || number === "—") return "—";
    const text = UNITS[String(unit || "").toLowerCase()] || String(unit || "");
    if (!text) return number;
    return text === "%" ? `${number}%` : `${number} ${text}`;
  }

  const figureCell = (text) => `<td class="r nowrap mono">${esc(text)}</td>`;
  const isNumber = (v) => v !== null && v !== undefined && v !== "" && Number.isFinite(Number(v));

  function deltaToneOf(direction, diff) {
    if (direction === "min") return diff < 0 ? "good" : "bad";
    if (direction === "max") return diff > 0 ? "good" : "bad";
    return "";
  }

  function deltaCell(m) {
    let txt = m.delta_text || "";
    let tone = m.delta_tone || "";
    if (!txt && isNumber(m.value) && isNumber(m.baseline) && Math.abs(Number(m.baseline)) > 1e-12) {
      const diff = Number(m.value) - Number(m.baseline);
      const pct = (diff / Math.abs(Number(m.baseline))) * 100;
      txt = Math.abs(pct) < 0.005 ? "持平" : `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%`;
      tone = Math.abs(pct) < 0.005 ? "" : deltaToneOf(m.direction, diff);
    }
    if (!txt) return figureCell("—");
    return `<td class="r nowrap mono"><span class="nd-delta"${tone ? ` data-tone="${esc(tone)}"` : ""}>${esc(txt)}</span></td>`;
  }

  // One metric of the node: what it measured, against the run's baseline and the target, and whether it holds
  function metricRow(m) {
    const way = m.direction === "min" ? "越小越好" : m.direction === "max" ? "越大越好" : "";
    const met = m.verdict === "达标" || m.verdict === "未达标";
    const verdict = met
      ? `<span class="verdict" data-tone="${m.verdict === "达标" ? "good" : "bad"}">${esc(m.verdict)}</span>`
      : '<span class="dim">—</span>';
    return `<tr data-key="metric:${esc(m.id || m.label || "")}"><td>${esc(m.label || m.id || "")}${way ? `<span class="cell-sub">${way}</span>` : ""}</td>${figureCell(withUnit(m.value, m.unit))}${figureCell(withUnit(m.baseline, m.unit))}${deltaCell(m)}${figureCell(withUnit(m.target, m.unit))}<td>${verdict}</td></tr>`;
  }

  // What looks like a reading not in the unit of the run's baseline (the server's ``warnings``): said in full
  // under the readings, so that nobody takes the comparison with the baseline as it stands
  function warningText(warnings) {
    const said = (warnings || []).map((text) => String(text).trim()).filter(Boolean);
    if (!said.length) return "";
    return `<div class="activity-text warn" data-key="result-warning" role="status">${icon("alert", 15)}<span>${esc(said.join("；"))}</span></div>`;
  }

  function nodeBriefBlock(node) {
    const brief = String((node && node.brief) || "").trim();
    if (!brief || brief === String((node && node.title) || "").trim()) return "";
    return `<p class="node-brief" data-key="node-brief">${esc(brief)}</p>`;
  }

  // What the node measured: a row for each metric
  function metricsCard(node) {
    const at = node.evaluated_at ? `<span class="sec-n">${esc(fmtDateTimeSeconds(node.evaluated_at))} 评测</span>` : "";
    const warning = warningText(node.warnings);
    const brief = nodeBriefBlock(node);
    return `<section class="card" data-key="node-result">
        <div class="card-h"><h2 class="card-title">结果</h2>${at}</div>
        ${brief}
        <div class="tbl-scroll"><table class="bt metrics"><thead><tr><th>指标</th><th class="r">本方案</th><th class="r">基线</th><th class="r">较基线</th><th class="r">目标</th><th>判定</th></tr></thead><tbody>${node.metrics.map(metricRow).join("")}</tbody></table></div>
        ${warning ? `<div class="activity">${warning}</div>` : ""}
      </section>`;
  }

  // How far along something is, as a bar: the share the output named, else done of total
  function progressBar(progress) {
    if (!progress) return "";
    let share = isNumber(progress.percent) ? Number(progress.percent) : NaN;
    if (!Number.isFinite(share) && isNumber(progress.done) && isNumber(progress.total) && Number(progress.total) > 0)
      share = (Number(progress.done) / Number(progress.total)) * 100;
    if (!Number.isFinite(share)) return "";
    const width = Math.min(100, Math.max(0, share));
    return `<div class="pgbar"><span class="pgbar-track"><i style="width:${width}%"></i></span>${progress.label ? `<span class="pgbar-label">${esc(progress.label)}</span>` : ""}</div>`;
  }

  // How long something has taken: counting from ``from`` while it runs, else the whole of it
  function elapsed(from, until) {
    if (!(Number(from) > 0)) return "—";
    if (until === undefined)
      return `<span data-elapsed="${Number(from)}">${esc(fmtDuration(Date.now() / 1000 - from))}</span>`;
    return esc(fmtDuration((Number(until) > 0 ? Number(until) : from) - from));
  }

  // Of some tasks: when the first of them started, and when the last of them ended
  function spanOf(tasks) {
    const times = (key) => tasks.map((t) => Number(t[key])).filter((n) => n > 0);
    const starts = times("started_at");
    return starts.length ? [Math.min(...starts), Math.max(0, ...times("finished_at"))] : [null, null];
  }

  // Why a node that has no result did not get one: what the task of it that failed says
  function failureOf(tasks) {
    const failed = tasks.find((t) => t.status === "failed");
    return failed ? failed.error_text || failed.error_message || failed.summary || "" : "";
  }

  // What is said of a node that has no result yet: what it is doing, how far along it is, and, where a task
  // of it failed, why
  function activityLines(node, tasks) {
    const said =
      node.activity ||
      (node.state === "running" ? "正在执行" : node.state === "unfinished" ? "运行结束时没有做完" : "");
    const why = failureOf(tasks);
    const nothing = !said && !node.progress && !why ? node.summary || "还没有结果" : "";
    return [
      said ? `<div class="activity-text">${esc(said)}</div>` : "",
      progressBar(node.progress),
      why ? `<div class="activity-text neg">${esc(why)}</div>` : "",
      nothing ? `<div class="sec-empty">${esc(nothing)}</div>` : "",
    ];
  }

  // What the node is doing now; ``key`` distinguishes the primary card from a companion live card below prior metrics
  function activityCard(node, tasks, key = "node-result", showBrief = true) {
    const running = node.state === "running";
    const unfinished = node.state === "unfinished";
    const [from, until] = spanOf(tasks);
    const stopped = unfinished ? Number((store.run && store.run.finished_at) || 0) || until : until;
    const took = `<dl class="kv-grid kv-elapsed"><dt>已用时间</dt><dd>${elapsed(from, running ? undefined : stopped)}</dd></dl>`;
    const brief = showBrief ? nodeBriefBlock(node) : "";
    return `<section class="card" data-key="${esc(key)}">
        <div class="card-h"><h2 class="card-title">${running ? "当前活动" : unfinished ? "未完成" : "结果"}</h2></div>
        ${brief}
        <div class="activity">${activityLines(node, tasks).join("")}${took}</div>
      </section>`;
  }

  // ---------- the curves of what an evaluation or a job printed ----------

  // The curves of a task's job, each a chart card: a placeholder while the detail is being read, and nothing
  // once it is read and the job printed no curve (unless multiple stages exist, so the person can switch stages)
  function chartsCard(taskId, stages) {
    if (!taskId) return "";
    const d = detail.taskOf(taskId);
    const charts = (d && d.metrics_charts) || [];
    const many = stages && stages.length > 1;
    if (d && !charts.length && !many) return "";
    const cards = !d
      ? region(detail.skeleton(2, [60]), 'data-key="charts-waiting"')
      : charts.length
        ? charts
            .map(
              (c, i) =>
                `<section class="gcard" data-panel-id="metric-${i}" data-panel-type="progress" style="--span:2"><header class="gh"><div class="ght"><h3>${esc(c.title)}</h3></div></header><div class="gplot">${c.svg_html}</div>${c.legend_html || ""}</section>`,
            )
            .join("")
        : '<div class="card"><div class="activity"><div class="sec-empty">该阶段尚未输出可绘制的指标曲线（至少需 2 次读数）。</div></div></div>';
    const switcher = many && detail.stageSwitcher ? detail.stageSwitcher(stages, taskId) : "";
    const head = switcher
      ? `<div class="sec-head"><h2 class="sec-title">指标曲线</h2>${switcher}</div>`
      : '<h2 class="sec-title">指标曲线</h2>';
    return `<section class="page-sec" data-key="page-charts">${head}<div class="ggrid">${cards}</div></section>`;
  }

  // ---------- the node's tasks: as what it delivered, and as its steps ----------

  const rowOf = (taskId) => detail.allTasks().find((t) => t.task_id === taskId);

  // How long a task took, counting while it runs
  function tookOf(t) {
    return t.status === "running" ? elapsed(t.started_at) : esc(fmtShortDuration(t.duration));
  }

  const openable = (key, t) =>
    `class="clickable" data-key="${key}:${esc(t.task_id)}" data-open-task="${esc(t.task_id)}" tabindex="0"`;

  // The steps of the node: its tasks in time order, a row each, opening the page of that task
  function stepsCard(tasks) {
    const rows = tasks.length
      ? tasks
          .map(
            (t) =>
              `<tr ${openable("step", t)}><td class="step-dot"><i class="dot" data-tone="${TONE[t.status] || "neutral"}"></i></td><td>${views.taskName(t)}</td><td class="r nowrap mono">${tookOf(t)}</td></tr>`,
          )
          .join("")
      : views.emptyRow(3, "这个节点还没有任务");
    return `<section class="card" data-key="node-steps">
        <div class="card-h"><h2 class="card-title">步骤</h2><span class="sec-n">${tasks.length ? `${tasks.length} 步，按时间排` : ""}</span></div>
        <div class="tbl-scroll"><table class="bt"><thead><tr><th class="step-dot"></th><th>任务</th><th class="r">用时</th></tr></thead><tbody>${rows}</tbody></table></div>
      </section>`;
  }

  // ---------- the node page ----------

  function nodeBar(node) {
    if (!node) return pageBar("节点", "", "");
    const stage = node.stage && node.stage.label ? `<span class="stage">${esc(node.stage.label)}</span>` : "";
    const apply = node.apply_command
      ? `<button type="button" class="btn-ctl" data-copy="${esc(node.apply_command)}" title="${esc(node.apply_command)}">${icon("copy", 13)}复制 apply</button>`
      : "";
    return pageBar(node.title || node.id, idTag(node.id), `${apply}${chip(node.state)}${stage}`);
  }

  function nodeBody(node) {
    if (!node)
      return `<div class="container page"><div class="state" role="status">${icon("branch", 32)}<h2>这次运行里没有这个节点</h2><p>地址里的节点不在这份运行数据里。</p></div></div>`;
    const tasks = detail.tasksOfNode(node);
    const hasMetrics = Boolean(node.metrics && node.metrics.length);
    const result = hasMetrics ? metricsCard(node) : activityCard(node, tasks);
    const liveCompanion =
      hasMetrics && node.state === "running" ? activityCard(node, tasks, "node-live-activity", false) : "";
    const stages = detail.curveTasksOf ? detail.curveTasksOf(node) : [];
    const activeStage = detail.activeCurveTaskOf
      ? detail.activeCurveTaskOf(node, route.current.get("stage"))
      : detail.evaluationOf(node);
    const nodePanels = detail.nodePanelsSection ? detail.nodePanelsSection(node) : "";
    const artifacts = detail.nodeArtifactsCard ? detail.nodeArtifactsCard(node, tasks) : "";
    const steps = detail.expandedStepsCard ? detail.expandedStepsCard(node, tasks) : stepsCard(tasks);
    return `<div class="container page" data-key="page:node">
      ${result}
      ${liveCompanion}
      ${nodePanels}
      ${chartsCard((activeStage || {}).task_id, stages)}
      ${artifacts}
      ${steps}
    </div>`;
  }

  // ---------- the task page: the same page with one step ----------

  // The node whose page the task was opened from, as the address says
  const nodeOpenedFrom = (r) => (r.get("node") ? detail.nodeData(r.get("node")) : null);

  function taskBar(r) {
    const t = rowOf(r.taskId);
    const d = detail.taskOf(r.taskId);
    const node = nodeOpenedFrom(r);
    const toNode = node
      ? `<a class="page-link" href="${esc(detail.nodeHref(node.id))}" data-open-node="${esc(node.id)}" title="这个节点的主页">${icon("branch", 13)}<span class="page-link-t">${esc(node.title)}</span></a>`
      : "";
    const status = (d || t || {}).status || "pending";
    return pageBar(views.taskLabel(d || t || { task_id: r.taskId }), idTag(r.taskId), `${chip(status)}${toNode}`);
  }

  // What a task that is over says came of it: its summary, else the numbers a script reported
  function outcomeOf(d) {
    if (d.status === "failed") return d.error_text || d.error_message || d.summary || "失败";
    const numbers = (d.result || []).map((it) => `${esc(it.label || it.id)} ${esc(withUnit(it.value, it.unit))}`);
    return d.summary || numbers.join(" · ") || "—";
  }

  // What came of the task; for a failure, what went wrong and the line the run stopped on
  function taskOutcome(d) {
    const failed = d.status === "failed";
    const line = failed && d.matched_line ? `<pre class="code-box">${esc(d.matched_line)}</pre>` : "";
    return `<div class="activity-text${failed ? " neg" : ""}">${esc(outcomeOf(d))}</div>${line}`;
  }

  // What the task is doing while it runs: what it printed last, how far along it is, and for how long
  function taskActivity(d) {
    const said = (d.activity && d.activity.text) || "正在执行工单";
    const soFar = `<dl class="kv-grid kv-elapsed"><dt>已用时间</dt><dd>${elapsed(d.started_at)}</dd></dl>`;
    return `<div class="activity-text">${esc(said)}</div>${progressBar(d.progress)}${soFar}`;
  }

  // What came of the task, or what it is doing while it runs
  function taskResultCard(d) {
    const failed = d.status === "failed";
    const running = d.status === "running";
    const title = failed ? "失败原因" : running ? "当前活动" : "结果";
    return `<section class="card" data-key="task-result">
        <div class="card-h"><h2 class="card-title">${title}</h2></div>
        <div class="activity">${running ? taskActivity(d) : taskOutcome(d)}${failed ? "" : warningText(d.warnings)}</div>
      </section>`;
  }

  // What the task is and how it ran: its role, how many times, from when, for how long
  function factsCard(d) {
    const role = d.role || (d.kind === "script" ? "脚本" : "子代理");
    const until = d.status === "running" ? undefined : d.finished_at;
    return `<section class="card" data-key="task-facts"><div class="card-h"><h2 class="card-title">经过</h2></div>
        <dl class="kv-grid">
          <dt>角色</dt><dd>${esc(role)}</dd>
          <dt>执行</dt><dd>第 ${esc(Math.max(1, Number(d.dispatch_count || 0)))} 次</dd>
          <dt>开始</dt><dd class="mono">${esc(fmtDateTimeSeconds(d.started_at))}</dd>
          ${d.finished_at ? `<dt>结束</dt><dd class="mono">${esc(fmtDateTimeSeconds(d.finished_at))}</dd>` : ""}
          <dt>用时</dt><dd>${elapsed(d.started_at, until)}</dd>
        </dl>
      </section>`;
  }

  // ---------- what there is to read of the task ----------

  function fileRow(path, meta, attrs, extraCls, dlHtml) {
    const btn = `<button type="button" class="file-row${extraCls || ""}" ${attrs} title="${esc(path)}"><span class="file-ic">${icon("file", 14)}</span><span class="file-name" title="${esc(path)}">${esc(path)}</span><span class="file-meta">${meta}</span></button>`;
    return dlHtml ? `<div class="file-row-wrap">${btn}${dlHtml}</div>` : btn;
  }

  const firstLine = (text) =>
    String(text || "")
      .split("\n")
      .find((ln) => ln.trim())
      ?.replace(/^#+\s*/, "") || "";

  // One thing to read: the work order of one dispatch, the conversation of one, or the log
  function entryCard(d, it) {
    const names = { order: "工单", transcript: "代理会话", log: "日志" };
    const no = it.dispatch === null || it.dispatch === undefined ? "" : String(it.dispatch);
    const dispatch = (d.dispatches || []).find((x) => String(x.dispatch) === no);
    const kind = `${names[it.kind] || esc(it.kind)}${no ? ` · 第 ${esc(no)} 次执行` : ""}`;
    const said = it.kind === "order" ? firstLine(dispatch && dispatch.order_md) : "";
    const note = [said ? kind : "", it.note || ""].filter(Boolean).join(" · ");
    return `<button type="button" class="doc-entry" data-read-open="${esc(it.kind)}" data-read-dispatch="${esc(no)}" title="在阅读视图里打开">
        <div class="de-t">${esc(said || kind)}</div>
        ${note ? `<div class="de-s">${esc(note)}</div>` : ""}
        <div class="de-go">打开全文${icon("chevron-right", 13)}</div>
      </button>`;
  }

  // The files the task promised; one that is there opens in full and can be downloaded directly
  function deliverablesList(taskId, deliverables) {
    if (!deliverables.length) return '<div class="sec-empty">这个任务没有约定交付文件。</div>';
    return `<div class="file-list">${deliverables
      .map((d) =>
        d.exists
          ? fileRow(
              d.path,
              esc(fmtBytes(d.size_bytes)),
              `data-open-file="${esc(d.path)}"`,
              "",
              G.fileDownloadLink(taskId, d.path, { source: "deliverable", cls: "btn-ctl nd-act-btn" }),
            )
          : `<div class="file-row is-missing" title="${esc(d.path)}"><span class="file-ic">${icon("file", 14)}</span><span class="file-name" title="${esc(d.path)}">${esc(d.path)}</span><span class="file-meta neg">没有生成</span></div>`,
      )
      .join("")}</div>`;
  }

  // The files the task changed, each with how much was added and removed; one opens its diff or downloads whole
  function changedFilesList(d, deliverables) {
    const changed = d.changed_files || [];
    const hint = d.apply_command ? `<div class="sec-empty mono">${esc(d.apply_command)}</div>` : "";
    if (changed.length)
      return `<div class="file-list">${changed
        .map((f) =>
          fileRow(
            f.path,
            `<span class="add-num">+${esc(f.additions)}</span> <span class="del-num">−${esc(f.deletions)}</span>`,
            `data-open-diff="${esc(d.task_id)}" data-diff-file="${esc(f.path)}"`,
            "",
            G.fileDownloadLink(d.task_id, f.path, { cls: "btn-ctl nd-act-btn" }),
          ),
        )
        .join("")}</div>${hint}`;
    const single = d.kind === "agent" && deliverables.some((x) => x.exists);
    return `<div class="sec-empty">${single ? "单文件模式没有 Git 差异：这一步的改动就是上面的交付文件。" : "没有记录到代码改动。"}</div>${hint}`;
  }

  // The last lines of a script's log; 0-stdout pure JSON scripts show command + output.json KV table
  function logBox(d) {
    if (d.is_silent_json && detail.silentJsonBlock) {
      return `<div class="page-sec"><div class="page-sec-t">脚本输出（纯 JSON）</div>${detail.silentJsonBlock(d, d)}</div>`;
    }
    const total = d.log_total_lines;
    const said = total ? `最后 ${Math.min(40, total)} 行，共 ${fmtNum(total)} 行` : "";
    return `<div class="page-sec"><div class="page-sec-t">日志输出<span class="sec-n">${said}</span></div><pre class="code-box">${esc(d.log_tail || "（暂无输出）")}</pre></div>`;
  }

  const part = (title, count, body, extra = "") =>
    `<div class="page-sec"><div class="page-sec-t">${title}<span class="sec-n">${count}</span>${extra}</div>${body}</div>`;

  // What there is to read: the entries that open the reading view, then the task's files, then its log
  function readingCard(d) {
    const items = detail.readItems(d);
    const deliverables = d.deliverables || [];
    const changed = d.changed_files || [];
    const files = deliverables.length
      ? part("交付文件", `${deliverables.length} 个`, deliverablesList(d.task_id, deliverables))
      : "";
    const patchUrl = changed.length ? G.api.patchDownloadUrl(d.task_id) : "";
    const patchDl = patchUrl
      ? `<a class="btn-ctl nd-act" href="${esc(patchUrl)}" download="${esc(`${d.task_id}.patch`)}" title="下载 Git 差异补丁">${icon("download", 13)}下载补丁</a>`
      : "";
    const diff =
      d.kind === "agent"
        ? part("改动文件", changed.length ? `${changed.length} 个` : "", changedFilesList(d, deliverables), patchDl)
        : "";
    const entries = items.length
      ? `<div class="entry-list">${items.map((it) => entryCard(d, it)).join("")}</div>`
      : '<div class="sec-empty">这个任务没有留下可以读的东西。</div>';
    return `<section class="card" data-key="task-reading">
        <div class="card-h"><h2 class="card-title">可以读的</h2></div>
        <div class="page-secs">${entries}${files}${diff}${d.kind === "script" ? logBox(d) : ""}</div>
      </section>`;
  }

  function taskBody(r) {
    const d = detail.taskOf(r.taskId);
    if (d)
      return `<div class="container page" data-key="page:task">${taskResultCard(d)}${chartsCard(r.taskId)}${factsCard(d)}${readingCard(d)}</div>`;
    if (store.error && !rowOf(r.taskId))
      return `<div class="container page"><div class="state" role="alert">${icon("alert", 40)}<h2>找不到这个任务</h2><p>${esc(String(store.error.message || r.taskId))}</p></div></div>`;
    return `<div class="container page">${region(detail.skeleton(6, [50, 30]), 'data-key="task-waiting"')}</div>`;
  }

  // The pages a run has besides its tabs, as ``20-run.js`` draws them
  views.opened = {
    node: {
      bar: () => nodeBar(detail.nodeData(route.current.nodeId)),
      body: () => nodeBody(detail.nodeData(route.current.nodeId)),
    },
    task: { bar: () => taskBar(route.current), body: () => taskBody(route.current) },
  };

  // ---------- what a click on the page's own markup opens ----------

  // The tasks a canvas item names by its ``ref``, in time order
  function tasksUnder(el) {
    let ref = {};
    try {
      ref = JSON.parse(el.getAttribute("data-ref") || el.getAttribute("data-canvas-ref") || "{}");
    } catch {
      /* not JSON: there is nothing to match */
    }
    return detail.matchTasksByRef(ref).sort(detail.byTime);
  }

  // A band or a group of tasks on the canvas opens the page of the task that matters most among them
  function openTaskGroup(el, tasks) {
    if (!tasks.length) {
      const name =
        el.getAttribute("data-node-name") || el.getAttribute("aria-label") || el.getAttribute("data-group-name");
      G.toast(`“${name || ""}”在这次运行里还没有任务`);
      return;
    }
    detail.openTask(
      detail.chooseTask(tasks, el.getAttribute("data-step-status") || el.getAttribute("data-node-state")).task_id,
    );
  }

  // A node of the canvas opens the drawer on run tabs (Ctrl/Cmd+click jumps straight to the node page)
  function openCanvasItem(el, _t, ev) {
    const nodeId = el.getAttribute("data-node-id") || el.getAttribute("data-step-id") || "";
    if (nodeId && detail.nodeData(nodeId)) {
      if (route.current.view === "run" && G.drawer && G.drawer.inspect && !(ev && (ev.ctrlKey || ev.metaKey))) {
        G.drawer.inspect(nodeId, el);
        return;
      }
      detail.openNode(nodeId);
      return;
    }
    openTaskGroup(el, tasksUnder(el));
  }

  // A row, a card or a link that names a task opens its page; from a node's page, the node goes along in the
  // address. Where it is a link, the page goes there itself.
  function openTaskRow(el, _t, ev) {
    ev.preventDefault();
    detail.openTask(el.getAttribute("data-open-task"), route.current.view === "node" ? route.current.nodeId : null);
  }

  // The node a task's page was opened from, named by a link: the page goes there, the link itself does not
  function openNodeLink(el, _t, ev) {
    ev.preventDefault();
    detail.openNode(el.getAttribute("data-open-node"));
  }

  for (const [selector, action] of [
    [".cv-scale [data-ref], [data-canvas-ref]", openCanvasItem],
    ["[data-open-node]", openNodeLink],
    ["[data-open-task]", openTaskRow],
    ["[data-back]", () => detail.back()],
  ]) {
    G.onClick(selector, action);
  }
})(window.Grove);
