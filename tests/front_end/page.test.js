// What the page's own functions do, called the way the other parts call them.
"use strict";

import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { loadPage } from "./load_page.js";

// What would run, or be drawn, if a string from the data got past the page
const HOSTILE = '\"><img src=x onerror=alert(1)><script>alert(2)</script>';

describe("text that goes on screen", () => {
  const { G } = loadPage();

  test("nothing of the markup characters is left for the page to read", () => {
    assert.equal(G.esc(`<a href="x" title='y'>&</a>`), "&lt;a href=&quot;x&quot; title=&#39;y&#39;&gt;&amp;&lt;/a&gt;");
    assert.equal(G.esc(HOSTILE), "&quot;&gt;&lt;img src=x onerror=alert(1)&gt;&lt;script&gt;alert(2)&lt;/script&gt;");
    assert.equal(G.esc(null), "");
    assert.equal(G.esc(undefined), "");
    assert.equal(G.esc(0), "0");
    assert.equal(G.esc(false), "false");
  });

  test("a number is put on screen as a number, never as the text that came in", () => {
    for (const notANumber of [HOSTILE, "abc", "12abc", NaN, Infinity, {}, true]) {
      assert.equal(G.fmtScore(notANumber), "—");
      assert.equal(G.fmtNum(notANumber), "—");
    }
    assert.equal(G.fmtScore(null), "");
    assert.equal(G.fmtScore(""), "");
    assert.equal(G.fmtScore(1), "1");
    assert.equal(G.fmtScore("1.0"), "1");
    assert.equal(G.fmtScore(0.9812), "0.9812");
    assert.equal(G.fmtNum(1234567), "1,234,567");
    assert.equal(G.fmtNum("1234"), "1,234");
  });

  test("durations, dates and sizes read as a person reads them", () => {
    assert.equal(G.fmtDuration(undefined), "—");
    assert.equal(G.fmtDuration(HOSTILE), "—");
    assert.equal(G.fmtDuration(0), "0 秒");
    assert.equal(G.fmtDuration(0.4), "不到 1 秒");
    assert.equal(G.fmtDuration(59.6), "1 分钟");
    assert.equal(G.fmtDuration(65), "1 分 05 秒");
    assert.equal(G.fmtDuration(3600), "1 小时");
    assert.equal(G.fmtDuration(3660), "1 小时 1 分");
    assert.equal(G.fmtShortDuration(65), "1:05");
    assert.equal(G.fmtShortDuration(3661), "1:01:01");
    assert.equal(G.fmtShortDuration(-5), "0 秒");
    assert.equal(G.fmtBytes(0), "0 B");
    assert.equal(G.fmtBytes(1023), "1023 B");
    assert.equal(G.fmtBytes(1024), "1 KB");
    assert.equal(G.fmtBytes(1.5 * 1024 * 1024), "1.5 MB");
    assert.equal(G.fmtBytes(HOSTILE), "0 B");
    // A date is read in the machine's own zone, as the page shows it
    const at = new Date(2026, 0, 5, 7, 8).getTime() / 1000;
    assert.equal(G.fmtDateTime(at), "2026-01-05 07:08");
    assert.equal(G.fmtDateTimeSeconds(at + 1), "2026-01-05 07:08:01");
    assert.equal(G.fmtDateTimeSeconds(HOSTILE), "—");
    assert.equal(G.fmtClock(at + 61), "07:09:01");
    assert.equal(G.fmtDateTime(HOSTILE), "—");
  });

  test("how long ago, in words", () => {
    const now = new Date(2026, 0, 5, 12, 0).getTime();
    assert.equal(G.fmtRel(now / 1000 - 5, now), "刚刚");
    assert.equal(G.fmtRel(now / 1000 - 45, now), "45 秒前");
    assert.equal(G.fmtRel(now / 1000 - 90, now), "1 分钟前");
    assert.equal(G.fmtRel(now / 1000 - 7200, now), "2 小时前");
    assert.equal(G.fmtRel(now / 1000 + 600, now), G.fmtDateTime(now / 1000 + 600));
    assert.equal(G.fmtRel("not a date", now), "—");
  });

  test("what the method pinned is shown as it was written", () => {
    assert.equal(G.pinnedValue({ value: 0.9812 }), "0.9812");
    assert.equal(G.pinnedValue({ value: 12345678 }), "12345678");
    assert.equal(G.pinnedValue({ prefix: "×", value: "2" }), "×2");
    assert.equal(G.pinnedValue({ value: "resnet18" }), "resnet18");
    assert.equal(G.pinnedValue({ value: null }), "");
  });
});

