"""Five-trigger Notes distillation queue, programmatic validation retry, and brief retrieval."""

from __future__ import annotations

import math
import random
import re
from collections.abc import Mapping, Sequence
from typing import Any

KIND = "notes"
MAX_VALIDATION_RETRIES = 3
MAX_ERROR_NOTES_IN_BRIEF = 10
MAX_STRATEGY_NOTES_IN_BRIEF = 5

_PLACEHOLDER_RE = re.compile(r"\b(?:todo|fixme|tbd|placeholder|xxx|lorem\s+ipsum)\b", re.IGNORECASE)
_PLACEHOLDER_SUBSTRINGS: tuple[str, ...] = ("待填写", "占位符")
_VALID_CATEGORIES: frozenset[str] = frozenset({"positive", "negative", "error"})


def empty() -> dict[str, Any]:
    """Initialize pure JSON-serializable Notes state."""
    return {
        "seq": 0,
        "queue": [],
        "active_batch": [],
        "retries": 0,
        "feedback": None,
        "items": [],
        "dropped_batches": 0,
    }


def _contains_placeholder(text: str) -> bool:
    if _PLACEHOLDER_RE.search(text):
        return True
    return any(tok in text for tok in _PLACEHOLDER_SUBSTRINGS)


def _promote_if_idle(ns: dict[str, Any]) -> None:
    if not ns.get("active_batch") and ns.get("queue"):
        # Batch up to 6 pending trigger requests into a single notes_writer work order
        batch = list(ns["queue"][:6])
        ns["queue"] = list(ns["queue"][6:])
        ns["active_batch"] = batch
        ns["retries"] = 0
        ns["feedback"] = None


def enqueue(s: dict[str, Any], requests: Sequence[Mapping[str, Any]]) -> None:
    """Enqueue 0 or more distillation trigger requests from completed candidates."""
    if not requests:
        return
    ns = s.setdefault("notes", empty())
    for req in requests:
        if isinstance(req, Mapping):
            ns["queue"].append(dict(req))
    _promote_if_idle(ns)


def pending(s: dict[str, Any]) -> str | None:
    """Return the ``notes_writer`` work-order brief when a distillation batch is ready, else ``None``."""
    ns = s.setdefault("notes", empty())
    _promote_if_idle(ns)
    batch: list[dict[str, Any]] = ns.get("active_batch") or []
    if not batch:
        return None

    lines: list[str] = []
    feedback = ns.get("feedback")
    if isinstance(feedback, str) and feedback.strip():
        retry_no = int(ns.get("retries", 0))
        lines.extend(
            [
                f"## 上次提交校验失败（Validation Failed · Retry {retry_no}/{MAX_VALIDATION_RETRIES}）",
                "请逐条修正以下问题后重新写入合法的 `notes.json`：",
                feedback.strip(),
                "",
            ]
        )

    lines.extend(
        [
            "## 经验蒸馏任务（Notes Distillation）",
            "请基于以下候选演化事件，提炼可复用的算法经验或故障防呆教训，并写入本任务目录下的 `notes.json`。",
            "",
            "### 待蒸馏事件列表",
        ]
    )

    cands_map = s.get("lineage", {}).get("cands", {})
    for idx, req in enumerate(batch, start=1):
        cid = str(req.get("cand_id") or "")
        cat = str(req.get("category") or "positive")
        trig = str(req.get("trigger") or "improvement")
        fit = req.get("fitness")
        pfit = req.get("parent_fitness")
        detail = str(req.get("detail") or "")
        cand_obj = cands_map.get(cid, {}) if isinstance(cands_map, Mapping) else {}
        file_hint = cand_obj.get("file") or ""
        lines.append(
            f"{idx}. 候选 `{cid}` | 谱系 `{req.get('lane', cid)}` | 触发器 `{trig}` | 类别 `{cat}`"
            + (f" | 评分 `{fit}`" if fit is not None else "")
            + (f" | 父代评分 `{pfit}`" if pfit is not None else "")
        )
        if file_hint:
            lines.append(f"   - 代码位置：`{file_hint}`")
        if detail:
            lines.append(f"   - 事件摘要：{detail}")

    lines.extend(
        [
            "",
            "### `notes.json` 严格 JSON Schema 要求",
            "输出顶层对象 `{\"notes\": [ ... ]}`（至少 1 条），每条必须包含：",
            "- `title`（字符串，4~120 字符）：简明精准的经验标题；",
            "- `category`（`\"positive\"` | `\"negative\"` | `\"error\"`）：经验类别；",
            "- `cand_id`（字符串）：关联候选 ID（如 `\"c0001\"`）；",
            "- `lane`（字符串）：所属谱系 ID；",
            "- `lesson`（字符串，12~800 字符）：根因分析或性能变化机理；",
            "- `actionable_guidance`（字符串，12~800 字符）：后续候选可直接执行或规避的具体动作；",
            "- `evidence_summary`（字符串，8~600 字符）：客观评测数据或报错证据；",
            "- `confidence`（0.0 到 1.0 之间的有限浮点数）：置信度。",
            "严禁包含 `TODO`、`FIXME`、`TBD`、`placeholder` 等占位词！",
        ]
    )
    return "\n".join(lines)


