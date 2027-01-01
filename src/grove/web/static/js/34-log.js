/* Grove dashboard: the log viewer.
   A job log as a reading pane of its own: numbered lines coloured by what they say, a filter, following the
   end while the task runs, a link to a line. A long log is drawn a window at a time. It is the reading view's
   pane for ``view=log``. */
(function (G) {
  "use strict";
  const { esc, route, ui, icon, api, fmtNum } = G;
  const detail = G.detail;

  const LOG_ERR = /(\berror\b|exception|traceback|\bfatal\b|\bpanic\b|\bcritical\b|错误|异常|失败| segmentat)/i;
  const LOG_WARN = /(\bwarn(ing)?\b|deprecat|警告|注意)/i;
  const LOG_OK = /(^|\s)(ok|pass(ed)?|success(ful)?)\s*[:!]|✓|✔|成功|通过/i;

  function logLineClass(text) {
    if (LOG_ERR.test(text)) return " is-err";
    if (LOG_WARN.test(text)) return " is-warn";
    if (LOG_OK.test(text)) return " is-ok";
    return "";
  }

  function logRow(no, text, current) {
    const currentCls = Number(current) === no ? " is-current" : "";
    return `<div class="log-line${logLineClass(text)}${currentCls}" id="L${no}" data-line="${no}"><button type="button" class="log-ln" data-log-line="${no}" title="链接到第 ${no} 行" aria-label="链接到第 ${no} 行">${no}</button><code class="log-tx">${esc(text) || " "}</code></div>`;
  }

  // ---------- a long log is drawn a window at a time ----------

  // The server sends at most 5000 lines. Drawn all at once they were 16,000 elements on the page, made again
  // for every tick and for every keystroke in the filter: the page stood still for a fifth of a second each
  // time. A log longer than WINDOW lines is drawn as WINDOW lines around where the person reads — at its end
  // while it is followed — and the lines outside as empty space of the height they take; the window moves as
  // the person scrolls.
  const WINDOW = 300;
  const LINE_PX = 20.8; // a row of one line (``.log-line`` of the stylesheet); a row on the page is measured once drawn
  const CHARS = 100; // characters a row of the pane holds when it wraps, until one on the page is measured

  // What the last drawing was made of: the lines that pass the filter, whether they wrap, and the task whose
  // log it is
  let drawn = { lines: [], wrap: true, log: null, task: {}, filter: null };

  // The lines that pass the filter, with their numbers in the file
  function logLines(log, filter) {
    const lines = String(log.log || "").split("\n");
    const start = Number(log.start_line || 1);
    const out = [];
    for (let i = 0; i < lines.length; i++) {
      if (filter && !lines[i].toLowerCase().includes(filter)) continue;
      out.push({ no: start + i, text: lines[i] });
    }
    return out;
  }

  // How many rows of the pane a line takes: one, or as many as its text wraps to at the pane's width
  function rowsOf(text) {
    if (!drawn.wrap) return 1;
    return Math.max(1, Math.ceil(text.length / (ui.logChars || CHARS)));
  }

  // The height lines take, in px: the rows they are taken to need, at the height a row has on the page, as
  // the window drawn came out against that (``measure``)
  const linePx = () => ui.logLinePx || LINE_PX;
  const heightOf = (lines) =>
    Math.round(lines.reduce((sum, x) => sum + rowsOf(x.text), 0) * linePx() * (ui.logScale || 1));

  // Where the window starts: at the line the address names, at the end while following, else where it was left
  // …and at the end while following, else where it was left — except for a filter typed anew: its matches
  // are other lines, so a place kept by number would be somewhere else; they show from the end while
  // following, else from the first
  function windowStart(lines, at, anew) {
    const last = Math.max(0, lines.length - WINDOW);
    if (lines.length <= WINDOW) return 0;
    if (at >= 0) return Math.min(last, Math.max(0, at - Math.floor(WINDOW / 2)));
    if (anew) return ui.logFollow !== false ? last : 0;
    if (ui.logFollow !== false) return last;
    return Math.min(last, Math.max(0, Number(ui.logTop) || 0));
  }

  // The lines of the window, with the lines outside it as empty space of their height
  function windowMarkup(lines, top, current) {
    const gap = (side, part) => `<div class="log-gap" data-log-gap="${side}" style="height:${heightOf(part)}px"></div>`;
    const rows = lines.slice(top, top + WINDOW).map((x) => logRow(x.no, x.text, current));
    if (lines.length <= WINDOW) return rows.join("");
    return `${gap("top", lines.slice(0, top))}${rows.join("")}${gap("bottom", lines.slice(top + WINDOW))}`;
  }

  function logView(log, d) {
    const r = route.current;
    const filter = (r.get("logq") || "").trim().toLowerCase();
    const follow = ui.logFollow !== false;
    const wrap = ui.logWrap !== false;
    const lines = logLines(log, filter);
    const line = r.get("line");
    const anew = drawn.filter !== filter;
    const top = windowStart(lines, line ? lines.findIndex((x) => x.no === Number(line)) : -1, anew);
    if (drawn.wrap !== wrap) ui.logScale = 1; // the heights of the lines not drawn are taken anew
    drawn = { lines, wrap, log, task: d, filter };
    ui.logTop = top;
    const total = log.total_lines || lines.length;
    const url = api.logDownloadUrl(d.task_id);
    return `<div class="log-view${wrap ? " is-wrap" : ""}">
      <div class="log-ctl">
        <label class="search">${icon("search", 15)}<input type="search" data-log-q placeholder="在日志里查找" value="${esc(r.get("logq") || "")}" aria-label="在日志里查找"></label>
        <span class="log-count">${fmtNum(total)} 行${log.truncated ? "，显示最后这些" : ""}${filter ? `，${fmtNum(lines.length)} 行匹配` : ""}</span>
        <div class="log-btns">
          ${d.status === "running" ? `<button type="button" class="btn-ctl${follow ? " on" : ""}" data-log-follow aria-pressed="${follow}" title="有新行时跟着滚到底部">${icon("arrow-down", 14)}跟随</button>` : ""}
          <button type="button" class="btn-ctl${wrap ? " on" : ""}" data-log-wrap aria-pressed="${wrap}" title="长行在这里换行">${icon("wrap", 14)}换行</button>
          ${url ? `<a class="btn-ctl" href="${esc(url)}" download title="把整个日志文件存下来">${icon("download", 14)}下载</a>` : ""}
        </div>
      </div>
      <div class="log-scroll" data-log-scroll>${lines.length ? windowMarkup(lines, top, line) : `<div class="state state-in-card">${icon("search", 32)}<h2>没有匹配的行</h2><p>换一个词试试。</p></div>`}</div>
    </div>`;
  }

  function logPane(_r, d) {
    const log = detail.logOf(d.task_id);
    if (log) return { title: "日志", controls: "", pane: logView(log, d) };
    return { title: "日志 · 读取中", controls: "", pane: detail.readPad(detail.skeleton(10, [70, 30])) };
  }
  detail.readingPanes.log = logPane;

  // The first row the person sees — its line, and how far its top is below the top of the pane. It is read
  // from the rows on the page, so it holds whatever the heights of the lines outside the window are taken to be
  function anchorOf(scroll) {
    const top = scroll.getBoundingClientRect().top;
    for (const row of scroll.querySelectorAll(".log-line")) {
      const at = row.getBoundingClientRect();
      if (at.bottom > top) return { line: Number(row.getAttribute("data-line")), offset: at.top - top };
    }
    return null;
  }

  // The row of the log at a height in the pane, by the heights the lines are taken to have: a way into the
  // empty space outside the window, where no row is to be seen
  function rowAt(offset) {
    let sum = 0;
    for (let i = 0; i < drawn.lines.length; i++) {
      sum += rowsOf(drawn.lines[i].text) * linePx() * (ui.logScale || 1);
      if (sum > offset) return i;
    }
    return Math.max(0, drawn.lines.length - 1);
  }

  // Whether the empty space after the window has come up to the bottom of the pane, within ``rows`` rows
  function nearTheEnd(scroll, rows) {
    const gap = scroll.querySelector('[data-log-gap="bottom"]');
    if (!gap) return true;
    return gap.getBoundingClientRect().top < scroll.getBoundingClientRect().bottom + rows * linePx();
  }

  // The window is moved to start at line ``top``, and the person stays where they were: with the first row
  // they see where it was when one is to be seen (a scroll a little at a time); else — a jump into the empty
  // space outside the window — with the row at the top of the pane, as the heights take it to be (``first``),
  // at the top of the pane
  function moveWindow(scroll, top, first) {
    const anchor = anchorOf(scroll);
    ui.logTop = top;
    scroll.innerHTML = windowMarkup(drawn.lines, top, route.current.get("line"));
    const row =
      anchor && anchor.offset < scroll.clientHeight ? scroll.querySelector(`[data-line="${anchor.line}"]`) : null;
    if (row) scroll.scrollTop += row.getBoundingClientRect().top - scroll.getBoundingClientRect().top - anchor.offset;
    else scroll.scrollTop = heightOf(drawn.lines.slice(0, first));
  }

  // Following is the person's too: scrolling away from the end of a log that is followed stops the following
  // (the next lines do not pull them back), scrolling to the very end starts it again. The button says so.
  function followByScroll(atEnd) {
    if (drawn.task.status !== "running" || ui.logFollow === atEnd) return;
    ui.logFollow = atEnd;
    const button = document.querySelector("[data-log-follow]");
    if (!button) return;
    button.classList.toggle("on", atEnd);
    button.setAttribute("aria-pressed", atEnd ? "true" : "false");
  }

  // The window follows the person: it is moved so that a quarter of it is above the row at the top of the
  // pane — when less than that is, or when the empty space after it has come near the pane's bottom
  function followScroll(scroll) {
    const n = drawn.lines.length;
    if (n <= WINDOW) return;
    const top = Number(ui.logTop) || 0;
    const first = rowAt(scroll.scrollTop);
    const last = rowAt(scroll.scrollTop + scroll.clientHeight);
    followByScroll(nearTheEnd(scroll, 0));
    const margin = Math.floor(WINDOW / 4);
    if (first >= top + margin && last < top + WINDOW - margin) return;
    const next = Math.min(n - WINDOW, Math.max(0, first - margin));
    if (next !== top) moveWindow(scroll, next, first);
  }

  // How the window drawn came out against what its lines were taken to need, where lines wrap: the heights
  // of the lines not drawn are scaled by it. (Without wrapping a row of one line has the height a row has.)
  function calibrate(rows, row) {
    if (rows.length !== WINDOW || !row) return;
    const actual = rows[rows.length - 1].getBoundingClientRect().bottom - row.getBoundingClientRect().top;
    const top = Number(ui.logTop) || 0;
    const estimate = heightOf(drawn.lines.slice(top, top + WINDOW)) / (ui.logScale || 1);
    if (estimate > 0) ui.logScale = Math.max(0.5, Math.min(2, actual / estimate));
  }

  // What a row and a character really measure on this page, for the heights of the lines not drawn
  function measure(scroll) {
    const rows = scroll.querySelectorAll(".log-line");
    const row = rows[0];
    if (row && row.getBoundingClientRect) ui.logLinePx = row.getBoundingClientRect().height || ui.logLinePx;
    if (drawn.wrap) calibrate(rows, row);
    if (ui.logChars || !document.createRange) return;
    const text = [...scroll.querySelectorAll(".log-tx")].find((el) => (el.textContent || "").length >= 12);
    if (!text) return;
    const range = document.createRange();
    range.selectNodeContents(text);
    const width = range.getBoundingClientRect().width;
    if (width > 0 && text.clientWidth > 40)
      ui.logChars = Math.max(20, Math.floor((text.clientWidth - 16) / (width / text.textContent.length)));
  }

  // The log is at its end while it is followed — on every drawing, also one that moved the window to the end
  // under a person who was reading higher up (they turned following back on) or changed the heights the lines
  // not drawn are taken to have; following is off once they scroll away (``followByScroll``). A line pointed
  // at from the address is brought to the middle (its window is drawn around it: ``windowStart``)
  function followLog(r) {
    const scroll = document.querySelector("[data-log-scroll]");
    if (!scroll) return;
    const line = Number(r.get("line"));
    const target = line ? scroll.querySelector(`[data-line="${line}"]`) : null;
    if (target) target.scrollIntoView({ block: "center" });
    else if (ui.logFollow !== false) scroll.scrollTop = scroll.scrollHeight;
    measure(scroll);
  }

  // ---------- clicks on the log and its filter ----------

  // A line number of the log: the address points at this line from now on, and the link to it is copied
  async function copyLineLink(el) {
    route.patch({ line: el.getAttribute("data-log-line") });
    document.querySelectorAll(".log-line.is-current").forEach((x) => x.classList.remove("is-current"));
    const row = el.closest(".log-line");
    if (row) row.classList.add("is-current");
    G.toast((await G.copyText(location.href)) ? "这一行的链接已复制" : "没有复制成功");
  }

  function toggleLogFollow() {
    ui.logFollow = !ui.logFollow;
    G.redraw();
  }

  function toggleLogWrap() {
    ui.logWrap = !ui.logWrap;
    G.redraw();
  }

  for (const [selector, action] of [
    ["[data-log-line]", copyLineLink],
    ["[data-log-follow]", toggleLogFollow],
    ["[data-log-wrap]", toggleLogWrap],
  ]) {
    G.onClick(selector, action);
  }

  // The filter of the log lives in the address too
  document.addEventListener("input", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLInputElement) || !t.hasAttribute("data-log-q")) return;
    // As typed, spaces included: the filter matches without what surrounds it (``logView``), and a space
    // typed in the middle must stay in the box
    route.patch({ logq: t.value || null });
  });

  // Scrolling in the log moves its window (the listener on the document, since the pane is drawn anew)
  document.addEventListener(
    "scroll",
    (ev) => {
      const el = ev.target;
      if (el instanceof Element && el.hasAttribute("data-log-scroll")) followScroll(el);
    },
    true,
  );

  // Once the page is on screen: the log at its end, or at the line the address names
  G.afterDraw(() => followLog(route.current));

  // The reader keeps following and wrapping until they turn it off; these are the first page's choices
  ui.logFollow = true;
  ui.logWrap = true;
  // Exported for unit tests
  G.logView = { logView, logLines, windowMarkup, WINDOW };
})(window.Grove);
