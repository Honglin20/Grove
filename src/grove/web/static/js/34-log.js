/* Grove dashboard: the log viewer.
   A job log as a reading pane of its own: numbered lines coloured by what they say, a filter, following the
   end while the task runs, a link to a line. It is the reading view's pane for ``view=log``. */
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

  // The lines of the log that match the filter, with their numbers in the file; how many there are in all
  function logRows(log, filter, current) {
    const lines = String(log.log || "").split("\n");
    const start = Number(log.start_line || 1);
    const rows = [];
    for (let i = 0; i < lines.length; i++) {
      const text = lines[i];
      if (filter && !text.toLowerCase().includes(filter)) continue;
      rows.push(logRow(start + i, text, current));
    }
    return { rows, shown: rows.length, total: log.total_lines || lines.length };
  }

  function logView(log, d) {
    const r = route.current;
    const filter = (r.get("logq") || "").trim().toLowerCase();
    const follow = ui.logFollow !== false;
    const wrap = ui.logWrap !== false;
    const { rows, shown, total } = logRows(log, filter, r.get("line"));
    const url = api.logDownloadUrl(d.task_id);
    return `<div class="log-view${wrap ? " is-wrap" : ""}">
      <div class="log-ctl">
        <label class="search">${icon("search", 15)}<input type="search" data-log-q placeholder="在日志里查找" value="${esc(r.get("logq") || "")}" aria-label="在日志里查找"></label>
        <span class="log-count">${fmtNum(total)} 行${log.truncated ? "，显示最后这些" : ""}${filter ? `，${fmtNum(shown)} 行匹配` : ""}</span>
        <div class="log-btns">
          ${d.status === "running" ? `<button type="button" class="btn-ctl${follow ? " on" : ""}" data-log-follow aria-pressed="${follow}" title="有新行时跟着滚到底部">${icon("arrow-down", 14)}跟随</button>` : ""}
          <button type="button" class="btn-ctl${wrap ? " on" : ""}" data-log-wrap aria-pressed="${wrap}" title="长行在这里换行">${icon("wrap", 14)}换行</button>
          ${url ? `<a class="btn-ctl" href="${esc(url)}" download title="把整个日志文件存下来">${icon("download", 14)}下载</a>` : ""}
        </div>
      </div>
      <div class="log-scroll" data-log-scroll>${rows.length ? rows.join("") : `<div class="state state-in-card">${icon("search", 32)}<h2>没有匹配的行</h2><p>换一个词试试。</p></div>`}</div>
    </div>`;
  }

  function logPane(_r, d) {
    const log = detail.logOf(d.task_id);
    if (log) return { title: `日志 · ${d.name}`, controls: "", pane: logView(log, d) };
    return { title: `日志 · ${d.name} · 读取中`, controls: "", pane: detail.readPad(detail.skeleton(10, [70, 30])) };
  }
  detail.readingPanes.log = logPane;

  // The log follows its end while the task runs, unless the person scrolled up to read; a line pointed at from
  // the address is brought to the middle
  let lastLogLines = 0;
  function followLog(r) {
    const scroll = document.querySelector("[data-log-scroll]");
    if (!scroll) return;
    const line = Number(r.get("line"));
    const target = line ? scroll.querySelector(`[data-line="${line}"]`) : null;
    const lines = scroll.querySelectorAll(".log-line").length;
    if (target) target.scrollIntoView({ block: "center" });
    else if (ui.logFollow !== false && lines !== lastLogLines) scroll.scrollTop = scroll.scrollHeight;
    lastLogLines = lines;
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
    route.patch({ logq: t.value.trim() || null });
  });

  // Once the page is on screen: the log at its end, or at the line the address names
  G.afterDraw(() => followLog(route.current));

  // The reader keeps following and wrapping until they turn it off; these are the first page's choices
  ui.logFollow = true;
  ui.logWrap = true;
})(window.Grove);
