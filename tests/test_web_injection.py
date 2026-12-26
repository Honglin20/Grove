"""A hostile string in every field the server sends cannot make the dashboard run code or draw an element.

The page's own data comes from runs: names a method chose, summaries an agent wrote, paths of files, lines of
logs, the text of a conversation. None of it is trusted. Here every string of every ``/api`` answer is replaced,
in the browser, by a string that tries several ways in (an ``onerror`` handler, a ``<script>``, a
``javascript:`` link, the same as Markdown), while numbers, booleans and the page's own vocabulary keep their
values so that every view is drawn the way it is for real data. On each view the test checks three things:
no injected script ran, no element the page never draws is on screen, and the hostile string is there as text,
which shows the view really showed that field.

The browser is taken from ``GROVE_TEST_CHROME`` or the usual install locations; the module is skipped when
Playwright or Chrome is missing.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright", reason="the injection test needs Playwright (pip install playwright)")

from playwright.sync_api import Browser, Page, Route, sync_playwright

# The gate's run builders and its browser environment: the runs are the same, so the page asks for the same
# data it asks for there
from test_ui_layout_dom import (
    _build_evotrias_run,
    _build_greedy_run,
    _give_an_agent_task_its_conversation,
    browser_env,
    find_chrome,
)

from grove.web.server import create_server

# What the page's code would run if a hostile string got past it
_SENTINEL = "window.__x"
_IMG = f'<img src=x onerror="{_SENTINEL}=({_SENTINEL}||0)+1">'
# Ends an attribute and a tag where the value is drawn inside one, then tries each way in
_HOSTILE = (
    f'">{_IMG}<script>{_SENTINEL}=99</script>'
    f'<a href="javascript:{_SENTINEL}=98">x</a>'
    f"[l](javascript:{_SENTINEL}=96)<b>&'"
)
# The part of the hostile string a person reads on screen
_SHOWN = "<img src=x onerror="
# Values the page compares with a word of its own (a panel's type, an event's kind, a task's status…)
_PAGE_WORDS = frozenset({"type", "kind", "status", "state", "role", "view", "mode", "tone"})
# Markup the server drew itself, escaped there (``tests/test_plot_panels.py``, ``tests/test_web_server.py``)
_SERVER_MARKUP = frozenset(
    {"svg_html", "chart_panels", "legend_html", "overview_markdown", "table_panels", "progress_html", "scatter_html"}
)

# Nothing of this is ever drawn by the page; a hostile string that got past it would put one on screen
_INJECTED = (
    "#app script, #app iframe, #app object, #app embed, #app [onerror], #app [onload], #app a[href^='javascript:']"
)
# Every answer of the server the page draws data from; the tour must have asked for each
_DATA_ANSWERS = frozenset(
    {
        "/api/projects",
        "/api/run",
        "/api/task",
        "/api/agent-transcript",
        "/api/job-log",
        "/api/file",
        "/api/compare",
        "/api/run-doc",
    }
)


def _hostile(value: Any, key: str = "") -> Any:
    """``value`` with every free string made hostile. The same string always becomes the same hostile string,
    so an id named in two places still names the same thing."""
    if key in _SERVER_MARKUP:
        return value
    if isinstance(value, str):
        return value if key in _PAGE_WORDS else f"{_HOSTILE}{value}<i>&</i>"
    if isinstance(value, list):
        return [_hostile(item) for item in value]
    if isinstance(value, dict):
        return {name: _hostile(item, name) for name, item in value.items()}
    return value


@dataclass(frozen=True)
class _Env:
    base_url: str
    run_id: str
    project_id: str
    other_run: tuple[str, str]
    # Real tasks the tour's hostile ids stand for: one given to an agent, one run as a script
    agent_task: str
    script_task: str
    first_file: str
    # A real document the hostile one stands for
    first_doc: str

    def run_url(self, tab: str, **params: Any) -> str:
        query = urllib.parse.urlencode({"project": self.project_id, **params})
        return f"{self.base_url}/#/run/{self.run_id}/{tab}?{query}"

    def page_url(self, page: str, **params: Any) -> str:
        """The address of one of a run's own pages (``node/<id>``, ``task/<id>``, ``goal``), its id written the
        way the page writes one in an address."""
        where, _, name = page.partition("/")
        query = urllib.parse.urlencode({"project": self.project_id, **params})
        tail = f"/{urllib.parse.quote(name, safe='')}" if name else ""
        return f"{self.base_url}/#/run/{self.run_id}/{where}{tail}?{query}"

    def compare_url(self) -> str:
        runs = ",".join((f"{self.run_id}@{self.project_id}", "@".join(self.other_run)))
        return f"{self.base_url}/#/compare?runs={urllib.parse.quote(runs, safe='')}"


def _get_json(url: str) -> Any:
    with urllib.request.urlopen(url, timeout=15) as res:
        return json.loads(res.read().decode("utf-8"))


@pytest.fixture(scope="module")
def hostile_browser() -> Iterator[Browser]:
    chrome = find_chrome()
    if chrome is None:
        pytest.skip("Chrome not found: install it or point GROVE_TEST_CHROME at the executable")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=str(chrome), args=["--no-sandbox"], env=browser_env())
        try:
            yield browser
        finally:
            browser.close()


@contextmanager
def _sandboxed_home(root: Path) -> Iterator[Path]:
    """A Grove home, a place to work in and hosts' session homes under ``root``, for as long as the block runs:
    the server and the transcript readers find nothing of the person's own."""
    home = root / "grove_home"
    home.mkdir(parents=True)
    (root / "work").mkdir(parents=True)
    previous = {name: os.environ.get(name) for name in ("GROVE_HOME", "CLAUDE_CONFIG_DIR", "CAC_CONFIG_DIR")}
    os.environ["GROVE_HOME"] = str(home)
    os.environ["CLAUDE_CONFIG_DIR"] = str(root / "claude_home")
    os.environ.pop("CAC_CONFIG_DIR", None)
    try:
        yield home
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _tasks_to_open(run: Mapping[str, Any], parsed_diff: Callable[[str], list[dict[str, Any]]]) -> tuple[str, str, str]:
    """The agent task the views open on, with the first file it changed, and a task that ran as a script.

    The agent task is one given more than once that changed a file, where the run has one: the reading views and
    the diff all open on it.
    """
    agents = [str(t["task_id"]) for t in run["all_tasks"] if t["kind"] == "agent" and t.get("dispatch_count", 0) > 1]
    agents += [str(t["task_id"]) for t in run["all_tasks"] if t["kind"] == "agent" and str(t["task_id"]) not in agents]
    agent_task, files = next(
        ((task_id, parsed_diff(task_id)) for task_id in agents if parsed_diff(task_id)),
        (agents[0], []),
    )
    scripts = [t for t in run["all_tasks"] if t["kind"] != "agent"]
    script_task = str(scripts[0]["task_id"]) if scripts else agent_task
    return agent_task, str(files[0]["path"]) if files else "", script_task


