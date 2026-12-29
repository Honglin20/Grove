"""The process canvas of a run page (``docs/web/pages.md`` §5): where the panels a method pushed are shown,
the drawing and the plain data of each kind of canvas (a procedure's steps, the lineage, a strip of tasks),
and the widths drawings are laid out for."""


from __future__ import annotations

import hashlib
import json
import re
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from typing import Any, NamedTuple, TypeVar, cast

from grove.plot.charts import render_panel, render_panel_svg, render_task_strip
from grove.spec import PanelType
from grove.web.files import clip, is_number, one_line
from grove.web.status import COUNTED_STATUSES

# A full-width chart is laid out in this many units when the page does not say how wide its column is
# (``docs/web/chart-style.md``: one unit is 12/11 px, so 1000 units are 1091 px)
DEFAULT_CHART_UNITS: int = 1000

_HALF_CHROME_UNITS: int = 60

# Half of the content column is never laid out narrower than this; the canvas is this much narrower than the column
_HALF_MIN_UNITS: int = 320

CANVAS_MIN_UNITS: int = 560

CANVAS_SIDE_UNITS: int = 70

_VIEWBOX_RE: re.Pattern[str] = re.compile(r'viewBox="0 0 ([0-9]+) ([0-9]+)"')

# Drawings by what they were drawn from. A run's database changes many times a minute while its panels do
# not change at all, and one reading of a run places its panels twice (again after the base's own charts are
# put first): a chart made from the same content at the same width is not made again
# (``docs/status/2026-12-23-node-page-work-order.md``, WP7)
_DRAWINGS: OrderedDict[tuple[str, str, int], Any] = OrderedDict()
_DRAWINGS_KEPT: int = 128


