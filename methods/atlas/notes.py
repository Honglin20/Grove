"""Periodic experience distillation (Notes) adapted from EvoTrias for Atlas."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from . import lineage

_VALID_CATEGORIES = frozenset({"positive", "negative", "error"})


def empty() -> dict[str, Any]:
    return {
        "seq": 0,
        "requested": False,
        "items": [],
        "skipped": 0,
    }


def should_trigger(s: Mapping[str, Any], *, notes_every: int) -> bool:
    if notes_every <= 0:
        return False
    ns = s.get("notes") or {}
    if ns.get("requested"):
        return False
    done = int(s.get("evaluated_count", 0))
    last = int(s.get("last_notes_at", 0))
    return done > 0 and (done - last) >= notes_every


def build_brief(s: Mapping[str, Any]) -> str:
    digest = "\n".join(lineage.digest_lines(s, limit=12)) or "暂无候选记录"
    return (
        "任务：基于以下近期候选评估摘要，总结哪些结构改动在哪些数据视图上有效或无效。\n"
        "交付物：`notes.json`。\n"
        'Schema：`{"notes":[{"title":"...","category":"positive|negative|error",'
        '"cand_id":"c0001","lesson":"...","actionable_guidance":"...","confidence":0.7}]}`\n\n'
        f"候选摘要：\n{digest}"
    )


def commit(s: dict[str, Any], payload: Any) -> bool:
    """Validate and merge ``notes.json``; skip cleanly on malformed output."""
    ns = s.setdefault("notes", empty())
    ns["requested"] = False
    s["last_notes_at"] = int(s.get("evaluated_count", 0))
    if not isinstance(payload, Mapping) or not isinstance(payload.get("notes"), list):
        ns["skipped"] = int(ns.get("skipped", 0)) + 1
        return False
    added = 0
    for item in payload["notes"]:
        if not isinstance(item, Mapping):
            continue
        title = str(item.get("title") or "").strip()
        lesson = str(item.get("lesson") or "").strip()
        guidance = str(item.get("actionable_guidance") or "").strip()
        cat = str(item.get("category") or "positive").strip().lower()
        if cat not in _VALID_CATEGORIES:
            cat = "positive"
        raw_conf = item.get("confidence", 0.6)
        is_num = isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool)
        conf = float(raw_conf) if (is_num and math.isfinite(float(raw_conf))) else 0.6
        if not title or (not lesson and not guidance):
            continue
        ns["seq"] = int(ns.get("seq", 0)) + 1
        ns["items"].append(
            {
                "id": f"n{ns['seq']:03d}",
                "title": title[:120],
                "category": cat,
                "cand_id": str(item.get("cand_id") or ""),
                "lesson": lesson[:600],
                "actionable_guidance": guidance[:600],
                "confidence": round(max(0.0, min(1.0, conf)), 3),
            }
        )
        added += 1
    if added == 0:
        ns["skipped"] = int(ns.get("skipped", 0)) + 1
        return False
    return True


def skip(s: dict[str, Any]) -> None:
    ns = s.setdefault("notes", empty())
    ns["requested"] = False
    ns["skipped"] = int(ns.get("skipped", 0)) + 1
    s["last_notes_at"] = int(s.get("evaluated_count", 0))


def select_for_brief(s: Mapping[str, Any], limit: int = 3) -> list[dict[str, Any]]:
    ns = s.get("notes") or {}
    items = list(ns.get("items") or ())
    return items[-limit:]