describe("the address", () => {
  test("every form of the address is read", () => {
    const { G } = loadPage({ hash: "#/home?filter=running&q=a%20b&sort=best&dir=desc&page=2" });
    const home = G.route.parse();
    assert.equal(home.view, "home");
    assert.equal(home.get("filter"), "running");
    assert.equal(home.get("q"), "a b");
    assert.equal(home.get("page"), "2");
    assert.equal(home.get("nothing"), null);

    const run = G.route.parse("#/run/r-1/charts?project=p-1&task=t%201");
    assert.deepEqual([run.view, run.runId, run.project, run.tab, run.get("task")], ["run", "r-1", "p-1", "charts", "t 1"]);
    for (const address of ["#/run/r-1", "#/run/r-1/no-such-tab"]) {
      assert.equal(G.route.parse(address).tab, "overview");
    }
    assert.equal(G.route.parse("").view, "home");
    assert.equal(G.route.parse("#/compare?runs=a%40p,b").view, "compare");
    assert.deepEqual([...G.route.parse("#/compare").parts], ["compare"]);
  });

  test("a tab on its own means that tab of the run shown, or of the first run; with none, the list", () => {
    const { G } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
    G.route.current = G.route.parse();
    const same = G.route.parse("#/tables");
    assert.deepEqual([same.runId, same.project, same.tab], ["r-1", "p-1", "tables"]);

    G.route.current = G.route.parse("#/home");
    G.store.runs = [{ run_id: "r-9", project_id: "p-9" }];
    const first = G.route.parse("#/tables");
    assert.deepEqual([first.runId, first.project, first.tab], ["r-9", "p-9", "tables"]);

    G.store.runs = [];
    assert.equal(G.route.parse("#/tables").view, "home");
  });

  test("an address is built from what should stay, and an id with a space or a sign survives the trip", () => {
    const { G } = loadPage({ hash: "#/run/r 1/tables?project=p&task=t&sort=x" });
    G.route.current = G.route.parse();
    assert.equal(G.route.with({ page: 3, sort: null }), "#/run/r%201/tables?project=p&task=t&page=3");
    assert.equal(G.route.build({ view: "home" }, { params: { q: "a b", page: null, filter: "", ok: 0 } }), "#/home?q=a+b&ok=0");
    const odd = "r&1?#/x";
    assert.equal(G.route.parse(G.route.build({ runId: odd, tab: "tables" }, { params: {} })).runId, odd);
  });

  test("the offline page has one run, and its address is only the tab", () => {
    const { G } = loadPage({ hash: "#/charts", archive: { run: { run_id: "r-a" } } });
    const route = G.route.parse("#/no-such-tab");
    assert.deepEqual([route.view, route.runId, route.tab], ["run", "r-a", "overview"]);
    assert.equal(G.route.parse("#/run/r-a/records").tab, "records");
  });
});

