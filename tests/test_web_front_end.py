"""The dashboard's own scripts: that they agree with each other, and what their functions do.

The first part needs neither a browser nor Node. The icons the page's scripts name are all in its table; the
start page lists the scripts the offline page inlines, in that order; every click the page handles has markup
that asks for it; each vendored library is listed with its licence; and the offline page cannot be closed by
the data it carries. With Node (skipped without it): every script parses, and the unit tests under
``tests/front_end/`` pass.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from grove.plot.tokens import STATIC_DIR
from grove.web.archive import archive_html

REPO_ROOT = Path(__file__).resolve().parents[1]
JS_DIR = STATIC_DIR / "js"
VENDOR_DIR = STATIC_DIR / "vendor"
PACKAGE_DIR = STATIC_DIR.parents[2]

# One row of the table of what a click does: ``    ["[data-x]", handler],``
_CLICK_ROW = re.compile(r'^\s{4}\["((?:\[[^\]]+\],? ?)+)", .+\],?$', re.MULTILINE)
_ICON_IN_TABLE = re.compile(r'^\s+"([a-z0-9-]+)":', re.MULTILINE)
# ``node``, when it is installed
NODE = shutil.which("node")


def _page_sources() -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(JS_DIR.glob("*.js"))}


def _string_end(line: str, start: int) -> int:
    """Where the string that opens at ``start`` on ``line`` closes."""
    quote = line[start]
    index = start + 1
    while index < len(line):
        if line[index] == "\\":
            index += 1
        elif line[index] == quote:
            return index + 1
        index += 1
    return index


def _arguments_of(source: str, function: str) -> Iterator[str]:
    """What is between the parentheses of each call of ``function`` in ``source``. A call is on one line, as the
    page's scripts are kept (``prettier``), and the strings inside it are skipped."""
    for line in source.splitlines():
        for call in re.finditer(rf"(?<![\w.]){function}\(", line):
            depth, index = 1, call.end()
            while index < len(line) and depth:
                char = line[index]
                if char in "\"'`":
                    index = _string_end(line, index)
                elif char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                index += 1
            yield line[call.end() : index - 1]


def test_every_icon_the_page_names_is_in_its_table_and_none_is_left_unused() -> None:
    sources = _page_sources()
    icons = set(_ICON_IN_TABLE.findall(sources["05-icons.js"]))
    assert len(icons) >= 30, "the icon table is the drawings the page draws"
    named = {
        name
        for text in sources.values()
        for call in _arguments_of(text, "icon")
        # A word the call compares another with (``dir === "asc"``) is not an icon
        for name in re.findall(r'"([a-z][a-z0-9-]*)"', re.sub(r"[!=]==?\s*\"[a-z][a-z0-9-]*\"", "", call))
    }
    assert named <= icons, f"named by the page but not drawn: {sorted(named - icons)}"
    # An icon is also named where a helper is told which one to draw (``button(…, "chevron-left")``)
    quoted = {literal for text in sources.values() for literal in re.findall(r'"([a-z][a-z0-9-]*)"', text)}
    assert icons <= quoted, f"in the table and drawn by no one: {sorted(icons - quoted)}"


