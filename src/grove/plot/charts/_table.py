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
    sections: dict[int, str]
    numeric_cols: set[int]
    col_float_dec: dict[int, int]
    hi: int | None
    delta_col: int | None
    badges: bool
    max_default_rows: int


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
        # Generous glyph-width estimate (1.08 for CJK) so container-query font sizing never overflows .ctr
        em = sum(
            1.08 if ord(ch) > 0x2E7F else (0.62 if ch.isdigit() else (0.32 if ch in ".,: /" else 0.66))
            for ch in val_text
        ) + sum(0.55 if ord(ch) > 0x2E7F else 0.32 for ch in unit)
        em = max(3.2, em)
        unit_html = f"<small>{esc(unit)}</small>" if unit else ""
        # ``compare`` is a second figure of the same stat (a share, a baseline), not an explanation: it stands
        # under the label at the size of body text (发起人 2026-12-19: no small print)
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
    """The head of each column: right-aligned when numeric, marked when highlighted, with the direction arrow."""
    head_cells: list[str] = []
    for i, col_name in enumerate(cols):
        th_classes: list[str] = []
        if i in numeric_cols:
            th_classes.append("r")
        if i == hi:
            th_classes.append("ours")
        arrow = " ↓" if (i == dir_col and way == "min") else (" ↑" if i == dir_col else "")
        cls_attr = f' class="{" ".join(th_classes)}"' if th_classes else ""
        head_cells.append(f"<th{cls_attr}>{esc(col_name)}{arrow}</th>")
    return head_cells


def _float_decimals(numeric_cols: set[int], rows: list[list[Any]]) -> dict[int, int]:
    """Unified per-column decimal places for float cells (`chart-style.md` §5: 26.0 next to 24.3, 1.0000 next to
    0.9988)."""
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
    """One `<td>`: its alignment and highlight classes, its text, a medal on the first two rows of the highlight."""
    classes: list[str] = []
    if c_idx in drw.numeric_cols:
        classes.append("r")
    if c_idx == drw.hi:
        classes.append("ours")

    if cell_val is None:
        classes.append("dim")
        cls_s = f' class="{" ".join(classes)}"' if classes else ""
        return f"<td{cls_s}>—</td>"

    disp = _format_cell(drw, cell_val, c_idx=c_idx)

    if c_idx == drw.hi and r_idx in (0, 1) and drw.badges:
        badge_cls = "first" if r_idx == 0 else "second"
        cls_s = f' class="{" ".join(classes)}"' if classes else ""
        return f'<td{cls_s}><span class="v {badge_cls}">{esc(disp)}</span></td>'

    if c_idx == drw.delta_col and isinstance(disp, str):
        if disp.startswith("+"):
            classes.append("up")
        elif disp.startswith(("\u2212", "-")):
            classes.append("down")
        else:
            classes.append("even")

    cls_s = f' class="{" ".join(classes)}"' if classes else ""
    return f"<td{cls_s}>{esc(disp)}</td>"


def _row_html(drw: _TableDrawing, row: list[Any], *, r_idx: int) -> list[str]:
    """One row as `<tr>`s: its section heading when a section starts here, then its cells."""
    cols, sections = drw.cols, drw.sections
    hidden_attr = ' data-extra-row="1" hidden' if r_idx >= drw.max_default_rows else ""
    out: list[str] = []
    if r_idx in sections:
        out.append(
            f'<tr class="grp"{hidden_attr}><td colspan="{len(cols)}"><span>{esc(sections[r_idx])}</span></td></tr>'
        )
    td_cells = [_cell_html(drw, cell_val, c_idx=c_idx, r_idx=r_idx) for c_idx, cell_val in enumerate(row)]
    out.append(f"<tr{hidden_attr}>{''.join(td_cells)}</tr>")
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


def render_table(data: Mapping[str, Any], *, max_default_rows: int = 10) -> str:
    cols = [str(c) for c in (data.get("columns") or ())]
    rows = [list(r) for r in (data.get("rows") or ())]
    hi = _opt_col_idx(data.get("highlight"))
    delta_col = _opt_col_idx(data.get("delta"))
    dir_col = _opt_col_idx(data.get("direction_col"))
    way = str(data.get("direction") or ("min" if data.get("lower_is_better") else "max"))

    numeric_cols = _numeric_columns(cols, rows, hi, delta_col)
    head_cells = _header_cells(cols, numeric_cols, hi, dir_col, way)

    sections = {
        int(s["at"]): str(s["label"])
        for s in (data.get("sections") or ())
        if isinstance(s, Mapping) and isinstance(s.get("at"), int)
    }

    drw = _TableDrawing(
        data=data, cols=cols, rows=rows, sections=sections, numeric_cols=numeric_cols,
        col_float_dec=_float_decimals(numeric_cols, rows), hi=hi, delta_col=delta_col,
        badges=bool(data.get("badges", True)), max_default_rows=max_default_rows,
    )
    body_rows = _body_rows(drw)

    toggle_btn = ""
    if len(rows) > max_default_rows:
        toggle_btn = (
            f'<button type="button" class="tbl-more" data-toggle-rows="1"'
            f' data-total="{len(rows)}">看全部（共 {len(rows)} 行）</button>'
        )

    # ``footnote`` explains the table; the page does not draw it (发起人 2026-12-19). Column heads carry it.
    return (
        f'<div class="twrap"><table class="gt"><thead><tr>{"".join(head_cells)}</tr></thead>'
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