_NOTE_FIELD_BOUNDS: tuple[tuple[str, int, int], ...] = (
    ("title", 4, 120),
    ("lesson", 12, 800),
    ("actionable_guidance", 12, 800),
    ("evidence_summary", 8, 600),
)


def _validate_note_text_fields(prefix: str, item: Mapping[str, Any], errors: list[str]) -> dict[str, str] | None:
    cleaned_strs: dict[str, str] = {}
    ok = True
    for fname, min_len, max_len in _NOTE_FIELD_BOUNDS:
        raw_val = item.get(fname)
        if not isinstance(raw_val, str) or not raw_val.strip():
            errors.append(f"{prefix}.{fname}: 缺失或非字符串。")
            ok = False
            continue
        s_val = raw_val.strip()
        if len(s_val) < min_len or len(s_val) > max_len:
            errors.append(f"{prefix}.{fname}: 长度需在 [{min_len}, {max_len}] 字符之间（当前 {len(s_val)}）。")
            ok = False
        if _contains_placeholder(s_val):
            errors.append(f"{prefix}.{fname}: 包含禁止使用的占位词（TODO/FIXME/TBD/placeholder）。")
            ok = False
        cleaned_strs[fname] = s_val
    return cleaned_strs if ok else None


def _validate_single_note_item(
    idx: int,
    item: Any,
    matched_req: Mapping[str, Any],
    defaults: tuple[str, str, str],
    errors: list[str],
) -> dict[str, Any] | None:
    prefix = f"notes[{idx}]"
    if not isinstance(item, Mapping):
        errors.append(f"{prefix}: 必须是 JSON 对象。")
        return None

    default_cid, default_lane, default_cat = defaults
    cleaned_strs = _validate_note_text_fields(prefix, item, errors)
    item_ok = cleaned_strs is not None

    raw_conf = item.get("confidence")
    conf_val = 0.0
    if isinstance(raw_conf, bool) or not isinstance(raw_conf, (int, float)) or not math.isfinite(float(raw_conf)):
        errors.append(f"{prefix}.confidence: 必须是 [0.0, 1.0] 范围内的有限数值。")
        item_ok = False
    else:
        conf_val = float(raw_conf)
        if not (0.0 <= conf_val <= 1.0):
            errors.append(f"{prefix}.confidence: 数值 {conf_val} 超出 [0.0, 1.0] 范围。")
            item_ok = False

    raw_cat = item.get("category")
    if raw_cat is None:
        cat = str(matched_req.get("category") or default_cat)
    elif isinstance(raw_cat, str) and raw_cat.strip().lower() in _VALID_CATEGORIES:
        cat = raw_cat.strip().lower()
    else:
        errors.append(f"{prefix}.category: 必须是 'positive'、'negative' 或 'error' 之一。")
        item_ok = False
        cat = default_cat
    if cat not in _VALID_CATEGORIES:
        cat = default_cat

    if not item_ok or cleaned_strs is None:
        return None

    cid = str(item.get("cand_id") or matched_req.get("cand_id") or default_cid).strip()
    lane = str(item.get("lane") or matched_req.get("lane") or default_lane or cid).strip()
    trigger = str(item.get("trigger") or matched_req.get("trigger") or "distilled").strip()
    return {
        "cand_id": cid,
        "lane": lane,
        "category": cat,
        "trigger": trigger,
        "title": cleaned_strs["title"],
        "lesson": cleaned_strs["lesson"],
        "actionable_guidance": cleaned_strs["actionable_guidance"],
        "evidence_summary": cleaned_strs["evidence_summary"],
        "confidence": round(conf_val, 4),
    }


