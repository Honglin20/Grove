"""Safe loading, validation, baseline enrichment, and rendering of node-scoped panel files."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from grove.plot import PanelValidator, render_panel
from grove.web.baseline import enrich_panels_with_baseline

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
    "safe_node_panel_file",
]
