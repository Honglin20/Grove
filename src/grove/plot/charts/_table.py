"""The panels that are not a drawing: the counters at the top of a run and a table of rows."""


from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from grove.plot.charts._numbers import fmt_axis_number, fmt_sig
from grove.plot.charts._svg import esc
from grove.spec import PanelType


@dataclass(frozen=True)
class _TableDrawing:
    """What every helper of the table hands on: the panel's data and rows, the columns' reading, and the
    envelope settings the cells answer to."""

    data: Mapping[str, Any]
    cols: list[str]
    rows: list[list[Any]]
    row_nodes: list[str | None]
    sections: dict[int, str]
    numeric_cols: set[int]
    col_float_dec: dict[int, int]
    shade_ranges: dict[int, tuple[float, float]]
    hi: int | None
    delta_col: int | None
    badges: bool
    max_default_rows: int
    rank_by_row: dict[int, str]


def extract_pinned_stats(panels: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Extract all ``pin: true`` items from ``stats`` panels (`panel-contract.md` §6)."""
    pinned: list[dict[str, Any]] = []
    for p in panels:
        if not isinstance(p, Mapping) or p.get("type") != PanelType.STATS:
            continue
        data = p.get("data")
        if not isinstance(data, Mapping):
            continue
        pinned.extend(
            dict(item) for item in (data.get("items") or ()) if isinstance(item, Mapping) and item.get("pin") is True
        )
    return pinned


def render_stats(data: Mapping[str, Any], *, span: int = 1, panel_id: str = "") -> str:
    items = [dict(it) for it in (data.get("items") or ())]
    if not items:
        return ""
    cards: list[str] = []
    for item in items:
        prefix = str(item.get("prefix") or "")
        val_raw = item.get("value", "")
        val_text = f"{prefix}{val_raw}"
        unit = str(item.get("unit") or "")
        caption = str(item.get("caption") or "")
        compare = str(item.get("compare") or "")
        em = sum(
            1.08 if ord(ch) > 0x2E7F else (0.62 if ch.isdigit() else (0.32 if ch in ".,: /" else 0.66))
            for ch in val_text
        ) + sum(0.55 if ord(ch) > 0x2E7F else 0.32 for ch in unit)
        em = max(3.2, em)
        unit_html = f"<small>{esc(unit)}</small>" if unit else ""
        cmp_html = f'<span class="ctr-c">{esc(compare)}</span>' if compare else ""
        cards.append(
            f'<div class="ctr" data-stat-id="{esc(item.get("id", ""))}">'
            f'<div class="ctr-v" style="--em:{em:.2f}">{esc(val_text)}{unit_html}</div>'
            f'<div class="ctr-l">{esc(caption)}</div>{cmp_html}</div>'
        )
    pid_attr = f' data-panel-id="{esc(panel_id)}" data-panel-type="stats"' if panel_id else ""
    return (
        f'<div class="counters"{pid_attr} style="--n:{min(4, max(1, len(cards)))};grid-column:span {span}">'
        f'{"".join(cards)}</div>'
    )


_NUMERIC_STR_RE = re.compile(r"^[+\-\u2212]?[0-9]+(?:\.[0-9]+)?(?:%|[a-zA-Z]{0,3})?$")
_NUM_EXTRACT_RE = re.compile(r"^([+\-\u2212]?[0-9]+(?:\.[0-9]+)?)")


def _extract_numeric(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return f if math.isfinite(f) else None
    if isinstance(val, str):
        s = val.strip()
        if not s or not _NUMERIC_STR_RE.match(s):
            return None
        m = _NUM_EXTRACT_RE.match(s)
        if m:
            try:
                f = float(m.group(1).replace("\u2212", "-"))
                return f if math.isfinite(f) else None
            except ValueError:
                return None
    return None


def _looks_numeric_cell(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, bool):
        return False
    if isinstance(val, (int, float)):
        return True
    if isinstance(val, str):
        s = val.strip()
        return bool(s) and bool(_NUMERIC_STR_RE.match(s))
    return False


def _opt_col_idx(val: Any) -> int | None:
    return int(val) if (not isinstance(val, bool) and isinstance(val, int) and val >= 0) else None


def _numeric_columns(cols: list[str], rows: list[list[Any]], hi: int | None, delta_col: int | None) -> set[int]:
    """The columns that read as numbers, right-aligned: all-numeric cells, or the highlight and delta columns."""
    numeric_cols: set[int] = set()
    for c_idx in range(len(cols)):
        if c_idx == 0:
            continue
        non_null = [r[c_idx] for r in rows if c_idx < len(r) and r[c_idx] is not None]
        if (non_null and all(_looks_numeric_cell(v) for v in non_null)) or c_idx in (hi, delta_col):
            numeric_cols.add(c_idx)
    return numeric_cols


def _header_cells(cols: list[str], numeric_cols: set[int], hi: int | None, dir_col: int | None, way: str) -> list[str]:
    """The head of each column: right-aligned when numeric, marked when highlighted, sortable."""
    head_cells: list[str] = []
    for i, col_name in enumerate(cols):
        th_classes: list[str] = []
        if i in numeric_cols:
            th_classes.append("r")
        if i == hi:
            th_classes.append("ours")
        arrow = " ↓" if (i == dir_col and way == "min") else (" ↑" if i == dir_col else "")
        cls_attr = f' class="{" ".join(th_classes)}"' if th_classes else ""
        head_cells.append(f'<th data-sort-col="{i}"{cls_attr}>{esc(col_name)}{arrow}</th>')
    return head_cells


def _float_decimals(numeric_cols: set[int], rows: list[list[Any]]) -> dict[int, int]:
    """Unified per-column decimal places for float cells."""
    col_float_dec: dict[int, int] = {}
    for c_idx in numeric_cols:
        decs: list[int] = []
        for r in rows:
            if c_idx < len(r) and isinstance(r[c_idx], float) and math.isfinite(r[c_idx]):
                txt = fmt_sig(r[c_idx], 5)
                decs.append(len(txt.split(".", 1)[1]) if "." in txt else 0)
        if decs:
            col_float_dec[c_idx] = min(6, max(*decs, 1))
    return col_float_dec


def _shade_ranges(raw_shade: Any, col_count: int, rows: list[list[Any]]) -> dict[int, tuple[float, float]]:
    if not isinstance(raw_shade, Sequence) or isinstance(raw_shade, (str, bytes)):
        return {}
    ranges: dict[int, tuple[float, float]] = {}
    for c_raw in raw_shade:
        c_idx = _opt_col_idx(c_raw)
        if c_idx is None or c_idx >= col_count:
            continue
        vals = [num for r in rows if c_idx < len(r) and (num := _extract_numeric(r[c_idx])) is not None]
        if vals:
            ranges[c_idx] = (min(vals), max(vals))
    return ranges


def _format_cell(drw: _TableDrawing, cell_val: Any, *, c_idx: int) -> str:
    """One cell as text: unified decimals in a numeric column, true minus for integers and signed numerals."""
    if isinstance(cell_val, float) and c_idx in drw.col_float_dec and math.isfinite(cell_val):
        return fmt_axis_number(cell_val, drw.col_float_dec[c_idx])
    if isinstance(cell_val, float):
        return fmt_sig(cell_val, 5)
    if isinstance(cell_val, int) and not isinstance(cell_val, bool):
        return str(cell_val).replace("-", "\u2212")
    disp = str(cell_val)
    if c_idx in drw.numeric_cols and disp.startswith("-"):
        return "\u2212" + disp[1:]
    return disp


def _cell_html(drw: _TableDrawing, cell_val: Any, *, c_idx: int, r_idx: int) -> str:
    """One ``<td>``: alignment, highlight, optional ``data-num``, and optional ``shade_cols`` background."""
    classes: list[str] = []
    if c_idx in drw.numeric_cols:
        classes.append("r")
    if c_idx == drw.hi:
        classes.append("ours")

    if cell_val is None:
        classes.append("dim")
        cls_s = f' class="{" ".join(classes)}"' if classes else ""
        return f"<td{cls_s}>—</td>"

    num = _extract_numeric(cell_val)
    num_attr = f' data-num="{num:g}"' if num is not None else ""
    style_attr = ""
    if num is not None and c_idx in drw.shade_ranges:
        lo, hi = drw.shade_ranges[c_idx]
        norm = 0.5 if hi <= lo else (num - lo) / (hi - lo)
        pct = round(5 + 22 * max(0.0, min(1.0, norm)))
        style_attr = f' style="background:color-mix(in srgb,var(--accent) {pct}%,transparent)"'

    disp = _format_cell(drw, cell_val, c_idx=c_idx)

    badge_cls = drw.rank_by_row.get(r_idx) if (c_idx == drw.hi and drw.badges) else None
    if badge_cls is not None:
        cls_s = f' class="{" ".join(classes)}"' if classes else ""
        return f'<td{cls_s}{num_attr}{style_attr}><span class="v {badge_cls}">{esc(disp)}</span></td>'

    if c_idx == drw.delta_col and isinstance(disp, str):
        if disp.startswith("+"):
            classes.append("up")
        elif disp.startswith(("\u2212", "-")):
            classes.append("down")
        else:
            classes.append("even")

    cls_s = f' class="{" ".join(classes)}"' if classes else ""
    return f"<td{cls_s}{num_attr}{style_attr}>{esc(disp)}</td>"


def _row_html(drw: _TableDrawing, row: list[Any], *, r_idx: int) -> list[str]:
    """One row as ``<tr>``s: its section heading when a section starts here, then its cells."""
    cols, sections = drw.cols, drw.sections
    hidden_attr = ' data-extra-row="1" hidden' if r_idx >= drw.max_default_rows else ""
    out: list[str] = []
    if r_idx in sections:
        out.append(
            f'<tr class="grp"{hidden_attr}><td colspan="{len(cols)}"><span>{esc(sections[r_idx])}</span></td></tr>'
        )
    nid = drw.row_nodes[r_idx] if r_idx < len(drw.row_nodes) else None
    node_attr = f' class="clickable" data-inspect-node="{esc(nid)}" tabindex="0"' if nid else ""
    td_cells = [_cell_html(drw, cell_val, c_idx=c_idx, r_idx=r_idx) for c_idx, cell_val in enumerate(row)]
    out.append(f"<tr{node_attr}{hidden_attr}>{''.join(td_cells)}</tr>")
    return out


def _body_rows(drw: _TableDrawing) -> list[str]:
    """The body of the table: a `no records` row when empty, else every row (and section heading) in order."""
    body_rows: list[str] = []
    if not drw.rows:
        body_rows.append(
            f'<tr><td colspan="{max(1, len(drw.cols))}" class="empty" style="padding:18px 10px">暂无记录</td></tr>'
        )
    for r_idx, row in enumerate(drw.rows):
        body_rows.extend(_row_html(drw, row, r_idx=r_idx))
    return body_rows


def _compute_rank_by_row(
    rows: list[list[Any]],
    hi: int | None,
    *,
    dir_col: int | None,
    way: str,
    has_direction: bool,
    badges: bool,
) -> dict[int, str]:
    if not badges or hi is None:
        return {}
    if has_direction and dir_col == hi:
        scored: list[tuple[float, int]] = []
        for idx, row in enumerate(rows):
            if hi < len(row) and (num := _extract_numeric(row[hi])) is not None:
                scored.append((num if way == "min" else -num, idx))
        scored.sort(key=lambda item: (item[0], item[1]))
        ranks: dict[int, str] = {}
        if len(scored) >= 1:
            ranks[scored[0][1]] = "first"
        if len(scored) >= 2:
            ranks[scored[1][1]] = "second"
        return ranks
    ranks = {}
    for idx in (0, 1):
        if idx < len(rows) and hi < len(rows[idx]) and rows[idx][hi] is not None:
            ranks[idx] = "first" if idx == 0 else "second"
    return ranks


def render_table(data: Mapping[str, Any], *, max_default_rows: int = 10) -> str:
    cols = [str(c) for c in (data.get("columns") or ())]
    rows = [list(r) for r in (data.get("rows") or ())]
    raw_row_nodes = data.get("row_nodes")
    row_nodes = [
        (n.strip() or None) if isinstance(n, str) else None
        for n in (raw_row_nodes if isinstance(raw_row_nodes, Sequence) and not isinstance(raw_row_nodes, str) else ())
    ]
    hi = _opt_col_idx(data.get("highlight"))
    delta_col = _opt_col_idx(data.get("delta"))
    dir_col = _opt_col_idx(data.get("direction_col"))
    has_direction = data.get("direction") in ("min", "max") or "lower_is_better" in data
    way = str(data.get("direction") or ("min" if data.get("lower_is_better") else "max"))

    numeric_cols = _numeric_columns(cols, rows, hi, delta_col)
    head_cells = _header_cells(cols, numeric_cols, hi, dir_col, way)

    sections = {
        int(s["at"]): str(s["label"])
        for s in (data.get("sections") or ())
        if isinstance(s, Mapping) and isinstance(s.get("at"), int)
    }

    badges = bool(data.get("badges", True))
    drw = _TableDrawing(
        data=data,
        cols=cols,
        rows=rows,
        row_nodes=row_nodes,
        sections=sections,
        numeric_cols=numeric_cols,
        col_float_dec=_float_decimals(numeric_cols, rows),
        shade_ranges=_shade_ranges(data.get("shade_cols"), len(cols), rows),
        hi=hi,
        delta_col=delta_col,
        badges=badges,
        max_default_rows=max_default_rows,
        rank_by_row=_compute_rank_by_row(
            rows, hi, dir_col=dir_col, way=way, has_direction=has_direction, badges=badges
        ),
    )
    body_rows = _body_rows(drw)

    toggle_btn = ""
    if len(rows) > max_default_rows:
        toggle_btn = (
            f'<button type="button" class="tbl-more" data-toggle-rows="1"'
            f' data-total="{len(rows)}">看全部（共 {len(rows)} 行）</button>'
        )

    return (
        f'<div class="twrap"><table class="gt" data-interactive-table="1">'
        f'<thead><tr>{"".join(head_cells)}</tr></thead>'
        f'<tbody>{"".join(body_rows)}</tbody></table>{toggle_btn}</div>'
    )


__all__ = [
    "_NUMERIC_STR_RE",
    "_looks_numeric_cell",
    "_opt_col_idx",
    "extract_pinned_stats",
    "render_stats",
    "render_table",
]