def _of_what(panel: Mapping[str, Any]) -> str:
    """What a drawing is drawn from, as one short name: the panel's whole content."""
    content = json.dumps(panel, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha1(content.encode("utf-8")).hexdigest()


_T = TypeVar("_T")


def drawn_before(kind: str, panel: Mapping[str, Any], width: int, draw: Callable[[int], _T]) -> _T:
    """The drawing of ``panel`` laid out for ``width``: one made before from the same content, else ``draw(width)``
    (and kept for the next reading)."""
    key = (kind, _of_what(panel), width)
    found = _DRAWINGS.get(key)
    if found is not None:
        _DRAWINGS.move_to_end(key)
        return cast(_T, found)
    found = draw(width)
    _DRAWINGS[key] = found
    while len(_DRAWINGS) > _DRAWINGS_KEPT:
        _DRAWINGS.popitem(last=False)
    return cast(_T, found)


def chart_card(panel: Mapping[str, Any], width: int) -> str:
    """A chart panel as the page shows it, drawn once for its content and width."""
    return drawn_before("card", panel, width, lambda w: str(render_panel(panel, width=w)))


def _without_transient_activity(panel: Mapping[str, Any]) -> Mapping[str, Any]:
    """Strip transient job-log ``activity`` strings that ``render_panel_svg`` never draws, keeping canvas cache warm."""
    data = panel.get("data")
    if not isinstance(data, Mapping):
        return panel
    changed = False
    clean_data = dict(data)
    for key in ("nodes", "steps"):
        items = data.get(key)
        if not isinstance(items, Sequence) or isinstance(items, (str, bytes)):
            continue
        if any(isinstance(it, Mapping) and "activity" in it for it in items):
            clean_data[key] = [
                {k: v for k, v in it.items() if k != "activity"} if isinstance(it, Mapping) else it for it in items
            ]
            changed = True
    return {**panel, "data": clean_data} if changed else panel


def process_drawing(panel: Mapping[str, Any], width: int) -> tuple[str, str]:
    """The drawing and the legend of the panel the canvas shows, drawn once for its content and width."""
    return drawn_before("canvas", _without_transient_activity(panel), width, lambda w: render_panel_svg(panel, width=w))


def _canvas(
    kind: str, title: str, now_label: str, drawing: tuple[str, str], nodes: list[dict[str, Any]], **more: Any
) -> dict[str, Any]:
    """The process canvas: a drawing that is laid out already, and the same content as data for the page."""
    svg_html, legend_html = drawing
    sig = hashlib.sha1(svg_html.encode("utf-8")).hexdigest()[:16] if svg_html else ""
    return {
        "kind": kind,
        "title": title,
        "now_label": now_label,
        "svg_html": svg_html,
        "canvas_sig": sig,
        "legend_html": legend_html,
        "nodes": nodes,
        "size": _svg_units(svg_html),
        **more,
    }


def _canvas_node(node: Mapping[str, Any]) -> dict[str, Any]:
    """A lineage node of the canvas as plain data for the page.

    The page draws nothing from this: the drawing is ``svg_html``. It uses this to say what is under the pointer,
    to list a node's parent and children, and to open the tasks a node points at.
    """
    nid = str(node.get("id") or "")
    clickable = node.get("clickable") is not False
    ref = node.get("ref") if isinstance(node.get("ref"), Mapping) else {"meta": {"cand": nid}}
    quality = node.get("quality")
    return {
        "id": nid,
        "label": str(node.get("label") or nid),
        "name": one_line(node.get("name")),
        "summary": one_line(node.get("summary")),
        "gen": int(node.get("gen") or 0),
        "lane": str(node.get("lane") or ""),
        "parent": str(node.get("parent") or ""),
        "state": str(node.get("state") or "done"),
        "quality": float(quality) if is_number(quality) else None,
        "badges": [str(b) for b in (node.get("badges") or ()) if str(b).strip()],
        "outcome": str(node.get("outcome") or ""),
        "clickable": clickable,
        "ref": dict(ref) if clickable else None,
    }


def _step_node(step: Mapping[str, Any]) -> dict[str, Any]:
    """A step of a procedure as plain data for the page (``_canvas_node`` is the lineage one)."""
    sid = str(step.get("id") or "")
    title = str(step.get("title") or sid)
    ref = step.get("ref") if isinstance(step.get("ref"), Mapping) else {"name": sid}
    return {
        "id": sid,
        "label": title,
        "name": title,
        "state": str(step.get("status") or "pending"),
        "ref": ref,
        "clickable": True,
    }


def _steps_now_label(running: Sequence[str], failed: Sequence[str], *, status: str, otherwise: str) -> str:
    """What a procedure says about now: the step being run, else the one that failed, else how the run stands."""
    if running:
        return f"正在执行 {', '.join(running)}"
    if failed:
        return f"出错于 {', '.join(failed)}"
    return "全部完成" if status == "finished" else otherwise


def _steps_canvas(
    panel: Mapping[str, Any], width: int, *, status: str, status_sentence: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The canvas and the overview strip for a ``steps`` panel: where the run is in its procedure."""
    steps = panel["data"].get("steps") or []
    entries = [(str(s.get("title") or s["id"]), str(s.get("status") or "pending")) for s in steps]
    canvas = _canvas(
        "steps",
        str(panel.get("title") or "步骤流程"),
        _steps_now_label(
            [title for title, state in entries if state == "running"],
            [title for title, state in entries if state == "failed"],
            status=status,
            otherwise=status_sentence,
        ),
        process_drawing(panel, width),
        [_step_node(s) for s in steps],
    )
    strip = [
        {"label": f"{number}. {title}", "title": title, "status": state}
        for number, (title, state) in enumerate(entries, 1)
    ]
    return canvas, strip


# How much of the best candidate's name the canvas heading carries
_BEST_NAME_CHARS: int = 60

# How late in a run the overview strip stops listing candidates
_STRIP_CANDIDATES: int = 60


def _svg_units(svg_html: str) -> list[int]:
    """``[width, height]`` of a drawing in layout units, read from its ``viewBox``; ``[0, 0]`` when there is none."""
    found = _VIEWBOX_RE.search(svg_html or "")
    return [int(found.group(1)), int(found.group(2))] if found else [0, 0]


def _lineage_now_label(candidates: Sequence[Mapping[str, Any]], best: Any, nodes: Sequence[Mapping[str, Any]]) -> str:
    """``已完成 N 个节点 · M 个进行中 · K 个未完成 · 当前最优 <name>``: the best candidate by its name, where it
    has one. What is unfinished is counted only where the run is over and a node was left running."""
    parts = [f"已完成 {sum(1 for n in candidates if n.get('state') == 'done')} 个节点"]
    running = sum(1 for n in candidates if n.get("state") == "running")
    if running > 0:
        parts.append(f"{running} 个进行中")
    unfinished = sum(1 for n in candidates if n.get("state") == "unfinished")
    if unfinished > 0:
        parts.append(f"{unfinished} 个未完成")
    if best:
        named = next((n for n in nodes if str(n.get("id")) == str(best)), None)
        parts.append(f"当前最优 {clip(one_line(named.get('name')) if named else '', _BEST_NAME_CHARS) or best}")
    return " · ".join(parts)


def _canvas_milestones(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract optional lightweight orchestration milestones (e.g. Scout, Critic) for the process canvas bar."""
    raw = data.get("milestones")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        mid = str(item.get("id") or "").strip()
        if not mid:
            continue
        lbl = str(item.get("label") or mid).strip()
        ref = dict(item["ref"]) if isinstance(item.get("ref"), Mapping) else {"name": mid}
        out.append(
            {
                "id": mid,
                "label": lbl,
                "detail": str(item.get("detail") or "").strip(),
                "state": str(item.get("state") or "done"),
                "kind": str(item.get("kind") or "step"),
                "title": str(item.get("title") or lbl),
                "ref": ref,
            }
        )
    return out


def _lineage_lane_views(panel: Mapping[str, Any], width: int) -> list[dict[str, Any]]:
    """Pre-render focused solo-direction subtree views for clustered ``lineage`` trees with 2..12 directions."""
    data = panel.get("data")
    if not isinstance(data, Mapping) or not data.get("cluster_lanes"):
        return []
    raw_lanes = [dict(ln) for ln in (data.get("lanes") or ()) if isinstance(ln, Mapping) and ln.get("id")]
    raw_nodes = [dict(n) for n in (data.get("nodes") or ()) if isinstance(n, Mapping) and n.get("id")]
    if len(raw_nodes) > 240:
        return []

    by_id = {str(n["id"]): n for n in raw_nodes}
    origin_lane_ids: set[str] = set()
    for ln in raw_lanes:
        lid = str(ln["id"])
        ln_nodes = [n for n in raw_nodes if str(n.get("lane") or "") == lid]
        if ln_nodes and all(n.get("parent") is None and int(n.get("gen") or 0) == 0 for n in ln_nodes):
            origin_lane_ids.add(lid)

    dir_lanes = [ln for ln in raw_lanes if str(ln["id"]) not in origin_lane_ids]
    if not (2 <= len(dir_lanes) <= 12):
        return []

    best = data.get("best")
    out: list[dict[str, Any]] = []
    for ln in dir_lanes:
        lid = str(ln["id"])
        own = [n for n in raw_nodes if str(n.get("lane") or "") == lid]
        if not own:
            continue
        keep_ids = {str(n["id"]) for n in own}
        for n in own:
            cur = str(n.get("parent") or "")
            seen_anc: set[str] = set()
            while cur and cur in by_id and cur not in seen_anc:
                seen_anc.add(cur)
                keep_ids.add(cur)
                cur = str(by_id[cur].get("parent") or "")

        sub_nodes: list[dict[str, Any]] = []
        for n in raw_nodes:
            nid = str(n["id"])
            if nid not in keep_ids:
                continue
            copy_n = dict(n)
            if copy_n.get("insp"):
                copy_n["insp"] = [x for x in copy_n["insp"] if str(x) in keep_ids]
            sub_nodes.append(copy_n)

        used_lids = {str(n.get("lane") or "") for n in sub_nodes}
        sub_lanes = [dict(x) for x in raw_lanes if str(x["id"]) in used_lids]
        sub_data: dict[str, Any] = {"lanes": sub_lanes, "nodes": sub_nodes, "cluster_lanes": True}
        if best and str(best) in keep_ids:
            sub_data["best"] = best
        if data.get("col_label") is not None:
            sub_data["col_label"] = data["col_label"]
        sub_panel = {"id": f"{panel.get('id', 'lineage')}:lane:{lid}", "type": PanelType.LINEAGE, "data": sub_data}
        svg_html, legend_html = process_drawing(sub_panel, width)
        out.append(
            {
                "id": lid,
                "label": str(ln.get("label") or lid),
                "role": str(ln.get("role") or ""),
                "count": len(own),
                "svg_html": svg_html,
                "size": _svg_units(svg_html),
                "legend_html": legend_html,
            }
        )
    return out if len(out) >= 2 else []


def _lineage_canvas(panel: Mapping[str, Any], width: int) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The canvas and the overview strip for a ``lineage`` panel: the candidates tried so far."""
    data = panel["data"]
    nodes = data.get("nodes") or []
    # A node a method marks ``clickable: false`` is no candidate (the start node of a tree): not counted
    candidates = [n for n in nodes if n.get("clickable") is not False]
    best = data.get("best")
    lane_views = _lineage_lane_views(panel, width)
    milestones = _canvas_milestones(data)
    extra: dict[str, Any] = {"best": best}
    if lane_views:
        extra["lane_views"] = lane_views
        extra["all_lanes_label"] = str(data.get("all_lanes_label") or "全部方向")
    if milestones:
        extra["milestones"] = milestones
    canvas = _canvas(
        "lineage",
        str(panel.get("title") or "候选树"),
        _lineage_now_label(candidates, best, nodes),
        process_drawing(panel, width),
        [_canvas_node(n) for n in nodes],
        **extra,
    )
    # A node's name says what it set out to do; the bare id is only the fallback
    strip = [
        {
            "label": str(n.get("name") or n.get("label") or n["id"]),
            "status": str(n.get("state") or "done"),
            "id": str(n["id"]),
        }
        for n in candidates[-_STRIP_CANDIDATES:]
    ]
    return canvas, strip


def _group_state(group: Mapping[str, Any]) -> str:
    """``running`` while a task of the group is in hand or queued, ``failed`` when nothing succeeded, else ``done``."""
    if group["running"] + group["ready"] > 0:
        return "running"
    return "failed" if group["failed"] > 0 and group["done"] == 0 else "done"


def _group_node(group: Mapping[str, Any]) -> dict[str, Any]:
    """A group of tasks as one item of the canvas, for a run that pushed no procedure."""
    return {
        "id": str(group["name"]),
        "label": str(group["name"]),
        "name": str(group["name"]),
        "state": _group_state(group),
        "ref": {"name": str(group["name"])},
        "clickable": True,
        "counts": {key: int(group[key]) for key in COUNTED_STATUSES},
    }


def _new_group(name: str) -> dict[str, Any]:
    """The counts of a group of tasks that share a name, all at zero."""
    return {"name": name, "done": 0, "running": 0, "ready": 0, "failed": 0, "cancelled": 0}


def _task_strip_canvas(
    tasks: Sequence[Mapping[str, Any]], width: int, *, status_sentence: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The canvas and the overview strip for a run that pushed no procedure: its tasks by name."""
    groups: dict[str, dict[str, Any]] = {}
    for task in tasks:
        group = groups.setdefault(task["name"], _new_group(task["name"]))
        if task["status"] in group:
            group[task["status"]] += 1
    strip = []
    for group in groups.values():
        total = sum(group[key] for key in COUNTED_STATUSES)
        strip.append(
            {
                "label": f"{group['name']} ({group['done']}/{total})",
                "title": group["name"],
                "status": _group_state(group),
            }
        )
    canvas = _canvas(
        "task_strip",
        "任务分组",
        status_sentence,
        render_task_strip(list(groups.values()), width=width),
        [_group_node(g) for g in groups.values()],
    )
    return canvas, strip


def _graph_canvas_node(node: Mapping[str, Any]) -> dict[str, Any]:
    """A composable ``graph`` node as plain data for the page."""
    nid = str(node.get("id") or "")
    kind = str(node.get("kind") or "candidate")
    clickable = node.get("clickable") is not False and kind != "summary"
    default_ref: dict[str, Any] = {"name": nid} if kind in ("step", "gate", "start", "end") else {"meta": {"cand": nid}}
    ref = node.get("ref") if isinstance(node.get("ref"), Mapping) else default_ref
    quality = node.get("quality")
    return {
        "id": nid,
        "kind": kind,
        "label": str(node.get("label") or node.get("name") or nid),
        "name": one_line(node.get("name")),
        "summary": one_line(node.get("summary")),
        "gen": int(node.get("gen") or 0),
        "lane": str(node.get("lane") or node.get("group") or ""),
        "group": str(node.get("group") or ""),
        "parent": str(node.get("parent") or ""),
        "state": str(node.get("state") or "done"),
        "quality": float(quality) if is_number(quality) else None,
        "badges": [str(b) for b in (node.get("badges") or ()) if str(b).strip()],
        "outcome": str(node.get("outcome") or ""),
        "clickable": clickable,
        "ref": dict(ref) if clickable else None,
    }


def _lane_descendants(root_gid: str, groups: Sequence[Mapping[str, Any]]) -> set[str]:
    """Return ``root_gid`` and every descendant group id nested beneath it."""
    by_parent: dict[str, list[str]] = {}
    for g in groups:
        pid = g.get("parent")
        if isinstance(pid, str) and pid:
            by_parent.setdefault(pid, []).append(str(g["id"]))
    seen = {root_gid}
    stack = [root_gid]
    while stack:
        cur = stack.pop()
        for child in by_parent.get(cur, ()):
            if child not in seen:
                seen.add(child)
                stack.append(child)
    return seen


def _graph_lane_views(panel: Mapping[str, Any], width: int) -> list[dict[str, Any]]:
    """Pre-render focused solo SVG views for each ``lane`` group when a graph has 2..12 lanes."""
    data = panel.get("data")
    if not isinstance(data, Mapping):
        return []
    raw_groups = [dict(g) for g in (data.get("groups") or ()) if isinstance(g, Mapping) and g.get("id")]
    raw_nodes = [dict(n) for n in (data.get("nodes") or ()) if isinstance(n, Mapping) and n.get("id")]
    raw_edges = [dict(e) for e in (data.get("edges") or ()) if isinstance(e, Mapping)]
    lanes = [g for g in raw_groups if g.get("kind") == "lane"]
    if not (2 <= len(lanes) <= 12) or len(raw_nodes) > 240:
        return []

    best = data.get("best")
    out: list[dict[str, Any]] = []
    for lane in lanes:
        lid = str(lane["id"])
        keep_gids = _lane_descendants(lid, raw_groups)
        sub_groups: list[dict[str, Any]] = []
        for g in raw_groups:
            gid = str(g["id"])
            if gid not in keep_gids:
                continue
            copy_g = dict(g)
            if gid == lid:
                copy_g.pop("parent", None)
                copy_g.pop("collapsed", None)
            sub_groups.append(copy_g)
        sub_nodes = [n for n in raw_nodes if str(n.get("group") or "") in keep_gids]
        if not sub_nodes:
            continue
        keep_nids = {str(n["id"]) for n in sub_nodes}
        sub_edges = [
            e for e in raw_edges if str(e.get("from") or "") in keep_nids and str(e.get("to") or "") in keep_nids
        ]
        sub_data: dict[str, Any] = {"groups": sub_groups, "nodes": sub_nodes, "edges": sub_edges}
        if best and str(best) in keep_nids:
            sub_data["best"] = best
        if data.get("col_label") is not None:
            sub_data["col_label"] = data["col_label"]
        sub_panel = {"id": f"{panel.get('id', 'graph')}:lane:{lid}", "type": PanelType.GRAPH, "data": sub_data}
        svg_html, legend_html = process_drawing(sub_panel, width)
        out.append(
            {
                "id": lid,
                "label": str(lane.get("label") or lid),
                "role": str(lane.get("role") or ""),
                "count": sum(1 for n in sub_nodes if n.get("kind") != "summary"),
                "svg_html": svg_html,
                "size": _svg_units(svg_html),
                "legend_html": legend_html,
            }
        )
    return out if len(out) >= 2 else []


def _graph_canvas(panel: Mapping[str, Any], width: int) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The canvas and overview strip for a composable ``graph`` panel."""
    data = panel["data"]
    raw_nodes = data.get("nodes") or []
    raw_groups = [dict(g) for g in (data.get("groups") or ()) if isinstance(g, Mapping)]
    candidates = [
        n
        for n in raw_nodes
        if isinstance(n, Mapping) and n.get("kind") != "summary" and n.get("clickable") is not False
    ]
    best = data.get("best")
    lane_views = _graph_lane_views(panel, width)
    canvas = _canvas(
        "graph",
        str(panel.get("title") or "组合画布"),
        _lineage_now_label(candidates, best, raw_nodes),
        process_drawing(panel, width),
        [_graph_canvas_node(n) for n in raw_nodes if isinstance(n, Mapping)],
        groups=raw_groups,
        lane_views=lane_views,
        best=best,
    )
    strip = [
        {
            "label": str(n.get("name") or n.get("label") or n["id"]),
            "status": str(n.get("state") or "done"),
            "id": str(n["id"]),
        }
        for n in candidates[-_STRIP_CANDIDATES:]
    ]
    return canvas, strip


class _PlacedPanels(NamedTuple):
    """The panels of a run, each where the page shows it (`docs/web/pages.md` §3)."""

    prose: list[str]  # markdown panels (or panels placed in overview), rendered
    tables: list[str]  # table panels (or panels placed in tables), rendered
    charts: list[str]  # chart panels, rendered for the width they are shown at
    chart_meta: list[dict[str, Any]]  # what each drawing in ``charts`` is, for a page that lays them out by type
    process: dict[str, Any] | None  # the steps, lineage, or graph panel, drawn as the canvas


def _default_place(kind: str) -> str:
    if kind == PanelType.MARKDOWN:
        return "overview"
    if kind == PanelType.TABLE:
        return "tables"
    if kind in (PanelType.IMAGE, PanelType.GALLERY):
        return "attachments"
    return "charts"


def _order_key(item: tuple[int, Mapping[str, Any]]) -> tuple[int, int, int]:
    idx, panel = item
    raw = panel.get("order")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return (0, raw, idx)
    return (1, 0, idx)


def place_panels(panels: Sequence[Mapping[str, Any]], full_units: int, half_units: int) -> _PlacedPanels:
    """Sort the panels a method pushed into the places the page has for them, honoring ``place`` and ``order``."""
    placed = _PlacedPanels([], [], [], [], None)
    ordered = [panel for _, panel in sorted(enumerate(panels), key=_order_key)]
    for panel in ordered:
        kind = panel["type"]
        raw_place = panel.get("place")
        explicit_place = raw_place if raw_place in ("overview", "charts", "tables", "attachments") else None
        if kind in (PanelType.STEPS, PanelType.LINEAGE, PanelType.GRAPH) and explicit_place is None:
            if placed.process is None:
                placed = placed._replace(process=panel)
            continue
        dest = explicit_place or _default_place(str(kind))
        span = int(panel.get("span") or 1)
        rendered = (
            render_panel(panel)
            if kind in (PanelType.MARKDOWN, PanelType.TABLE)
            else chart_card(panel, full_units if span >= 2 else half_units)
        )
        if dest == "overview":
            placed.prose.append(rendered)
        elif dest == "tables":
            placed.tables.append(rendered)
        else:
            placed.charts.append(rendered)
            placed.chart_meta.append(
                {
                    "id": str(panel.get("id") or ""),
                    "type": str(kind),
                    "span": span,
                    "title": str(panel.get("title") or ""),
                    "place": dest,
                }
            )
    return placed


def half_chart_width(full_units: int) -> int:
    """The width of half of the content column, inside a card: what a drawing in a half-width card is laid out for."""
    return max(_HALF_MIN_UNITS, (full_units - _HALF_CHROME_UNITS) // 2)


def chart_widths(raw_w: str | None, raw_hw: str | None) -> tuple[int, int]:
    """The widths the page asked for (layout units, ``w`` and ``hw``), kept inside what a drawing is laid out for."""

    def clamp(raw: str | None, low: int, high: int, default: int) -> int:
        try:
            val = int(str(raw or "").strip())
        except ValueError:
            return default
        return min(high, max(low, val)) if val > 0 else default

    full = clamp(raw_w, 480, 2600, DEFAULT_CHART_UNITS)
    return full, clamp(raw_hw, 240, 1300, half_chart_width(full))


def canvas_of_run(
    placed: _PlacedPanels, tasks: Sequence[Mapping[str, Any]], *, width: int, status: str, status_sentence: str
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """The canvas of a run and the strip the overview shows under it, by the kind of panel the method pushed."""
    panel = placed.process
    if panel is not None and panel["type"] == PanelType.STEPS:
        return _steps_canvas(panel, width, status=status, status_sentence=status_sentence)
    if panel is not None and panel["type"] == PanelType.LINEAGE:
        return _lineage_canvas(panel, width)
    if panel is not None and panel["type"] == PanelType.GRAPH:
        return _graph_canvas(panel, width)
    return _task_strip_canvas(tasks, width, status_sentence=status_sentence)


__all__ = [
    "CANVAS_MIN_UNITS",
    "CANVAS_SIDE_UNITS",
    "DEFAULT_CHART_UNITS",
    "canvas_of_run",
    "chart_card",
    "chart_widths",
    "drawn_before",
    "half_chart_width",
    "place_panels",
    "process_drawing",
]