@pytest.fixture(scope="module")
def hostile_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[_Env]:
    """A read-only server over two real runs; one agent task of the first has a conversation."""
    root = tmp_path_factory.mktemp("grove_hostile")
    with _sandboxed_home(root) as home:
        built = {"evotrias": _build_evotrias_run(root / "work"), "greedy": _build_greedy_run(root / "work")}
        _give_an_agent_task_its_conversation(root, built["evotrias"])
        srv = create_server(grove_home=home, host="127.0.0.1", port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            _projects, runs = srv.registry.list_runs()
            by_run = {str(row["run_id"]): str(row["project_id"]) for row in runs}
            run_id = built["evotrias"][1]
            other_id = built["greedy"][1]
            project_id = by_run[run_id]
            run = _get_json(f"{srv.url}/api/run?run_id={run_id}&project={project_id}")

            def parsed_diff(task_id: str) -> list[dict[str, Any]]:
                query = urllib.parse.urlencode({"run_id": run_id, "project": project_id, "task_id": task_id})
                return _get_json(f"{srv.url}/api/task?{query}")["parsed_diff"]

            agent_task, first_file, script_task = _tasks_to_open(run, parsed_diff)
            docs = [str(doc["id"]) for doc in run.get("docs") or []]
            yield _Env(
                base_url=srv.url,
                run_id=run_id,
                project_id=project_id,
                other_run=(other_id, by_run[other_id]),
                agent_task=agent_task,
                script_task=script_task,
                first_file=first_file,
                first_doc=docs[0] if docs else "",
            )
        finally:
            srv.shutdown()
            srv.server_close()


class _Hostile:
    """Answers every request for data with the server's real answer, every free string made hostile.

    The page asks for tasks and files by hostile ids; each stands for a real one, and that is what is asked
    of the server, so that the answer is a task that is there, shown as the page shows it."""

    def __init__(self, env: _Env) -> None:
        self.env = env
        self.answered: set[str] = set()
        self.problems: list[str] = []

    def __call__(self, route: Route) -> None:
        parts = urllib.parse.urlsplit(route.request.url)
        if parts.path not in _DATA_ANSWERS:
            route.continue_()  # a document (the offline page), or something else
            return
        self.answered.add(parts.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        task_key = "task_id"
        if task_key in query:
            query[task_key] = self.env.script_task if parts.path == "/api/job-log" else self.env.agent_task
        if "path" in query and self.env.first_file:
            query["path"] = self.env.first_file
        if "doc" in query and self.env.first_doc:
            query["doc"] = self.env.first_doc
        url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))
        try:
            payload = _get_json(url)
        except (urllib.error.URLError, ValueError) as err:
            self.problems.append(f"the server did not answer {parts.path}: {err}")
            route.fulfill(status=500, json={"error": str(err)})
            return
        route.fulfill(status=200, json=_hostile(payload))


