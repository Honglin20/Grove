"""Exact 2D non-dominated Pareto frontier & quality normalization for ``nas_agent``.

Pure Python standard-library module (zero external or runtime dependencies).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any


def finite_float(value: Any) -> float | None:
    """Convert ``value`` to a finite ``float``, rejecting booleans, ``None``, ``NaN``, and ``Inf``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            fval = float(stripped)
        except ValueError:
            return None
        return fval if math.isfinite(fval) else None
    return None


def is_better(candidate: float, reference: float, direction: str = "max") -> bool:
    """Return ``True`` when ``candidate`` strictly improves upon ``reference`` along ``direction``."""
    if direction == "min":
        return candidate < reference
    return candidate > reference


def _dir_sign(direction: str) -> float:
    return -1.0 if direction == "min" else 1.0


def dominates_2d(
    bx: float,
    by: float,
    ax: float,
    ay: float,
    *,
    x_direction: str = "min",
    y_direction: str = "max",
) -> bool:
    """Return ``True`` iff point ``(bx, by)`` strictly Pareto-dominates ``(ax, ay)``.

    A point ``B`` dominates ``A`` when ``B`` is at least as good as ``A`` on both objectives
    and strictly better on at least one objective. Identical points never dominate each other.
    """
    sx = _dir_sign(x_direction)
    sy = _dir_sign(y_direction)
    sbx, sby = sx * float(bx), sy * float(by)
    sax, say = sx * float(ax), sy * float(ay)
    return (sbx >= sax and sby >= say) and (sbx > sax or sby > say)


def _valid_2d_entries(
    records: Sequence[Mapping[str, Any]],
    *,
    id_key: str,
    x_key: str,
    y_key: str,
    require_feasible: bool,
) -> list[tuple[str, float, float, dict[str, Any]]]:
    valid: list[tuple[str, float, float, dict[str, Any]]] = []
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        if require_feasible and rec.get("feasible", True) is False:
            continue
        raw_id = rec.get(id_key)
        if not isinstance(raw_id, str) or not raw_id.strip():
            continue
        xv = finite_float(rec.get(x_key))
        yv = finite_float(rec.get(y_key))
        if xv is None or yv is None:
            continue
        valid.append((raw_id.strip(), xv, yv, dict(rec)))
    return valid


def pareto_front_ids(
    records: Sequence[Mapping[str, Any]],
    *,
    id_key: str = "id",
    x_key: str = "secondary_val",
    y_key: str = "primary_val",
    x_direction: str = "min",
    y_direction: str = "max",
    require_feasible: bool = True,
) -> set[str]:
    """Compute the exact set of non-dominated architecture IDs over ``(x_key, y_key)``."""
    entries = _valid_2d_entries(
        records,
        id_key=id_key,
        x_key=x_key,
        y_key=y_key,
        require_feasible=require_feasible,
    )
    front: set[str] = set()
    for idx, (aid, ax, ay, _) in enumerate(entries):
        dominated = any(
            j != idx and dominates_2d(bx, by, ax, ay, x_direction=x_direction, y_direction=y_direction)
            for j, (_, bx, by, _) in enumerate(entries)
        )
        if not dominated:
            front.add(aid)
    return front


def rank_pareto_front(
    records: Sequence[Mapping[str, Any]],
    *,
    id_key: str = "id",
    x_key: str = "secondary_val",
    y_key: str = "primary_val",
    x_direction: str = "min",
    y_direction: str = "max",
    require_feasible: bool = True,
) -> list[dict[str, Any]]:
    """Return non-dominated frontier records ordered best-first on primary objective (secondary tie-break)."""
    entries = _valid_2d_entries(
        records,
        id_key=id_key,
        x_key=x_key,
        y_key=y_key,
        require_feasible=require_feasible,
    )
    front_set = pareto_front_ids(
        records,
        id_key=id_key,
        x_key=x_key,
        y_key=y_key,
        x_direction=x_direction,
        y_direction=y_direction,
        require_feasible=require_feasible,
    )
    sx = _dir_sign(x_direction)
    sy = _dir_sign(y_direction)
    front_entries = [(aid, xv, yv, rec) for aid, xv, yv, rec in entries if aid in front_set]
    front_entries.sort(key=lambda item: (-sy * item[2], -sx * item[1], item[0]))
    return [item[3] for item in front_entries]


