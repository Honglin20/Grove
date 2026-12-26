"""Dataset collection helpers conforming to Atlas Appendix C (``arch`` / ``eval`` / ``full``)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from grove.api import ContextProtocol, collect_records


def record_arch(ctx: ContextProtocol, cand: Mapping[str, Any], *, source_task_id: str | None = None) -> None:
    cid = str(cand["id"])
    parent = cand.get("parent")
    s = ctx.state
    rec = {
        "key": f"arch:{cid}",
        "source_task_id": source_task_id or cand.get("propose_task_id"),
        "parent_key": f"arch:{parent}" if parent else None,
        "outcome": str(cand.get("outcome") or "ok"),
        "tags": [str(cand.get("lane") or ""), str(cand.get("direction_type") or "")],
        "fidelity": dict(s.get("fidelity") or {}),
        "fields": {
            "lane": cand.get("lane"),
            "direction_type": cand.get("direction_type"),
            "change_categories": list(cand.get("change_categories") or []),
            "hypothesis": dict(cand.get("hypothesis") or {}),
            "params": cand.get("params"),
            "flops": cand.get("flops"),
            "latency": cand.get("latency"),
            "latency_source": cand.get("latency_source") or "none",
            "graph_hash": cand.get("graph_hash"),
            "outcome": cand.get("outcome"),
            "last_error": cand.get("last_error"),
            "repair_count": int(cand.get("repair_count", 0)),
            "refs": list(cand.get("refs") or []),
            "agg_a": cand.get("agg_a"),
            "worst_z": cand.get("worst_z"),
            "protocol_fingerprint": s.get("protocol_fingerprint"),
        },
    }
    collect_records(ctx, rec)


def record_eval(
    ctx: ContextProtocol,
    *,
    cand_id: str,
    view_id: str,
    seed: int,
    budget_steps: int,
    metrics: Mapping[str, Any],
    task_id: str | None = None,
    duration_s: float = 0.0,
) -> None:
    s = ctx.state
    key = f"eval:{cand_id}@{view_id}@s{seed}@b{budget_steps}"
    rec = {
        "key": key,
        "eval_task_ids": [task_id] if task_id else [],
        "parent_key": f"arch:{cand_id}",
        "outcome": "completed",
        "fidelity": {
            "budget_steps": int(budget_steps),
            "view_id": str(view_id),
            "protocol": str((s.get("contract") or {}).get("mode") or "runner"),
        },
        "fields": {
            "cand_id": cand_id,
            "view_id": view_id,
            "seed": int(seed),
            "budget_steps": int(budget_steps),
            "metrics": dict(metrics),
            "duration_s": float(duration_s),
            "protocol_fingerprint": s.get("protocol_fingerprint"),
        },
    }
    collect_records(ctx, rec)


def record_full(
    ctx: ContextProtocol,
    *,
    cand_id: str,
    metrics: Mapping[str, Any],
    duration_s: float = 0.0,
    task_id: str | None = None,
    outcome: str = "completed",
) -> None:
    s = ctx.state
    rec = {
        "key": f"full:{cand_id}",
        "eval_task_ids": [task_id] if task_id else [],
        "parent_key": f"arch:{cand_id}",
        "outcome": outcome,
        "fidelity": {"protocol": "user_full"},
        "fields": {
            "cand_id": cand_id,
            "metrics": dict(metrics),
            "duration_s": float(duration_s),
            "protocol_fingerprint": s.get("protocol_fingerprint"),
        },
    }
    collect_records(ctx, rec)
