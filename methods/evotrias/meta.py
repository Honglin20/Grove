"""Meta-guidance plateau breakout lifecycle, programmatic validation, and outcome archival."""

from __future__ import annotations

import re
from typing import Any, Mapping

KIND = "meta"
MAX_VALIDATION_RETRIES = 3

_PLACEHOLDER_RE = re.compile(r"\b(?:todo|fixme|tbd|placeholder|xxx|lorem\s+ipsum)\b", re.IGNORECASE)
_PLACEHOLDER_SUBSTRINGS: tuple[str, ...] = ("待填写", "占位符")


def empty() -> dict[str, Any]:
    """Initialize pure JSON-serializable Meta-Guidance state."""
    return {
        "seq": 0,
        "rounds": 0,
        "requested": False,
        "retries": 0,
        "feedback": None,
        "items": [],
        "avoid": [],
        "dropped": 0,
    }


def _contains_placeholder(text: str) -> bool:
    if _PLACEHOLDER_RE.search(text):
        return True
    return any(tok in text for tok in _PLACEHOLDER_SUBSTRINGS)


def has_available(s: dict[str, Any]) -> bool:
    """Return True if at least one committed guidance item still has remaining ``max_uses``."""
    ms = s.get("meta")
    if not isinstance(ms, Mapping):
        return False
    return any(
        isinstance(it, Mapping) and int(it.get("used", 0)) < int(it.get("max_uses", 1))
        for it in ms.get("items", [])
    )


def request(s: dict[str, Any]) -> None:
    """Open a new ``meta_writer`` request and reset plateau stall counter."""
    ms = s.setdefault("meta", empty())
    ms["requested"] = True
    ms["retries"] = 0
    ms["feedback"] = None
    ms["rounds"] = int(ms.get("rounds", 0)) + 1
    watch = s.get("watch")
    if isinstance(watch, dict):
        watch["stall_count"] = 0
        watch["triggers"] = int(watch.get("triggers", 0)) + 1


def pending(s: dict[str, Any]) -> str | None:
    """Return ``meta_writer`` work-order brief while meta-guidance is awaited, else ``None``."""
    ms = s.setdefault("meta", empty())
    if not ms.get("requested"):
        return None

    lines: list[str] = []
    feedback = ms.get("feedback")
    if isinstance(feedback, str) and feedback.strip():
        retry_no = int(ms.get("retries", 0))
        lines.extend(
            [
                f"## 上次提交校验失败（Validation Failed · Retry {retry_no}/{MAX_VALIDATION_RETRIES}）",
                "请修正以下 `meta.json` 校验错误后重新提交：",
                feedback.strip(),
                "",
            ]
        )

    lin = s.get("lineage", {})
    best_id = lin.get("best_id")
    best_fit = s.get("best_fitness")
    cands_map = lin.get("cands", {}) if isinstance(lin, Mapping) else {}

    lines.extend(
        [
            "## 平台期破局元指导任务（Meta-Guidance Synthesis）",
            "当前多谱系搜索进入平台停滞期，请诊断各谱系的收敛瓶颈，提出正交、可落地的破局策略并写入 `meta.json`。",
            "",
            "### 当前全局盘面",
            f"- 当前最优候选：`{best_id or '尚无'}`（评分：`{best_fit if best_fit is not None else '—'}`）",
            f"- 已完成候选数：`{s.get('completed', 0)} / {s.get('max_total_tasks', '—')}`",
        ]
    )

    if isinstance(cands_map, Mapping) and cands_map:
        scored = [
            c for c in cands_map.values() if isinstance(c, Mapping) and c.get("fitness") is not None
        ]
        scored.sort(key=lambda c: float(c["fitness"]), reverse=True)
        if scored:
            lines.append("- 当前高分候选概览：")
            for c in scored[:6]:
                lines.append(
                    f"  - `{c['id']}` (谱系 `{c.get('lane')}`, 代数 G{c.get('gen', 0)}): "
                    f"fitness={c['fitness']}"
                    + (f" | 摘要: {c['last_summary']}" if c.get("last_summary") else "")
                )

    avoid_list: list[dict[str, Any]] = list(ms.get("avoid", []))
    if avoid_list:
        lines.extend(
            [
                "",
                "### 禁止重复的失效策略清单（Avoid / Do-Not-Repeat Archive）",
                "以下元指导在历史尝试中未带来任何收益（`no_gain`），严禁重复相同思路或标题：",
            ]
        )
        for av in avoid_list:
            lines.append(
                f"- [{av.get('id', '')}] **{av.get('title', '')}** (`strategy_type`: `{av.get('strategy_type', '')}`) "
                f"— 结局：`{av.get('outcome', 'no_gain')}`；原诊断：{av.get('diagnosis', '')}"
            )

    lines.extend(
        [
            "",
            "### `meta.json` 严格 JSON Schema 要求",
            "输出顶层对象 `{\"guidances\": [ ... ]}`（1~6 条破局策略），每条必须包含：",
            "- `title`（字符串，4~120 字符）：策略标题（不得与 Avoid 清单重复）；",
            "- `strategy_type`（字符串，2~80 字符）：策略维度标识，**同一批内每条的 `strategy_type` 必须互不相同（unique）**；",
            "- `diagnosis`（字符串，10~800 字符）：平台期停滞根因诊断；",
            "- `actionable_plan`（字符串，10~1000 字符）：围绕当前全局最优候选的具体改造步骤；",
            "- `max_uses`（整数，1~10，默认 1）：该指导分配给多少个演化候选验证。",
            "严禁包含 `TODO`、`FIXME`、`TBD`、`placeholder` 等占位词！",
        ]
    )
    return "\n".join(lines)