def select_best_primary(
    records: Sequence[Mapping[str, Any]],
    *,
    id_key: str = "id",
    x_key: str = "secondary_val",
    y_key: str = "primary_val",
    x_direction: str = "min",
    y_direction: str = "max",
    require_feasible: bool = True,
) -> dict[str, Any] | None:
    """Return the feasible record achieving the best primary metric (breaking ties by secondary metric)."""
    sx = _dir_sign(x_direction)
    sy = _dir_sign(y_direction)
    candidates_2d: list[tuple[float, float, str, dict[str, Any]]] = []
    candidates_1d: list[tuple[float, str, dict[str, Any]]] = []
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        if require_feasible and rec.get("feasible", True) is False:
            continue
        aid = rec.get(id_key)
        if not isinstance(aid, str) or not aid.strip():
            continue
        yv = finite_float(rec.get(y_key))
        if yv is None:
            continue
        xv = finite_float(rec.get(x_key)) if x_key else None
        if xv is not None:
            candidates_2d.append((sy * yv, sx * xv, aid.strip(), dict(rec)))
        else:
            candidates_1d.append((sy * yv, aid.strip(), dict(rec)))
    if candidates_2d:
        candidates_2d.sort(key=lambda item: (-item[0], -item[1], item[2]))
        return candidates_2d[0][3]
    if candidates_1d:
        candidates_1d.sort(key=lambda item: (-item[0], item[1]))
        return candidates_1d[0][2]
    return None


def normalize_qualities(
    records: Sequence[Mapping[str, Any]],
    *,
    id_key: str = "id",
    x_key: str | None = "secondary_val",
    score_key: str = "primary_val",
    direction: str = "max",
    require_feasible: bool = True,
) -> dict[str, float]:
    """Min-max normalize observed primary scores into ``[0.0, 1.0]`` (``1.0`` = current best)."""
    scored: list[tuple[str, float]] = []
    for rec in records:
        if not isinstance(rec, Mapping):
            continue
        if require_feasible and rec.get("feasible", True) is False:
            continue
        if x_key is not None and finite_float(rec.get(x_key)) is None:
            continue
        aid = rec.get(id_key)
        val = finite_float(rec.get(score_key))
        if isinstance(aid, str) and aid.strip() and val is not None:
            scored.append((aid.strip(), val))

    if not scored:
        return {}

    vals = [v for _, v in scored]
    lo, hi = min(vals), max(vals)
    span = hi - lo
    out: dict[str, float] = {}
    for aid, val in scored:
        if span <= 1e-12:
            q = 1.0
        elif direction == "min":
            q = (hi - val) / span
        else:
            q = (val - lo) / span
        out[aid] = min(1.0, max(0.0, float(q)))
    return out


def summarize_pareto_for_prompt(
    records: Sequence[Mapping[str, Any]],
    *,
    primary_metric: str,
    primary_direction: str,
    secondary_metric: str,
    secondary_direction: str,
) -> str:
    """Format the active 2D Pareto frontier into a crisp briefing table for ``architect``."""
    ranked = rank_pareto_front(
        records,
        x_direction=secondary_direction,
        y_direction=primary_direction,
        require_feasible=True,
    )
    if not ranked:
        return (
            "No feasible architecture has completed full 2D evaluation yet. "
            "Propose an initial clean structural variation anchored on HEAD (`base_arch_id: null`)."
        )

    lines: list[str] = [
        f"Active 2D Pareto Frontier ({len(ranked)} non-dominated architectures; "
        f"{primary_metric} [{primary_direction}] vs {secondary_metric} [{secondary_direction}]):"
    ]
    for idx, rec in enumerate(ranked, start=1):
        aid = rec.get("id", "?")
        name = rec.get("arch_name") or aid
        pv = finite_float(rec.get("primary_val"))
        sv = finite_float(rec.get("secondary_val"))
        lat = finite_float(rec.get("latency_ms"))
        prx = finite_float(rec.get("proxy_score"))
        changes = rec.get("structural_changes") or []
        change_txt = "; ".join(str(c) for c in changes[:2]) if isinstance(changes, list) and changes else "baseline"
        p_str = f"{pv:.4g}" if pv is not None else "n/a"
        s_str = f"{sv:.4g}" if sv is not None else "n/a"
        lat_str = f", latency_ms={lat:.3g}" if lat is not None else ""
        prx_str = f", proxy={prx:.3g}" if prx is not None else ""
        lines.append(
            f"  {idx}. {aid} ({name}): {primary_metric}={p_str}, {secondary_metric}={s_str}"
            f"{lat_str}{prx_str} | motif: {change_txt}"
        )
    return "\n".join(lines)