describe("small pieces of the page", () => {
  const { G } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
  G.route.current = G.route.parse();

  test("a chip says its status in words and in colour; a status it does not know is shown as it is", () => {
    assert.equal(G.chip("running"), '<span class="chip" data-tone="running"><i class="dot"></i>运行中</span>');
    assert.equal(G.chip("done"), '<span class="chip" data-tone="good"><i class="dot"></i>完成</span>');
    assert.equal(G.chip('weird"<x>'), '<span class="chip" data-tone="neutral"><i class="dot"></i>weird&quot;&lt;x&gt;</span>');
  });

  test("an icon is drawn from the table; one that is not there draws nothing, and does not fail", () => {
    assert.match(G.icon("home", 20), /^<svg class="ic" width="20" height="20" [^>]*><path d=/);
    assert.equal((G.icon("no-such-icon").match(/<path/g) || []).length, 0);
  });

  test("the pager offers the pages there are, and no way to go where there is none", () => {
    const middle = G.pager(2, 3);
    assert.match(middle, /<span>第 2 \/ 3 页<\/span>/);
    assert.match(middle, /data-page="1" title="上一页"/);
    assert.match(middle, /data-page="3" title="下一页"/);
    assert.match(G.pager(1, 3), /<button type="button" class="btn-ic" disabled aria-label="上一页">/);
    assert.match(G.pager(3, 3), /<button type="button" class="btn-ic" disabled aria-label="下一页">/);
    assert.doesNotMatch(G.pager(1, 1), /data-page=/);
  });

  test("the address of a run's page keeps the project and what else is asked for", () => {
    assert.equal(G.shell.runHref("r 1", "tables", { project: "p&1", status: "done" }), "#/run/r%201/tables?project=p%261&status=done");
    assert.equal(G.shell.runHref("r-1", "overview", { project: null }), "#/run/r-1/overview");
    assert.equal(G.shell.runKeyOf({ run_id: "r", project_id: "" }), "r@");
  });

  test("what a status sentence says beyond its label", () => {
    assert.equal(G.shell.sentenceDetail("运行中：正在评估第 3 个候选", "运行中："), "正在评估第 3 个候选");
    assert.equal(G.shell.sentenceDetail("  已结束：没有更多的候选  ", "已结束："), "没有更多的候选");
    assert.equal(G.shell.sentenceDetail("something else", "运行中："), "something else");
    assert.equal(G.shell.sentenceDetail(null, "运行中："), "");
  });

  test("a state (nothing yet, an error) escapes what it says and carries its way out", () => {
    const state = G.shell.stateHTML("error", HOSTILE, "<i>why</i>", "重新加载", "data-reload");
    assert.match(state, /^<div class="state state-error" role="alert">/);
    assert.ok(state.includes("<h2>&quot;&gt;&lt;img src=x onerror=alert(1)&gt;"));
    assert.ok(state.includes("<p>&lt;i&gt;why&lt;/i&gt;</p>"));
    assert.match(state, /<button[^>]*data-reload/);
  });

  test("the trend of a run is a line through its points, or nothing", () => {
    assert.equal(G.shell.sparkline(undefined), "");
    assert.equal(G.shell.sparkline({ points: [[0, 1]] }), "");
    const line = G.shell.sparkline({ points: [[0, 1], [1, 2], [2, 1.5]] });
    assert.match(line, /^<svg class="spark" width="132" height="30" viewBox="0 0 132 30" role="img" aria-label="最优值从 1 到 1.5">/);
    assert.match(line, /<path class="spark-line" d="M3\.0,27\.0L66\.0,3\.0L129\.0,15\.0"\/>/);
    // Points that are not numbers make a drawing of nothing, not an error
    const junk = G.shell.sparkline({ points: [["a", "b"], ["c", HOSTILE]], label: HOSTILE });
    assert.match(junk, /class="spark-line" d="MNaN,NaNLNaN,NaN"/);
    assert.ok(!junk.includes("<img"));
  });

  test("when something was, as a clock that keeps counting", () => {
    const now = Date.now() / 1000;
    const time = G.shell.relTime(now - 90);
    assert.equal(time, `<time data-rel="${Number(now - 90)}" title="${G.fmtDateTime(now - 90)}">1 分钟前</time>`);
    assert.equal(
      G.shell.relTime(now - 90, "x"),
      `<time class="x" data-rel="${Number(now - 90)}" title="${G.fmtDateTime(now - 90)}">1 分钟前</time>`,
    );
  });
});