def _validate_meta_payload(
    payload: Any,
    avoid_list: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    errors: list[str] = []
    if not isinstance(payload, Mapping):
        return [], ["`meta.json` 顶层必须是 JSON 对象（形如 `{\"guidances\": [...]}`）。"]

    raw_list = payload.get("guidances")
    if not isinstance(raw_list, list) or not (1 <= len(raw_list) <= 6):
        return [], ["`meta.json` 的 `guidances` 必须是包含 1~6 条策略的非空数组。"]

    avoid_titles = {str(a.get("title", "")).strip().lower() for a in avoid_list if a.get("title")}
    seen_types: set[str] = set()
    validated: list[dict[str, Any]] = []

    field_bounds: tuple[tuple[str, int, int], ...] = (
        ("title", 4, 120),
        ("strategy_type", 2, 80),
        ("diagnosis", 10, 800),
        ("actionable_plan", 10, 1000),
    )

    for idx, item in enumerate(raw_list):
        prefix = f"guidances[{idx}]"
        if not isinstance(item, Mapping):
            errors.append(f"{prefix}: 必须是 JSON 对象。")
            continue

        item_ok = True
        cleaned: dict[str, str] = {}
        for fname, min_len, max_len in field_bounds:
            raw_v = item.get(fname)
            if not isinstance(raw_v, str) or not raw_v.strip():
                errors.append(f"{prefix}.{fname}: 缺失或非字符串。")
                item_ok = False
                continue
            sv = raw_v.strip()
            if len(sv) < min_len or len(sv) > max_len:
                errors.append(f"{prefix}.{fname}: 长度需在 [{min_len}, {max_len}] 之间（当前 {len(sv)}）。")
                item_ok = False
            if _contains_placeholder(sv):
                errors.append(f"{prefix}.{fname}: 包含禁止使用的占位词（TODO/FIXME/TBD/placeholder）。")
                item_ok = False
            cleaned[fname] = sv

        stype_norm = cleaned.get("strategy_type", "").lower()
        if stype_norm:
            if stype_norm in seen_types:
                errors.append(
                    f"{prefix}.strategy_type: 出现重复的 strategy_type {cleaned['strategy_type']!r}；"
                    "每条元指导必须覆盖互不相同的 strategy_type。"
                )
                item_ok = False
            seen_types.add(stype_norm)

        title_norm = cleaned.get("title", "").lower()
        if title_norm and title_norm in avoid_titles:
            errors.append(f"{prefix}.title: 重复了 Avoid 清单中已失效的策略标题 {cleaned['title']!r}。")
            item_ok = False

        raw_uses = item.get("max_uses", 1)
        if isinstance(raw_uses, bool) or not isinstance(raw_uses, int) or not (1 <= raw_uses <= 10):
            errors.append(f"{prefix}.max_uses: 必须是 1~10 之间的正整数。")
            item_ok = False
            max_uses = 1
        else:
            max_uses = int(raw_uses)

        if item_ok:
            validated.append(
                {
                    "title": cleaned["title"],
                    "strategy_type": cleaned["strategy_type"],
                    "diagnosis": cleaned["diagnosis"],
                    "actionable_plan": cleaned["actionable_plan"],
                    "max_uses": max_uses,
                }
            )

    return validated, errors


def commit(s: dict[str, Any], payload: Any) -> bool:
    """Validate and commit ``meta.json``; retry up to 3 times on validation failure, then drop cleanly."""
    ms = s.setdefault("meta", empty())
    avoid_list = list(ms.get("avoid", []))
    validated, errors = _validate_meta_payload(payload, avoid_list)

    if errors or not validated:
        retries = int(ms.get("retries", 0))
        if retries < MAX_VALIDATION_RETRIES:
            ms["retries"] = retries + 1
            ms["feedback"] = "\n".join(f"- {e}" for e in errors)
        else:
            drop(s)
        return False

    best_id = s.get("lineage", {}).get("best_id")
    best_fit = s.get("best_fitness")

    for entry in validated:
        ms["seq"] = int(ms.get("seq", 0)) + 1
        gid = f"g{ms['seq']:02d}"
        ms["items"].append(
            {
                "id": gid,
                **entry,
                "used": 0,
                "completed_uses": 0,
                "anchor_id": best_id,
                "anchor_fitness": best_fit,
                "best_child_fitness": None,
                "outcome": "pending",
                "assigned_cands": [],
                "hit_new_best": False,
                "hit_improved_anchor": False,
            }
        )

    ms["requested"] = False
    ms["retries"] = 0
    ms["feedback"] = None
    watch = s.get("watch")
    if isinstance(watch, dict):
        watch["stall_count"] = 0
    return True


def drop(s: dict[str, Any]) -> None:
    """Drop an unrecoverable meta-guidance request cleanly so candidate minting resumes."""
    ms = s.setdefault("meta", empty())
    if ms.get("requested"):
        ms["dropped"] = int(ms.get("dropped", 0)) + 1
    ms["requested"] = False
    ms["retries"] = 0
    ms["feedback"] = None


def assign(s: dict[str, Any]) -> dict[str, Any] | None:
    """Assign the next available meta-guidance item (respecting ``max_uses``) or return ``None``."""
    ms = s.get("meta")
    if not isinstance(ms, dict):
        return None

    best_id = s.get("lineage", {}).get("best_id")
    best_fit = s.get("best_fitness")

    for item in ms.get("items", []):
        if isinstance(item, dict) and int(item.get("used", 0)) < int(item.get("max_uses", 1)):
            if int(item.get("used", 0)) == 0:
                if best_id is not None:
                    item["anchor_id"] = best_id
                if best_fit is not None:
                    item["anchor_fitness"] = best_fit
            item["used"] = int(item.get("used", 0)) + 1
            if item.get("outcome") == "pending":
                item["outcome"] = "active"
            return {
                "id": item["id"],
                "title": item["title"],
                "strategy_type": item["strategy_type"],
                "diagnosis": item["diagnosis"],
                "actionable_plan": item["actionable_plan"],
            }
    return None


def observe_candidate(s: dict[str, Any], cand: Mapping[str, Any]) -> None:
    """Record terminal candidate evaluation outcome against its assigned meta-guidance item."""
    g_ref = cand.get("guidance")
    if not isinstance(g_ref, Mapping) or not g_ref.get("id"):
        return
    ms = s.get("meta")
    if not isinstance(ms, dict):
        return

    gid = str(g_ref["id"])
    target: dict[str, Any] | None = None
    for item in ms.get("items", []):
        if isinstance(item, dict) and item.get("id") == gid:
            target = item
            break
    if target is None:
        return

    cid = str(cand.get("id") or "")
    assigned: list[str] = target.setdefault("assigned_cands", [])
    if cid and cid not in assigned:
        assigned.append(cid)
    target["completed_uses"] = int(target.get("completed_uses", 0)) + 1

    fit = cand.get("fitness")
    if isinstance(fit, (int, float)) and not isinstance(fit, bool):
        fval = float(fit)
        prev_child_best = target.get("best_child_fitness")
        if prev_child_best is None or fval > float(prev_child_best):
            target["best_child_fitness"] = fval

        if cand.get("achieved_new_best"):
            target["hit_new_best"] = True
        else:
            pfit = cand.get("parent_fitness")
            afit = target.get("anchor_fitness")
            ref_fit = pfit if pfit is not None else afit
            if ref_fit is not None and fval > float(ref_fit):
                target["hit_improved_anchor"] = True

    if target.get("hit_new_best"):
        target["outcome"] = "new_best"
    elif target.get("hit_improved_anchor"):
        target["outcome"] = "improved_anchor"
    elif int(target.get("completed_uses", 0)) >= int(target.get("max_uses", 1)):
        target["outcome"] = "no_gain"
        avoid_list: list[dict[str, Any]] = ms.setdefault("avoid", [])
        if not any(isinstance(a, Mapping) and a.get("id") == gid for a in avoid_list):
            avoid_list.append(
                {
                    "id": gid,
                    "title": target["title"],
                    "strategy_type": target["strategy_type"],
                    "diagnosis": target["diagnosis"],
                    "outcome": "no_gain",
                }
            )
    else:
        target["outcome"] = "active"
