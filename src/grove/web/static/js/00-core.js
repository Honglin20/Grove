/* Grove dashboard: the shared vocabulary.
   The words and colours a run's states have, the formatting of numbers, times and sizes for the screen, the
   small pieces every part draws (icons, chips, the pager), the theme, copying, and the tooltip; and the little
   bus one part announces on and another listens to. The parts share one global (``Grove``) and load in
   file-name order; this file comes first. */
window.Grove = window.Grove || {};
(function (G) {
  "use strict";

  // The offline page carries everything in one document; there is no server behind it
  const ARCHIVE_EL = document.getElementById("grove-archive-data");
  const ARCHIVE = ARCHIVE_EL ? JSON.parse(ARCHIVE_EL.textContent) : null;

  const TABS = [
    ["overview", "总览"],
    ["process", "流程"],
    ["charts", "图表"],
    ["tables", "表格"],
    ["records", "记录"],
  ];
  const TAB_KEYS = TABS.map(([k]) => k);
  const TAB_LABEL = Object.fromEntries(TABS);

  // Plain words. A run: 运行中 / 等人确认 / 停滞 / 已结束 / 已叫停 / 失败. A task: 完成 / 运行中 / 排队中 / 失败 / 已作废
  const STATUS_LABEL = {
    running: "运行中",
    attention: "等人确认",
    stalled: "停滞",
    finished: "已结束",
    stopped: "已叫停",
    failed: "失败",
    done: "完成",
    ready: "排队中",
    cancelled: "已作废",
    pending: "未开始",
    unfinished: "未完成",
  };
  // One colour for one meaning: under way is blue, needs a person is amber, no progress is coral, went well
  // is green, went badly is red, and what a person ended or what has not started is grey
  const TONE = {
    running: "running",
    attention: "attention",
    stalled: "stalled",
    finished: "good",
    stopped: "neutral",
    failed: "bad",
    done: "good",
    ready: "queued",
    cancelled: "neutral",
    pending: "neutral",
    // Left running where the run is over: it is a fact about the run, not a state that asks for anything
    unfinished: "neutral",
  };
  const LIVE_STATUSES = new Set(["running", "attention", "stalled"]);
  const TERMINAL_STATUSES = new Set(["finished", "stopped", "failed"]);
  const TASK_TERMINAL = new Set(["done", "failed", "cancelled"]);

  // A drawing is laid out in units and shown at 12/11 px per unit (``grove.plot.charts.TEXT_SCALE``): 11 units
  // of text are 12 px on the page. The page asks for the widths it has, in units.
  const TEXT_SCALE = 12 / 11;

  // ---------- text ----------

  const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const esc = (v) => String(v === null || v === undefined ? "" : v).replace(/[&<>"']/g, (c) => ESCAPES[c]);
  const pad2 = (n) => String(n).padStart(2, "0");

  function fmtDuration(sec) {
    if (sec === null || sec === undefined || sec === "" || Number.isNaN(Number(sec))) return "—";
    const raw = Math.max(0, Number(sec));
    if (raw < 1) return raw > 0 ? "不到 1 秒" : "0 秒";
    const s = Math.round(raw);
    if (s < 60) return `${s} 秒`;
    const m = Math.floor(s / 60);
    const r = s % 60;
    if (m < 60) return r ? `${m} 分 ${pad2(r)} 秒` : `${m} 分钟`;
    const h = Math.floor(m / 60);
    const rm = m % 60;
    return rm ? `${h} 小时 ${rm} 分` : `${h} 小时`;
  }

  // The same in the width of a table cell: 45 秒, 3:05, 1:20:03
  function fmtShortDuration(sec) {
    if (sec === null || sec === undefined || sec === "" || Number.isNaN(Number(sec))) return "—";
    const s = Math.round(Math.max(0, Number(sec)));
    if (s < 60) return `${s} 秒`;
    const hh = Math.floor(s / 3600);
    const mm = Math.floor((s % 3600) / 60);
    const ss = pad2(s % 60);
    return hh ? `${hh}:${pad2(mm)}:${ss}` : `${mm}:${ss}`;
  }

  function toDate(ts) {
    if (ts === null || ts === undefined || ts === "") return null;
    const d = new Date(typeof ts === "number" ? ts * 1000 : ts);
    return Number.isNaN(d.getTime()) ? null : d;
  }

  function fmtDateTime(ts) {
    const d = toDate(ts);
    return d
      ? `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`
      : "—";
  }

  // The date and the clock to the second: when something happened in a run, which may last a minute
  function fmtDateTimeSeconds(ts) {
    const d = toDate(ts);
    return d ? `${fmtDateTime(ts)}:${pad2(d.getSeconds())}` : "—";
  }

  function fmtClock(ts) {
    const d = toDate(ts);
    return d ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}` : "";
  }

  // "刚刚", "12 秒前", "3 分钟前", "2 小时前", then the day and the clock time; the exact time goes in a title
  function fmtRel(ts, now) {
    const d = toDate(ts);
    if (!d) return "—";
    const at = now === undefined ? Date.now() : now;
    const diff = at - d.getTime();
    if (diff < 0) return fmtDateTime(ts);
    if (diff < 10e3) return "刚刚";
    if (diff < 60e3) return `${Math.floor(diff / 1e3)} 秒前`;
    if (diff < 3600e3) return `${Math.floor(diff / 60e3)} 分钟前`;
    if (diff < 12 * 3600e3) return `${Math.floor(diff / 3600e3)} 小时前`;
    const today = new Date(at);
    const year = d.getFullYear() === today.getFullYear() ? "" : `${d.getFullYear()}-`;
    return `${year}${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }

  function fmtBytes(n) {
    const v = Number(n) || 0;
    if (v >= 1024 * 1024) return `${(v / (1024 * 1024)).toFixed(1)} MB`;
    if (v >= 1024) return `${Math.round(v / 1024)} KB`;
    return `${v} B`;
  }

  // Whether a value reads as a number: a count comes from the data as a number, or as text that is one
  const isCount = (v) =>
    typeof v === "number" ? Number.isFinite(v) : typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v));

  // A count with its thousands separated; what is not a number is 「—」
  const fmtNum = (n) => (isCount(n) ? Number(n).toLocaleString("en-US") : "—");

  // A figure with no more digits than it needs: 0.9812 stays, 1.0 is 1. The page puts the result on screen as
  // it is, so it is never anything but a number: what does not read as one is 「—」.
  function fmtScore(v) {
    if (v === null || v === undefined || v === "") return "";
    return isCount(v) ? String(Number(Number(v).toPrecision(6))) : "—";
  }

  // The value of something the method pinned, as plain text: a number as it was written, or the words it wrote
  // (the name of a model, a setting). Not escaped: whoever puts it on screen escapes it.
  function pinnedValue(it) {
    const value = it.value === null || it.value === undefined ? "" : String(it.value);
    return `${it.prefix || ""}${value}`;
  }

  // ---------- small shared pieces ----------

  // An icon of Lucide (``05-icons.js`` carries the drawings), drawn at ``size`` px in the colour of its surroundings
  function icon(name, size) {
    const s = size || 16;
    const drawing = (G.ICONS && G.ICONS[name]) || "";
    return `<svg class="ic" width="${s}" height="${s}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${drawing}</svg>`;
  }

  // A status chip: the coloured dot and the word say the same thing
  function chip(status, extra) {
    const label = (extra && extra.label) || STATUS_LABEL[status] || status;
    const tone = (extra && extra.tone) || TONE[status] || "neutral";
    return `<span class="chip" data-tone="${tone}"><i class="dot"></i>${esc(label)}</span>`;
  }

  // 「第 n / m 页」, with a button to the page before and the page after (disabled where there is none)
  function pagerHTML(page, pages) {
    const button = (no, label, glyph) =>
      no
        ? `<button type="button" class="btn-ic" data-page="${no}" title="${label}" aria-label="${label}">${icon(glyph, 16)}</button>`
        : `<button type="button" class="btn-ic" disabled aria-label="${label}">${icon(glyph, 16)}</button>`;
    return `<div class="pager">${button(page > 1 ? page - 1 : 0, "上一页", "chevron-left")}<span>第 ${page} / ${pages} 页</span>${button(page < pages ? page + 1 : 0, "下一页", "chevron-right")}</div>`;
  }

  function theme() {
    return document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  }

  function setTheme(next) {
    document.documentElement.setAttribute("data-theme", next);
    try {
      localStorage.setItem("grove-theme", next);
    } catch {
      /* storage refused: the choice lasts for the page */
    }
    G.emit("theme");
  }

  function initTheme() {
    let saved = null;
    try {
      saved = localStorage.getItem("grove-theme");
    } catch {
      /* no storage */
    }
    if (!saved)
      saved = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    if (!document.documentElement.getAttribute("data-theme"))
      document.documentElement.setAttribute("data-theme", saved);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // A page opened from a file, or a browser without the permission: select and copy the old way
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try {
        ok = document.execCommand("copy");
      } catch {
        ok = false;
      }
      ta.remove();
      return ok;
    }
  }

  // ---------- what is under the pointer ----------

  const tip = { el: null, current: null };
  function nodeForInspect(target) {
    const holder = target.hasAttribute("data-inspect-node")
      ? target
      : target.closest && target.closest("[data-inspect-node]");
    const id = holder ? holder.getAttribute("data-inspect-node") : "";
    const nodes = (G.store && G.store.run && G.store.run.nodes) || [];
    if (!id || !nodes.length) return { node: null, holder: null };
    return { node: nodes.find((n) => n.id === id) || null, holder };
  }
  function metricUnitOf(unit) {
    if (unit === "pct" || unit === "percent") return "%";
    return unit ? ` ${unit}` : "";
  }
  function metricPctText(m) {
    if (m.delta_text) return m.delta_text;
    if (!isCount(m.value) || !isCount(m.baseline) || Math.abs(Number(m.baseline)) <= 1e-12) return "";
    const pct = ((Number(m.value) - Number(m.baseline)) / Math.abs(Number(m.baseline))) * 100;
    return Math.abs(pct) < 0.005 ? "持平" : `${pct > 0 ? "+" : ""}${pct.toFixed(2)}%`;
  }
  function metricDeltaLine(m) {
    if (!m) return "";
    const val = m.value == null || m.value === "" ? "" : `${fmtScore(m.value)}${metricUnitOf(m.unit)}`;
    const base = [m.label || m.id || "", val].filter(Boolean).join(" ");
    const delta = metricPctText(m);
    if (!delta) return base;
    return base ? `${base} (${delta})` : delta;
  }
  function appendUniqueLine(out, text) {
    if (text && !out.some((ln) => ln.includes(text))) out.push(text);
  }
  function mergeTipTitle(baseLines, title, isStar) {
    const prefix = isStar ? `★ ${title}` : title;
    const hasTitle = baseLines.some((ln) => ln.trim() === title || ln.trim() === `★ ${title}`);
    const out = title && !hasTitle ? [prefix] : [];
    baseLines.forEach((ln) => out.push(isStar && ln.trim() === title && !out.length ? prefix : ln));
    return out;
  }
  function enrichedTipLines(target, rawText) {
    const baseLines = rawText ? String(rawText).split("\n").filter(Boolean) : [];
    const { node, holder } = nodeForInspect(target);
    if (!node) return baseLines;
    const isStar = Boolean(
      node.best || target.hasAttribute("data-milestone") || holder?.hasAttribute("data-milestone"),
    );
    const title = String(node.title || node.label || node.id || "").trim();
    const out = mergeTipTitle(baseLines, title, isStar);
    const brief = String(node.brief || "").trim();
    if (brief && brief !== title) appendUniqueLine(out, brief);
    const deltas = (node.metrics || []).slice(0, 2).map(metricDeltaLine).filter(Boolean);
    if (deltas.length) appendUniqueLine(out, deltas.join(" · "));
    return out;
  }
  function tipShow(target, x, y) {
    const lines = enrichedTipLines(target, target.getAttribute("data-tip") || "");
    if (!lines.length) return;
    if (!tip.el) {
      tip.el = document.createElement("div");
      tip.el.className = "tip";
      tip.el.setAttribute("role", "tooltip");
      document.body.appendChild(tip.el);
    }
    if (tip.current !== target) {
      tip.el.innerHTML = lines.map((line) => `<div>${esc(line)}</div>`).join("");
      tip.current = target;
    }
    tip.el.hidden = false;
    tipMove(x, y);
  }
  function tipMove(x, y) {
    if (!tip.el || tip.el.hidden) return;
    const pad = 14;
    const r = tip.el.getBoundingClientRect();
    let left = x + pad;
    let top = y + pad;
    if (left + r.width > window.innerWidth - 8) left = x - r.width - pad;
    if (top + r.height > window.innerHeight - 8) top = y - r.height - pad;
    tip.el.style.transform = `translate(${Math.max(8, left)}px, ${Math.max(8, top)}px)`;
  }
  function tipHide() {
    if (tip.el) tip.el.hidden = true;
    tip.current = null;
  }
  document.addEventListener("pointerover", (ev) => {
    const t = ev.target;
    if (!(t instanceof Element)) return;
    const target = t.closest("[data-tip], [data-inspect-node]");
    if (target) tipShow(target, ev.clientX, ev.clientY);
    else if (tip.current && !tip.current.contains(t)) tipHide();
  });
  document.addEventListener("pointermove", (ev) => {
    if (tip.current) tipMove(ev.clientX, ev.clientY);
  });
  document.addEventListener("pointerout", (ev) => {
    if (tip.current && !tip.current.contains(ev.relatedTarget)) tipHide();
  });
  window.addEventListener("scroll", tipHide, true);

  // ---------- a name one part announces and another listens for ----------

  const bus = {};
  G.on = (name, fn) => {
    (bus[name] = bus[name] || []).push(fn);
  };
  G.emit = (name, arg) => {
    (bus[name] || []).forEach((fn) => fn(arg));
  };

  // ---------- what this part hands to the others ----------

  G.ARCHIVE = ARCHIVE;
  G.TABS = TABS;
  G.TAB_KEYS = TAB_KEYS;
  G.TAB_LABEL = TAB_LABEL;
  G.STATUS_LABEL = STATUS_LABEL;
  G.TONE = TONE;
  // A run that is not over and whose engine is gone (``runtime/engine_mark.py``): the page says so
  // instead of 运行中, and its clock stands where it last changed
  function engineGone(run) {
    return !!run && !!run.engine && run.engine.alive === false && LIVE_STATUSES.has(run.status);
  }

  // What a run is called on a page: its status, or 运行已中断
  function statusName(run) {
    return engineGone(run) ? "运行已中断" : STATUS_LABEL[run.status] || run.status;
  }

  // When the run last changed: the last line a job printed where that is later than its row
  const lastChange = (run) => run.last_activity || run.updated_at;

  G.engineGone = engineGone;
  G.statusName = statusName;
  G.lastChange = lastChange;
  G.LIVE_STATUSES = LIVE_STATUSES;
  G.TERMINAL_STATUSES = TERMINAL_STATUSES;
  G.TASK_TERMINAL = TASK_TERMINAL;
  G.TEXT_SCALE = TEXT_SCALE;
  G.esc = esc;
  G.fmtDuration = fmtDuration;
  G.fmtShortDuration = fmtShortDuration;
  G.fmtDateTime = fmtDateTime;
  G.fmtDateTimeSeconds = fmtDateTimeSeconds;
  G.fmtClock = fmtClock;
  G.fmtRel = fmtRel;
  G.fmtBytes = fmtBytes;
  G.fmtNum = fmtNum;
  G.fmtScore = fmtScore;
  G.pinnedValue = pinnedValue;
  G.icon = icon;
  G.chip = chip;
  G.pager = pagerHTML;
  G.theme = theme;
  G.setTheme = setTheme;
  G.initTheme = initTheme;
  G.copyText = copyText;
  G.tipShow = tipShow;
  G.tipHide = tipHide;
})(window.Grove);