def test_start_page_lists_the_scripts_the_offline_page_inlines_in_that_order() -> None:
    listed = re.findall(
        r'<script src="/static/([^"]+)"></script>', (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    )
    inlined = [f"vendor/{path.name}" for path in sorted(VENDOR_DIR.glob("*.js"))]
    inlined += [f"js/{path.name}" for path in sorted(JS_DIR.glob("*.js"))]
    assert listed == inlined


def test_every_click_the_page_handles_has_markup_that_asks_for_it() -> None:
    markup = "\n".join(_page_sources().values())
    # Markup the server draws (a canvas node, a legend button, a fold-out row of a table)
    markup += "\n" + "\n".join(path.read_text(encoding="utf-8") for path in sorted(PACKAGE_DIR.rglob("*.py")))
    # Reading an attribute is not drawing it
    markup = re.sub(r"""\b(?:get|has|remove)Attribute\(\s*["']data-[\w-]+["']\s*\)""", "", markup)
    handled = {
        attribute
        for text in _page_sources().values()
        for selector in _CLICK_ROW.findall(text)
        for attribute in re.findall(r"\[data-([\w-]+)", selector)
    }
    assert len(handled) >= 40, sorted(handled)
    drawn: set[str] = set()
    for attribute in handled:
        # Written in markup as ``data-x="…"`` or ``data-x`` on its own (with what follows made on the spot), or
        # given to a helper as a name
        if re.search(rf"""data-{attribute}(?:=|[$"'\s>])""", markup):
            drawn.add(attribute)
    assert handled == drawn, f"handled, and no markup asks for it: {sorted(handled - drawn)}"


def test_each_vendored_library_is_listed_with_its_licence() -> None:
    listed = set(
        re.findall(
            r"^\| `([\w.\-]+\.js)` \|", (VENDOR_DIR / "LICENSES.md").read_text(encoding="utf-8"), flags=re.MULTILINE
        )
    )
    assert listed == {path.name for path in VENDOR_DIR.glob("*.js")}


def test_the_offline_page_cannot_be_closed_by_what_it_carries() -> None:
    closing = "</script><script>alert(1)</script>"
    bundle = {
        "run": {"run_id": f"r{closing}", "project_name": '<img src=x onerror="alert(2)">'},
        "tasks_detail": {"t-1": {"summary": closing, "name": "<b>&</b>"}},
    }
    html = archive_html(bundle)
    opening = '<script id="grove-archive-data" type="application/json">'
    assert html.count(opening) == 1
    data, _, rest = html.split(opening, 1)[1].partition("</script>")
    # The first end of a script after the data is the page's own: the data reads back as it went in
    assert json.loads(data) == bundle
    assert rest.lstrip().startswith("<script>")
    # What the title says is said as text
    assert (
        "<title>Grove · &lt;img src=x onerror=&quot;alert(2)&quot;&gt; · r&lt;/script&gt;&lt;script&gt;alert(1)" in html
    )


def test_two_level_inspect_contract() -> None:
    """Two-level inspection contract: slide-out #node-drawer lives in 32-drawer.js (no legacy inspector code),
    and Plan A keeps the underlying tasks table in 25-records.js rather than 24-tables.js."""
    sources = _page_sources()
    index_html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    styles = (STATIC_DIR / "styles.css").read_text(encoding="utf-8")
    assert "32-drawer.js" in sources
    assert "/static/js/32-drawer.js" in index_html
    assert "node-drawer" in sources["32-drawer.js"]
    assert "node-drawer" in styles
    combined = {**sources, "styles.css": styles, "index.html": index_html}
    for legacy_word in ("inspector", "insp-", "is-covered", "inspWidth"):
        found = [name for name, text in combined.items() if legacy_word in text]
        assert not found, (legacy_word, found)
    assert "data-task-filter" not in sources["24-tables.js"]
    assert "data-task-filter" in sources["25-records.js"]
    assert "data-node-table-q" in sources["24-tables.js"]


@pytest.mark.skipif(NODE is None, reason="needs Node.js")
def test_every_script_parses() -> None:
    for path in [*sorted(VENDOR_DIR.glob("*.js")), *sorted(JS_DIR.glob("*.js"))]:
        result = subprocess.run(
            [NODE or "node", "--check", str(path)], capture_output=True, text=True, encoding="utf-8", check=False
        )
        assert result.returncode == 0, f"{path.name} does not parse:\n{result.stderr}"


@pytest.mark.skipif(NODE is None, reason="needs Node.js")
def test_what_the_pages_functions_do() -> None:
    result = subprocess.run(
        [NODE or "node", "--test", "tests/front_end/page.test.js"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"pass \d+", result.stdout), result.stdout