class _Tour:
    """Opens views one after another and checks each; what went wrong says which view."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self.problems: list[str] = []
        self.views: list[str] = []
        page.on("pageerror", lambda exc: self.problems.append(f"pageerror: {exc}"))
        page.on(
            "console",
            lambda msg: self.problems.append(f"console.error: {msg.text}") if msg.type == "error" else None,
        )
        page.on(
            "dialog",
            lambda dialog: (self.problems.append(f"dialog: {dialog.message}"), dialog.dismiss()),
        )

    def open(self, view: str, url: str) -> None:
        self.views.append(view)
        self.page.goto(url)
        # The page is drawn at once and filled in when its data has come: wait for that
        self.page.wait_for_function(
            "() => document.querySelector('#app') && document.querySelector('#app').children.length > 0 && "
            "!document.documentElement.hasAttribute('data-loading')"
        )
        self.page.wait_for_load_state("networkidle")
        self.page.wait_for_timeout(250)
        self.check(view)

    def check(self, view: str) -> None:
        ran = self.page.evaluate("() => (typeof window.__x === 'undefined' ? null : String(window.__x))")
        if ran is not None:
            self.problems.append(f"[{view}] a script from the data ran (__x = {ran})")
            self.page.evaluate("() => delete window.__x")
        drawn = self.page.evaluate(
            "(sel) => Array.from(document.querySelectorAll(sel)).map((el) => el.outerHTML.slice(0, 160))", _INJECTED
        )
        if drawn:
            self.problems.append(f"[{view}] elements the page never draws: {drawn}")
        text = self.page.locator("#app").inner_text()
        if _SHOWN not in text:
            self.problems.append(f"[{view}] the hostile string is not on screen as text: {text[:200]!r}")


def _walk_the_list(page: Page, tour: _Tour, env: _Env) -> None:
    """The list of runs: as it comes, searched, filtered and sorted; then two runs side by side."""
    tour.open("home", f"{env.base_url}/#/home")
    page.locator("[data-home-q]").fill("img")
    page.wait_for_timeout(300)
    tour.views.append("home:search")
    tour.check("home:search")
    tour.open("home:filtered", f"{env.base_url}/#/home?filter=running&sort=best&dir=desc")
    tour.open("compare", env.compare_url())


def _walk_the_run(page: Page, tour: _Tour, env: _Env) -> None:
    """The five pages of a run, what the pointer says about the canvas, a node's page, the pages of tasks with
    the reading views over them, the goal view, and an address of the old form."""
    for tab in ("overview", "process", "charts", "tables", "records"):
        tour.open(f"run:{tab}", env.run_url(tab))
    tour.open("run:tables:failed", env.run_url("tables", status="failed", sort="duration", dir="desc", q="img"))
    tour.open("run:records:notes", env.run_url("records", events="note", q="img"))
    tour.open("run:process:fit", env.run_url("process", zoom="fit"))
    node = page.locator(".cv-scale .lineage-node, .cv-scale .step-node").first
    if node.count():
        node.hover()
        page.wait_for_timeout(150)
        tip = page.locator(".tip")
        if tip.count() and tip.is_visible():
            tour.views.append("run:process:tooltip")
            if _SHOWN not in tip.inner_text():
                tour.problems.append("[run:process:tooltip] the tooltip does not show the node's text")

    # A node's drawer and page: the node named by its id as the page has it
    nodes = page.evaluate("() => Grove.store.run.nodes.map((n) => n.id)")
    if nodes:
        tour.open("run:drawer", env.run_url("overview", inspect=nodes[0]))
        tour.open("node", env.page_url(f"node/{nodes[0]}"))

    # The pages of tasks of different kinds and states, one for each pair, six at the most
    tasks = page.evaluate("() => Grove.store.run.all_tasks.map((t) => [t.task_id, t.status, t.kind])")
    assert tasks, "the run lists no tasks"
    seen: set[tuple[str, str]] = set()
    chosen: list[str] = []
    for task_id, status, kind in tasks:
        if (status, kind) not in seen and len(chosen) < 6:
            seen.add((status, kind))
            chosen.append(task_id)
    for index, task_id in enumerate(chosen):
        tour.open(f"task:{index}", env.page_url(f"task/{task_id}"))
    # An address of the old form: the page changes it where it stands and draws the task's page
    tour.open("task:old-address", env.run_url("tables", task=chosen[0]))

    # The reading views over the first task's page
    first = chosen[0]
    for name, view, extra in _READING_VIEWS:
        tour.open(f"read:{name}", env.page_url(f"task/{first}", view=view, **extra))
    # A file of the diff on its own, then the same file whole
    if env.first_file:
        path = str(_hostile(env.first_file))
        tour.open("read:diff:file", env.page_url(f"task/{first}", view="diff", diff=path, file="1"))
        tour.open("read:diff:full", env.page_url(f"task/{first}", view="diff", diff=path, full="1"))

    # What the run was started from: the list of it, then one document named in the address
    if env.first_doc:
        tour.open("goal", env.page_url("goal"))
        tour.open("goal:doc", env.page_url("goal", doc=str(_hostile(env.first_doc))))


# (what the view is called in the report, the kind of view, what else the address says)
_READING_VIEWS = (
    ("order", "order", {"dispatch": 1}),
    ("transcript", "transcript", {"dispatch": 1}),
    ("transcript:raw", "transcript", {"dispatch": 1, "raw": 1}),
    ("log", "log", {}),
    ("log:filter", "log", {"logq": "img"}),
    ("log:line", "log", {"line": 3}),
    ("diff:unified", "diff", {"mode": "unified", "all": 1}),
    ("diff:split", "diff", {"mode": "split"}),
)


def test_hostile_strings_cannot_inject_anywhere(hostile_browser: Browser, hostile_env: _Env) -> None:
    page = hostile_browser.new_page(viewport={"width": 1440, "height": 900})
    hostile = _Hostile(hostile_env)
    page.route("**/api/**", hostile)
    tour = _Tour(page)
    try:
        _walk_the_list(page, tour, hostile_env)
        _walk_the_run(page, tour, hostile_env)
        # The page asks again by itself: the same checks hold after a round, in both themes. A finished run
        # is polled slowly (20 s), so for this check the page is asked to beat faster.
        last_ok = page.evaluate("() => Grove.net.lastOk")
        page.evaluate("() => { Grove.poll.delay = () => 100; Grove.poll.kick(); }")
        page.wait_for_function("(before) => Grove.net.lastOk > before", arg=last_ok, timeout=15000)
        page.wait_for_load_state("networkidle")
        tour.views.append("after:refresh")
        tour.check("after:refresh")
        page.locator("[data-toggle-theme]").click()
        page.wait_for_timeout(200)
        tour.views.append("after:theme")
        tour.check("after:theme")
    finally:
        page.close()
    problems = [*hostile.problems, *tour.problems]
    assert not problems, "\n".join(problems)
    # Every view named above was opened, and every answer the page draws from was drawn from
    assert len(tour.views) >= 24, tour.views
    not_asked = _DATA_ANSWERS - hostile.answered
    assert not not_asked, sorted(not_asked)
