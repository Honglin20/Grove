"""Shape validators for comparative and extended panels.

Each check returns ``(field, reason)`` for the first fault found, or ``None`` when valid.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

from grove.spec import MEDIA_IMAGE_EXTENSIONS, VALID_AXIS_DIRECTIONS, PanelType

_DIST_MODES = ("box", "hist", "ecdf", "strip")
_FORBIDDEN_SCHEMES = ("http://", "https://", "data:", "javascript:", "file:")


def _is_safe_media_src(src: Any) -> bool:
    if not isinstance(src, Mapping):
        return False
    task, rel = src.get("task"), src.get("path")
    if not isinstance(task, str) or not isinstance(rel, str):
        return False
    tid, path = task.strip(), rel.strip()
    if (
        not tid
        or not path
        or any(ch in tid for ch in ("\x00", "/", "\\"))
        or ".." in tid
        or "\x00" in path
        or "\\" in path
        or path.startswith("/")
        or path.lower().startswith(_FORBIDDEN_SCHEMES)
    ):
        return False
    parts = PurePosixPath(path).parts
    return (
        bool(parts)
        and all(p not in ("..", ".") for p in parts)
        and (PurePosixPath(path).suffix.lower() in MEDIA_IMAGE_EXTENSIONS)
    )


def _is_finite(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))


def _is_seq(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _check_grouped(data: Mapping[str, Any]) -> tuple[str, str] | None:
    groups = data.get("groups")
    if not _is_seq(groups) or len(groups) == 0:
        return ("data.groups", "grouped requires a non-empty 'groups' array")
    has_val = False
    for idx, g in enumerate(groups):
        if not isinstance(g, Mapping):
            return (f"data.groups[{idx}]", "Each grouped entry must be a mapping")
        vals = g.get("values")
        if not _is_seq(vals) or len(vals) == 0:
            return (f"data.groups[{idx}].values", "Each group requires a non-empty 'values' array")
        for v_idx, v in enumerate(vals):
            if v is not None and not _is_finite(v):
                return (f"data.groups[{idx}].values[{v_idx}]", "Group values must be finite numbers or null")
            if v is not None:
                has_val = True
    if not has_val:
        return ("data.groups", "grouped requires at least one finite numeric value")
    return None


def _check_tradeoff(data: Mapping[str, Any]) -> tuple[str, str] | None:
    bars = data.get("bars")
    line = data.get("line")
    if bars is None and line is None:
        return ("data", "tradeoff requires 'bars' and/or 'line' series")
    has_any = False
    for key, sub in (("bars", bars), ("line", line)):
        if sub is None:
            continue
        if not isinstance(sub, Mapping):
            return (f"data.{key}", f"tradeoff '{key}' must be a mapping")
        vals = sub.get("values")
        if not _is_seq(vals):
            return (f"data.{key}.values", f"tradeoff '{key}.values' must be an array")
        for v_idx, v in enumerate(vals):
            if v is not None and not _is_finite(v):
                return (f"data.{key}.values[{v_idx}]", "tradeoff values must be finite numbers or null")
            if v is not None:
                has_any = True
    if not has_any:
        return ("data", "tradeoff requires at least one finite numeric value in 'bars' or 'line'")
    for idx_key in ("select", "knee"):
        val = data.get(idx_key)
        if val is not None and (isinstance(val, bool) or not isinstance(val, int) or val < 0):
            return (f"data.{idx_key}", f"tradeoff '{idx_key}' must be a non-negative integer")
    return None


def _check_deviation(data: Mapping[str, Any]) -> tuple[str, str] | None:
    rows = data.get("rows")
    if not _is_seq(rows) or len(rows) == 0:
        return ("data.rows", "deviation requires a non-empty 'rows' array")
    direction = data.get("direction")
    if direction is not None and direction not in VALID_AXIS_DIRECTIONS:
        return ("data.direction", f"deviation direction must be one of {VALID_AXIS_DIRECTIONS}")
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            return (f"data.rows[{idx}]", "Each deviation row must be a mapping")
        if not _is_finite(row.get("value")):
            return (f"data.rows[{idx}].value", "Each deviation row requires finite numeric 'value'")
        if row.get("ci") is not None and not _is_finite(row.get("ci")):
            return (f"data.rows[{idx}].ci", "deviation row 'ci' must be a finite number or null")
    return None


def _check_slope(data: Mapping[str, Any]) -> tuple[str, str] | None:
    rows = data.get("rows")
    if not _is_seq(rows) or len(rows) == 0:
        return ("data.rows", "slope requires a non-empty 'rows' array")
    for idx, row in enumerate(rows):
        if not isinstance(row, Mapping):
            return (f"data.rows[{idx}]", "Each slope row must be a mapping")
        for end in ("from", "to"):
            pair = row.get(end)
            if not _is_seq(pair) or len(pair) != 2 or not _is_finite(pair[0]) or not _is_finite(pair[1]):
                return (f"data.rows[{idx}].{end}", f"slope row '{end}' must be [x, y] with finite numbers")
    return None


def _check_heatmap_meta(data: Mapping[str, Any], row_count: int) -> tuple[str, str] | None:
    row_nodes = data.get("row_nodes")
    if row_nodes is not None:
        if not _is_seq(row_nodes) or len(row_nodes) != row_count:
            return ("data.row_nodes", "heatmap 'row_nodes' must match the length of 'rows'")
        for idx, nid in enumerate(row_nodes):
            if nid is not None and not isinstance(nid, str):
                return (f"data.row_nodes[{idx}]", "Each heatmap row_node must be a string or null")
    direction = data.get("direction")
    if direction is not None and direction not in VALID_AXIS_DIRECTIONS:
        return ("data.direction", f"heatmap direction must be one of {VALID_AXIS_DIRECTIONS}")
    vrange = data.get("vrange")
    if vrange is not None and (
        not _is_seq(vrange)
        or len(vrange) != 2
        or not _is_finite(vrange[0])
        or not _is_finite(vrange[1])
        or float(vrange[1]) <= float(vrange[0])
    ):
        return ("data.vrange", "heatmap 'vrange' must be [lo, hi] with finite numbers and hi > lo")
    return None


def _check_heatmap(data: Mapping[str, Any]) -> tuple[str, str] | None:
    rows = data.get("rows")
    cols = data.get("columns")
    values = data.get("values")
    if not _is_seq(rows) or len(rows) == 0 or not all(isinstance(r, str) for r in rows):
        return ("data.rows", "heatmap requires non-empty string array 'rows'")
    if not _is_seq(cols) or len(cols) == 0 or not all(isinstance(c, str) for c in cols):
        return ("data.columns", "heatmap requires non-empty string array 'columns'")
    if not _is_seq(values) or len(values) != len(rows):
        return ("data.values", "heatmap 'values' must have one row array per entry in 'rows'")
    n_c = len(cols)
    for r_idx, row in enumerate(values):
        if not _is_seq(row) or len(row) != n_c:
            return (f"data.values[{r_idx}]", f"heatmap row {r_idx} must have {n_c} entries matching 'columns'")
        for c_idx, cell in enumerate(row):
            if cell is not None and not _is_finite(cell):
                return (f"data.values[{r_idx}][{c_idx}]", "heatmap cell must be a finite number or null")
    return _check_heatmap_meta(data, len(rows))


def _check_dist_stats(stats: Any, where: str) -> tuple[str, str] | None:
    if not isinstance(stats, Mapping):
        return (where, "distribution 'stats' must be a mapping with min/q1/median/q3/max")
    keys = ("min", "q1", "median", "q3", "max")
    vals: list[float] = []
    for k in keys:
        if not _is_finite(stats.get(k)):
            return (f"{where}.{k}", f"distribution stats '{k}' must be a finite number")
        vals.append(float(stats[k]))
    if not (vals[0] <= vals[1] <= vals[2] <= vals[3] <= vals[4]):
        return (where, "distribution stats must satisfy min <= q1 <= median <= q3 <= max")
    return None


def _check_distribution(data: Mapping[str, Any]) -> tuple[str, str] | None:
    mode = data.get("mode")
    if mode is not None and (not isinstance(mode, str) or mode.lower() not in _DIST_MODES):
        return ("data.mode", f"distribution 'mode' must be one of {_DIST_MODES}")
    groups = data.get("groups")
    if not _is_seq(groups) or len(groups) == 0:
        return ("data.groups", "distribution requires a non-empty 'groups' array")
    for idx, g in enumerate(groups):
        if not isinstance(g, Mapping):
            return (f"data.groups[{idx}]", "Each distribution group must be a mapping")
        if not isinstance(g.get("label"), str) or not g["label"].strip():
            return (f"data.groups[{idx}].label", "Each distribution group requires a non-empty string 'label'")
        vals = g.get("values")
        stats = g.get("stats")
        if vals is None and stats is None:
            return (f"data.groups[{idx}]", "Each distribution group requires 'values' or 'stats'")
        if vals is not None and (not _is_seq(vals) or len(vals) == 0 or not all(_is_finite(v) for v in vals)):
            return (f"data.groups[{idx}].values", "distribution 'values' must be a non-empty finite number array")
        if stats is not None:
            err = _check_dist_stats(stats, f"data.groups[{idx}].stats")
            if err is not None:
                return err
    return None


def _check_media_item(item: Mapping[str, Any], where: str) -> tuple[str, str] | None:
    src = item.get("src")
    if isinstance(src, str):
        return (f"{where}.src", "External URL strings are forbidden; use {'task': ..., 'path': ...}")
    if not _is_safe_media_src(src):
        return (
            f"{where}.src",
            "Media src must be {'task': '<tid>', 'path': '<rel>'} pointing to a safe allowed image file",
        )
    for opt_str in ("alt", "caption"):
        if item.get(opt_str) is not None and not isinstance(item[opt_str], str):
            return (f"{where}.{opt_str}", f"Media '{opt_str}' must be a string when provided")
    return None


def _check_image(data: Mapping[str, Any]) -> tuple[str, str] | None:
    return _check_media_item(data, "data")


def _check_gallery(data: Mapping[str, Any]) -> tuple[str, str] | None:
    items = data.get("items")
    if not _is_seq(items) or len(items) == 0:
        return ("data.items", "gallery requires a non-empty 'items' array")
    for idx, item in enumerate(items):
        if not isinstance(item, Mapping):
            return (f"data.items[{idx}]", "Each gallery item must be a mapping")
        err = _check_media_item(item, f"data.items[{idx}]")
        if err is not None:
            return err
    return None


COMPARATIVE_SHAPE_CHECKS: dict[str, Callable[[Mapping[str, Any]], tuple[str, str] | None]] = {
    PanelType.GROUPED: _check_grouped,
    PanelType.TRADEOFF: _check_tradeoff,
    PanelType.DEVIATION: _check_deviation,
    PanelType.SLOPE: _check_slope,
    PanelType.HEATMAP: _check_heatmap,
    PanelType.DISTRIBUTION: _check_distribution,
    PanelType.IMAGE: _check_image,
    PanelType.GALLERY: _check_gallery,
}

__all__ = ["COMPARATIVE_SHAPE_CHECKS"]
