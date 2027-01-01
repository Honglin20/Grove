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
    // The page of a node, of a task (with the node it was opened from and a view over it), and of the goal
    const node = G.route.parse("#/run/r-1/node/a%202?project=p-1");
    assert.deepEqual([node.view, node.runId, node.project, node.nodeId], ["node", "r-1", "p-1", "a 2"]);
    const task = G.route.parse("#/run/r-1/task/t%201?project=p-1&node=a2&view=log&line=3");
    assert.deepEqual([task.view, task.runId, task.taskId, task.get("node"), task.get("view"), task.get("line")], ["task", "r-1", "t 1", "a2", "log", "3"]);
    assert.deepEqual([G.route.parse("#/run/r-1/goal?project=p-1&doc=research").view, G.route.parse("#/run/r-1/goal").get("doc")], ["goal", null]);
    // A node or a task address without its id is the run's overview
    assert.equal(G.route.parse("#/run/r-1/node/?project=p-1").tab, "overview");
    assert.equal(G.route.parse("#/run/r-1/task/?project=p-1").tab, "overview");
    assert.equal(G.route.parse("").view, "home");
    assert.equal(G.route.parse("#/compare?runs=a%40p,b").view, "compare");
    assert.deepEqual([...G.route.parse("#/compare").parts], ["compare"]);
  });

  test("an address from before node and task pages had their own means the page of what it named", () => {
    const legacy = loadPage({ hash: "" }).G.route.legacy;
    // A tab's address that opens nothing is in the form of now
    assert.equal(legacy("#/run/r-1/tables?project=p-1"), "");
    assert.equal(legacy("#/run/r-1/process?project=p-1&zoom=fit"), "");
    // A task opens the page of that task; what the address carried for what was open goes along, the tab's own
    // parameters do not
    assert.equal(legacy("#/run/r-1/tables?project=p-1&task=t-0007"), "#/run/r-1/task/t-0007?project=p-1");
    assert.equal(
      legacy("#/run/r-1/records?project=p-1&task=t-0007&node=c0002&view=diff&diff=a.py&file=1&q=img&sort=x"),
      "#/run/r-1/task/t-0007?project=p-1&node=c0002&view=diff&diff=a.py&file=1",
    );
    // A node alone opens the page of that node, which has no reading view
    assert.equal(legacy("#/run/r-1/process?project=p-1&node=c0002&view=log&dispatch=1"), "#/run/r-1/node/c0002?project=p-1");
    // Without the run in the address there is nothing to build, unless the page carries the run itself
    assert.equal(legacy("#/tables?task=t-1"), "");
    const offline = loadPage({ hash: "", archive: { run: { run_id: "r-a" } } }).G.route.legacy;
    assert.equal(offline("#/tables?task=t-1&view=log"), "#/run/r-a/task/t-1?view=log");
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
    const { G } = loadPage({ hash: "#/run/r 1/task/t 1?project=p&node=a%202&sort=x" });
    G.route.current = G.route.parse();
    assert.equal(G.route.with({ page: 3, sort: null }), "#/run/r%201/task/t%201?project=p&node=a+2&page=3");
    assert.equal(G.route.build({ view: "home" }, { params: { q: "a b", page: null, filter: "", ok: 0 } }), "#/home?q=a+b&ok=0");
    const odd = "r&1?#/x";
    assert.equal(G.route.parse(G.route.build({ runId: odd, tab: "tables" }, { params: {} })).runId, odd);
    // The pages opened from another one: a node, a task (with the node it was opened from), the goal, a tab
    const opened = G.route.parse(G.route.build({ view: "node", runId: odd, nodeId: "a b" }, { params: { project: "p" } }));
    assert.deepEqual([opened.view, opened.runId, opened.nodeId, opened.project], ["node", odd, "a b", "p"]);
    const task = G.route.parse(G.route.build({ view: "task", runId: odd, taskId: "t&1" }, { params: { project: "p", node: null } }));
    assert.deepEqual([task.view, task.taskId, task.get("node")], ["task", "t&1", null]);
    assert.deepEqual(
      [G.detail.nodeHref("c1"), G.detail.taskHref("t-0001", "c1"), G.detail.taskHref("t-0001"), G.route.build({ view: "goal", runId: "r-1" }, { params: { project: "p-1" } })],
      ["#/run/r%201/node/c1?project=p", "#/run/r%201/task/t-0001?project=p&node=c1", "#/run/r%201/task/t-0001?project=p", "#/run/r-1/goal?project=p-1"],
    );
  });

  test("the offline page has one run, and its address is only the page", () => {
    const { G } = loadPage({ hash: "#/charts", archive: { run: { run_id: "r-a" } } });
    const route = G.route.parse("#/no-such-tab");
    assert.deepEqual([route.view, route.runId, route.tab], ["run", "r-a", "overview"]);
    assert.equal(G.route.parse("#/run/r-a/records").tab, "records");
    assert.deepEqual([G.route.parse("#/node/n-1").view, G.route.parse("#/node/n-1").nodeId], ["node", "n-1"]);
    assert.deepEqual([G.route.parse("#/task/t-1?view=log").view, G.route.parse("#/task/t-1?view=log").taskId], ["task", "t-1"]);
    assert.equal(G.route.parse("#/goal?doc=research").view, "goal");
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

  test("a tick of the poll that was on its way when the person moved to another run is dropped: its answer is not written over the page", async () => {
    const { G, page, document } = loadPage();
    page.location.hash = "#/run/r-1/overview?project=p-1";
    const root = { innerHTML: "" };
    document.getElementById = (id) => (id === "app" ? root : null);
    const drawings = [];
    page.morphdom = (el, box) => drawings.push(box.innerHTML);
    G.poll.enabled = false;
    const waiting = [];
    page.fetch = () => new Promise((resolve) => waiting.push(resolve));
    // Answers the read asked ``at`` among the ones waiting, out of order when a test wants a late answer
    const answer = (payload, at = 0) =>
      waiting.splice(at, 1)[0]({ ok: true, status: 200, headers: { get: () => "" }, json: async () => payload });
    const runOf = (id) => ({ run_id: id, project_id: "p-1", status: "running", all_tasks: [], task_counts: {}, metrics: {} });
    const settled = async () => {
      for (let i = 0; i < 5; i++) await new Promise((done) => setImmediate(done));
    };

    const loading = G.renderRoute();
    answer({ projects: [], runs: [] });
    await settled();
    answer(runOf("r-1"));
    await loading;
    assert.equal(G.store.run.run_id, "r-1");

    // A tick begins on r-1: its list is answered, and it asks for r-1…
    const tick = G.poll.tick();
    answer({ projects: [], runs: [] });
    await settled();
    assert.equal(waiting.length, 1);
    // …and while that answer is on its way the person moves to r-2, which is read and drawn first
    page.location.hash = "#/run/r-2/overview?project=p-1";
    const next = G.renderRoute();
    assert.equal(waiting.length, 2);
    answer(runOf("r-2"), 1);
    await next;
    assert.equal(G.store.run.run_id, "r-2");
    const drawn = drawings.length;
    // The answer about r-1 comes last: it is dropped, not written over the page and not drawn under r-2's address
    answer(runOf("r-1"));
    assert.equal(await tick, false);
    assert.equal(G.store.run.run_id, "r-2");
    assert.equal(drawings.length, drawn);
  });

  test("a tick that finds nothing changed draws nothing: the run is the same object as the page holds", async () => {
    const { G, page, document } = loadPage();
    page.location.hash = "#/run/r-1/overview?project=p-1";
    const root = { innerHTML: "" };
    document.getElementById = (id) => (id === "app" ? root : null);
    const drawings = [];
    page.morphdom = (el, box) => drawings.push(box.innerHTML);
    G.poll.enabled = false;
    // A server whose answers are "not changed" from the second reading on
    const notChanged = { ok: false, status: 304, headers: { get: () => '"etag-1"' }, json: async () => ({}) };
    const fresh = (payload) => ({ ok: true, status: 200, headers: { get: () => '"etag-1"' }, json: async () => payload });
    const payloads = [
      fresh({ projects: [], runs: [] }),
      fresh({ run_id: "r-1", project_id: "p-1", status: "running", process_canvas: { unchanged: true }, all_tasks: [], task_counts: {}, metrics: {} }),
    ];
    page.fetch = () => Promise.resolve(payloads.length ? payloads.shift() : notChanged);
    await G.renderRoute();
    const run = G.store.run;
    assert.equal(run.run_id, "r-1");
    const drawn = drawings.length;
    assert.equal(await G.poll.tick(), false);
    assert.equal(G.store.run, run, "the very object: nothing to draw");
    assert.equal(drawings.length, drawn);
  });

  test("a read the server does not answer is given up, the page says so, and the polling goes on", async () => {
    const { G, page } = loadPage({ hash: "#/home" });
    G.route.current = G.route.parse();
    // The read's clock runs out at once, and the server never answers
    page.setTimeout = (fn, ms) => (ms > 1000 ? setTimeout(fn, 5) : 0);
    page.fetch = (_url, { signal }) => new Promise((_resolve, reject) => signal.addEventListener("abort", () => reject(new Error("aborted"))));
    await assert.rejects(G.api.projects(), /服务器 45 秒没有回答/);
    assert.equal(G.net.online, false);
    assert.match(G.net.error, /服务器 45 秒没有回答/);
    // A tick that fails lets the next one in
    G.poll.tick = async () => {
      throw new Error("no answer");
    };
    await G.poll.kick();
    assert.equal(G.poll.running, false);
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
    const asked = [];
    loaded.page.fetch = (url) => {
      asked.push(String(url));
      return new Promise((resolve) =>
        resolve({ ok: true, status: 200, headers: { get: () => "" }, json: async () => queue.shift() }),
      );
    };
    return { ...loaded, drawings, asked };
  }

  // What the page asked for after it was drawn has come by then
  const later = () => new Promise((resolve) => setTimeout(resolve, 20));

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
    page.location.hash = "#/run/r-1/records?project=p-1";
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

  test("a run on the home table: how far it is in its method's own units and under that what it used of its limits, its trend, and the best the method says it is", async () => {
    const list = {
      projects: LIST.projects,
      runs: [
        {
          run_id: "r-1",
          project_id: "p-1",
          project_name: "one",
          project_dir: "/tmp/one",
          method_name: "nas_agent",
          status: "running",
          goal: "目标：把时延减半，准确率不降。",
          goal_short: "目标：把时延减半，准确率不降。",
          updated_at: 5,
          progress: { done: 3, total: 16, unit: "个方案", text: "3 / 16 个方案" },
          progress_text: "3 / 16 个方案",
          budget: { items: [], text: "总时长 12m34s / 2h00m · 任务数 6 / 50" },
          spark: { points: [[0, 0.97], [1, 0.98], [2, 0.99]], label: "accuracy" },
          best: { value: 0.9925, metric: "accuracy", number: "0.9925", text: "accuracy 0.9925 · 比基线高 0.0011" },
          best_text: "0.9925",
        },
        {
          run_id: "r-2",
          project_id: "p-1",
          project_name: "one",
          project_dir: "/tmp/one",
          method_name: "evoresearch",
          status: "finished",
          goal: "research=research.md",
          goal_short: "",
          updated_at: 1,
          progress: null,
          progress_text: "尚无进展",
          best: null,
          best_text: "",
          budget: null,
          spark: {},
        },
      ],
    };
    const { page, drawings } = drawnPage([list]);
    page.location.hash = "#/home";
    await page.Grove.renderRoute();
    const html = drawings.at(-1);
    const row = (id) => html.match(new RegExp(`<tr class="clickable"[^>]*data-goto-run="${id}"[^>]*>([\\s\\S]*?)</tr>`))[1];
    const cells = (id) => [...row(id).matchAll(/<td[^>]*>([\s\S]*?)<\/td>/g)].map((found) => found[1]);
    const head = [...html.matchAll(/<th[^>]*>(?:<button[^>]*>)?([^<]*)/g)].map((found) => found[1]).filter(Boolean);
    // From left to right: the project, the method with the goal's sentence, the state, how far, the trend, the best, when
    assert.deepEqual(head, ["项目", "方法与目标", "状态", "进展", "趋势", "当前最佳", "更新时间"]);
    const first = cells("r-1");
    assert.equal(first.length, 7, first.join(" | "));
    // The whole goal is said on hover, also when the short form is the whole of it (the cell clips)
    assert.ok(
      first[1].includes('<div class="goal" title="目标：把时延减半，准确率不降。">目标：把时延减半，准确率不降。</div>'),
      first[1],
    );
    assert.equal(
      first[3],
      '<div class="prog"><span>3 / 16 个方案</span><span class="budget">总时长 12m34s / 2h00m · 任务数 6 / 50</span></div>',
    );
    assert.ok(first[4].startsWith('<svg class="spark"'), first[4]);
    // The text sits in a span of its own: a narrow window keeps a sentence to one line (styles.css)
    assert.equal(
      first[5],
      '<span class="best-text" title="accuracy 0.9925 · 比基线高 0.0011">accuracy 0.9925 · 比基线高 0.0011</span>'
    );
    // A run whose method says neither how far it is nor which number is best says so in words, never in task counts
    const second = cells("r-2");
    assert.equal(second[3], '<div class="prog"><span>尚无进展</span></div>');
    assert.equal(second[4], '<span class="none">—</span>');
    assert.doesNotMatch(row("r-2"), /任务/);
  });

  test("the overview shows the run's trend under its numbers and before the two task cards; its scatter stays on the charts tab", async () => {
    // A run whose charts, in order, are of the types given
    const runOf = (types) => ({
      run_id: "r-1",
      project_id: "p-1",
      status: "finished",
      task_counts: {},
      metrics: {},
      chart_meta: types.map((type, i) => ({ id: `p-${i}`, type, span: 2 })),
      chart_panels: types.map((type) => `<article data-chart="${type}"></article>`),
      active_tasks: [],
      recent_done_tasks: [],
      process_strip: [],
      overview_markdown: ["<section data-prose></section>"],
    });
    const pageOf = async (types, tab) => {
      const { page, drawings } = drawnPage([LIST, runOf(types)]);
      page.location.hash = `#/run/r-1/${tab}?project=p-1`;
      await page.Grove.renderRoute();
      return drawings.at(-1);
    };
    const at = (html, marker) => html.indexOf(marker);
    const overview = await pageOf(["progress", "scatter"], "overview");
    assert.ok(at(overview, "base-kpis") < at(overview, 'data-chart="progress"'), "the trend comes after the numbers");
    assert.ok(at(overview, 'data-chart="progress"') < at(overview, "ov-two-col"), "and before the two task cards");
    // The trade-off would push the overview past two screens: it is on the charts tab, after the trend
    assert.ok(!overview.includes('data-chart="scatter"'));
    const charts = await pageOf(["progress", "scatter"], "charts");
    assert.ok(at(charts, 'data-chart="progress"') < at(charts, 'data-chart="scatter"'));
  });

  // A run with two nodes — one that has a result, one at work — and the tasks of both
  const NODES = {
    run_id: "r-1",
    project_id: "p-1",
    status: "running",
    created_at: 1000,
    task_counts: {},
    metrics: { wall_seconds: 30 },
    chart_meta: [],
    chart_panels: [],
    process_strip: [],
    nodes: [
      {
        id: "c1",
        title: "把通道数减半，并保持精度",
        label: "c1",
        state: "done",
        stage: null,
        metrics: [{ id: "accuracy", label: "accuracy", value: 98.99, unit: "pct", baseline: 99.14, verdict: "未达标", direction: "max" }],
        summary: "accuracy 98.99%（基线 99.14%）未达标",
        task_ids: ["t-0001", "t-0002"],
        evaluated_at: 1500,
      },
      {
        id: "c2",
        title: "加深第一层",
        label: "c2",
        state: "running",
        stage: { label: "训练" },
        metrics: [],
        summary: "",
        activity: "训练方案 · epoch 1/2 · loss=0.31",
        progress: { done: 1, total: 2, percent: 50, label: "epoch 1/2" },
        task_ids: ["t-0003"],
        evaluated_at: null,
      },
    ],
    active_tasks: [{ task_id: "t-0003", name: "train", kind: "script", status: "running", started_at: 2000, summary: "S".repeat(400) }],
    recent_done_tasks: [
      { task_id: "t-0002", name: "evaluate", display_title: "评估方案 c1", kind: "script", status: "done", duration: 12, summary: "Y".repeat(400), result: [{ label: "accuracy", value: 0.9899 }] },
    ],
    all_tasks: [
      { task_id: "t-0001", name: "coder", role: "coder", kind: "agent", display_title: "把通道数减半", status: "done", created_at: 1100, started_at: 1200, finished_at: 1400, duration: 200, has_artifact: true },
      { task_id: "t-0002", name: "evaluate", kind: "script", display_title: "评估方案 c1", status: "done", created_at: 1400, started_at: 1450, finished_at: 1500, duration: 50, result: [{ label: "accuracy", value: 0.9899 }] },
      { task_id: "t-0003", name: "train", kind: "script", display_title: "训练方案 c2", status: "running", created_at: 1900, started_at: Date.now() / 1000 - 65 },
    ],
  };

  test("the overview's two cards list the nodes that have a result and the nodes at work, by what they are called", async () => {
    const { page, drawings } = drawnPage([LIST, NODES]);
    page.location.hash = "#/run/r-1/overview?project=p-1";
    await page.Grove.renderRoute();
    const html = drawings.at(-1);
    const card = (key) => html.match(new RegExp(`<section class="card ov-card" data-key="${key}">([\\s\\S]*?)</section>`))[1];
    assert.match(
      card("ov-results"),
      /<a class="ov-row" href="#\/run\/r-1\/node\/c1\?project=p-1" data-inspect-node="c1"><span class="ov-row-t">把通道数减半，并保持精度<\/span><span class="ov-row-s">accuracy 98\.99%（基线 99\.14%）未达标<\/span><\/a>/,
    );
    assert.match(
      card("ov-active"),
      /<a class="ov-row" href="#\/run\/r-1\/node\/c2\?project=p-1" data-inspect-node="c2"><span class="ov-row-t">加深第一层<\/span><span class="ov-row-s">训练 · 已用 <span data-elapsed="[\d.]+">[^<]*<\/span><\/span><\/a>/,
    );
    // What a task wrote of itself is not what the overview says
    assert.ok(!html.includes("Y".repeat(400)) && !html.includes("S".repeat(400)));
    // Primary KPI leads with method-unit 进展 (no "已完成的任务" or "进行中的任务" primary KPI cards)
    assert.ok(html.includes('<div class="kpi-k">进展</div>'));
    assert.ok(!html.includes('<div class="kpi-k">已完成的任务</div>'));
    assert.ok(!html.includes('<div class="kpi-k">进行中的任务</div>'));
    // The run's time counts from its start while it runs
    assert.match(html, /<div class="kpi"><div class="kpi-k">用时<\/div><div class="kpi-v" data-elapsed="1000">/);
    // The top bar says what the run is for in one sentence, and renders direct clickable document pills
    const long = {
      ...NODES,
      status: "finished",
      nodes: [NODES.nodes[0]],
      goal: "第一句话只是说项目。目标：把时延减半，准确率不降。",
      goal_short: "目标：把时延减半，准确率不降。",
      docs: [
        { id: "goal", label: "目标", name: "inputs.goal" },
        { id: "research", label: "研究说明", name: "research.md" },
        { id: "spec", label: "指标契约", name: "research_spec.json" },
      ],
    };
    const other = drawnPage([LIST, long]);
    other.page.location.hash = "#/run/r-1/overview?project=p-1";
    await other.G.renderRoute();
    const otherHtml = other.drawings.at(-1);
    const top = otherHtml.match(/<header class="top"[\s\S]*?<\/header>/)[0];
    assert.match(top, /<span class="goal-text" title="第一句话只是说项目。目标：把时延减半，准确率不降。">目标：把时延减半，准确率不降。<\/span>/);
    assert.match(top, /<a class="btn-ctl" href="#\/run\/r-1\/goal\?project=p-1" data-open-goal[^>]*>[^<]*<svg[^>]*>.*?<\/svg>目标与输入<\/a>/);
    assert.match(top, /data-open-doc="research"[^>]*>research\.md<\/a>/);
    assert.match(top, /data-open-doc="spec"[^>]*>research_spec\.json<\/a>/);
    // Terminal run with 0 unfinished nodes keeps symmetric equal-height card saying all nodes completed
    assert.ok(otherHtml.includes('data-key="ov-active"') && otherHtml.includes("运行已结束，全部节点均已完成"));
  });

  test("a node that has a result shows it against the baseline and the target, then what it delivered and its steps", async () => {
    const { page, drawings } = drawnPage([LIST, NODES, {}]);
    page.location.hash = "#/run/r-1/node/c1?project=p-1";
    await page.Grove.renderRoute();
    const done = drawings.at(-1);
    assert.match(done, /<button type="button" class="btn-back" data-back title="返回（Esc）" aria-label="返回">/);
    assert.match(done, /<h1 class="page-title" title="把通道数减半，并保持精度">把通道数减半，并保持精度<\/h1><span class="page-sub mono">c1<\/span>/);
    assert.match(done, /<div class="pagebar-side"><span class="chip" data-tone="good"><i class="dot"><\/i>完成<\/span><\/div>/);
    assert.ok(!done.includes('class="tabs"'), "a node's page has no tabs: it is left by 返回");
    assert.match(
      done,
      /<th>指标<\/th><th class="r">本方案<\/th><th class="r">基线<\/th><th class="r">较基线<\/th><th class="r">目标<\/th><th>判定<\/th>/,
    );
    assert.match(
      done,
      /<td>accuracy<span class="cell-sub">越大越好<\/span><\/td><td class="r nowrap mono">98\.99%<\/td><td class="r nowrap mono">99\.14%<\/td><td class="r nowrap mono"><span class="nd-delta" data-tone="bad">-0\.15%<\/span><\/td><td class="r nowrap mono">—<\/td><td><span class="verdict" data-tone="bad">未达标<\/span><\/td>/,
    );
    assert.match(done, /data-key="node-artifacts"[\s\S]*?主要交付件[\s\S]*?评估方案 c1/);
    assert.equal((done.match(/data-key="step:t-000\d"/g) || []).length, 2);
    // The page is on screen before the curves of its evaluation are asked for (they are asked for after
    // the drawing): a placeholder stands where they will be
    assert.match(done, /<h2 class="sec-title">指标曲线<\/h2><div class="ggrid"><div data-key="charts-waiting"/);
    await later();
    // Its evaluation printed no curve: there is no section of curves once its detail has come
    assert.ok(!drawings.at(-1).includes("指标曲线"));
  });

  test("a node at work shows what it is doing, how far along it is and for how long; its live job's curves are asked for apart", async () => {
    const { page, drawings, asked: liveAsked } = drawnPage([
      LIST,
      NODES,
      { task_id: "t-0003", metrics_charts: [{ title: "train_loss", svg_html: "<svg data-live-train></svg>", legend_html: "" }] },
    ]);
    page.location.hash = "#/run/r-1/node/c2?project=p-1";
    await page.Grove.renderRoute();
    const running = drawings.at(-1);
    assert.match(
      running,
      /<h2 class="card-title">当前活动<\/h2><\/div>\s*<div class="activity"><div class="activity-text">训练方案 · epoch 1\/2 · loss=0\.31<\/div><div class="pgbar"><span class="pgbar-track"><i style="width:50%"><\/i><\/span><span class="pgbar-label">epoch 1\/2<\/span><\/div><dl class="kv-grid kv-elapsed"><dt>已用时间<\/dt><dd><span data-elapsed="[\d.]+">[^<]*<\/span><\/dd><\/dl><\/div>/,
    );
    // The page was drawn before anything but the run was read: no task's detail was asked for synchronously
    assert.equal(drawings.length, 2, "the placeholder, the page");
    await later();
    assert.match(liveAsked.find((url) => url.startsWith("/api/task?")), /[?&]task_id=t-0003[&?]/);
    assert.match(drawings.at(-1), /<svg data-live-train><\/svg>/);

    const withCurve = drawnPage([LIST, NODES, { task_id: "t-0002", metrics_charts: [{ title: "loss", svg_html: "<svg data-loss></svg>", legend_html: "<div class='glegend'></div>" }] }]);
    withCurve.page.location.hash = "#/run/r-1/node/c1?project=p-1";
    await withCurve.G.renderRoute();
    // The node's page was drawn without asking the server for it, and the run itself was not asked for again
    assert.equal(withCurve.asked.filter((url) => url.startsWith("/api/run?")).length, 1);
    const asked = withCurve.drawings.at(-1);
    assert.match(asked, /<h2 class="sec-title">指标曲线<\/h2><div class="ggrid"><div data-key="charts-waiting" data-sig="[^"]*">/, "a placeholder while it is read");
    await later();
    const drawn = withCurve.drawings.at(-1);
    assert.match(drawn, /<section class="gcard" data-panel-id="metric-0" data-panel-type="progress" style="--span:2"><header class="gh"><div class="ght"><h3>loss<\/h3><\/div><\/header><div class="gplot"><svg data-loss><\/svg><\/div><div class='glegend'><\/div><\/section>/);
    // The curve is asked for at the width of the page, where it is the one card of a row: no wider than a
    // full-width card of the run's tabs
    const taskRead = withCurve.asked.find((url) => url.startsWith("/api/task?"));
    assert.match(taskRead, /[?&]task_id=t-0002[&?]/);
    const runRead = withCurve.asked.find((url) => url.startsWith("/api/run?"));
    const widthOf = (url, name) => Number(new URLSearchParams(url.split("?")[1]).get(name));
    assert.ok(widthOf(taskRead, "w") >= 480);
    assert.ok(widthOf(taskRead, "w") <= widthOf(runRead, "w"));
  });

  test("a multi-stage node shows brief, true deliverables, and stage pills defaulting to the live training stage", async () => {
    const multiRun = {
      ...NODES,
      nodes: [
        {
          id: "c9",
          title: "深度可分离卷积",
          brief: "将前两层标准卷积替换为深度可分离卷积，探测通过后启动完整训练。",
          label: "c9",
          state: "running",
          stage: { label: "完整训练" },
          metrics: [{ id: "latency_ms", label: "latency", value: 0.65, unit: "ms", baseline: 1.351, delta_text: "-51.89%", delta_tone: "good", verdict: "达标", direction: "min" }],
          summary: "latency 0.65 ms（基线 1.351 ms）达标",
          activity: "完整训练 · step 12/20",
          progress: { done: 12, total: 20, percent: 60, label: "step 12/20" },
          task_ids: ["t-10", "t-11", "t-12"],
          evaluated_at: 1500,
        },
      ],
      all_tasks: [
        {
          task_id: "t-10",
          name: "coder",
          role: "coder",
          kind: "agent",
          display_title: "实现深度可分离卷积",
          status: "done",
          created_at: 1100,
          started_at: 1200,
          finished_at: 1400,
          duration: 200,
          has_artifact: true,
          head_commit: "a1b2c3d4e5f6",
          diff_stat: "1 file changed, 18 insertions(+), 9 deletions(-)",
          changed_files: ["model.py"],
          deliverables: [{ path: "impl.json", exists: true, size_bytes: 210 }],
        },
        {
          task_id: "t-11",
          name: "probe",
          kind: "script",
          display_title: "快训探测 c9",
          status: "done",
          created_at: 1410,
          started_at: 1420,
          finished_at: 1500,
          duration: 80,
          result: [{ id: "latency_ms", label: "latency", value: 0.65 }],
        },
        {
          task_id: "t-12",
          name: "train",
          kind: "script",
          display_title: "完整训练 c9",
          status: "running",
          created_at: 1510,
          started_at: 1520,
        },
      ],
    };
    const { page, drawings, asked } = drawnPage([
      LIST,
      multiRun,
      { task_id: "t-12", metrics_charts: [{ title: "acc", svg_html: "<svg data-full-train></svg>", legend_html: "" }] },
    ]);
    page.location.hash = "#/run/r-1/node/c9?project=p-1";
    await page.Grove.renderRoute();
    await later();
    const html = drawings.at(-1);
    assert.match(html, /data-key="node-brief"[^>]*>将前两层标准卷积替换为深度可分离卷积/);
    assert.match(html, /data-key="node-live-activity"[\s\S]*?完整训练 · step 12\/20/);
    assert.match(html, /data-node-stage="t-11"[\s\S]*?快训探测 c9/);
    assert.match(html, /class="stage-pill on" data-node-stage="t-12"[\s\S]*?完整训练 c9/);
    assert.match(asked.find((url) => url.startsWith("/api/task?")), /[?&]task_id=t-12[&?]/);
    assert.match(html, /<svg data-full-train><\/svg>/);
    assert.match(html, /代码改动[\s\S]*?a1b2c3d[\s\S]*?model\.py/);
    assert.match(html, /方案与交付文档[\s\S]*?impl\.json/);
    assert.match(html, /评测与训练日志[\s\S]*?查看日志/);
  });

  test("a task's page is the node's page with one step: what came of it, its curves, how it ran, and what there is to read", async () => {
    const detail = {
      task_id: "t-0002",
      name: "evaluate",
      display_title: "评估方案 c1",
      kind: "script",
      status: "done",
      started_at: 1450,
      finished_at: 1500,
      duration: 50,
      summary: "accuracy 0.9899",
      result: [{ label: "accuracy", value: 0.9899 }],
      dispatch_count: 1,
      deliverables: [{ path: "eval.json", exists: true, size_bytes: 120 }],
      changed_files: [],
      parsed_diff: [],
      log_tail: "[eval] step=01",
      log_total_lines: 3,
      metrics_charts: [{ title: "loss", unit: "", series: ["loss"], svg_html: "<svg data-loss></svg>", legend_html: "", size: [10, 10] }],
    };
    const { page, drawings } = drawnPage([LIST, NODES, detail]);
    page.location.hash = "#/run/r-1/task/t-0002?project=p-1&node=c1";
    await page.Grove.renderRoute();
    const task = drawings.at(-1);
    assert.match(
      task,
      /<h1 class="page-title" title="评估方案 c1">评估方案 c1<\/h1><span class="page-sub mono">t-0002<\/span><\/div>\s*<div class="pagebar-side"><span class="chip" data-tone="good"><i class="dot"><\/i>完成<\/span><a class="page-link" href="#\/run\/r-1\/node\/c1\?project=p-1" data-open-node="c1" title="这个节点的主页">/,
    );
    assert.match(task, /<h2 class="card-title">结果<\/h2><\/div>\s*<div class="activity"><div class="activity-text">accuracy 0\.9899<\/div>/);
    assert.match(task, /<svg data-loss><\/svg>/);
    assert.match(
      task,
      /<dt>角色<\/dt><dd>脚本<\/dd>\s*<dt>执行<\/dt><dd>第 1 次<\/dd>\s*<dt>开始<\/dt><dd class="mono">[^<]*<\/dd>\s*<dt>结束<\/dt><dd class="mono">[^<]*<\/dd>\s*<dt>用时<\/dt><dd>50 秒<\/dd>/,
    );
    assert.match(
      task,
      /<div class="page-sec-t">可以读的|<h2 class="card-title">可以读的<\/h2>/,
    );
    assert.match(task, /<button type="button" class="doc-entry" data-read-open="log" data-read-dispatch="" title="在阅读视图里打开">\s*<div class="de-t">日志<\/div>\s*<div class="de-s">3 行<\/div>/);
    // The files a task delivered are read and downloaded on the page of their node, not from the task's page
    assert.doesNotMatch(task, /data-open-file|交付文件/);
    assert.match(task, /<pre class="code-box">\[eval\] step=01<\/pre>/);
    // A task that failed says why, and the line the run stopped on
    const failed = drawnPage([LIST, NODES, { ...detail, status: "failed", error_text: "脚本以退出码 1 结束", matched_line: "assert acc > 0.99", metrics_charts: [] }]);
    failed.page.location.hash = "#/run/r-1/task/t-0002?project=p-1";
    await failed.G.renderRoute();
    assert.match(
      failed.drawings.at(-1),
      /<h2 class="card-title">失败原因<\/h2><\/div>\s*<div class="activity"><div class="activity-text neg">脚本以退出码 1 结束<\/div><pre class="code-box">assert acc &gt; 0\.99<\/pre>/,
    );
  });

  test("an address of the old form is changed where it stands, and the page is drawn for the new one", async () => {
    const { page, drawings } = drawnPage([LIST, NODES, {}]);
    page.location.hash = "#/run/r-1/tables?project=p-1&task=t-0002&node=c1&view=log&sort=x&q=y";
    await page.Grove.renderRoute();
    assert.equal(page.location.hash, "#/run/r-1/task/t-0002?project=p-1&node=c1&view=log");
    assert.match(drawings.at(-1), /data-key="page:task"/);
    // Opened by its address, 「← 返回」 first gives the reading view way to the task's page under it, then goes
    // to the process tab, taking the entry's place
    page.Grove.detail.back();
    assert.equal(page.location.hash, "#/run/r-1/task/t-0002?project=p-1&node=c1");
    page.Grove.detail.back();
    assert.equal(page.location.hash, "#/run/r-1/process?project=p-1");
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

describe("Wave 2B node UX, tables, views, and silent scripts", () => {
  test("slide-out #node-drawer renders with drawer: data-key prefixes, steps forward/back, and closes cleanly", () => {
    const { G, page } = loadPage({ hash: "#/run/r-1/overview?project=p-1&inspect=n1" });
    G.route.current = G.route.parse();
    G.store.runKey = "r-1@p-1";
    G.store.run = {
      run_id: "r-1",
      project_id: "p-1",
      status: "running",
      nodes: [
        {
          id: "n1",
          label: "n1",
          title: "基线方案",
          brief: "初始基线",
          state: "done",
          metrics: [{ id: "acc", label: "acc", value: 90, unit: "pct", baseline: 90, verdict: "达标", direction: "max" }],
          task_ids: [],
          apply_command: "grove apply r-1 n1",
        },
        {
          id: "n2",
          label: "n2",
          title: "改进方案",
          brief: "加入残差连接",
          state: "done",
          best: true,
          parent: "n1",
          metrics: [{ id: "acc", label: "acc", value: 95, unit: "pct", baseline: 90, delta_text: "+5.56%", delta_tone: "good", verdict: "达标", direction: "max" }],
          task_ids: [],
        },
      ],
      all_tasks: [],
    };
    const html = G.drawer.html();
    assert.match(html, /id="node-drawer"/);
    assert.match(html, /1\/2/);
    assert.match(html, /data-drawer-copy="grove apply r-1 n1"/);
    const keys = [...html.matchAll(/data-key="([^"]+)"/g)].map((m) => m[1]);
    assert.ok(keys.length > 0 && keys.every((k) => k.startsWith("drawer:")), keys.join(", "));
    G.drawer.step(1);
    assert.match(page.location.hash, /inspect=n2/);
    G.route.current = G.route.parse(page.location.hash);
    const html2 = G.drawer.html();
    assert.match(html2, /2\/2/);
    assert.match(html2, /来自/);
    assert.match(html2, /data-drawer-node="n1"/);
    G.drawer.close();
    assert.ok(!page.location.hash.includes("inspect="));
  });

  test("24-tables client-side sort prefers numeric data-num order and falls back to string order", () => {
    const { G } = loadPage({ hash: "#/run/r-1/tables?project=p-1" });
    const makeRow = (name, numText, numAttr) => ({
      children: [
        { hasAttribute: () => false, textContent: name },
        { hasAttribute: (a) => a === "data-num", getAttribute: () => String(numAttr), textContent: numText },
      ],
    });
    const rows = [makeRow("b", "10", 10), makeRow("a", "2", 2), makeRow("c", "100", 100)];
    const tbody = {
      querySelectorAll: () => rows,
      appendChild(tr) {
        const idx = rows.indexOf(tr);
        if (idx >= 0) rows.splice(idx, 1);
        rows.push(tr);
      },
    };
    const tbl = {
      querySelector: (sel) => (sel === "tbody" ? tbody : null),
      querySelectorAll: () => [],
    };
    G.tableSort.sortInteractiveTable(tbl, 1, 1);
    assert.deepEqual(rows.map((r) => r.children[0].textContent), ["a", "b", "c"]);
    G.tableSort.sortInteractiveTable(tbl, 1, -1);
    assert.deepEqual(rows.map((r) => r.children[0].textContent), ["c", "b", "a"]);
  });

  // An element as the parts read and write it: its attributes, its classes, its text
  function stubEl(attributes = {}) {
    const attrs = new Map(Object.entries(attributes));
    const classes = new Set();
    return {
      attrs,
      children: [],
      textContent: "",
      hasAttribute: (k) => attrs.has(k),
      getAttribute: (k) => attrs.get(k) ?? null,
      setAttribute: (k, v) => void attrs.set(k, String(v)),
      removeAttribute: (k) => void attrs.delete(k),
      classList: {
        contains: (c) => classes.has(c),
        toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
        add: (c) => void classes.add(c),
        remove: (c) => void classes.delete(c),
      },
    };
  }

  test("24-tables the sort, the filter and 看全部 are the address's: every drawing is made for them, and a press writes them", () => {
    const { G, page, listeners } = loadPage({ hash: "#/run/r-1/tables?project=p-1" });
    const at = (query) => {
      page.location.hash = `#/run/r-1/tables?project=p-1${query}`;
      G.route.current = G.route.parse();
    };
    // A method's table card as the server sends it: ten rows and an eleventh beyond the first ones (hidden),
    // a 「看全部」 button, a header whose second column sorts
    const cell = (text) => Object.assign(stubEl(), { textContent: text });
    const makeRow = (name, num, extra) => {
      const tr = extra ? stubEl({ "data-extra-row": "1", hidden: "" }) : stubEl();
      tr.children = [cell(name), cell(String(num))];
      tr.textContent = `${name} ${num}`;
      return tr;
    };
    const fillers = Array.from({ length: 8 }, (_, i) => makeRow(`f${i + 3}`, i + 13));
    const sent = [makeRow("b", 10), makeRow("a", 2), ...fillers, makeRow("c", 100, true)];
    const rows = () => [...tbody.querySelectorAll("tr")];
    const tbody = {
      querySelector: (sel) => table.rows.find((tr) => sel === '[data-extra-row="1"]' && tr.hasAttribute("data-extra-row")) || null,
      querySelectorAll: () => table.rows,
      appendChild(tr) {
        table.rows.splice(table.rows.indexOf(tr), 1);
        table.rows.push(tr);
      },
    };
    const ths = [stubEl({ "data-sort-col": "0" }), stubEl({ "data-sort-col": "1" })];
    const table = {
      rows: sent,
      querySelector: (sel) => (sel === "tbody" ? tbody : null),
      querySelectorAll: (sel) => (sel === "th[data-sort-col]" ? ths : []),
    };
    const button = Object.assign(stubEl({ "data-toggle-rows": "1", "data-total": "11" }), {
      textContent: "看全部（共 11 行）",
    });
    const cardQuery = (sel) =>
      sel === "[data-toggle-rows]"
        ? [button]
        : sel === '[data-extra-row="1"]'
          ? table.rows.filter((tr) => tr.hasAttribute("data-extra-row"))
          : sel === 'table[data-interactive-table="1"]'
            ? [table]
            : [];
    const card = Object.assign(stubEl({ "data-panel-id": "base-nodes-table" }), {
      querySelectorAll: cardQuery,
      querySelector: (sel) => cardQuery(sel)[0] || null,
    });
    table.closest = (sel) => (sel === ".gcard[data-panel-id]" || sel === ".gcard" ? card : null);
    const root = { querySelectorAll: (sel) => (sel === ".gcard[data-panel-id]" ? [card] : []) };
    // What a drawing starts from: the card as the server sends it (the rows in their order, the eleventh
    // beyond the first ones), with the choices of the address applied to it
    const sentOrder = [...sent];
    const draw = () => {
      table.rows = [...sentOrder];
      table.rows.forEach((tr, i) => {
        tr.classList.remove("is-filtered-out");
        tr.removeAttribute("hidden");
        if (i === 10) tr.setAttribute("data-extra-row", "1");
        else tr.removeAttribute("data-extra-row");
      });
      table.rows[10].setAttribute("hidden", "");
      G.tableState.applyTableState(root);
    };
    const names = () => rows().map((tr) => tr.children[0].textContent);
    const hidden = () => rows().map((tr) => tr.hasAttribute("hidden"));
    const press = (target) => {
      for (const fn of listeners.click) fn({ target, preventDefault() {} });
    };
    const highFirst = ["c", "f10", "f9", "f8", "f7", "f6", "f5", "f4", "f3", "b", "a"];

    // As the server sends it, the address saying nothing: rows in their order, the eleventh hidden
    at("");
    draw();
    assert.deepEqual(names(), ["b", "a", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "c"]);
    assert.equal(button.textContent, "看全部（共 11 行）");
    assert.deepEqual(hidden(), [false, false, false, false, false, false, false, false, false, false, true]);

    // Sorted by the second column, high first: the address says so, and the drawing is made for it — and
    // folded, the rows beyond the first ten are the last of that order
    at("&tsort=base-nodes-table%3A1%3Adesc");
    draw();
    assert.deepEqual(names(), highFirst);
    assert.ok(ths[1].classList.contains("is-sorted") && ths[1].getAttribute("data-sort-dir") === "desc");
    assert.deepEqual(hidden(), [false, false, false, false, false, false, false, false, false, false, true]);
    assert.ok(rows()[10].hasAttribute("data-extra-row") && !rows()[0].hasAttribute("data-extra-row"));

    // The filter text hits one row: the others are filtered out; the hit is shown, beyond the first rows or not
    at("&tq=c");
    draw();
    assert.deepEqual(names().filter((_, i) => !rows()[i].classList.contains("is-filtered-out")), ["c"]);
    assert.ok(!rows()[10].hasAttribute("hidden"));

    // 看全部 pressed: the button says 收起, and every row is shown
    at("&open=base-nodes-table%3A1");
    draw();
    assert.equal(button.textContent, "收起");
    assert.ok(hidden().every((h) => !h));

    // The presses write the address: a header sorts high first, and low at the second press
    at("");
    const header = new page.Element("th");
    header.setAttribute("data-sort-col", "1");
    header.closest = (sel) =>
      sel === "table[data-interactive-table='1'] th[data-sort-col]" ? header : sel === 'table[data-interactive-table="1"]' ? table : null;
    press(header);
    assert.match(page.location.hash, /tsort=base-nodes-table%3A1%3Adesc/);
    press(header);
    assert.match(page.location.hash, /tsort=base-nodes-table%3A1%3Aasc/);
    // 看全部 opens the table, and closes it at the second press
    const more = new page.Element("button");
    more.closest = (sel) => (sel === "[data-toggle-rows]" ? more : sel === ".gcard[data-panel-id]" ? card : null);
    press(more);
    assert.match(page.location.hash, /open=base-nodes-table%3A1/);
    press(more);
    assert.doesNotMatch(page.location.hash, /open=/);
    // The filter typed is remembered in the address without a drawing
    G.route.remember({ tq: "c" });
    assert.equal(G.tableState.queryOf(), "c");
    assert.match(page.location.hash, /tq=c/);
  });

  test("a choice list in the address carries an id with a colon or a comma in it whole", () => {
    const { G, page } = loadPage({ hash: "#/run/r-1/charts?project=p-1" });
    G.route.current = G.route.parse();
    G.route.setChoices("pv", [["latency:front", "1"], ["a,b", "2"], ["plain", "3"]]);
    // The id is written as a parameter value is (``%253A`` is an encoded ``%3A``: the id's own colon)
    assert.match(page.location.hash, /pv=latency%253Afront%3A1%2Ca%252Cb%3A2%2Cplain%3A3/);
    // (Compared as text: the lists are made in the page's realm, and its arrays are not this file's)
    const plain = (entries) => JSON.stringify(entries);
    assert.equal(plain(G.route.choices("pv")), plain([["latency:front", "1"], ["a,b", "2"], ["plain", "3"]]));
    assert.equal(plain(G.route.withoutChoice("pv", "a,b")), plain([["latency:front", "1"], ["plain", "3"]]));
    // What was not written so is read as it is
    page.location.hash = "#/run/r-1/charts?project=p-1&tsort=base-nodes-table%3A0%3Adesc";
    G.route.current = G.route.parse();
    assert.equal(plain(G.route.choices("tsort")), plain([["base-nodes-table", "0:desc"]]));
  });

  test("the log's filter is matched without what surrounds it, and a space typed in the middle stays in the box", () => {
    const { G, page, listeners } = loadPage({ hash: "#/run/r-1/task/t-1?view=log&project=p-1" });
    G.route.current = G.route.parse();
    const log = { log: "step 1 done\nstep 10 done\nstep  2\nother", start_line: 1, total_lines: 4 };
    const d = { task_id: "t-1", status: "running" };
    const box = (html) => html.match(/<input type="search" data-log-q[^>]*value="([^"]*)"/)[1];
    const shown = (html) => [...html.matchAll(/class="log-tx">([^<]*)</g)].map((m) => m[1]);
    // Typed into the box: the address takes it as typed, spaces included, and the box is drawn with it
    const typed = new page.HTMLInputElement("input");
    typed.setAttribute("data-log-q", "");
    typed.value = "step 1";
    for (const fn of listeners.input || []) fn({ target: typed });
    assert.match(page.location.hash, /logq=step\+1/);
    const html = G.logView.logView(log, d);
    assert.equal(box(html), "step 1");
    // " step 1 " in the address: matched without what surrounds it
    page.location.hash = "#/run/r-1/task/t-1?view=log&project=p-1&logq=+step+1+";
    G.route.current = G.route.parse();
    assert.deepEqual(shown(G.logView.logView(log, d)), ["step 1 done", "step 10 done"]);
  });

  test("a filter typed anew shows its matches from the first (the end while following), not a place by number", () => {
    const { G, page } = loadPage({ hash: "#/run/r-1/task/t-1?view=log&project=p-1" });
    G.route.current = G.route.parse();
    const text = Array.from({ length: 1000 }, (_, i) => (i % 2 ? `odd ${i}` : `even ${i}`)).join("\n");
    const log = { log: text, start_line: 1, total_lines: 1000 };
    const d = { task_id: "t-1", status: "finished" };
    const first = (html) => Number(html.match(/data-line="(\d+)"/)[1]);
    // Following: the end of the log; following off, the place is where it was left
    assert.equal(first(G.logView.logView(log, d)), 701);
    G.ui.logFollow = false;
    assert.equal(first(G.logView.logView(log, d)), 701, "the same filter again: the place is kept");
    page.location.hash = "#/run/r-1/task/t-1?view=log&project=p-1&logq=even";
    G.route.current = G.route.parse();
    assert.equal(first(G.logView.logView(log, d)), 1, "a new filter: from the first match");
    G.ui.logFollow = true;
    assert.equal(first(G.logView.logView(log, d)), 401, "following: the end of the matches");
  });

  test("a table that stands in no panel card is sorted by its place among such tables", () => {
    const { G, page } = loadPage({ hash: "#/run/r-1/tables?project=p-1" });
    const at = (query) => {
      page.location.hash = `#/run/r-1/tables?project=p-1${query}`;
      G.route.current = G.route.parse();
    };
    const cell = (text) => Object.assign(stubEl(), { textContent: text });
    const row = (name, num) => {
      const tr = stubEl();
      tr.children = [cell(name), cell(String(num))];
      tr.textContent = `${name} ${num}`;
      return tr;
    };
    const table = { rows: [row("b", 10), row("a", 2)], closest: () => null };
    const tbody = {
      querySelectorAll: () => table.rows,
      appendChild(tr) {
        table.rows.splice(table.rows.indexOf(tr), 1);
        table.rows.push(tr);
      },
    };
    table.querySelector = (sel) => (sel === "tbody" ? tbody : null);
    table.querySelectorAll = () => [];
    const root = {
      querySelectorAll: (sel) => (sel === ".gcard[data-panel-id]" ? [] : sel === 'table[data-interactive-table="1"]' ? [table] : []),
    };
    at("&tsort=tbl-0%3A1%3Adesc");
    G.tableState.applyTableState(root);
    assert.deepEqual(table.rows.map((tr) => tr.children[0].textContent), ["b", "a"]);
    at("&tsort=tbl-0%3A1%3Aasc");
    G.tableState.applyTableState(root);
    assert.deepEqual(table.rows.map((tr) => tr.children[0].textContent), ["a", "b"]);
  });

  test("23-charts static multi-view switcher: the view on is in the address, and every drawing is made for it", () => {
    const { G, page } = loadPage({ hash: "#/run/r-1/charts?project=p-1" });
    // The page is on its address (what ``renderRoute`` does first)
    G.route.current = G.route.parse();
    const makeBtn = (idx) => {
      const cls = new Set(idx === "0" ? ["on"] : []);
      const attrs = { "data-panel-view": idx, "aria-pressed": idx === "0" ? "true" : "false" };
      return {
        getAttribute: (k) => attrs[k] ?? null,
        setAttribute: (k, v) => (attrs[k] = String(v)),
        classList: { toggle: (c, on) => (on ? cls.add(c) : cls.delete(c)), contains: (c) => cls.has(c) },
      };
    };
    const makePane = (idx) => {
      const attrs = idx === "0" ? { "data-view-panel": idx } : { "data-view-panel": idx, hidden: "" };
      return {
        getAttribute: (k) => attrs[k] ?? null,
        setAttribute: (k, v) => (attrs[k] = String(v)),
        removeAttribute: (k) => delete attrs[k],
        hasAttribute: (k) => Object.hasOwn(attrs, k),
      };
    };
    // A card as the server sends it: view 0 on, the others hidden
    const makeKeyedCard = (pid = "xai-strategic-review") => {
      const b = [makeBtn("0"), makeBtn("1")];
      const p = [makePane("0"), makePane("1")];
      const c = {
        getAttribute: (k) => (k === "data-panel-id" ? pid : null),
        querySelectorAll: (sel) => (sel === "[data-panel-view]" ? b : sel === "[data-view-panel]" ? p : []),
      };
      b.forEach((btn) => {
        btn.closest = (sel) => (sel === ".gcard" ? c : null);
      });
      return { card: c, btns: b, panes: p };
    };
    // The page's drawings go over the new markup before it is drawn (``finishMarkup``)
    const drawn = (g, card) => {
      g.applyPanelViews({ querySelectorAll: (sel) => (sel === ".gcard[data-panel-id]" ? [card.card] : []) });
      return [card.btns[1].classList.contains("on"), card.panes[1].hasAttribute("hidden")];
    };

    // Sub-view 1 chosen: written in the address, and the drawing made for it shows it (not the server's 0)
    G.store.run = { run_id: "r-1", project_id: "p-1" };
    G.switchPanelView(makeKeyedCard().btns[1]);
    assert.match(page.location.hash, /pv=xai-strategic-review%3A1/);
    assert.equal(G.ui.panelViews.get("r-1@p-1|xai-strategic-review"), "1");
    assert.deepEqual(drawn(G, makeKeyedCard()), [true, false]);
    // A card of another panel on the same page is left as the server sent it
    assert.deepEqual(drawn(G, makeKeyedCard("base-tradeoff")), [false, true]);

    // The same address opened anew (a reload, a new tab): nothing was kept on the page before, and it is still on
    const again = loadPage({ hash: page.location.hash });
    again.G.route.current = again.G.route.parse();
    assert.deepEqual(drawn(again.G, makeKeyedCard()), [true, false]);

    // A link to another tab of the run carries the choice along; one to another run does not
    assert.match(G.shell.runHref("r-1", "tables", { project: "p-1" }), /pv=xai-strategic-review%3A1/);
    assert.doesNotMatch(G.shell.runHref("r-2", "charts", { project: "p-1" }), /pv=/);

    // Two cards chosen, then the first back to view 0: its entry leaves the address, the other's stays
    G.switchPanelView(makeKeyedCard("base-tradeoff").btns[1]);
    G.switchPanelView(makeKeyedCard().btns[0]);
    assert.match(page.location.hash, /pv=base-tradeoff%3A1/);
    assert.doesNotMatch(page.location.hash, /xai-strategic-review/);
    assert.deepEqual(drawn(G, makeKeyedCard()), [false, true]);
    assert.deepEqual(drawn(G, makeKeyedCard("base-tradeoff")), [true, false]);
  });

  test("0-stdout silent JSON script renders command summary and KV table instead of empty log box", () => {
    const { G } = loadPage({ hash: "#/run/r-1/node/c1?project=p-1" });
    const html = G.detail.silentJsonBlock(
      { task_id: "t-9", duration: 12 },
      {
        is_silent_json: true,
        command_text: "python eval.py --fast",
        exit_code: 0,
        output_kv: [
          { key: "accuracy", value: 0.985 },
          { key: "latency_ms", value: 1.2 },
        ],
      },
    );
    assert.match(html, /python eval\.py --fast/);
    assert.match(html, /退出码 0/);
    assert.match(html, /accuracy/);
    assert.match(html, /0\.985/);
    assert.match(html, /latency_ms/);
  });

  test("00-core tipShow enriches [data-inspect-node] tooltips without duplicating the title line", () => {
    const { G, document } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
    G.store.run = {
      run_id: "r-1",
      nodes: [
        {
          id: "c1",
          title: "剪枝方案 A",
          brief: "移除冗余通道",
          best: true,
          metrics: [{ label: "acc", value: 98.1, unit: "pct", delta_text: "+1.20%" }],
        },
      ],
    };
    const tipEl = document.createElement("div");
    const origCreate = document.createElement;
    document.createElement = (tag) => (tag === "div" ? tipEl : origCreate(tag));
    const el = document.createElement("circle");
    el.setAttribute("data-inspect-node", "c1");
    el.setAttribute("data-tip", "剪枝方案 A");
    G.tipShow(el, 10, 20);
    assert.equal((tipEl.innerHTML.match(/剪枝方案 A/g) || []).length, 1);
    assert.match(tipEl.innerHTML, /★ 剪枝方案 A/);
    assert.match(tipEl.innerHTML, /移除冗余通道/);
    assert.match(tipEl.innerHTML, /\+1\.20%/);
  });

  test("22-process renders multi-lane switcher bar and switches SVG when ?lane= matches", () => {
    const { G } = loadPage({ hash: "#/run/r-1/process?project=p-1&lane=lane_b" });
    G.route.current = G.route.parse();
    const run = {
      run_id: "r-1",
      process_canvas: {
        title: "探索流程",
        now_label: "运行中",
        svg_html: '<svg data-kind="all"></svg>',
        legend_html: "<span>all-legend</span>",
        size: [800, 400],
        lane_views: [
          { id: "lane_a", label: "泳道 A", role: "blue", count: 3, svg_html: '<svg data-kind="a"></svg>', legend_html: "", size: [600, 180] },
          { id: "lane_b", label: "泳道 B", role: "amber", count: 2, svg_html: '<svg data-kind="b"></svg>', legend_html: "<span>b-legend</span>", size: [600, 160] },
        ],
      },
    };
    const html = G.views.runTab.process(run);
    assert.match(html, /class="cv-lanes"/);
    assert.match(html, /data-canvas-lane="lane_a"/);
    assert.match(html, /data-canvas-lane="lane_b" aria-pressed="true"/);
    assert.match(html, /data-kind="b"/);
    assert.doesNotMatch(html, /data-kind="all"/);
    assert.match(html, /b-legend/);

    // Clearing lane parameter falls back to the combined all-lanes canvas
    G.route.current = G.route.parse("#/run/r-1/process?project=p-1");
    const allHtml = G.views.runTab.process(run);
    assert.match(allHtml, /data-canvas-lane="" aria-pressed="true"/);
    assert.match(allHtml, /data-kind="all"/);
  });

  test("22-process uses 全部方向 for lineage trees and renders clickable orchestration milestone capsules", () => {
    const { G } = loadPage({ hash: "#/run/r-1/process?project=p-1" });
    G.route.current = G.route.parse();
    const run = {
      run_id: "r-1",
      process_canvas: {
        kind: "lineage",
        title: "XAI 单根多方向白盒演化树",
        now_label: "已完成 4 个节点",
        all_lanes_label: "全部方向",
        svg_html: '<svg data-kind="tree"></svg>',
        legend_html: "",
        size: [900, 460],
        lane_views: [
          { id: "D01", label: "D01 · 频域解耦", role: "blue", count: 2, svg_html: "<svg></svg>", legend_html: "", size: [600, 220] },
          { id: "D02", label: "D02 · 子空间", role: "teal", count: 2, svg_html: "<svg></svg>", legend_html: "", size: [600, 220] },
        ],
        milestones: [
          { id: "scout", label: "Stage-0 勘察", detail: "辟2向", state: "done", title: "Stage-0 勘察详情", ref: { name: "scout" } },
          { id: "R01", label: "R01 审视", detail: "Eval#4 · 汰1/辟1", state: "running", title: "Critic R01", ref: { meta: { critic: "R01" } } },
        ],
      },
    };
    const html = G.views.runTab.process(run);
    assert.match(html, /<span>全部方向<\/span>/);
    assert.match(html, /class="cv-milestones"/);
    assert.match(html, /Stage-0 勘察/);
    assert.match(html, /R01 审视/);
    assert.match(html, /data-canvas-ref=/);
  });

  test("33-reading pins tool names like bash on a single line with hover titles and CSS flex-shrink protection", async () => {
    const fs = await import("node:fs");
    const url = await import("node:url");
    const path = await import("node:path");
    const { G } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
    const longCmd = "python3 -c " + "x".repeat(240);
    const docHtml = G.detail.transcriptDoc({
      messages: [
        { kind: "tool_use", tool: "bash", brief: longCmd, input: JSON.stringify({ command: longCmd }), dur: 1.4 },
        { kind: "tool_use", tool: "Read", brief: "", input: "{}", dur: 0.2 },
      ],
    });
    assert.match(docHtml, /<b title="bash">bash<\/b><code title="python3 -c /);
    assert.match(docHtml, /<b title="Read">Read<\/b><span class="ag-dur"/);

    const here = path.dirname(url.fileURLToPath(import.meta.url));
    const css = fs.readFileSync(path.join(here, "../../src/grove/web/static/styles.css"), "utf8");
    assert.match(css, /\.ag-item>summary b\{[^}]*flex:none;[^}]*white-space:nowrap/);
    assert.match(css, /\.ag-item>summary code\{[^}]*overflow:hidden;[^}]*text-overflow:ellipsis;[^}]*white-space:nowrap/);
    assert.match(css, /\.cv-now-k\{[^}]*flex:none;[^}]*white-space:nowrap/);
  });
});

test("a node with no script task revalidates its custom panels while the agent works", async () => {
  const { G } = loadPage();
  G.store.runKey = "run@demo";
  G.route.current = { view: "node", nodeId: "C001", get: () => null };
  G.store.run = { nodes: [{ id: "C001", has_node_panels: true }], all_tasks: [] };
  let reply = { found: true, panels: [] };
  G.api.nodePanels = async () => reply;
  await G.detail.ensureNodePanels("C001", G.store.loadSeq);
  assert.equal(await G.detail.refresh(), false);
  reply = { found: true, panels: [{ html: "trial 2" }] };
  assert.equal(await G.detail.refresh(), true);
  assert.equal(G.detail.nodePanelsOf("C001").panels[0].html, "trial 2");
  G.api.nodePanels = async () => { throw new Error("temporarily offline"); };
  assert.equal(await G.detail.refresh(), false);
  assert.equal(G.detail.nodePanelsOf("C001").panels[0].html, "trial 2");
});

describe("deliverable download links across views and offline archive", () => {
  test("api download URL builders include project, source, raw=1, and patch=1 even before renderRoute", () => {
    const { G } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
    assert.equal(
      G.api.fileDownloadUrl("t-1", "out/报告.md", "deliverable"),
      "/api/file?run_id=r-1&project=p-1&task_id=t-1&path=out%2F%E6%8A%A5%E5%91%8A.md&source=deliverable&raw=1",
    );
    assert.equal(
      G.api.workFileDownloadUrl("reports/FINAL.md"),
      "/api/file?run_id=r-1&project=p-1&source=work&path=reports%2FFINAL.md&raw=1",
    );
    assert.equal(
      G.api.patchDownloadUrl("t-1"),
      "/api/file?run_id=r-1&project=p-1&task_id=t-1&patch=1&raw=1",
    );
    assert.equal(
      G.api.runDocDownloadUrl("research"),
      "/api/run-doc?run_id=r-1&project=p-1&doc=research&raw=1",
    );
  });

  test("node artifacts, drawer, records tab, and diff/full-file overlay render clickable download links", async () => {
    const { G } = loadPage({ hash: "#/run/r-1/node/n1?project=p-1" });
    G.route.current = G.route.parse();
    const taskObj = {
      task_id: "t-0001",
      name: "explore",
      kind: "agent",
      role: "scientist",
      display_title: "生成白盒算子",
      status: "done",
      head_commit: "abcdef1234567",
      deliverables: [
        { path: "reports/summary.md", exists: true, size_bytes: 2048, is_image: false },
        { path: "plots/fit.png", exists: true, size_bytes: 4096, is_image: true },
      ],
      changed_files: ["solver.py"],
      parsed_diff: [{ path: "solver.py", status: "M", additions: 12, deletions: 3, hunks: [] }],
      has_diff: true,
    };
    const run = {
      run_id: "r-1",
      project_id: "p-1",
      status: "running",
      goal: "提炼纯白盒公式",
      method_name: "xai",
      budget: { unset: true },
      resources: [],
      dropped_panel_issues: [],
      nodes: [
        {
          id: "n1",
          label: "n1",
          title: "白盒候选 n1",
          state: "done",
          metrics: [],
          task_ids: ["t-0001"],
          code_task_id: "t-0001",
        },
      ],
      all_tasks: [taskObj],
    };
    G.store.run = run;
    G.store.runKey = "r-1@p-1";

    // 1. Node artifacts card: every file is saved under the node's id and its step's, the changed file as changed
    const nodeCardHtml = G.detail.nodeArtifactsCard(run.nodes[0], [taskObj]);
    assert.match(nodeCardHtml, /download="n1_t-0001_summary\.md"/);
    assert.match(nodeCardHtml, /download="n1_t-0001_fit\.png"/);
    assert.match(nodeCardHtml, /download="n1_t-0001\.patch"/);
    assert.match(nodeCardHtml, /class="nd-file-dl"[^>]*download="n1_t-0001_solver\.py"/);
    assert.match(nodeCardHtml, /title="下载改动后的 solver\.py（节点 n1 · t-0001）"/);

    // 2. Slide-out drawer preserves drawer:* data-key contract while exposing download buttons
    G.route.current = G.route.parse("#/run/r-1/process?project=p-1&inspect=n1");
    const drawerHtml = G.drawer.html();
    assert.match(drawerHtml, /download="n1_t-0001_summary\.md"/);
    assert.match(drawerHtml, /download="n1_t-0001\.patch"/);
    assert.match(drawerHtml, /download="n1_t-0001_solver\.py"/);
    const drawerKeys = [...drawerHtml.matchAll(/data-key="([^"]+)"/g)].map((m) => m[1]);
    assert.ok(drawerKeys.every((k) => k.startsWith("drawer:")), drawerKeys.join(", "));

    // 3. The records tab lists no deliverables: they belong to the run's nodes, and are read and downloaded there
    G.route.current = G.route.parse("#/run/r-1/records?project=p-1");
    const recordsHtml = G.views.runTab.records(run);
    assert.doesNotMatch(recordsHtml, /records-deliverables|data-open-record-file|download="summary\.md"/);

    // 4. Full-file & Diff overlay renders top-bar and per-file download controls (and isolates deliverable vs git cache)
    G.detail.taskOf = () => taskObj;
    G.api.file = async (_tid, _p, source) => ({
      content: source === "deliverable" ? "# 交付全文\n通过" : "SCALE = 16\n",
    });
    await G.detail.loadFullFile("t-0001", "reports/summary.md", G.store.loadSeq, "deliverable");
    await G.detail.loadFullFile("t-0001", "reports/summary.md", G.store.loadSeq, null);
    assert.equal(G.detail.fullFileOf("t-0001", "reports/summary.md", "deliverable"), "# 交付全文\n通过");
    assert.equal(G.detail.fullFileOf("t-0001", "reports/summary.md", null), "SCALE = 16\n");

    G.route.current = G.route.parse("#/run/r-1/task/t-0001?project=p-1&view=diff&diff=reports%2Fsummary.md&file=1");
    const fileOverlayHtml = G.views.diffOverlay();
    assert.match(fileOverlayHtml, /下载文件/);
    assert.match(fileOverlayHtml, /download="summary\.md"/);

    G.route.current = G.route.parse("#/run/r-1/task/t-0001?project=p-1&view=diff&diff=solver.py");
    const diffOverlayHtml = G.views.diffOverlay();
    assert.match(diffOverlayHtml, /下载补丁/);
    assert.match(diffOverlayHtml, /download="t-0001\.patch"/);
    assert.match(diffOverlayHtml, /download="solver\.py"/);
  });

  test("markdown /api/file download links inherit project query in live mode and disable cleanly in offline archive", () => {
    const { G, document } = loadPage({ hash: "#/run/r-1/overview?project=proj-9" });
    G.route.current = G.route.parse();
    G.store.run = { run_id: "r-1", project_id: "proj-9" };
    const anchor = document.createElement("a");
    anchor.setAttribute("href", "/api/file?run_id=r-1&source=work&path=reports%2FFINAL.md&raw=1");
    const root = {
      querySelectorAll: (sel) => (sel === '.md a[href^="/api/file?"]' ? [anchor] : []),
    };
    G.resolveMarkdownDownloads(root);
    assert.match(anchor.getAttribute("href"), /project=proj-9/);
    assert.equal(anchor.getAttribute("download"), "");

    // Offline archive mode disables live-only /api/file?source=work links and uses #archive-dl on [data-file-dl]
    const offline = loadPage({
      hash: "#/run/r-1/overview",
      archive: { run: { run_id: "r-1" }, tasks_detail: {}, files: { "t-1": { "a.md": "hi" } }, media_data: {} },
    });
    const archiveLinkHtml = offline.G.fileDownloadLink("t-1", "a.md", { source: "deliverable" });
    assert.match(archiveLinkHtml, /href="#archive-dl"/);
    assert.match(archiveLinkHtml, /data-file-dl="t-1\|a\.md"/);

    const offAnchor = offline.document.createElement("a");
    offAnchor.setAttribute("href", "/api/file?run_id=r-1&source=work&path=reports%2FFINAL.md&raw=1");
    offline.G.resolveMarkdownDownloads({
      querySelectorAll: (sel) => (sel === '.md a[href^="/api/file?"]' ? [offAnchor] : []),
    });
    assert.equal(offAnchor.getAttribute("aria-disabled"), "true");
    assert.equal(offAnchor.hasAttribute("href"), false);
  });
});


describe("the archive download of a run, and the names files are saved under", () => {
  const RUN = { run_id: "r-1", project_id: "p-1", status: "finished", method_name: "demo", all_tasks: [], nodes: [] };

  test("the control offers the download, and says how far along the build is while the daemon works", () => {
    const { G } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
    G.route.current = G.route.parse();
    G.store.run = RUN;
    const idle = G.shell.topHTML(RUN);
    assert.match(idle, /<button type="button" class="btn-ctl" data-archive-start title="把这次运行存成一个可以离线打开的网页">/);
    assert.doesNotMatch(idle, /data-archive-busy|data-archive-link/);

    // Building: it cannot be clicked, and it says how many of the run's tasks are read
    const job = { phase: "building", done: 37, total: 101, error: "" };
    G.archive.jobs.set("r-1@p-1", job);
    const busy = G.shell.topHTML(RUN);
    assert.match(busy, /data-archive-busy aria-live="polite" disabled/);
    assert.match(busy, /正在归档 37\/101 个任务/);
    assert.match(busy, /data-archive-bar style="width:37%"/);
    job.done = 0;
    job.total = 0;
    assert.match(G.shell.topHTML(RUN), /正在生成归档…/);

    // The page of another run is not told of this run's build
    assert.doesNotMatch(G.shell.topHTML({ ...RUN, run_id: "r-2" }), /data-archive-busy/);

    // Failed: said so, and clicking it tries again
    job.phase = "failed";
    job.error = "归档没有生成：磁盘已满。再点一次重试。";
    const failed = G.shell.topHTML(RUN);
    assert.match(failed, /data-archive-start title="归档没有生成：磁盘已满。再点一次重试。"/);
    assert.match(failed, /归档失败，重试/);

    // Once the file is on its way the control is the one it was: the download offered again, nothing said failed
    job.phase = "idle";
    assert.doesNotMatch(G.shell.topHTML(RUN), /归档失败|归档已生成/);
    assert.match(G.shell.topHTML(RUN), /data-archive-start title="把这次运行存成一个可以离线打开的网页"/);
  });

  test("the status of the build is asked with the run, and with a retry only where the person clicked", async () => {
    const { G, page } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
    G.route.current = G.route.parse();
    const asked = [];
    page.fetch = async (url) => {
      asked.push(url);
      return { ok: true, status: 200, headers: { get: () => "" }, json: async () => ({ state: "ready" }) };
    };
    await G.api.archiveStatus("r-1", "p-1");
    await G.api.archiveStatus("r-1", "p-1", true);
    assert.deepEqual(asked, [
      "/api/archive-build?run_id=r-1&project=p-1",
      "/api/archive-build?run_id=r-1&project=p-1&retry=1",
    ]);
  });

  test("clicks made while the build is under way start nothing more; a build that fails is said", async () => {
    const { G, page, listeners } = loadPage({ hash: "#/run/r-1/overview?project=p-1" });
    G.route.current = G.route.parse();
    G.store.run = RUN;
    let asks = 0;
    let answer;
    G.api.archiveStatus = () => {
      asks += 1;
      return new Promise((_resolve, reject) => {
        answer = reject;
      });
    };
    const click = () => {
      const target = new page.Element();
      target.closest = (selector) => (selector === "[data-archive-start]" ? target : null);
      for (const fn of listeners.click || []) fn({ target });
    };
    click();
    click();
    click();
    assert.equal(asks, 1);
    assert.equal(G.archive.jobs.get("r-1@p-1").phase, "building");

    answer(new Error("HTTP 500"));
    await new Promise((resolve) => setTimeout(resolve, 0));
    const job = G.archive.jobs.get("r-1@p-1");
    assert.equal(job.phase, "failed");
    assert.match(job.error, /归档没有生成：HTTP 500。再点一次重试。/);

    // The person clicks again: asked again, with a retry
    G.api.archiveStatus = (_runId, _project, retry) => {
      asks += 1;
      assert.equal(retry, true);
      return Promise.resolve({ state: "ready", done: 3, total: 3 });
    };
    click();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(asks, 2);
  });

  test("a file downloaded from a node's page is saved under the node's id, its step's, and its own name", () => {
    const { G } = loadPage();
    assert.equal(G.nodeFileName("W0010", "t-0099", "tasks/t-0099/report.md"), "W0010_t-0099_report.md");
    // An id keeps its underscores and dots; anything else in it becomes one hyphen
    assert.equal(G.nodeFileName("sf_propose", "t-0004", "output.json"), "sf_propose_t-0004_output.json");
    // ... and an id that is not ASCII gives hyphens, while the file's own name is kept as it is
    assert.equal(G.nodeFileName("方案 1", "t-1", "报告.md"), "1_t-1_报告.md");
    assert.equal(G.nodeFileName(null, "t-1", "solver.py"), "t-1_solver.py");
    // The link carries that name, and so does the download from an offline archive page
    const link = G.fileDownloadLink("t-0099", "tasks/t-0099/report.md", { source: "deliverable", name: "W0010_t-0099_report.md" });
    assert.match(link, /download="W0010_t-0099_report\.md"/);
    assert.match(link, /href="\/api\/file\?[^"]*task_id=t-0099&amp;path=tasks%2Ft-0099%2Freport\.md&amp;source=deliverable&amp;raw=1"/);
  });
});
