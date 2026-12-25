"""Non-fatal per-panel contract validator implementing ``docs/web/panel-contract.md`` §2 & §7."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from grove.plot._validate_shapes import SHAPE_CHECKS, _is_finite_number, _is_seq
from grove.runtime import PanelValidationIssue
from grove.spec import MAX_PANEL_POINTS, PANEL_ENVELOPE_KEYS, VALID_PANEL_PLACES, PanelType


def _sanitize_json(value: Any, *, field_path: str) -> Any:
    """Recursively copy to plain JSON dicts/lists while rejecting non-finite numbers and non-JSON types."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field_path} contains non-finite float {value!r}")
        return value
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError(f"{field_path} contains non-string key {k!r}")
            out[k] = _sanitize_json(v, field_path=f"{field_path}.{k}")
        return out
    if _is_seq(value):
        return [_sanitize_json(item, field_path=f"{field_path}[{idx}]") for idx, item in enumerate(value)]
    raise ValueError(f"{field_path} contains non-JSON-serializable value of type {type(value).__name__}")


def _array_len(data: Mapping[str, Any], key: str) -> int:
    """How long one of the data's arrays is, zero when it is not an array."""
    arr = data.get(key)
    return len(arr) if _is_seq(arr) else 0


def _progress_point_count(data: Mapping[str, Any]) -> int:
    """Every point of every series of a progress panel, plus every attempt."""
    total = 0
    series = data.get("series")
    if _is_seq(series):
        for s in series:
            if isinstance(s, Mapping) and _is_seq(s.get("points")):
                total += len(s["points"])
    attempts = data.get("attempts")
    if _is_seq(attempts):
        total += len(attempts)
    return total


def _grouped_point_count(data: Mapping[str, Any]) -> int:
    """Every value of every group of a grouped panel."""
    groups = data.get("groups")
    if not _is_seq(groups):
        return 0
    return sum(len(g["values"]) for g in groups if isinstance(g, Mapping) and _is_seq(g.get("values")))


def _tradeoff_point_count(data: Mapping[str, Any]) -> int:
    """Every value of the bars and of the line of a trade-off panel."""
    total = 0
    for key in ("bars", "line"):
        sub = data.get(key)
        if isinstance(sub, Mapping) and _is_seq(sub.get("values")):
            total += len(sub["values"])
    return total


def _heatmap_point_count(data: Mapping[str, Any]) -> int:
    """Total cell count in a heatmap matrix."""
    values = data.get("values")
    if not _is_seq(values):
        return 0
    return sum(len(row) for row in values if _is_seq(row))


def _distribution_point_count(data: Mapping[str, Any]) -> int:
    """Total observations across all groups (or group count when stats-only)."""
    groups = data.get("groups")
    if not _is_seq(groups):
        return 0
    total = 0
    for g in groups:
        if not isinstance(g, Mapping):
            continue
        vals = g.get("values")
        total += len(vals) if _is_seq(vals) else 1
    return total


def _image_point_count(_data: Mapping[str, Any]) -> int:
    return 1


_POINT_COUNTS: dict[str, Callable[[Mapping[str, Any]], int]] = {
    PanelType.PROGRESS: _progress_point_count,
    PanelType.SCATTER: partial(_array_len, key="points"),
    PanelType.BARS: partial(_array_len, key="rows"),
    PanelType.TABLE: partial(_array_len, key="rows"),
    PanelType.STEMS: partial(_array_len, key="rows"),
    PanelType.DEVIATION: partial(_array_len, key="rows"),
    PanelType.SLOPE: partial(_array_len, key="rows"),
    PanelType.STATS: partial(_array_len, key="items"),
    PanelType.LINEAGE: partial(_array_len, key="nodes"),
    PanelType.STEPS: partial(_array_len, key="steps"),
    PanelType.GROUPED: _grouped_point_count,
    PanelType.TRADEOFF: _tradeoff_point_count,
    PanelType.HEATMAP: _heatmap_point_count,
    PanelType.DISTRIBUTION: _distribution_point_count,
    PanelType.IMAGE: _image_point_count,
    PanelType.GALLERY: partial(_array_len, key="items"),
}


def _count_panel_points(ptype: str, data: Mapping[str, Any]) -> int:
    """Count total plotted items/points/rows across a panel (`panel-contract.md` §3 & §7)."""
    counter = _POINT_COUNTS.get(ptype)
    if counter is not None:
        return counter(data)
    for key in ("points", "rows", "items", "nodes", "steps"):
        arr = data.get(key)
        if _is_seq(arr):
            return len(arr)
    return 0