describe("the page and its data", () => {
  test("it is drawn before its data has come, and again when it has; nothing of another run shows meanwhile", async () => {
    const { G, page, document } = loadPage();
    page.location.hash = "#/run/r-1/overview?project=p-1";
    // A root to draw into, and a record of every drawing in place of the real morphing
    const root = { innerHTML: "" };
    document.getElementById = (id) => (id === "app" ? root : null);
    const drawings = [];
    page.morphdom = (el, box) => {
      drawings.push(box.innerHTML);
    };
    G.poll.enabled = false;
    // A server that answers only when told to
    const waiting = [];
    page.fetch = () => new Promise((resolve) => waiting.push(resolve));
    const answer = (payload) => waiting.shift()({ ok: true, status: 200, headers: { get: () => "" }, json: async () => payload });
    const settled = async () => {
      for (let i = 0; i < 5; i++) await new Promise((done) => setImmediate(done));
    };

    const loading = G.renderRoute();
    assert.equal(drawings.length, 1, "drawn at once");
    assert.match(drawings[0], /sk-wrap[^>]*aria-label="正在读取"/);
    assert.ok(document.documentElement.hasAttribute("data-loading"));
    answer({ projects: [], runs: [] }); // the list
    await settled();
    assert.equal(drawings.length, 1, "the same page while the run is still to come");
    assert.ok(document.documentElement.hasAttribute("data-loading"));
    answer({ run_id: "r-1", project_id: "p-1", status: "finished", all_tasks: [], task_counts: {}, metrics: {} }); // the run
    await loading;
    assert.equal(drawings.length, 2, "drawn again with the run");
    assert.match(drawings[1], /r-1/);
    assert.ok(!document.documentElement.hasAttribute("data-loading"));

    // Another run in the address: nothing of the first is drawn under it while the second is read
    page.location.hash = "#/run/r-2/overview?project=p-1";
    const next = G.renderRoute();
    assert.equal(drawings.length, 3);
    assert.ok(!drawings[2].includes("r-1") && /sk-wrap/.test(drawings[2]), "a placeholder, and no trace of the run before");
    answer({ run_id: "r-2", project_id: "p-1", status: "finished", all_tasks: [], task_counts: {}, metrics: {} });
    await next;
    assert.match(drawings[3], /r-2/);
  });

  // A page drawn into a string, and a server that answers with the payloads given, in their order
  function drawnPage(payloads) {
    const loaded = loadPage();
    const root = { innerHTML: "" };
    loaded.document.getElementById = (id) => (id === "app" ? root : null);
    const drawings = [];
    loaded.page.morphdom = (el, box) => {
      drawings.push(box.innerHTML);
    };
    loaded.G.poll.enabled = false;
    const queue = [...payloads];
    loaded.page.fetch = () =>
      new Promise((resolve) =>
        resolve({ ok: true, status: 200, headers: { get: () => "" }, json: async () => queue.shift() }),
      );
    return { ...loaded, drawings };
  }

  // Two runs of one project: the sidebar lists them under the project, the table gives each a row
  const LIST = {
    projects: [{ project_id: "p-1", project_name: "one", project_dir: "/tmp/one" }],
    runs: [
      { run_id: "r-1", project_id: "p-1", project_name: "one", project_dir: "/tmp/one", method_name: "greedy", status: "running", created_at: 1, updated_at: 2 },
      { run_id: "r-2", project_id: "p-1", project_name: "one", project_dir: "/tmp/one", method_name: "greedy", status: "finished", created_at: 1, updated_at: 1 },
    ],
  };

  test("no two elements of a page carry one key: a row and the sidebar's entry of the same run are matched apart", async () => {
    const { G, page, drawings } = drawnPage([LIST]);
    page.location.hash = "#/home";
    await G.renderRoute();
    const keys = [...drawings.at(-1).matchAll(/data-key="([^"]*)"/g)].map((found) => found[1]);
    assert.ok(keys.includes("row:run:r-1@p-1") && keys.includes("nav:run:r-1@p-1"), keys.join(", "));
    assert.equal(new Set(keys).size, keys.length, keys.join(", "));
  });

  test("in the task table a task is called by what it is for, its role and number being the small label under it", async () => {
    const run = {
      run_id: "r-1",
      project_id: "p-1",
      status: "finished",
      task_counts: {},
      metrics: {},
      all_tasks: [
        { task_id: "t-0001", name: "coder", role: "coder", kind: "agent", display_title: "把通道数减半，并保持精度", status: "done" },
        { task_id: "t-0007", name: "probe", kind: "script", status: "done" },
      ],
    };
    const { page, drawings } = drawnPage([LIST, run]);
    page.location.hash = "#/run/r-1/tables?project=p-1";
    await page.Grove.renderRoute();
    const cell = (id) => drawings.at(-1).match(new RegExp(`<tr class="clickable" data-key="t:${id}"[^>]*>(.*?)</tr>`))[1].match(/<td>(.*?)<\/td>/)[1];
    assert.equal(
      cell("t-0001"),
      '<span class="nowrap"><span class="cell-main">把通道数减半，并保持精度</span><span class="cell-sub mono" title="t-0001">coder · t-0001</span></span>',
    );
    assert.equal(
      cell("t-0007"),
      '<span class="nowrap"><span class="cell-main">probe</span><span class="cell-sub mono" title="t-0007">脚本 · t-0007</span></span>',
    );
  });

  test("where the width folds the sidebar, its button opens it at the first press and closes it at the next", async () => {
    const { page, listeners, drawings } = drawnPage([LIST]);
    page.innerWidth = 1000;
    page.location.hash = "#/home";
    await page.Grove.renderRoute();
    const side = () => drawings.at(-1).match(/<aside class="([^"]*)"/)[1];
    const expanded = () => drawings.at(-1).match(/data-toggle-side[^>]*aria-expanded="(\w+)"/)[1];
    assert.match(side(), /\bis-folded\b/);
    const press = () => {
      const target = new page.Element("button");
      target.closest = (selector) => (selector === "[data-toggle-side]" ? target : null);
      for (const fn of listeners.click) fn({ target, preventDefault() {} });
    };
    press();
    assert.doesNotMatch(side(), /\bis-folded\b/);
    assert.equal(expanded(), "true");
    press();
    assert.match(side(), /\bis-folded\b/);
    assert.equal(expanded(), "false");
  });

  test("picking a run for the comparison: the tick the browser put on the checkbox is kept, and a click on the box around it is not passed on", async () => {
    const { page, listeners, drawings } = drawnPage([LIST]);
    // Every later request of the home page is answered with the same list
    page.fetch = () =>
      new Promise((resolve) => resolve({ ok: true, status: 200, headers: { get: () => "" }, json: async () => LIST }));
    page.location.hash = "#/home";
    await page.Grove.renderRoute();
    const ticked = () =>
      /<label class="row-check[^"]*" data-compare-pick="r-1@p-1"><input type="checkbox"[^>]* checked/.test(drawings.at(-1));
    const picked = () => page.location.hash.includes("pick=");
    // The box around the checkbox carries the key; the click reaches the page from the checkbox or from the box
    const press = async (target) => {
      const box = new page.Element("label");
      box.getAttribute = (name) => (name === "data-compare-pick" ? "r-1@p-1" : null);
      target.closest = (selector) => (selector === "[data-compare-pick]" ? box : null);
      let stopped = false;
      for (const fn of listeners.click) fn({ target, preventDefault() { stopped = true; } });
      await new Promise((resolve) => setImmediate(resolve));
      return stopped;
    };
    const box = new page.Element("label");
    const input = new page.HTMLInputElement("input");
    // The browser ticks a checkbox before the page hears the click
    input.checked = true;
    assert.equal(await press(input), false);
    assert.ok(ticked() && picked(), page.location.hash);
    input.checked = false;
    assert.equal(await press(input), false);
    assert.ok(!ticked() && !picked(), page.location.hash);
    assert.equal(await press(box), true);
    assert.ok(ticked() && picked(), page.location.hash);
    assert.equal(await press(box), true);
    assert.ok(!ticked() && !picked(), page.location.hash);
  });
});

