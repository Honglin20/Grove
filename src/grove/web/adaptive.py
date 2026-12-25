"""Adaptive base-layer visualizations derived purely from node metrics and topology.

No method names or domain vocabulary appear here: panel selection is driven solely by
the number of directed metrics with readings (1D vs >=2D), available parent->child edges,
group cardinalities, and which panel types the method already published.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, Final

from grove.spec import PanelType
from grove.web.baseline import metric_reading
from grove.web.files import clip
from grove.web.nodes import with_unit
from grove.web.trend import base_name, ends_in_unit, finite, in_unit, measured_of, plain_label, way_of

NODES_TABLE_PANEL_ID: Final[str] = "base-nodes-table"
DELTAS_PANEL_ID: Final[str] = "base-deltas"
RANKING_PANEL_ID: Final[str] = "base-ranking"
DISTRIBUTION_PANEL_ID: Final[str] = "base-distribution"
FRONT_COMPARE_PANEL_ID: Final[str] = "base-front-compare"

_MAX_TABLE_METRICS: Final[int] = 6
_MAX_STEM_ROWS: Final[int] = 40
_TOP_RANK_LIMIT: Final[int] = 12
_LABEL_LIMIT: Final[int] = 28


def _match_node_id(cell: Any, node_ids: frozenset[str]) -> str | None:
    """Match a table cell against known node ids by exact text or ``'<id> · '`` / ``'<id> '`` prefix."""
    if not isinstance(cell, str):
        return None
    text = cell.strip()
    if not text:
        return None
    if text in node_ids:
        return text
    if " · " in text:
        head = text.split(" · ", 1)[0].strip()
        if head in node_ids:
            return head
    if " " in text:
        head = text.split(" ", 1)[0].strip()
        if head in node_ids:
            return head
    return None


def enrich_table_panel(panel: Mapping[str, Any], nodes: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Attach inferred ``row_nodes`` to a ``table`` panel when none are declared and rows match node ids."""
    if panel.get("type") != PanelType.TABLE:
        return dict(panel)
    data = panel.get("data")
    if not isinstance(data, Mapping):
        return dict(panel)
    existing = data.get("row_nodes")
    if isinstance(existing, Sequence) and not isinstance(existing, (str, bytes)) and len(existing) > 0:
        return dict(panel)
    rows = data.get("rows")
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes)) or not rows:
        return dict(panel)
    node_ids = frozenset(str(n.get("id") or "").strip() for n in nodes if str(n.get("id") or "").strip())
    if not node_ids:
        return dict(panel)

    matched: list[str | None] = []
    any_hit = False
    for row in rows:
        hit: str | None = None
        if isinstance(row, Sequence) and not isinstance(row, (str, bytes)):
            for col_idx in (0, 1):
                if col_idx < len(row):
                    hit = _match_node_id(row[col_idx], node_ids)
                    if hit is not None:
                        break
        if hit is not None:
            any_hit = True
        matched.append(hit)
    if not any_hit:
        return dict(panel)
    return {**panel, "data": {**data, "row_nodes": matched}}


