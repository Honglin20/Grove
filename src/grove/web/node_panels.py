"""Safe loading, validation, baseline enrichment, and rendering of node-scoped panel files."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from grove.plot import PanelValidator, render_panel
from grove.spec import MAX_PANEL_POINTS
from grove.web.baseline import enrich_panels_with_baseline
from grove.web.trend import finite

_SAFE_NODE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def safe_node_panel_file(run_dir: Path, node_id: str) -> Path | None:
    """Return the validated path ``<run_dir>/views/nodes/<node_id>.json`` or ``None`` if unsafe."""
    if not isinstance(node_id, str) or not node_id:
        return None
    if "\x00" in node_id or "/" in node_id or "\\" in node_id or ".." in node_id:
        return None
    if _SAFE_NODE_ID_RE.fullmatch(node_id) is None:
        return None

    base = Path(run_dir)
    views_dir = base / "views"
    nodes_dir = views_dir / "nodes"
    target = nodes_dir / f"{node_id}.json"
    if views_dir.is_symlink() or nodes_dir.is_symlink() or target.is_symlink():
        return None

    resolved_base = base.resolve()
    resolved_nodes = nodes_dir.resolve()
    resolved_target = target.resolve()
    if not resolved_nodes.is_relative_to(resolved_base):
        return None
    if not resolved_target.is_relative_to(resolved_nodes):
        return None
    return target


def node_trial_file(run_dir: Path, node_id: str) -> Path | None:
    """Optional per-node readings, written atomically while a task is still running."""
    if not _SAFE_NODE_ID_RE.fullmatch(node_id) or ".." in node_id:
        return None
    work = run_dir / "work"
    directory = work / "trials"
    path = directory / f"{node_id}.json"
    if work.is_symlink() or directory.is_symlink() or path.is_symlink():
        return None
    return path if path.resolve().is_relative_to(run_dir.resolve()) else None


def _trial_rows(path: Path | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not path or not path.is_file():
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}, []
    if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
        return {}, []
    if data.get("direction") not in ("min", "max"):
        return {}, []
    rows = [row for row in data["rows"] if isinstance(row, dict)]
    return data, rows


def trial_summary(path: Path | None) -> dict[str, Any] | None:
    """Keep trial readings separate from official metrics, ranking and selection."""
    data, rows = _trial_rows(path)
    if not rows:
        return None
    last = rows[-1]
    return {
        "count": len(rows),
        "train_count": sum(row.get("split") == "train" for row in rows),
        "valid_count": sum(row.get("split") != "train" for row in rows),
        "latest_split": str(last.get("split") or data.get("split") or "valid")[:20],
        "measured": sum(finite(row.get("score")) is not None for row in rows),
        "label": " · ".join(str(data.get(k) or "")[:60] for k in ("split", "metric")),
        "unit": str(data.get("unit") or "")[:20],
        "best": finite(data.get("best")),
        "best_trial": finite(data.get("best_trial")),
        "latest": finite(last.get("score")),
        "gain": finite(last.get("gain")),
        "change": str(last.get("change") or "")[:120],
        "seconds": sum(finite(r.get("seconds")) or 0 for r in rows),
        "review": bool(last.get("review")),
        "error": bool(last.get("error")),
    }


def _trial_panels(path: Path | None) -> list[dict[str, Any]]:
    data, rows = _trial_rows(path)
    if not rows:
        return []
    validation = "Train 留出集" if data.get("split") == "train_holdout" else "Valid"
    label = str(data.get("metric", ""))[:48]
    if data.get("unit"):
        label += f" ({str(data['unit'])[:16]})"
    series = []
    sampled = False
    # Preserve global call order while keeping Train out of the validation optimum.
    limit = MAX_PANEL_POINTS // 3
    for name, key, role, field, train in (
        ("Train 实测", "train", "amber", "score", True),
        (f"{validation} 实测", "actual", "blue", "score", False),
        (f"{validation} 历史最优", "best", "teal", "best", False),
    ):
        points = [
            [i, finite(row.get(field))]
            for i, row in enumerate(rows, 1)
            if (row.get("split") == "train") == train and finite(row.get(field)) is not None
        ]
        if not points:
            continue
        if len(points) > limit:
            sampled = True
            points = [points[i * (len(points) - 1) // (limit - 1)] for i in range(limit)]
        series.append(
            {"id": key, "name": name, "role": role, "draw": "step" if field == "best" else "line", "points": points}
        )
    panels = []
    if series:
        panels.append(
            {
                "id": "trial-curve",
                "type": "progress",
                "span": 2,
                "title": f"节点内部验证 · {label}" + ("（抽样显示）" if sampled else ""),
                "data": {
                    "x": {"kind": "index", "label": "评测序号"},
                    "y": {"label": label, "direction": data["direction"]},
                    "series": series,
                },
            }
        )
    table = []
    for i, row in reversed(list(enumerate(rows, 1))[-100:]):
        table.append(
            [
                i,
                "Train" if row.get("split") == "train" else validation,
                str(row.get("change", ""))[:300],
                finite(row.get("score")),
                finite(row.get("best")),
                finite(row.get("gain")),
                finite(row.get("seconds")),
                str(row.get("error") or row.get("reason") or "")[:800],
            ]
        )
    panels.append(
        {
            "id": "trial-history",
            "type": "table",
            "span": 2,
            "title": f"节点试验记录 · 最近 {len(table)} 次",
            "data": {
                "columns": ["序号", "数据集", "改动", label, "验证最优", "相对前最佳改善", "秒", "依据或错误"],
                "rows": table,
            },
        }
    )
    return panels


def _extract_raw_panels(raw_payload: Any) -> tuple[Any, list[dict[str, Any]]] | None:
    if isinstance(raw_payload, Mapping):
        raw_panels = raw_payload.get("panels")
        if raw_panels is None:
            raw_panels = raw_payload.get("views", [])
        pre_issues = [
            dict(iss)
            for iss in (raw_payload.get("issues") or raw_payload.get("dropped") or ())
            if isinstance(iss, Mapping)
        ]
        return raw_panels, pre_issues
    if isinstance(raw_payload, list):
        return raw_payload, []
    return None


def load_node_panels(
    run_dir: Path,
    node_id: str,
    *,
    baseline: Mapping[str, Any] | None = None,
    full_units: int = 920,
    half_units: int = 452,
) -> dict[str, Any]:
    """Load, validate, baseline-enrich, and render node-scoped panels for ``node_id``."""
    target = safe_node_panel_file(run_dir, node_id)
    if target is None or not target.is_file():
        return {"node_id": node_id, "found": False, "panels": [], "issues": []}

    try:
        raw_payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {
            "node_id": node_id,
            "found": False,
            "panels": [],
            "issues": [
                {
                    "panel_index": 0,
                    "panel_id": None,
                    "panel_type": None,
                    "field": "node_panels",
                    "reason": "node panel file is not valid JSON",
                }
            ],
        }

    extracted = _extract_raw_panels(raw_payload)
    if extracted is None:
        return {
            "node_id": node_id,
            "found": False,
            "panels": [],
            "issues": [
                {
                    "panel_index": 0,
                    "panel_id": None,
                    "panel_type": None,
                    "field": "node_panels",
                    "reason": "node panel root must be list or mapping",
                }
            ],
        }

    raw_panels, pre_issues = extracted
    if isinstance(raw_panels, list):
        raw_panels = [*_trial_panels(node_trial_file(run_dir, node_id)), *raw_panels]
    valid, val_issues = PanelValidator().validate_panels(raw_panels)
    combined_issues = pre_issues + [iss.to_dict() for iss in val_issues]
    enriched = enrich_panels_with_baseline(valid, baseline)

    rendered: list[dict[str, Any]] = []
    for idx, panel in enumerate(enriched):
        width = int(full_units) if int(panel.get("span") or 1) >= 2 else int(half_units)
        try:
            html = render_panel(panel, width=width)
        except (ValueError, KeyError, TypeError) as exc:
            combined_issues.append(
                {
                    "panel_index": idx,
                    "panel_id": str(panel.get("id") or "") or None,
                    "panel_type": str(panel.get("type") or "") or None,
                    "field": "render",
                    "reason": str(exc),
                }
            )
            continue
        rendered.append(
            {
                "id": str(panel.get("id") or ""),
                "type": str(panel.get("type") or ""),
                "title": str(panel.get("title") or ""),
                "html": html,
            }
        )

    return {"node_id": node_id, "found": True, "panels": rendered, "issues": combined_issues}


def load_all_node_panels(
    run_dir: Path,
    *,
    baseline: Mapping[str, Any] | None = None,
    full_units: int = 920,
    half_units: int = 452,
) -> dict[str, dict[str, Any]]:
    """Load and render all safe node panel files stored under ``<run_dir>/views/nodes``."""
    base = Path(run_dir)
    views_dir = base / "views"
    nodes_dir = views_dir / "nodes"
    if views_dir.is_symlink() or nodes_dir.is_symlink() or not nodes_dir.is_dir():
        return {}

    out: dict[str, dict[str, Any]] = {}
    for fp in sorted(nodes_dir.glob("*.json"), key=lambda p: p.name):
        if fp.is_symlink():
            continue
        node_id = fp.stem
        if safe_node_panel_file(base, node_id) is None:
            continue
        out[node_id] = load_node_panels(
            base,
            node_id,
            baseline=baseline,
            full_units=full_units,
            half_units=half_units,
        )
    return out


__all__ = [
    "load_all_node_panels",
    "load_node_panels",
    "node_trial_file",
    "safe_node_panel_file",
    "trial_summary",
]
