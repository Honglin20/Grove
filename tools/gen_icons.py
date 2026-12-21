"""Write the dashboard's icon table (``src/grove/web/static/js/05-icons.js``) from Lucide's drawings.

Lucide (https://lucide.dev, ISC licence) publishes every icon as a bare SVG outline in the ``lucide-static``
npm package. The page draws its icons from one small table, so it loads no icon font and asks for no icon.
This takes the inside of each drawing the page uses and writes that table; the names on the left are the
page's own (``icon("home")`` in the page's scripts).

Run it from the repository root when an icon is added or Lucide is brought forward::

    npm pack lucide-static@<version> && tar -xzf lucide-static-<version>.tgz
    python -I tools/gen_icons.py package src/grove/web/static/js/05-icons.js

``tests/test_web_front_end.py`` checks that every icon the page's scripts name is in the table.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# The page's name -> the Lucide icon it is (a file under ``icons/`` without ``.svg``)
NAMES: dict[str, str] = {
    "home": "house",
    "layers": "layers",
    "branch": "git-branch",
    "chart": "chart-line",
    "table": "table",
    "list": "list",
    "file": "file",
    "x": "x",
    "chevron-left": "chevron-left",
    "chevron-right": "chevron-right",
    "chevron-down": "chevron-down",
    "search": "search",
    "download": "download",
    "sun": "sun",
    "moon": "moon",
    "refresh": "refresh-cw",
    "sidebar": "panel-left",
    "collapse": "panel-right-close",
    "expand": "panel-right-open",
    "check": "check",
    "alert": "triangle-alert",
    "info": "info",
    "copy": "copy",
    "zoom-in": "zoom-in",
    "zoom-out": "zoom-out",
    "fit": "maximize",
    "terminal": "terminal",
    "message": "message-square",
    "box": "box",
    "clock": "clock",
    "link": "link",
    "arrow-up": "arrow-up",
    "arrow-down": "arrow-down",
    "arrow-right": "arrow-right",
    "columns": "columns-2",
    "wrap": "wrap-text",
    "inbox": "inbox",
    "sort": "arrow-up-down",
    "external": "external-link",
    "compare": "git-compare",
}


def _drawing(svg_text: str) -> str:
    """What is between the ``<svg>`` tags of a Lucide file, on one line, safe inside a single-quoted string."""
    without_note = re.sub(r"<!--.*?-->", "", svg_text, flags=re.DOTALL)  # the licence note that precedes each drawing
    on_one_line = re.sub(r"\s+", " ", without_note).strip()
    inside = re.sub(r"^<svg[^>]*>", "", on_one_line)
    inside = re.sub(r"</svg>$", "", inside).strip()
    return inside.replace("\\", "\\\\").replace("'", "\\'")


def icon_table(package_dir: Path, names: dict[str, str]) -> tuple[str, str]:
    """The script's text, and the Lucide version it was taken from."""
    version = str(json.loads((package_dir / "package.json").read_text(encoding="utf-8"))["version"])
    lines: list[str] = []
    missing: list[str] = []
    for name, lucide in names.items():
        path = package_dir / "icons" / f"{lucide}.svg"
        if not path.is_file():
            missing.append(f"{name} -> {lucide}")
            continue
        lines.append(f"    {json.dumps(name)}: '{_drawing(path.read_text(encoding='utf-8'))}',")
    if missing:
        raise SystemExit(f"not in this Lucide package: {', '.join(missing)}")
    body = "\n".join(lines)
    text = (
        "/* The icons this page draws are Lucide's (ISC licence, https://lucide.dev): "
        "the inside of each 24x24 outline.\n"
        f"   Written by a script from the `lucide-static` package {version}; "
        "the names on the left are this page's own. */\n"
        "window.Grove = window.Grove || {};\n"
        "(function (G) {\n"
        '  "use strict";\n'
        f"  G.ICONS = {{\n{body}\n  }};\n"
        "})(window.Grove);\n"
    )
    return text, version


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__)
        return 2
    text, version = icon_table(Path(argv[1]), NAMES)
    out = Path(argv[2])
    previous = out.read_text(encoding="utf-8") if out.is_file() else ""
    if previous.replace("\r\n", "\n") == text:
        print(f"{out} is already Lucide {version}, {len(NAMES)} icons")
        return 0
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {out}: {len(NAMES)} icons from lucide-static {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