def stepping_stone_ids(
    records: Sequence[Mapping[str, Any]],
    *,
    secondary_direction: str = "min",
    primary_direction: str = "max",
) -> set[str]:
    """Identify hardware-feasible architectures achieving latency/cost breakthroughs (even if primary/proxy dipped)."""
    hw_valid: list[tuple[str, float, float]] = []
    for rec in records:
        if not isinstance(rec, Mapping) or rec.get("probe_passed") is not True:
            continue
        if rec.get("terminal_outcome") == "constraint_rejected":
            continue
        aid = rec.get("id")
        sv = finite_float(rec.get("secondary_val"))
        yv = finite_float(rec.get("primary_val"))
        if yv is None:
            yv = finite_float(rec.get("proxy_score"))
        if isinstance(aid, str) and aid.strip() and sv is not None and yv is not None:
            hw_valid.append((aid.strip(), sv, yv))
    if not hw_valid:
        return set()
    best_sec = (
        min(hw_valid, key=lambda t: t[1])[1]
        if secondary_direction == "min"
        else max(hw_valid, key=lambda t: t[1])[1]
    )
    stones: set[str] = set()
    for idx, (aid, ax, ay) in enumerate(hw_valid):
        dominated = any(
            j != idx
            and dominates_2d(bx, by, ax, ay, x_direction=secondary_direction, y_direction=primary_direction)
            for j, (_, bx, by) in enumerate(hw_valid)
        )
        if not dominated or math.isclose(ax, best_sec, rel_tol=1e-9):
            stones.add(aid)
    return stones


def summarize_stepping_stones_for_prompt(
    records: Sequence[Mapping[str, Any]],
    *,
    primary_metric: str,
    primary_direction: str,
    secondary_metric: str,
    secondary_direction: str,
) -> str:
    """Format hardware-feasible latency/cost Stepping-Stone backbones not yet on the primary feasible frontier."""
    stone_set = stepping_stone_ids(
        records,
        secondary_direction=secondary_direction,
        primary_direction=primary_direction,
    )
    front_set = pareto_front_ids(
        records,
        x_direction=secondary_direction,
        y_direction=primary_direction,
        require_feasible=True,
    )
    extra_ids = stone_set - front_set
    if not extra_ids:
        return "None separate from the active 2D Pareto frontier."
    lines = [
        f"Stepping-Stone Pool ({len(extra_ids)} latency/cost breakthrough backbones available as `base_arch_id` "
        f"to recover `{primary_metric}`):"
    ]
    for rec in records:
        aid = str(rec.get("id") or "")
        if aid not in extra_ids:
            continue
        pv = finite_float(rec.get("primary_val"))
        prx = finite_float(rec.get("proxy_score"))
        sv = finite_float(rec.get("secondary_val"))
        q_str = f"{primary_metric}={pv:.4g}" if pv is not None else (f"proxy={prx:.4g}" if prx is not None else "n/a")
        s_str = f"{secondary_metric}={sv:.4g}" if sv is not None else "n/a"
        lines.append(f"  - {aid} ({rec.get('arch_name')}): {s_str}, {q_str} [STEPPING-STONE: `can_branch=yes`]")
    return "\n".join(lines)


__all__ = [
    "dominates_2d",
    "finite_float",
    "is_better",
    "normalize_qualities",
    "pareto_front_ids",
    "rank_pareto_front",
    "select_best_primary",
    "stepping_stone_ids",
    "summarize_pareto_for_prompt",
    "summarize_stepping_stones_for_prompt",
]