describe("how a task is named", () => {
  const { G } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });

  test("a task is called by what it is for, with its role and number below in smaller type", () => {
    const named = G.views.taskName({ task_id: "t-0003", name: "coder", role: "coder", display_title: "把通道数减半，并保持精度", status: "running" });
    assert.equal(
      named,
      '<span class="nowrap"><span class="cell-main">把通道数减半，并保持精度</span><span class="cell-sub mono" title="t-0003">coder · t-0003</span></span>',
    );
  });

  test("without a title it is called by its role, and a script by what it is; without either, by its number", () => {
    const main = (html) => html.match(/<span class="cell-main">(.*?)<\/span>/)[1];
    const sub = (html) => html.match(/<span class="cell-sub mono"[^>]*>(.*?)<\/span>/)[1];
    const agent = G.views.taskName({ task_id: "t-0001", name: "architect", role: "architect", status: "done" });
    assert.equal(main(agent), "architect");
    assert.equal(sub(agent), "architect · t-0001");
    const script = G.views.taskName({ task_id: "t-0007", name: "probe", kind: "script", status: "done" });
    assert.equal(main(script), "probe");
    assert.equal(sub(script), "脚本 · t-0007");
    const bare = G.views.taskName({ task_id: "t-0009", status: "done" });
    assert.equal(main(bare), "t-0009");
    assert.equal(sub(bare), "t-0009");
  });

  test("what a task is called is shown as text, never as markup", () => {
    const named = G.views.taskName({ task_id: "t-0001", name: "coder", role: "coder", display_title: HOSTILE, status: "done" });
    assert.ok(!named.includes("<img") && named.includes("&lt;img src=x onerror=alert(1)&gt;"));
  });
});