def _panel_hints(raw_panel: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The panel's id and type as far as they can be read from an envelope that may not be valid."""
    raw_id = raw_panel.get("id")
    pid_hint = raw_id if isinstance(raw_id, str) and raw_id.strip() else None
    raw_type = raw_panel.get("type")
    ptype_hint = raw_type if isinstance(raw_type, str) and raw_type.strip() else None
    return pid_hint, ptype_hint


def _header_error(
    raw_panel: Mapping[str, Any], seen_ids: set[str]
) -> tuple[str | None, str | None, tuple[str, str] | None]:
    """The envelope's mandatory fields: the whitelist, id and type validity and uniqueness, the data mapping."""
    unknown_keys = sorted(set(raw_panel.keys()) - PANEL_ENVELOPE_KEYS)
    if unknown_keys:
        return None, None, (f"envelope.{unknown_keys[0]}", f"Unknown envelope keys not in whitelist: {unknown_keys}")

    for req_key in ("id", "type", "data"):
        if req_key not in raw_panel:
            return None, None, (req_key, f"Missing required envelope key {req_key!r}")

    raw_id = raw_panel.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        return None, None, ("id", "Panel 'id' must be a non-empty string")
    pid = raw_id.strip()
    if pid in seen_ids:
        return pid, None, ("id", f"Duplicate panel id {pid!r} in publish batch")

    raw_type = raw_panel.get("type")
    if not isinstance(raw_type, str) or not raw_type.strip():
        return pid, None, ("type", "Panel 'type' must be a non-empty string")
    ptype = raw_type.strip()

    raw_data = raw_panel.get("data")
    if not isinstance(raw_data, Mapping):
        return pid, ptype, ("data", "Panel 'data' must be a JSON object mapping")

    return pid, ptype, None


def _tools_error(tools: Any, present: bool) -> tuple[str, str] | None:
    """Each tool declaration: a mapping of a known kind, with a non-empty list of string options."""
    if present and tools is not None:
        if not _is_seq(tools):
            return ("tools", "Envelope 'tools' must be a sequence of control mappings")
        for t_idx, tool in enumerate(tools):
            if not isinstance(tool, Mapping):
                return (f"tools[{t_idx}]", "Each tool declaration must be a mapping")
            if tool.get("kind") not in ("segment", "select"):
                return (f"tools[{t_idx}].kind", "Tool 'kind' must be 'segment' or 'select'")
            opts = tool.get("options")
            if not _is_seq(opts) or len(opts) == 0 or not all(isinstance(o, str) for o in opts):
                return (f"tools[{t_idx}].options", "Tool 'options' must be a non-empty list of strings")
    return None


def _views_envelope_error(views: Any, present: bool) -> tuple[str, str] | None:
    """Optional multi-view tab switcher: 2..6 entries each with label and data mapping."""
    if not present or views is None:
        return None
    if not _is_seq(views) or not (2 <= len(views) <= 6):
        return ("views", "Envelope 'views' must be a sequence of 2 to 6 view mappings")
    for v_idx, view in enumerate(views):
        if not isinstance(view, Mapping):
            return (f"views[{v_idx}]", "Each view must be a mapping")
        lbl = view.get("label")
        if not isinstance(lbl, str) or not lbl.strip():
            return (f"views[{v_idx}].label", "Each view requires a non-empty string 'label'")
        if not isinstance(view.get("data"), Mapping):
            return (f"views[{v_idx}].data", "Each view requires a mapping 'data'")
        v_type = view.get("type")
        if v_type is not None and (not isinstance(v_type, str) or not v_type.strip()):
            return (f"views[{v_idx}].type", "View 'type' must be a non-empty string when provided")
        v_title = view.get("title")
        if v_title is not None and not isinstance(v_title, str):
            return (f"views[{v_idx}].title", "View 'title' must be a string when provided")
    return None


def _optional_field_error(raw_panel: Mapping[str, Any]) -> tuple[str, str] | None:
    """The envelope's optional fields: strings, span, height, place, order, tools, views."""
    for str_key in ("title", "overline", "caption"):
        if str_key in raw_panel and raw_panel[str_key] is not None and not isinstance(raw_panel[str_key], str):
            return (str_key, f"Envelope {str_key!r} must be a string when provided")

    if "span" in raw_panel and raw_panel["span"] is not None:
        span_v = raw_panel["span"]
        if isinstance(span_v, bool) or not isinstance(span_v, int) or span_v not in (1, 2):
            return ("span", "Envelope 'span' must be integer 1 or 2")

    if "height" in raw_panel and raw_panel["height"] is not None:
        h_v = raw_panel["height"]
        if not _is_finite_number(h_v) or float(h_v) <= 0:
            return ("height", "Envelope 'height' must be a positive finite number")

    if "place" in raw_panel and raw_panel["place"] is not None:
        place_v = raw_panel["place"]
        if place_v not in VALID_PANEL_PLACES:
            return ("place", f"Envelope 'place' must be one of {VALID_PANEL_PLACES}")

    if "order" in raw_panel and raw_panel["order"] is not None:
        order_v = raw_panel["order"]
        if isinstance(order_v, bool) or not isinstance(order_v, int):
            return ("order", "Envelope 'order' must be an integer")

    err = _tools_error(raw_panel.get("tools"), "tools" in raw_panel)
    if err is not None:
        return err
    return _views_envelope_error(raw_panel.get("views"), "views" in raw_panel)


class PanelValidator:
    """Non-fatal per-panel validator implementing ``PanelValidatorProtocol``.

    Drops only malformed panels, returning ``(valid_panels, issues)`` and NEVER raising
    an exception that could interrupt an active research run.
    """

    def validate_panels(
        self, panels: Sequence[Mapping[str, Any]]
    ) -> tuple[list[dict[str, Any]], list[PanelValidationIssue]]:
        if not _is_seq(panels):
            return (
                [],
                [
                    PanelValidationIssue(
                        panel_index=0,
                        panel_id=None,
                        panel_type=None,
                        field="panels",
                        reason="panels must be a sequence of panel mappings",
                    )
                ],
            )

        valid_panels: list[dict[str, Any]] = []
        issues: list[PanelValidationIssue] = []
        seen_ids: set[str] = set()

        for idx, raw_panel in enumerate(panels):
            try:
                checked, issue = self._validate_one(idx, raw_panel, seen_ids)
            except Exception as exc:  # Defensive guarantee: UI validation NEVER crashes a run
                pid = (
                    raw_panel.get("id")
                    if isinstance(raw_panel, Mapping) and isinstance(raw_panel.get("id"), str)
                    else None
                )
                ptype = (
                    raw_panel.get("type")
                    if isinstance(raw_panel, Mapping) and isinstance(raw_panel.get("type"), str)
                    else None
                )
                issues.append(
                    PanelValidationIssue(
                        panel_index=idx,
                        panel_id=pid,
                        panel_type=ptype,
                        field="panel",
                        reason=f"Unexpected validation error: {exc}",
                    )
                )
                continue

            if issue is not None:
                issues.append(issue)
            elif checked is not None:
                seen_ids.add(checked["id"])
                valid_panels.append(checked)

        return valid_panels, issues

    def _validate_one(
        self,
        idx: int,
        raw_panel: Any,
        seen_ids: set[str],
    ) -> tuple[dict[str, Any] | None, PanelValidationIssue | None]:
        if not isinstance(raw_panel, Mapping):
            return None, PanelValidationIssue(
                panel_index=idx,
                panel_id=None,
                panel_type=None,
                field="envelope",
                reason=f"Panel must be a mapping, got {type(raw_panel).__name__}",
            )

        pid_hint, ptype_hint = _panel_hints(raw_panel)

        def fail(field: str, reason: str) -> tuple[None, PanelValidationIssue]:
            return None, PanelValidationIssue(
                panel_index=idx,
                panel_id=pid_hint,
                panel_type=ptype_hint,
                field=field,
                reason=reason,
            )

        pid, ptype, err = _header_error(raw_panel, seen_ids)
        if pid is not None:
            pid_hint = pid
        if ptype is not None:
            ptype_hint = ptype
        if err is not None:
            return fail(*err)

        field_err = _optional_field_error(raw_panel)
        if field_err is not None:
            return fail(*field_err)

        try:
            cleaned_panel: dict[str, Any] = _sanitize_json(raw_panel, field_path="panel")
        except ValueError as exc:
            return fail("data", str(exc))

        cleaned_panel["id"] = pid
        cleaned_panel["type"] = ptype
        data: dict[str, Any] = cleaned_panel["data"]

        point_count = _count_panel_points(ptype, data)
        if point_count > MAX_PANEL_POINTS:
            return fail(
                "data",
                f"Panel contains {point_count} data points, exceeding maximum {MAX_PANEL_POINTS}",
            )

        type_err = self._validate_type_shape(ptype, data)
        if type_err is not None:
            return fail(*type_err)

        v_err = self._validate_views(ptype, cleaned_panel.get("views"))
        return (fail(*v_err) if v_err is not None else (cleaned_panel, None))

    def _validate_views(self, ptype: str, views: Any) -> tuple[str, str] | None:
        if not _is_seq(views):
            return None
        for v_idx, view in enumerate(views):
            v_type = str(view.get("type") or ptype).strip()
            v_data = view["data"]
            v_pts = _count_panel_points(v_type, v_data)
            if v_pts > MAX_PANEL_POINTS:
                return (
                    f"views[{v_idx}].data",
                    f"View contains {v_pts} data points, exceeding maximum {MAX_PANEL_POINTS}",
                )
            v_err = self._validate_type_shape(v_type, v_data)
            if v_err is not None:
                err_field, err_reason = v_err
                return (f"views[{v_idx}].{err_field}", err_reason)
        return None

    def _validate_type_shape(self, ptype: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
        check = SHAPE_CHECKS.get(ptype)
        if check is None:
            return None
        return check(data)


__all__ = ["PanelValidator"]