def _collect_table_metrics(nodes: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Select up to ``_MAX_TABLE_METRICS`` columns, preferring directed metrics in first-seen order."""
    directed: list[dict[str, Any]] = []
    undirected: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node in nodes:
        for entry in node.get("metrics") or ():
            if not isinstance(entry, Mapping):
                continue
            val = finite(entry.get("value"))
            if val is None:
                continue
            base = base_name(entry.get("id"))
            if not base or base in seen:
                continue
            seen.add(base)
            spec = {
                "metric": base,
                "label": plain_label(entry) or base,
                "direction": way_of(entry),
                "unit": str(entry.get("unit") or "").strip() or None,
                "decimals": entry.get("decimals") if isinstance(entry.get("decimals"), int) else None,
            }
            if spec["direction"]:
                directed.append(spec)
            else:
                undirected.append(spec)
    return (directed + undirected)[:_MAX_TABLE_METRICS]


def _node_metric_cell(node: Mapping[str, Any], spec: Mapping[str, Any]) -> str | float | None:
    """Format one node's reading of ``spec`` in the column's unit, or ``None`` when absent."""
    for entry in node.get("metrics") or ():
        if not isinstance(entry, Mapping) or base_name(entry.get("id")) != spec["metric"]:
            continue
        val = finite(entry.get("value"))
        if val is None:
            return None
        conv = in_unit(val, entry.get("unit"), spec.get("unit"))
        if conv is None:
            return None
        return round(conv, 6)
    return None


def base_nodes_table(
    nodes: Sequence[Mapping[str, Any]],
    baseline: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build a fallback ``nodes`` overview table when the method published no table of its own."""
    metric_cols = _collect_table_metrics(nodes)
    measured_nodes = [n for n in nodes if isinstance(n, Mapping) and (n.get("metrics") or ())]
    if not measured_nodes or not metric_cols:
        return None

    col_labels = ["节点", "摘要"]
    for spec in metric_cols:
        lbl = str(spec["label"])
        unit = spec.get("unit")
        if unit and not ends_in_unit(lbl, unit):
            lbl = f"{lbl} ({unit})"
        col_labels.append(lbl)
    col_labels.append("状态")

    primary_spec = metric_cols[0]
    primary_dir = primary_spec["direction"]
    if primary_dir in ("min", "max"):
        def _sort_key(node: Mapping[str, Any]) -> tuple[int, float]:
            val = _node_metric_cell(node, primary_spec)
            if not isinstance(val, (int, float)):
                return (1, 0.0)
            fv = float(val)
            return (0, fv if primary_dir == "min" else -fv)

        measured_nodes = sorted(measured_nodes, key=_sort_key)

    state_zh_map = {
        "done": "完成",
        "running": "运行中",
        "failed": "失败",
        "pending": "等待中",
        "unfinished": "未完成",
        "cancelled": "已取消",
    }

    rows: list[list[Any]] = []
    row_nodes: list[str] = []
    for node in measured_nodes:
        nid = str(node.get("id") or "")
        name = str(node.get("name") or node.get("label") or nid).strip()
        node_cell = f"{nid} · {clip(name, 24)}" if name and name != nid else nid
        brief = clip(str(node.get("brief") or node.get("summary") or "").strip(), 48)
        raw_state = str(node.get("state") or "done")
        state = state_zh_map.get(raw_state, raw_state)
        if node.get("best"):
            state = f"{state} ★"
        vals = [_node_metric_cell(node, spec) for spec in metric_cols]
        rows.append([node_cell, brief, *vals, state])
        row_nodes.append(nid)

    data: dict[str, Any] = {
        "columns": col_labels,
        "rows": rows,
        "row_nodes": row_nodes,
        "highlight": 2,
    }
    if primary_dir in ("min", "max"):
        data["direction_col"] = 2
        data["direction"] = primary_dir

    caption = "按节点汇总已采集指标；点击任意行可查看对应节点详情。"
    if baseline is not None and baseline.get("label"):
        caption = f"按节点汇总已采集指标（基线：{baseline['label']}）；点击任意行可查看对应节点详情。"
    return {
        "id": NODES_TABLE_PANEL_ID,
        "type": PanelType.TABLE,
        "title": "节点结果总表",
        "overline": "基座 · 总表",
        "place": "tables",
        "span": 2,
        "caption": caption,
        "data": data,
    }


def compute_knee_index(points: Sequence[tuple[float, float]]) -> int | None:
    """Return the index maximizing perpendicular distance from the normalized chord between endpoints."""
    if len(points) < 3:
        return None
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    x_lo, x_hi = min(xs), max(xs)
    y_lo, y_hi = min(ys), max(ys)
    x_span = x_hi - x_lo
    y_span = y_hi - y_lo
    if x_span <= 1e-12 or y_span <= 1e-12:
        return None

    norm = [((x - x_lo) / x_span, (y - y_lo) / y_span) for x, y in zip(xs, ys, strict=True)]
    x1, y1 = norm[0]
    x2, y2 = norm[-1]
    dx = x2 - x1
    dy = y2 - y1
    chord = math.hypot(dx, dy)
    if chord <= 1e-12:
        return None

    best_idx: int | None = None
    best_dist = 0.0
    for idx in range(1, len(norm) - 1):
        px, py = norm[idx]
        dist = abs(dy * px - dx * py + x2 * y1 - y2 * x1) / chord
        if dist > best_dist:
            best_dist = dist
            best_idx = idx
    return best_idx if best_dist > 1e-12 else None


def _node_reading_for_metric(
    entries: Sequence[Mapping[str, Any]],
    metric_name: str,
    direction: str,
    unit: str | None,
) -> float | None:
    for entry in entries:
        if base_name(entry.get("id")) != metric_name:
            continue
        val = finite(entry.get("value"))
        if val is None or way_of(entry) != direction:
            return None
        return in_unit(val, entry.get("unit"), unit)
    return None


def _directed_metric_counts(
    rows: Sequence[Sequence[Mapping[str, Any]]],
) -> dict[str, int]:
    """Count how many nodes provide a finite directed reading for each base metric id."""
    counts: dict[str, int] = {}
    for entries in rows:
        seen_on_node: set[str] = set()
        for entry in entries:
            base = base_name(entry.get("id"))
            if not base or base in seen_on_node:
                continue
            if way_of(entry) and finite(entry.get("value")) is not None:
                seen_on_node.add(base)
                counts[base] = counts.get(base, 0) + 1
    return counts


def _axis_dict(trend: Mapping[str, Any]) -> dict[str, Any]:
    y: dict[str, Any] = {
        "label": str(trend.get("label") or trend["metric"]),
        "direction": str(trend["direction"]),
        "metric": str(trend["metric"]),
    }
    if trend.get("unit") and not ends_in_unit(y["label"], trend["unit"]):
        y["unit"] = trend["unit"]
    return y


def _build_delta_stems(
    nodes: Sequence[Mapping[str, Any]],
    rows: Sequence[Sequence[Mapping[str, Any]]],
    trend: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Build a ``stems`` panel comparing parent->child readings when at least 3 edges carry both."""
    metric = str(trend["metric"])
    direction = str(trend["direction"])
    unit = trend.get("unit")
    by_id: dict[str, float] = {}
    for node, entries in zip(nodes, rows, strict=True):
        nid = str(node.get("id") or "").strip()
        if not nid:
            continue
        val = _node_reading_for_metric(entries, metric, direction, unit)
        if val is not None:
            by_id[nid] = val

    candidates: list[tuple[tuple[bool, float, int], dict[str, Any]]] = []
    for order, node in enumerate(nodes):
        child_id = str(node.get("id") or "").strip()
        parent_id = str(node.get("parent") or "").strip()
        if not child_id or not parent_id or child_id not in by_id or parent_id not in by_id:
            continue
        p_val = by_id[parent_id]
        c_val = by_id[child_id]
        if math.isclose(c_val, p_val, rel_tol=1e-12, abs_tol=1e-12):
            kind = "plain"
        elif (c_val < p_val) if direction == "min" else (c_val > p_val):
            kind = "good"
        else:
            kind = "bad"
        at = finite(node.get("evaluated_at"))
        sort_key = (at is not None, at if at is not None else 0.0, order)
        candidates.append(
            (sort_key, {"x": child_id, "from": p_val, "to": c_val, "kind": kind, "node": child_id})
        )
    if len(candidates) < 3:
        return None
    candidates.sort(key=lambda pair: pair[0])
    stem_rows = [item[1] for item in candidates[-_MAX_STEM_ROWS:]]
    label = str(trend.get("label") or metric)
    return {
        "id": DELTAS_PANEL_ID,
        "type": PanelType.STEMS,
        "title": f"较前序节点变化：{label}",
        "overline": "基座 · 变化",
        "span": 2,
        "caption": "每根竖线表示子节点相对于前序父节点的变化；绿色为改进，红色为退步。",
        "data": {
            "x": {"label": "节点"},
            "y": _axis_dict(trend),
            "rows": stem_rows,
        },
    }


def _format_delta_vs_baseline(val: float, base_val: float, direction: str) -> dict[str, str] | None:
    diff = val - base_val
    if abs(diff) <= 1e-12:
        return {"text": "持平", "role": "dim"}
    improved = (diff < 0) if direction == "min" else (diff > 0)
    role = "good" if improved else "bad"
    if abs(base_val) > 1e-12:
        pct = (diff / abs(base_val)) * 100.0
        if abs(pct) < 0.005:
            return {"text": "持平", "role": "dim"}
        return {"text": f"{pct:+.2f}%", "role": role}
    return {"text": f"{diff:+.4g}", "role": role}


def _build_ranking_bars(
    nodes: Sequence[Mapping[str, Any]],
    rows: Sequence[Sequence[Mapping[str, Any]]],
    trend: Mapping[str, Any],
    baseline: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Build a top-12 horizontal ``bars`` ranking when at least 4 nodes have readings."""
    metric = str(trend["metric"])
    direction = str(trend["direction"])
    unit = trend.get("unit")
    items: list[tuple[float, str, str]] = []
    for node, entries in zip(nodes, rows, strict=True):
        val = _node_reading_for_metric(entries, metric, direction, unit)
        if val is None:
            continue
        nid = str(node.get("id") or "").strip()
        name = str(node.get("name") or node.get("label") or nid).strip()
        label = clip(f"{nid} · {name}" if name and name != nid else nid, _LABEL_LIMIT)
        items.append((val, nid, label))
    if len(items) < 4:
        return None
    items.sort(key=lambda it: it[0] if direction == "min" else -it[0])
    top = items[:_TOP_RANK_LIMIT]

    base_reading = metric_reading(baseline, metric, unit) if baseline is not None else None
    base_val = base_reading.value if base_reading is not None else None
    bar_rows: list[dict[str, Any]] = []
    for idx, (val, nid, label) in enumerate(top):
        row: dict[str, Any] = {"label": label, "value": val, "node": nid}
        if idx == 0:
            row["role"] = "primary"
        if base_val is not None:
            delta = _format_delta_vs_baseline(val, base_val, direction)
            if delta is not None:
                row["delta"] = delta
        bar_rows.append(row)

    title_label = str(trend.get("label") or metric)
    data: dict[str, Any] = {
        "direction": direction,
        "sort": True,
        "y": _axis_dict(trend),
        "rows": bar_rows,
    }
    if base_val is not None and base_val >= 0.0:
        data["baseline"] = base_val
        data["baseline_label"] = str((baseline or {}).get("label") or "基线")
    unit_suffix = f"（{with_unit('', unit).strip()}）" if unit and not ends_in_unit(title_label, unit) else ""
    return {
        "id": RANKING_PANEL_ID,
        "type": PanelType.BARS,
        "title": f"排名前列：{title_label}{unit_suffix}",
        "overline": "基座 · 排名",
        "span": 1,
        "caption": f"展示表现最佳的前 {len(bar_rows)} 个节点" + ("，虚线为基线。" if base_val is not None else "。"),
        "data": data,
    }


def _build_group_distribution(
    nodes: Sequence[Mapping[str, Any]],
    rows: Sequence[Sequence[Mapping[str, Any]]],
    trend: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Build a box ``distribution`` panel when >=2 groups each contain >=3 evaluated nodes."""
    metric = str(trend["metric"])
    direction = str(trend["direction"])
    unit = trend.get("unit")
    grouped: dict[str, list[float]] = {}
    for node, entries in zip(nodes, rows, strict=True):
        grp = str(node.get("lane") or node.get("group") or "").strip()
        if not grp:
            continue
        val = _node_reading_for_metric(entries, metric, direction, unit)
        if val is None:
            continue
        grouped.setdefault(grp, []).append(val)
    qualifying = [(name, vals) for name, vals in grouped.items() if len(vals) >= 3]
    if len(qualifying) < 2:
        return None
    label = str(trend.get("label") or metric)
    return {
        "id": DISTRIBUTION_PANEL_ID,
        "type": PanelType.DISTRIBUTION,
        "title": f"各分组分布：{label}",
        "overline": "基座 · 分布",
        "span": 1,
        "caption": "按分支/分组展示节点指标的箱线分布（最小、四分位、中位数、最大）。",
        "data": {
            "mode": "box",
            "y": _axis_dict(trend),
            "groups": [{"label": name, "values": vals} for name, vals in qualifying],
        },
    }


def _build_front_compare(tradeoff: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Build a ``tradeoff`` bar+line compromise panel when the Pareto front has at least 3 nodes."""
    if not tradeoff:
        return None
    front = [pt for pt in (tradeoff.get("points") or ()) if isinstance(pt, Mapping) and pt.get("front")]
    if len(front) < 3:
        return None
    front.sort(key=lambda pt: float(pt["x"]))
    x_axis = tradeoff["x"]
    y_axis = tradeoff["y"]
    bvals = [float(pt["x"]) for pt in front]
    lvals = [float(pt["y"]) for pt in front]
    knee = compute_knee_index(list(zip(bvals, lvals, strict=True)))
    node_ids = [str(pt.get("node") or pt.get("id") or "") for pt in front]
    data: dict[str, Any] = {
        "x": [clip(str(pt.get("label") or pt.get("id") or ""), 16) for pt in front],
        "bars": {"label": str(x_axis["label"]), "values": bvals},
        "line": {"label": str(y_axis["label"]), "values": lvals},
        "nodes": node_ids,
        "select": knee if knee is not None else 0,
        "knee_label": "拐点",
    }
    if knee is not None:
        data["knee"] = knee
    return {
        "id": FRONT_COMPARE_PANEL_ID,
        "type": PanelType.TRADEOFF,
        "title": f"前沿权衡与拐点：{x_axis['label']} 与 {y_axis['label']}",
        "overline": "基座 · 拐点",
        "span": 2,
        "caption": "按横轴排序展示前沿节点；柱体为横轴指标，折线为纵轴指标，虚线标出几何拐点。",
        "data": data,
    }


def adaptive_panels(
    nodes: Sequence[Mapping[str, Any]],
    *,
    trend: Mapping[str, Any] | None,
    tradeoff: Mapping[str, Any] | None,
    baseline: Mapping[str, Any] | None,
    method_panels: Sequence[Mapping[str, Any]],
    measured: Sequence[Sequence[Mapping[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Return adaptive base-layer charts tailored to the run's metric dimensionality and topology."""
    if trend is None:
        return []
    rows = measured_of(nodes) if measured is None else measured
    evaluated_count = sum(
        1
        for entries in rows
        if any(way_of(e) and finite(e.get("value")) is not None for e in entries)
    )
    if evaluated_count <= 2:
        return []

    dim_counts = _directed_metric_counts(rows)
    dims = sum(1 for cnt in dim_counts.values() if cnt >= 2)
    if dims == 0:
        return []

    method_types = {str(p.get("type") or "") for p in method_panels if isinstance(p, Mapping)}
    out: list[dict[str, Any]] = []

    if dims == 1:
        if PanelType.STEMS not in method_types:
            stems = _build_delta_stems(nodes, rows, trend)
            if stems is not None:
                out.append(stems)
        if PanelType.BARS not in method_types:
            ranking = _build_ranking_bars(nodes, rows, trend, baseline)
            if ranking is not None:
                out.append(ranking)
        if PanelType.DISTRIBUTION not in method_types:
            dist = _build_group_distribution(nodes, rows, trend)
            if dist is not None:
                out.append(dist)
    else:
        if PanelType.TRADEOFF not in method_types:
            front_panel = _build_front_compare(tradeoff)
            if front_panel is not None:
                out.append(front_panel)
        if PanelType.STEMS not in method_types:
            stems = _build_delta_stems(nodes, rows, trend)
            if stems is not None:
                out.append(stems)

    return out


__all__ = [
    "DELTAS_PANEL_ID",
    "DISTRIBUTION_PANEL_ID",
    "FRONT_COMPARE_PANEL_ID",
    "NODES_TABLE_PANEL_ID",
    "RANKING_PANEL_ID",
    "adaptive_panels",
    "base_nodes_table",
    "compute_knee_index",
    "enrich_table_panel",
]