describe("code and documents", () => {
  const { G, page } = loadPage();

  test("a file is coloured as the language its name says, by what highlight.js knows", () => {
    const language = (name) => {
      const known = page.hljs.getLanguage(G.detail.langOf(name));
      return known ? known.name : "Plain text";
    };
    assert.equal(language("src/grove/web/server.py"), "Python");
    assert.equal(language("types.pyi"), "Python");
    assert.equal(language("app.tsx"), "TypeScript");
    assert.equal(language("site.yml"), "YAML");
    assert.equal(language("pyproject.toml"), "TOML, also INI");
    assert.equal(language("setup.cfg"), "TOML, also INI");
    assert.equal(language("deploy.sh"), "Bash");
    assert.equal(language("Dockerfile.prod"), "Dockerfile");
    assert.equal(language("build.ps1"), "PowerShell");
    assert.equal(language("Makefile"), "Makefile");
    assert.equal(language("widget.vue"), "HTML, XML");
    assert.equal(language("kernel.h"), "C");
    for (const name of ["README", "notes.txt", "weird.scala", "kernel.cu", HOSTILE]) {
      assert.equal(language(name), "Plain text");
    }
  });

  test("a document keeps its headings and nested lists, colours its code, and leaves code alone", () => {
    const doc = G.detail.markdownDocument(
      [
        "# 派发 #1",
        "",
        "## 运行输入",
        "",
        "goal: 把猜测逼近秘密整数",
        "artifact: guess.py",
        "seed: 11",
        "",
        "- 顶层的",
        "  - 缩进的",
        "- 又回到顶层",
        "",
        "1. 先读工单",
        "2. 再改代码",
        "",
        "```python",
        "name: value",
        'print("<a href=x>")',
        "```",
        "",
      ].join("\n"),
    );
    assert.match(doc, /^<div class="doc"><h1>派发 #1<\/h1>/);
    assert.ok(doc.includes("<h2>运行输入</h2>"));
    assert.ok(
      doc.includes(
        '<table class="kv"><tbody><tr><th>goal</th><td>把猜测逼近秘密整数</td></tr><tr><th>artifact</th><td>guess.py</td></tr><tr><th>seed</th><td>11</td></tr></tbody></table>',
      ),
    );
    assert.ok(doc.includes("<ul>\n<li>顶层的\n<ul>\n<li>缩进的</li>\n</ul>\n</li>\n<li>又回到顶层</li>\n</ul>"));
    assert.ok(doc.includes("<ol>\n<li>先读工单</li>\n<li>再改代码</li>\n</ol>"));
    // The block is code: it is coloured, what is in it is escaped, and no rule of the page touched it
    assert.ok(doc.includes('<pre><code class="language-python">name: value\n'));
    assert.ok(doc.includes("&quot;&lt;a href=x&gt;&quot;"));
    assert.ok(!doc.includes("<a href=x>"));
  });

  test("three key-value lines together make a table; fewer stay as they were", () => {
    const table = G.detail.markdownDocument("a: 1\nb: 2\nc: 3");
    assert.match(table, /^<div class="doc"><table class="kv"><tbody><tr><th>a<\/th><td>1<\/td><\/tr>/);
    const few = G.detail.markdownDocument("a: 1\nb: 2");
    assert.ok(few.includes("<p>a: 1<br>\nb: 2</p>") && !few.includes("<table"));
    // A line of a list that looks like one is not one
    const list = G.detail.markdownDocument("- a: 1\n- b: 2\n- c: 3");
    assert.ok(!list.includes("<table") && list.includes("<li>a: 1</li>"));
  });

  test("markup in the text is shown as text, and a link that would run code is not a link", () => {
    const doc = G.detail.markdownDocument(
      ["<script>alert(1)</script>", "", "<img src=x onerror=alert(1)>", "", `[x](${HOSTILE}) [l](javascript:alert(1)) [ok](https://example.test/a?b=1&c=2)`].join("\n"),
    );
    assert.ok(!doc.includes("<script>") && doc.includes("&lt;script&gt;alert(1)&lt;/script&gt;"));
    assert.ok(!doc.includes("<img") && doc.includes("&lt;img src=x onerror=alert(1)&gt;"));
    assert.ok(!doc.includes('href="javascript:') && !doc.includes("<img"));
    assert.ok(doc.includes('<a href="https://example.test/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">ok</a>'));
  });

  test("inline code, bold and italics; nothing in, nothing out", () => {
    const doc = G.detail.markdownDocument("把 `GUESS` **对半收窄**，*一次到位*。\n");
    assert.ok(doc.includes("<code>GUESS</code>") && doc.includes("<strong>对半收窄</strong>") && doc.includes("<em>一次到位</em>"));
    assert.equal(G.detail.markdownDocument(""), '<div class="doc"></div>');
    assert.equal(G.detail.markdownDocument(undefined), '<div class="doc"></div>');
  });
});
