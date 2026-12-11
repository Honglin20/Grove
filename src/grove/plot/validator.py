"""Non-fatal per-panel contract validator implementing ``docs/web/panel-contract.md`` §2 & §7."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from grove.runtime._contracts import PanelValidationIssue
from grove.spec import (
    MAX_PANEL_POINTS,
    PANEL_ENVELOPE_KEYS,
    VALID_AXIS_DIRECTIONS,
    VALID_NODE_STATES,
    VALID_STEP_EDGE_KINDS,
    PanelType,
)


def _is_finite_number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(float(value))


def _is_seq(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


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


def _count_panel_points(ptype: str, data: Mapping[str, Any]) -> int:
    """Count total plotted items/points/rows across a panel (`panel-contract.md` §3 & §7)."""
    if ptype == PanelType.PROGRESS:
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
    if ptype == PanelType.SCATTER:
        pts = data.get("points")
        return len(pts) if _is_seq(pts) else 0
    if ptype in (PanelType.BARS, PanelType.TABLE, PanelType.STEMS, PanelType.DEVIATION, PanelType.SLOPE):
        rows = data.get("rows")
        return len(rows) if _is_seq(rows) else 0
    if ptype == PanelType.STATS:
        items = data.get("items")
        return len(items) if _is_seq(items) else 0
    if ptype == PanelType.LINEAGE:
        nodes = data.get("nodes")
        return len(nodes) if _is_seq(nodes) else 0
    if ptype == PanelType.STEPS:
        steps = data.get("steps")
        return len(steps) if _is_seq(steps) else 0
    if ptype == PanelType.GROUPED:
        groups = data.get("groups")
        if not _is_seq(groups):
            return 0
        return sum(len(g["values"]) for g in groups if isinstance(g, Mapping) and _is_seq(g.get("values")))
    if ptype == PanelType.TRADEOFF:
        total = 0
        for key in ("bars", "line"):
            sub = data.get(key)
            if isinstance(sub, Mapping) and _is_seq(sub.get("values")):
                total += len(sub["values"])
        return total
    # Unknown types: check common array keys
    for key in ("points", "rows", "items", "nodes", "steps"):
        arr = data.get(key)
        if _is_seq(arr):
            return len(arr)
    return 0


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
                pid = raw_panel.get("id") if isinstance(raw_panel, Mapping) and isinstance(raw_panel.get("id"), str) else None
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

        raw_id = raw_panel.get("id")
        pid_hint = raw_id if isinstance(raw_id, str) and raw_id.strip() else None
        raw_type = raw_panel.get("type")
        ptype_hint = raw_type if isinstance(raw_type, str) and raw_type.strip() else None

        def fail(field: str, reason: str) -> tuple[None, PanelValidationIssue]:
            return None, PanelValidationIssue(
                panel_index=idx,
                panel_id=pid_hint,
                panel_type=ptype_hint,
                field=field,
                reason=reason,
            )

        # 1. Envelope whitelist check
        unknown_keys = sorted(set(raw_panel.keys()) - PANEL_ENVELOPE_KEYS)
        if unknown_keys:
            return fail(f"envelope.{unknown_keys[0]}", f"Unknown envelope keys not in whitelist: {unknown_keys}")

        for req_key in ("id", "type", "data"):
            if req_key not in raw_panel:
                return fail(req_key, f"Missing required envelope key {req_key!r}")

        if not isinstance(raw_id, str) or not raw_id.strip():
            return fail("id", "Panel 'id' must be a non-empty string")
        pid = raw_id.strip()
        pid_hint = pid
        if pid in seen_ids:
            return fail("id", f"Duplicate panel id {pid!r} in publish batch")

        if not isinstance(raw_type, str) or not raw_type.strip():
            return fail("type", "Panel 'type' must be a non-empty string")
        ptype = raw_type.strip()
        ptype_hint = ptype

        raw_data = raw_panel.get("data")
        if not isinstance(raw_data, Mapping):
            return fail("data", "Panel 'data' must be a JSON object mapping")

        # Optional envelope fields
        for str_key in ("title", "overline", "caption"):
            if str_key in raw_panel and raw_panel[str_key] is not None and not isinstance(raw_panel[str_key], str):
                return fail(str_key, f"Envelope {str_key!r} must be a string when provided")

        if "span" in raw_panel and raw_panel["span"] is not None:
            span_v = raw_panel["span"]
            if isinstance(span_v, bool) or not isinstance(span_v, int) or span_v not in (1, 2):
                return fail("span", "Envelope 'span' must be integer 1 or 2")

        if "height" in raw_panel and raw_panel["height"] is not None:
            h_v = raw_panel["height"]
            if not _is_finite_number(h_v) or float(h_v) <= 0:
                return fail("height", "Envelope 'height' must be a positive finite number")

        if "tools" in raw_panel and raw_panel["tools"] is not None:
            tools_v = raw_panel["tools"]
            if not _is_seq(tools_v):
                return fail("tools", "Envelope 'tools' must be a sequence of control mappings")
            for t_idx, tool in enumerate(tools_v):
                if not isinstance(tool, Mapping):
                    return fail(f"tools[{t_idx}]", "Each tool declaration must be a mapping")
                if tool.get("kind") not in ("segment", "select"):
                    return fail(f"tools[{t_idx}].kind", "Tool 'kind' must be 'segment' or 'select'")
                opts = tool.get("options")
                if not _is_seq(opts) or len(opts) == 0 or not all(isinstance(o, str) for o in opts):
                    return fail(f"tools[{t_idx}].options", "Tool 'options' must be a non-empty list of strings")

        # 2. JSON serializability & finite float check across the entire panel
        try:
            cleaned_panel: dict[str, Any] = _sanitize_json(raw_panel, field_path="panel")
        except ValueError as exc:
            return fail("data", str(exc))

        cleaned_panel["id"] = pid
        cleaned_panel["type"] = ptype
        data: dict[str, Any] = cleaned_panel["data"]

        # 3. Total data points cap (<= 2000)
        point_count = _count_panel_points(ptype, data)
        if point_count > MAX_PANEL_POINTS:
            return fail(
                "data",
                f"Panel contains {point_count} data points, exceeding maximum {MAX_PANEL_POINTS}",
            )

        # 4. Per-type minimal shape validation (panel-contract.md §7)
        type_err = self._validate_type_shape(ptype, data)
        if type_err is not None:
            err_field, err_reason = type_err
            return fail(err_field, err_reason)

        return cleaned_panel, None

    def _validate_type_shape(self, ptype: str, data: Mapping[str, Any]) -> tuple[str, str] | None:
        if ptype == PanelType.PROGRESS:
            return self._check_progress(data)
        if ptype == PanelType.SCATTER:
            return self._check_scatter(data)
        if ptype == PanelType.BARS:
            return self._check_bars(data)
        if ptype == PanelType.STATS:
            return self._check_stats(data)
        if ptype == PanelType.TABLE:
            return self._check_table(data)
        if ptype == PanelType.MARKDOWN:
            return self._check_markdown(data)
        if ptype == PanelType.STEMS:
            return self._check_stems(data)
        if ptype == PanelType.LINEAGE:
            return self._check_lineage(data)
        if ptype == PanelType.STEPS:
            return self._check_steps(data)
        # grouped, tradeoff, deviation, slope, and unknown types validate envelope only (§7)
        return None

    @staticmethod
    def _check_progress(data: Mapping[str, Any]) -> tuple[str, str] | None:
        x = data.get("x")
        if x is None or not isinstance(x, (str, Mapping)):
            return ("data.x", "progress requires axis configuration 'x' (mapping or string)")
        y = data.get("y")
        if not isinstance(y, Mapping):
            return ("data.y", "progress requires axis configuration mapping 'y' with 'direction'")
        if y.get("direction") not in VALID_AXIS_DIRECTIONS:
            return ("data.y.direction", f"y.direction must be one of {VALID_AXIS_DIRECTIONS}")
        if y.get("tail") is not None:
            tail = y["tail"]
            if (
                not _is_seq(tail)
                or len(tail) != 2
                or not _is_finite_number(tail[0])
                or not _is_finite_number(tail[1])
                or float(tail[1]) <= float(tail[0])
            ):
                return ("data.y.tail", "y.tail must be [cut_value, upper_bound] with upper_bound > cut_value")

        series = data.get("series")
        if not _is_seq(series) or len(series) == 0:
            return ("data.series", "progress requires at least one series")
        for idx, s in enumerate(series):
            if not isinstance(s, Mapping):
                return (f"data.series[{idx}]", "Each series must be a mapping")
            pts = s.get("points")
            if not _is_seq(pts):
                return (f"data.series[{idx}].points", "Each series must provide a 'points' array")
            for p_idx, pt in enumerate(pts):
                if not _is_seq(pt) or len(pt) != 2 or not _is_finite_number(pt[0]) or not _is_finite_number(pt[1]):
                    return (
                        f"data.series[{idx}].points[{p_idx}]",
                        "Each series point must be [x, y] with finite numbers",
                    )
            if s.get("draw") is not None and s["draw"] not in ("step", "line"):
                return (f"data.series[{idx}].draw", "series.draw must be 'step' or 'line'")

        attempts = data.get("attempts")
        if attempts is not None:
            if not _is_seq(attempts):
                return ("data.attempts", "attempts must be an array of [x, y | null] pairs")
            for a_idx, att in enumerate(attempts):
                if not _is_seq(att) or len(att) < 2 or not _is_finite_number(att[0]):
                    return (f"data.attempts[{a_idx}]", "Each attempt must start with [x, y | null]")
                if att[1] is not None and not _is_finite_number(att[1]):
                    return (f"data.attempts[{a_idx}]", "Attempt y value must be a finite number or null")

        refs = data.get("refs")
        if refs is not None:
            if not _is_seq(refs):
                return ("data.refs", "refs must be an array of {value, label} mappings")
            for r_idx, ref in enumerate(refs):
                if not isinstance(ref, Mapping) or not _is_finite_number(ref.get("value")):
                    return (f"data.refs[{r_idx}]", "Each ref requires finite numeric 'value'")

        bands = data.get("bands")
        if bands is not None:
            if not _is_seq(bands):
                return ("data.bands", "bands must be an array of {from, to} mappings")
            for b_idx, b in enumerate(bands):
                if not isinstance(b, Mapping) or not _is_finite_number(b.get("from")) or not _is_finite_number(b.get("to")):
                    return (f"data.bands[{b_idx}]", "Each band requires finite numeric 'from' and 'to'")

        marks = data.get("marks")
        if marks is not None:
            if not _is_seq(marks):
                return ("data.marks", "marks must be an array of {x, y, label} mappings")
            for m_idx, mk in enumerate(marks):
                if not isinstance(mk, Mapping) or not _is_finite_number(mk.get("x")) or not _is_finite_number(mk.get("y")):
                    return (f"data.marks[{m_idx}]", "Each mark requires finite numeric 'x' and 'y'")

        stalls = data.get("stalls")
        if stalls is not None:
            if not _is_seq(stalls):
                return ("data.stalls", "stalls must be an array of {from, to, at} mappings")
            for s_idx, st in enumerate(stalls):
                if (
                    not isinstance(st, Mapping)
                    or not _is_finite_number(st.get("from"))
                    or not _is_finite_number(st.get("to"))
                    or not _is_finite_number(st.get("at"))
                ):
                    return (f"data.stalls[{s_idx}]", "Each stall requires finite numeric 'from', 'to', and 'at'")
        return None

    @staticmethod
    def _check_scatter(data: Mapping[str, Any]) -> tuple[str, str] | None:
        for axis_name in ("x", "y"):
            ax = data.get(axis_name)
            if not isinstance(ax, Mapping) or ax.get("direction") not in VALID_AXIS_DIRECTIONS:
                return (
                    f"data.{axis_name}.direction",
                    f"scatter requires {axis_name}.direction in {VALID_AXIS_DIRECTIONS}",
                )
        points = data.get("points")
        if not _is_seq(points) or len(points) == 0:
            return ("data.points", "scatter requires a non-empty 'points' array")
        for idx, pt in enumerate(points):
            if not isinstance(pt, Mapping):
                return (f"data.points[{idx}]", "Each scatter point must be a mapping")
            if not _is_finite_number(pt.get("x")) or not _is_finite_number(pt.get("y")):
                return (f"data.points[{idx}]", "Each scatter point requires finite numeric 'x' and 'y'")

        baseline = data.get("baseline")
        if baseline is not None:
            if (
                not isinstance(baseline, Mapping)
                or not _is_finite_number(baseline.get("x"))
                or not _is_finite_number(baseline.get("y"))
            ):
                return ("data.baseline", "scatter baseline requires finite numeric 'x' and 'y'")

        constraint = data.get("constraint")
        if constraint is not None:
            if not isinstance(constraint, Mapping) or not _is_finite_number(constraint.get("value")):
                return ("data.constraint", "scatter constraint requires finite numeric 'value'")
        return None

    @staticmethod
    def _check_bars(data: Mapping[str, Any]) -> tuple[str, str] | None:
        direction = data.get("direction")
        if direction is None and isinstance(data.get("x"), Mapping):
            direction = data["x"].get("direction")
        if direction is None and isinstance(data.get("y"), Mapping):
            direction = data["y"].get("direction")
        if direction not in VALID_AXIS_DIRECTIONS:
            return ("data.direction", f"bars requires direction in {VALID_AXIS_DIRECTIONS}")

        rows = data.get("rows")
        if not _is_seq(rows) or len(rows) == 0:
            return ("data.rows", "bars requires a non-empty 'rows' array")
        for idx, row in enumerate(rows):
            if not isinstance(row, Mapping):
                return (f"data.rows[{idx}]", "Each bars row must be a mapping")
            if not isinstance(row.get("label"), str) or not _is_finite_number(row.get("value")):
                return (f"data.rows[{idx}]", "Each bars row requires string 'label' and finite numeric 'value'")
        return None

    @staticmethod
    def _check_stats(data: Mapping[str, Any]) -> tuple[str, str] | None:
        items = data.get("items")
        if not _is_seq(items) or len(items) == 0:
            return ("data.items", "stats requires a non-empty 'items' array")
        seen_item_ids: set[str] = set()
        for idx, item in enumerate(items):
            if not isinstance(item, Mapping):
                return (f"data.items[{idx}]", "Each stats item must be a mapping")
            iid = item.get("id")
            if not isinstance(iid, str) or not iid.strip():
                return (f"data.items[{idx}].id", "Each stats item requires a non-empty string 'id'")
            if iid in seen_item_ids:
                return (f"data.items[{idx}].id", f"Duplicate stats item id {iid!r}")
            seen_item_ids.add(iid)
            val = item.get("value")
            if isinstance(val, bool) or not (isinstance(val, str) or _is_finite_number(val)):
                return (f"data.items[{idx}].value", "stats item 'value' must be a string or finite number")
            if "pin" in item and item["pin"] is not None and not isinstance(item["pin"], bool):
                return (f"data.items[{idx}].pin", "stats item 'pin' must be a boolean")
        return None

    @staticmethod
    def _check_table(data: Mapping[str, Any]) -> tuple[str, str] | None:
        cols = data.get("columns")
        if not _is_seq(cols) or len(cols) == 0 or not all(isinstance(c, str) for c in cols):
            return ("data.columns", "table requires 'columns' as a non-empty array of strings")
        rows = data.get("rows")
        if not _is_seq(rows):
            return ("data.rows", "table requires 'rows' as an array of row arrays")
        col_count = len(cols)
        for r_idx, row in enumerate(rows):
            if not _is_seq(row):
                return (f"data.rows[{r_idx}]", "Each table row must be an array of scalar cells")
            if len(row) != col_count:
                return (
                    f"data.rows[{r_idx}]",
                    f"Row {r_idx} has {len(row)} cells, expected {col_count} matching columns",
                )
            for c_idx, cell in enumerate(row):
                if cell is not None and not isinstance(cell, (bool, int, float, str)):
                    return (
                        f"data.rows[{r_idx}][{c_idx}]",
                        "Table cells must be scalars (null, bool, number, or string); objects are forbidden",
                    )
        sections = data.get("sections")
        if sections is not None:
            if not _is_seq(sections):
                return ("data.sections", "table 'sections' must be an array of {at, label} mappings")
            for s_idx, sec in enumerate(sections):
                if (
                    not isinstance(sec, Mapping)
                    or isinstance(sec.get("at"), bool)
                    or not isinstance(sec.get("at"), int)
                    or sec["at"] < 0
                    or not isinstance(sec.get("label"), str)
                ):
                    return (f"data.sections[{s_idx}]", "Each section requires non-negative integer 'at' and string 'label'")
        return None

    @staticmethod
    def _check_markdown(data: Mapping[str, Any]) -> tuple[str, str] | None:
        if not isinstance(data.get("text"), str):
            return ("data.text", "markdown requires string 'text'")
        return None

    @staticmethod
    def _check_stems(data: Mapping[str, Any]) -> tuple[str, str] | None:
        rows = data.get("rows")
        if not _is_seq(rows):
            return ("data.rows", "stems requires 'rows' array")
        for idx, row in enumerate(rows):
            if not isinstance(row, Mapping):
                return (f"data.rows[{idx}]", "Each stems row must be a mapping")
            if not _is_finite_number(row.get("to")):
                return (f"data.rows[{idx}].to", "Each stems row requires finite numeric 'to'")
            if row.get("from") is not None and not _is_finite_number(row.get("from")):
                return (f"data.rows[{idx}].from", "stems row 'from' must be a finite number or null")
        return None

    @staticmethod
    def _check_lineage(data: Mapping[str, Any]) -> tuple[str, str] | None:
        nodes = data.get("nodes")
        if not _is_seq(nodes):
            return ("data.nodes", "lineage requires 'nodes' array")
        seen_node_ids: set[str] = set()
        for idx, node in enumerate(nodes):
            if not isinstance(node, Mapping):
                return (f"data.nodes[{idx}]", "Each lineage node must be a mapping")
            nid = node.get("id")
            if not isinstance(nid, str) or not nid.strip():
                return (f"data.nodes[{idx}].id", "Each lineage node requires a non-empty string 'id'")
            if nid in seen_node_ids:
                return (f"data.nodes[{idx}].id", f"Duplicate lineage node id {nid!r}")
            seen_node_ids.add(nid)

            state = node.get("state")
            if state not in VALID_NODE_STATES:
                return (
                    f"data.nodes[{idx}].state",
                    f"lineage node state must be one of {VALID_NODE_STATES}, got {state!r}",
                )

            quality = node.get("quality")
            if quality is not None:
                if not _is_finite_number(quality) or not (0.0 <= float(quality) <= 1.0):
                    return (
                        f"data.nodes[{idx}].quality",
                        f"lineage node quality must be null or within [0, 1], got {quality!r}",
                    )
        return None

    @staticmethod
    def _check_steps(data: Mapping[str, Any]) -> tuple[str, str] | None:
        steps = data.get("steps")
        if not _is_seq(steps) or len(steps) == 0:
            return ("data.steps", "steps requires a non-empty 'steps' array")

        step_ids: list[str] = []
        seen_ids: set[str] = set()
        for idx, st in enumerate(steps):
            if not isinstance(st, Mapping):
                return (f"data.steps[{idx}]", "Each step entry must be a mapping")
            sid = st.get("id")
            if not isinstance(sid, str) or not sid.strip():
                return (f"data.steps[{idx}].id", "Each step requires a non-empty string 'id'")
            if sid in seen_ids:
                return (f"data.steps[{idx}].id", f"Duplicate step id {sid!r}")
            seen_ids.add(sid)
            step_ids.append(sid)

            status = st.get("status")
            if status not in VALID_NODE_STATES:
                return (
                    f"data.steps[{idx}].status",
                    f"step status must be one of {VALID_NODE_STATES}, got {status!r}",
                )
            if "title" in st and st["title"] is not None and not isinstance(st["title"], str):
                return (f"data.steps[{idx}].title", "step 'title' must be a string")

        # Validate exit targets against all step_ids
        for idx, st in enumerate(steps):
            nxt = st.get("next")
            if nxt is None:
                continue
            if isinstance(nxt, str):
                if nxt not in seen_ids:
                    return (f"data.steps[{idx}].next", f"step next target {nxt!r} does not exist in steps")
            elif _is_seq(nxt):
                for e_idx, edge in enumerate(nxt):
                    if not isinstance(edge, Mapping):
                        return (f"data.steps[{idx}].next[{e_idx}]", "Each step exit edge must be a mapping")
                    target = edge.get("to")
                    kind = edge.get("kind")
                    if not isinstance(target, str) or target not in seen_ids:
                        return (
                            f"data.steps[{idx}].next[{e_idx}].to",
                            f"step exit target {target!r} does not exist in steps",
                        )
                    if kind not in VALID_STEP_EDGE_KINDS:
                        return (
                            f"data.steps[{idx}].next[{e_idx}].kind",
                            f"step exit kind must be one of {VALID_STEP_EDGE_KINDS}, got {kind!r}",
                        )
            else:
                return (f"data.steps[{idx}].next", "step 'next' must be a step id string or list of exit mappings")

        return None


__all__ = ["PanelValidator"]