def _validate_notes_payload(
    payload: Any,
    active_batch: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    if not isinstance(payload, Mapping):
        return [], ["`notes.json` 顶层必须是 JSON 对象（形如 `{\"notes\": [...]}`）。"]

    raw_list = payload.get("notes")
    if not isinstance(raw_list, list) or len(raw_list) == 0:
        return [], ["`notes.json` 的 `notes` 字段必须是非空数组（至少包含 1 条经验）。"]

    default_req = active_batch[0] if active_batch else {}
    default_cid = str(default_req.get("cand_id") or "")
    default_lane = str(default_req.get("lane") or default_cid)
    default_cat = str(default_req.get("category") or "positive")
    if default_cat not in _VALID_CATEGORIES:
        default_cat = "positive"
    defaults = (default_cid, default_lane, default_cat)

    errors: list[str] = []
    validated: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_list):
        matched_req = active_batch[idx] if idx < len(active_batch) else default_req
        entry = _validate_single_note_item(idx, item, matched_req, defaults, errors)
        if entry is not None:
            validated.append(entry)
    return validated, errors


def commit(s: dict[str, Any], payload: Any) -> bool:
    """Validate and commit ``notes.json``; retry up to 3 times with feedback, then drop cleanly."""
    ns = s.setdefault("notes", empty())
    active_batch: list[dict[str, Any]] = ns.get("active_batch") or []
    validated, errors = _validate_notes_payload(payload, active_batch)

    if errors or not validated:
        retries = int(ns.get("retries", 0))
        if retries < MAX_VALIDATION_RETRIES:
            ns["retries"] = retries + 1
            ns["feedback"] = "\n".join(f"- {e}" for e in errors)
        else:
            drop(s)
        return False

    for entry in validated:
        ns["seq"] = int(ns.get("seq", 0)) + 1
        note_record = {"id": f"n{ns['seq']:03d}", **entry}
        ns["items"].append(note_record)

    ns["active_batch"] = []
    ns["retries"] = 0
    ns["feedback"] = None
    _promote_if_idle(ns)
    return True


def drop(s: dict[str, Any]) -> None:
    """Drop the currently active distillation batch without halting the evolutionary run."""
    ns = s.setdefault("notes", empty())
    if ns.get("active_batch"):
        ns["dropped_batches"] = int(ns.get("dropped_batches", 0)) + 1
    ns["active_batch"] = []
    ns["retries"] = 0
    ns["feedback"] = None
    _promote_if_idle(ns)


def select_for_brief(
    s: dict[str, Any],
    *,
    anchor_id: str | None,
    rng: random.Random,
) -> dict[str, list[dict[str, Any]]]:
    """Select up to 10 most recent error notes + up to 5 anchor-relevant/shuffled strategy notes."""
    ns = s.get("notes")
    items: list[dict[str, Any]] = list(ns.get("items", [])) if isinstance(ns, Mapping) else []
    if not items:
        return {"errors": [], "strategies": []}

    error_notes = [n for n in items if n.get("category") == "error"]
    recent_errors = error_notes[-MAX_ERROR_NOTES_IN_BRIEF:]

    strategy_notes = [n for n in items if n.get("category") in ("positive", "negative")]
    cands_map = s.get("lineage", {}).get("cands", {})
    anchor_lane: str | None = None
    if anchor_id and isinstance(cands_map, Mapping) and anchor_id in cands_map:
        anchor_lane = str(cands_map[anchor_id].get("lane") or anchor_id)
    elif anchor_id:
        anchor_lane = anchor_id

    relevant: list[dict[str, Any]] = []
    external: list[dict[str, Any]] = []
    for n in strategy_notes:
        is_rel = bool(
            anchor_id
            and (
                n.get("cand_id") == anchor_id
                or n.get("lane") == anchor_id
                or (anchor_lane is not None and n.get("lane") == anchor_lane)
            )
        )
        if is_rel:
            relevant.append(n)
        else:
            external.append(n)

    if len(relevant) >= MAX_STRATEGY_NOTES_IN_BRIEF:
        chosen_strategies = relevant[-MAX_STRATEGY_NOTES_IN_BRIEF:]
    else:
        chosen_strategies = list(relevant)
        pool = list(external)
        rng.shuffle(pool)
        needed = MAX_STRATEGY_NOTES_IN_BRIEF - len(chosen_strategies)
        chosen_strategies.extend(pool[:needed])

    return {
        "errors": recent_errors,
        "strategies": chosen_strategies,
    }
