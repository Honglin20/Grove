/* Grove dashboard: the reading view.
   What covers the page to be read: a work order set out as a document, and the conversation of an agent
   dispatch with its outline. DOMPurify (``vendor/``) goes over the Markdown, markdown-it (``vendor/``) sets it.
   The log has a pane here too, brought by the log viewer. */
/* global DOMPurify */
(function (G) {
  "use strict";
  const { esc, route, icon, fmtClock, fmtDuration, fmtNum } = G;
  const views = G.views;
  const detail = G.detail;

  // ---------- what there is to read for the open task ----------

  function readItems(d) {
    const items = [];
    const dispatches = d.dispatches || [];
    for (const x of dispatches) {
      if (x.order_md)
        items.push({
          kind: "order",
          dispatch: x.dispatch,
          note: `${fmtNum(x.order_lines || x.order_md.split("\n").length)} 行`,
        });
    }
    if (d.kind === "agent") {
      for (const x of dispatches) {
        if (x.transcript && x.transcript.found) items.push({ kind: "transcript", dispatch: x.dispatch, note: "" });
      }
    } else if (d.log_total_lines > 0) {
      items.push({ kind: "log", dispatch: null, note: `${fmtNum(d.log_total_lines)} 行` });
    }
    return items;
  }

  // The task's page lists the same things as the entries that open the reading view
  detail.readItems = readItems;

  // ---------- the conversation, item by item ----------

  // A tool call's input as a person reads it: JSON becomes ``key: value`` lines, a long string keeps its lines
  function formatToolInput(raw) {
    const text = String(raw || "");
    let obj = null;
    try {
      obj = JSON.parse(text);
    } catch {
      /* not JSON */
    }
    if (!obj || typeof obj !== "object" || Array.isArray(obj)) return text;
    return Object.entries(obj)
      .map(([key, v]) => {
        if (typeof v !== "string") return `${key}: ${JSON.stringify(v)}`;
        const lines = v.replace(/\r/g, "").split("\n");
        return lines.length > 1 || v.length > 80
          ? `${key}:\n${lines.map((ln) => `  ${ln}`).join("\n")}`
          : `${key}: ${v}`;
      })
      .join("\n");
  }

  function tokensText(usage) {
    if (!usage) return "";
    const parts = [];
    if (usage.input_tokens) parts.push(`输入 ${fmtNum(usage.input_tokens)}`);
    if (usage.output_tokens) parts.push(`输出 ${fmtNum(usage.output_tokens)}`);
    if (usage.cache_read_input_tokens) parts.push(`缓存读取 ${fmtNum(usage.cache_read_input_tokens)}`);
    return parts.length ? `${parts.join(" · ")} tokens` : "";
  }

  // markdown-it (``vendor/``) sets the agents' prose and the work orders; DOMPurify keeps what comes out of it
  // to safe HTML. Raw HTML in the text is shown as text, and nothing is fetched to show it: no picture.
  const markdownIt = window.markdownit
    ? window.markdownit({ html: false, linkify: false, breaks: true, typographer: false, highlight: detail.highlight })
    : null;
  const SAFE_HTML = {
    USE_PROFILES: { html: true },
    FORBID_TAGS: [
      "img",
      "video",
      "audio",
      "iframe",
      "object",
      "embed",
      "form",
      "input",
      "button",
      "select",
      "textarea",
      "style",
    ],
  };
  if (markdownIt) {
    // A link opens beside the page, never inside it
    const plainLink = (tokens, idx, options, _env, self) => self.renderToken(tokens, idx, options);
    const openLink = markdownIt.renderer.rules.link_open || plainLink;
    markdownIt.renderer.rules.link_open = (tokens, idx, options, env, self) => {
      tokens[idx].attrSet("target", "_blank");
      tokens[idx].attrSet("rel", "noopener noreferrer");
      return openLink(tokens, idx, options, env, self);
    };
  }
  function markdown(text) {
    const source = String(text || "");
    if (!markdownIt || !window.DOMPurify) return esc(source);
    return DOMPurify.sanitize(markdownIt.render(source), SAFE_HTML);
  }

  // A ``key: value`` line: the run's inputs, at the top of a work order
  const KEY_VALUE_LINE = /^([A-Za-z][A-Za-z0-9_.-]{0,40}):\s*(.*)$/;
  const KEY_VALUE_MIN = 3;

  // A document set out for reading. Runs of ``key: value`` lines (three or more together) become two-column
  // tables, as the page has always set a work order out; the rest is Markdown. Code is left alone.
  function markdownDocument(text) {
    const pieces = [];
    let prose = [];
    let pairs = [];
    const closeProse = () => {
      if (prose.length) pieces.push(markdown(prose.join("\n")));
      prose = [];
    };
    const closePairs = () => {
      if (pairs.length >= KEY_VALUE_MIN) {
        closeProse();
        const rows = pairs.map(([key, value]) => `<tr><th>${esc(key)}</th><td>${esc(value)}</td></tr>`).join("");
        pieces.push(`<table class="kv"><tbody>${rows}</tbody></table>`);
      } else {
        prose.push(...pairs.map(([key, value]) => `${key}: ${value}`));
      }
      pairs = [];
    };
    let inCode = false;
    for (const line of String(text || "").split("\n")) {
      if (/^\s*(```|~~~)/.test(line)) {
        closePairs();
        inCode = !inCode;
        prose.push(line);
      } else if (inCode) {
        prose.push(line);
      } else {
        const pair = KEY_VALUE_LINE.exec(line.trim());
        if (pair) pairs.push([pair[1], pair[2]]);
        else {
          closePairs();
          prose.push(line);
        }
      }
    }
    closePairs();
    closeProse();
    return `<div class="doc">${pieces.join("")}</div>`;
  }

  function toolUseItem(m, id, dur, open) {
    const tool = m.tool || "工具";
    const brief = m.brief || "";
    const codeHtml = brief ? `<code title="${esc(brief)}">${esc(brief)}</code>` : "";
    return `<details class="ag-item ag-tool"${id}${open ? " open" : ""}><summary>${icon("box", 14)}<b title="${esc(tool)}">${esc(tool)}</b>${codeHtml}${dur}</summary><pre class="ag-pre">${esc(formatToolInput(m.input))}</pre></details>`;
  }

  function toolResultItem(m, id, dur, open) {
    const len = (m.text || "").length;
    return `<details class="ag-item ag-result${m.is_error ? " err" : ""}"${id}${open ? " open" : ""}><summary>${icon("terminal", 14)}<span>结果${m.is_error ? "（出错）" : ""}</span><span class="ag-n">${fmtNum(len)} 字</span>${dur}</summary><pre class="ag-pre">${esc(m.text || "")}</pre></details>`;
  }

  function thinkingItem(m, id, dur, open) {
    return `<details class="ag-item ag-think"${id}${open ? " open" : ""}><summary>${icon("info", 14)}<span>思考</span>${dur}</summary><pre class="ag-pre">${esc(m.text || "")}</pre></details>`;
  }

  // Something said: the agent's prose is set as Markdown, a command is shown as it was written
  function messageItem(m, index, id, dur, tok) {
    const agent = m.role === "assistant";
    const meta = `<div class="ag-meta"><span class="ag-role">${agent ? "代理" : "指令"}</span>${m.at ? `<time class="ag-ts">${esc(fmtClock(m.at))}</time>` : ""}${dur}${tok}<button type="button" class="btn-ic ag-copy" data-copy-msg="${index}" title="复制这一段" aria-label="复制这一段">${icon("copy", 13)}</button></div>`;
    const text = agent
      ? `<div class="ag-text md">${markdown(m.text)}</div>`
      : `<div class="ag-text">${esc(m.text || "")}</div>`;
    return `<div class="ag-item ${agent ? "ag-assistant" : "ag-user"}"${id}>${meta}${text}</div>`;
  }

  // One item of the conversation; a foldable one starts open or closed as the reader asked, else by default
  function transcriptItem(m, i, fold) {
    const id = ` id="ag-${i}"`;
    const dur =
      m.dur !== undefined && m.dur !== null
        ? `<span class="ag-dur" title="到下一步用了这么久">${esc(fmtDuration(m.dur))}</span>`
        : "";
    const tokens = tokensText(m.usage);
    const tok = tokens ? `<span class="ag-tok">${esc(tokens)}</span>` : "";
    if (m.kind === "tool_use") return toolUseItem(m, id, dur, fold(false));
    if (m.kind === "tool_result") return toolResultItem(m, id, dur, fold((m.text || "").length <= 300));
    if (m.kind === "thinking") return thinkingItem(m, id, dur, fold(false));
    return messageItem(m, i, id, dur, tok);
  }

  function transcriptDoc(tr, expandAll) {
    const msgs = (tr && tr.messages) || [];
    const fold = (byDefault) => (expandAll === undefined ? byDefault : expandAll);
    const items = msgs.map((m, i) => transcriptItem(m, i, fold)).join("");
    return `<div class="ag-list">${items || '<div class="sec-empty">会话记录是空的。</div>'}</div>`;
  }

  // One line per step of the conversation; a click brings the reading pane to that step
  function transcriptOutline(tr) {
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
          text = `结果 · ${fmtNum((m.text || "").length)} 字`;
        } else if (m.kind === "thinking") {
          kind = "think";
          text = "思考";
        } else if (m.role === "assistant") {
          kind = "say";
        }
        const line = text.replace(/\s+/g, " ").slice(0, 80);
        return `<button type="button" class="read-step k-${kind}${m.is_error ? " err" : ""}" data-read-jump="${i}"><i></i><span title="${esc(line)}">${esc(line)}</span></button>`;
      })
      .join("");
    const more =
      msgs.length > shown.length
        ? `<div class="read-more">之后还有 ${fmtNum(msgs.length - shown.length)} 步</div>`
        : "";
    return `<div class="read-steps">${steps}${more}</div>`;
  }

  // ---------- the pieces the overlays share ----------

  function copyLinkBtn() {
    return `<button type="button" class="btn-ic" data-copy-link title="复制这一页的链接" aria-label="复制这一页的链接">${icon("link", 15)}</button>`;
  }

  // A choice between two ways to show something; ``second`` says which of the two is on
  function choice(label, firstText, firstAttr, secondText, secondAttr, second) {
    return `<div class="segc" role="group" aria-label="${label}"><button type="button" class="segc-btn${second ? "" : " on"}" ${firstAttr} aria-pressed="${!second}">${firstText}</button><button type="button" class="segc-btn${second ? " on" : ""}" ${secondAttr} aria-pressed="${second}">${secondText}</button></div>`;
  }

  const READING_NAMES = { order: "工单", transcript: "代理会话", log: "日志" };

  // What there is to read for the task, one entry each; the open one carries the conversation's outline
  function readingList(items, kind, dispatch) {
    return items
      .map((it) => {
        const on = it.kind === kind && String(it.dispatch) === String(dispatch);
        const tr = detail.transcriptOf(route.current.taskId, it.dispatch);
        const outline = on && it.kind === "transcript" ? transcriptOutline(tr) : "";
        const no =
          it.dispatch !== null && it.dispatch !== "" ? `<span class="ri-no">第 ${esc(it.dispatch)} 次</span>` : "";
        return `<button type="button" class="read-item${on ? " on" : ""}" data-read-open="${esc(it.kind)}" data-read-dispatch="${it.dispatch === null ? "" : esc(it.dispatch)}" aria-current="${on}"><span class="ri-name">${esc(READING_NAMES[it.kind] || it.kind)}</span>${no}${it.note ? `<span class="ri-note">${esc(it.note)}</span>` : ""}</button>${outline}`;
      })
      .join("");
  }

  const readPad = (inner) => `<div class="read-pad">${inner}</div>`;

  // ---------- the pane of each kind of document ----------

  // The work order of a dispatch: set out as a document, or as it was written
  function orderPane(r, d, dispatch) {
    const disp = (d.dispatches || []).find((x) => x.dispatch === dispatch) || null;
    const md = (disp ? disp.order_md : "") || d.order_md || "";
    const raw = Boolean(r.get("raw"));
    return {
      title: `工单${disp ? ` · 第 ${disp.dispatch} 次执行` : ""}`,
      controls: md ? choice("工单的显示方式", "排版", 'data-read-raw="0"', "原文", 'data-read-raw="1"', raw) : "",
      pane: readPad(raw || !md ? `<pre class="doc-raw">${esc(md || "（无工单文本）")}</pre>` : markdownDocument(md)),
    };
  }

  // The conversation of a dispatch, as a document to be read
  function transcriptPane(r, _d, dispatch) {
    const title = `代理会话 · 第 ${dispatch} 次执行`;
    const tr = detail.transcriptOf(r.taskId, dispatch);
    const nothing = (heading, text) => ({
      title,
      controls: "",
      pane: readPad(
        `<div class="state state-in-card">${icon("message", 32)}<h2>${heading}</h2>${text ? `<p>${text}</p>` : ""}</div>`,
      ),
    });
    if (!tr) return { title, controls: "", pane: readPad(detail.skeleton(6)) };
    if (!tr.found) {
      return nothing(
        "没有找到这次执行的代理会话",
        "Grove 只读宿主自己的会话目录：Claude Code 在 ~/.claude/projects/，CAC 在 ~/.cac/projects/，按工单路径对上号。由脚本扮演代理的任务没有会话。",
      );
    }
    if (tr.omitted) return nothing("这份会话太大，离线归档没有带上它", "");
    const span = tr.started_at ? `${esc(fmtClock(tr.started_at))} → ${esc(fmtClock(tr.ended_at))}` : "";
    const expandAll = r.get("expand") === "1";
    const usage = tokensText(tr.usage);
    return {
      title,
      controls: `${choice("折叠", "按默认折叠", 'data-read-expand="0"', "全部展开", 'data-read-expand="1"', expandAll)}${copyLinkBtn()}`,
      pane: readPad(
        `<div class="ag-head"><span>${esc(tr.model || tr.host || "")}</span><span>${fmtNum(tr.messages.length)} 条</span>${span ? `<span>${span}</span>` : ""}${tr.truncated ? "<span>已截断</span>" : ""}${usage ? `<span>${esc(usage)}</span>` : ""}</div>${transcriptDoc(tr, expandAll || undefined)}`,
      ),
    };
  }

  // What the reading view shows in its pane, by the kind of document open; the log viewer brings its own
  detail.readingPanes = { order: orderPane, transcript: transcriptPane };

  // What covers the task's page: at the left of its bar 「← 返回」, then where this is (the task, the view of
  // it that is open), and the view's own controls at the right
  function readOverlayHTML() {
    const r = route.current;
    const kind = r.get("view");
    const open = detail.covered() && Object.hasOwn(detail.readingPanes, kind);
    const shell = `<div id="read-overlay" class="overlay read-view" role="dialog" aria-label="阅读视图"${open ? "" : " hidden"}>`;
    if (!open) return `${shell}</div>`;
    const taskId = r.taskId;
    const d = detail.taskOf(taskId);
    const dispatch = detail.dispatchRead(r, d);
    const listHtml = d ? readingList(readItems(d), kind, dispatch) : "";
    const { title, controls, pane } = d
      ? detail.readingPanes[kind](r, d, dispatch)
      : { title: "", controls: "", pane: readPad(detail.skeleton(6)) };
    const named = d ? views.taskLabel(d) : taskId;
    return `${shell}
      <div class="ov-top">
        ${detail.backButton()}
        <div class="ov-crumb"><span class="ov-name" title="${esc(named)}">${esc(named)}</span><span class="ov-sep" aria-hidden="true">›</span><h2 class="ov-title" title="${esc(title)}">${esc(title)}</h2></div>
        <div class="ov-ctl">${controls}${copyLinkBtn()}</div>
      </div>
      <div class="ov-body">
        <aside class="read-files" aria-label="这份任务可以读的内容">${listHtml || '<div class="sec-empty">没有可读的内容</div>'}</aside>
        <div class="read-pane" id="read-pane">${pane}</div>
      </div>
    </div>`;
  }
  views.readOverlay = readOverlayHTML;

  // A document set out for reading, and the pieces the diff's overlay shares: for the tests, and for the parts
  detail.markdownDocument = markdownDocument;
  detail.transcriptDoc = transcriptDoc;
  detail.choice = choice;
  detail.copyLinkBtn = copyLinkBtn;
  detail.readPad = readPad;

  // ---------- what the reader asks the folds to do ----------

  // What the transcript's folds were told the time before, to hear the order only when it changes
  let lastExpand = null;

  // 「全部展开」 and 「按默认折叠」 are orders: they set every fold, once, when they change
  function applyFoldOrder(r) {
    if (r.get("view") !== "transcript") return;
    const expand = r.get("expand");
    if (expand !== lastExpand && expand !== null) {
      const list = document.querySelector("#read-pane .ag-list");
      if (list) G.setFolds(list, expand === "1");
    }
    lastExpand = expand;
  }

  // ---------- clicks in the reading view ----------

  // Opens the reading view an entry names (the order, the conversation, the log). The entry of the view that is
  // open already, in the list of what there is to read, closes it.
  function openReading(el, t) {
    const kind = el.getAttribute("data-read-open");
    const rawNo = el.getAttribute("data-read-dispatch");
    const dispatch = rawNo ? Number(rawNo) : null;
    const cur = route.current;
    const same =
      cur.get("view") === kind && String(cur.get("dispatch") || "") === String(dispatch === null ? "" : dispatch);
    if (same && t.closest(".read-files")) return;
    detail.openView({ view: kind, dispatch, raw: null, line: null });
  }

  function setRaw(el) {
    route.go(route.with({ raw: el.getAttribute("data-read-raw") === "1" ? "1" : null }), { replace: true });
  }

  function setExpand(el) {
    route.go(route.with({ expand: el.getAttribute("data-read-expand") === "1" ? "1" : "0" }), { replace: true });
  }

  // Brings one message of the conversation into view and flashes it
  function jumpToMessage(el) {
    const target = document.getElementById(`ag-${el.getAttribute("data-read-jump")}`);
    if (!target) return;
    if (target.tagName === "DETAILS") target.open = true;
    target.scrollIntoView({ block: "start" });
    target.classList.remove("flash");
    void target.offsetWidth;
    target.classList.add("flash");
  }

  async function copyMessage(el) {
    const tr = detail.transcriptOf(
      route.current.taskId,
      detail.dispatchRead(route.current, detail.taskOf(route.current.taskId)),
    );
    const m = tr && tr.messages ? tr.messages[Number(el.getAttribute("data-copy-msg"))] : null;
    if (m) G.toast((await G.copyText(m.text || "")) ? "已复制" : "没有复制成功");
  }

  async function copyLink() {
    G.toast((await G.copyText(location.href)) ? "链接已复制" : "没有复制成功");
  }

  for (const [selector, action] of [
    ["[data-read-open]", openReading],
    ["[data-read-raw]", setRaw],
    ["[data-read-expand]", setExpand],
    ["[data-read-jump]", jumpToMessage],
    ["[data-copy-msg]", copyMessage],
    ["[data-copy-link]", copyLink],
  ]) {
    G.onClick(selector, action);
  }

  // Once the page is on screen: the folds as the last order left them
  G.afterDraw(() => applyFoldOrder(route.current));
})(window.Grove);
