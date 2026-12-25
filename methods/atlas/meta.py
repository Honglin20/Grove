"""Stagnation meta-guidance adapted from EvoTrias for Atlas lineage retirement & spawning."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import lineage
from .scoring import VALID_DIRECTION_TYPES, VALID_SINGLE_TYPES


def empty() -> dict[str, Any]:
    return {
        "seq": 0,
        "requested": False,
        "items": [],
        "skipped": 0,
    }


def build_brief(s: Mapping[str, Any], stalled_lane: str) -> str:
    dual = bool(s.get("dual_objective", False))
    allowed = "accuracy|latency|radical" if dual else "accuracy|radical|capacity|routing"
    digest = "\n".join(lineage.digest_lines(s, limit=12)) or "暂无"
    return (
        f"任务：谱系 `{stalled_lane}` 已停滞。请提出 1 条新的正交宏观方向以替代该谱系。\n"
        "交付物：`meta.json`。\n"
        f'Schema：`{{"id":"L_new","type":"{allowed}","hypothesis":"...","evidence":"...",'
        '"change_categories":["..."],"diagnosis":"..."}}`\n\n'
        f"近期候选：\n{digest}"
    )


def commit(
    s: dict[str, Any],
    payload: Any,
    *,
    stalled_lane: str | None,
    trigger_cand: str | None = None,
) -> dict[str, Any] | None:
    """Validate ``meta.json``; retire stalled lane and spawn a new lane on success, else skip."""
    ms = s.setdefault("meta", empty())
    ms["requested"] = False
    watch = s.get("watch")
    if isinstance(watch, dict):
        watch["stall_count"] = 0
        if stalled_lane:
            watch.setdefault("lane_stalls", {})[stalled_lane] = 0

    if not isinstance(payload, Mapping):
        ms["skipped"] = int(ms.get("skipped", 0)) + 1
        return None
    raw_dir = payload.get("direction") if isinstance(payload.get("direction"), Mapping) else payload
    hyp = str(raw_dir.get("hypothesis") or "").strip()
    dtype = str(raw_dir.get("type") or "radical").strip().lower()
    dual = bool(s.get("dual_objective", False))
    allowed = VALID_DIRECTION_TYPES if dual else VALID_SINGLE_TYPES
    if not hyp or dtype not in allowed or (not dual and dtype == "latency"):
        ms["skipped"] = int(ms.get("skipped", 0)) + 1
        return None

    cats = [str(c).strip() for c in (raw_dir.get("change_categories") or []) if str(c).strip()] or ["representation"]
    if stalled_lane:
        reason = f"停滞触发元指导更换（{raw_dir.get('diagnosis') or hyp[:40]}）"
        lineage.retire_lane(s, stalled_lane, reason, trigger_cand=trigger_cand)
    new_lane = lineage.add_lane(
        s,
        {
            "type": dtype if dual else ("radical" if dtype == "radical" else "accuracy"),
            "hypothesis": hyp,
            "evidence": str(raw_dir.get("evidence") or "meta_guidance"),
            "change_categories": cats,
        },
        spawn_from=trigger_cand,
    )
    ms["seq"] = int(ms.get("seq", 0)) + 1
    rec = {
        "id": f"m{ms['seq']:02d}",
        "retired_lane": stalled_lane,
        "new_lane": new_lane["id"],
        "type": new_lane["type"],
        "hypothesis": hyp,
        "diagnosis": str(raw_dir.get("diagnosis") or ""),
        "outcome": "spawned",
    }
    ms["items"].append(rec)
    return new_lane


def skip(s: dict[str, Any], *, stalled_lane: str | None = None) -> None:
    ms = s.setdefault("meta", empty())
    ms["requested"] = False
    ms["skipped"] = int(ms.get("skipped", 0)) + 1
    watch = s.get("watch")
    if isinstance(watch, dict):
        watch["stall_count"] = 0
        if stalled_lane:
            watch.setdefault("lane_stalls", {})[stalled_lane] = 0
