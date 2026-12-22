"""Lineage-aware parent & cross-lineage reference selectors, mention parser, argv builder, and brief assembler."""

from __future__ import annotations

import math
import random
import re
from collections.abc import Mapping, Sequence
from typing import Any

from . import notes

DEFAULT_MAX_REFS = 2
DEFAULT_P_MIGRATE = 0.1
_CAND_MENTION_RE = re.compile(r"\bc(\d{4,})\b", re.IGNORECASE)


def _scored_candidates(s: dict[str, Any]) -> list[dict[str, Any]]:
    lin = s.get("lineage", {})
    if not isinstance(lin, Mapping):
        return []
    cands_map = lin.get("cands", {})
    if not isinstance(cands_map, Mapping):
        return []
    order_ids = lin.get("order") or list(cands_map.keys())
    scored: list[dict[str, Any]] = []
    for cid in order_ids:
        c = cands_map.get(cid)
        if not isinstance(c, dict):
            continue
        fit = c.get("fitness")
        if (
            c.get("outcome") in ("success", "repaired")
            and isinstance(fit, (int, float))
            and not isinstance(fit, bool)
            and math.isfinite(float(fit))
        ):
            scored.append(c)
    return scored


def _progress_temperature(s: dict[str, Any]) -> tuple[float, float]:
    minted = max(0, int(s.get("minted", 0)))
    budget = max(1, int(s.get("max_total_tasks", 50)))
    progress = min(1.0, max(0.0, minted / float(budget)))
    # Smooth annealing from early exploration (0.45) to late exploitation (0.10)
    tau = max(0.08, 0.45 * (1.0 - 0.78 * progress))
    return progress, tau


def _weighted_pick(items: Sequence[Any], weights: Sequence[float], rng: random.Random) -> Any:
    total = sum(weights)
    if total <= 0.0 or not math.isfinite(total):
        return items[int(rng.random() * len(items)) % len(items)]
    target = rng.random() * total
    acc = 0.0
    for item, w in zip(items, weights, strict=True):
        acc += w
        if target <= acc:
            return item
    return items[-1]


def _boltzmann_pick(
    cands: Sequence[dict[str, Any]],
    *,
    min_fit: float,
    max_fit: float,
    tau: float,
    rng: random.Random,
) -> dict[str, Any]:
    if len(cands) == 1:
        return cands[0]
    span = max_fit - min_fit
    utilities: list[float] = []
    for c in cands:
        q = (float(c["fitness"]) - min_fit) / span if span > 1e-12 else 1.0
        utilities.append(q)
    u_max = max(utilities)
    weights = [math.exp((u - u_max) / max(0.05, tau)) for u in utilities]
    return _weighted_pick(cands, weights, rng)


def parent(
    s: dict[str, Any],
    rng: random.Random,
    guidance: Mapping[str, Any] | None = None,
) -> str | None:
    """Select evolutionary parent candidate ID using deterministic ``rng``.

    - Returns ``None`` when the scored archive is empty.
    - When ``guidance`` is assigned, anchors strictly on the current global best candidate.
    - Otherwise combines lineage-share allocation (lineage elite quality + lineage UCB)
      with intra-lineage rank, local UCB visit bonus, elite protection, and progress-annealed temperature.
    """
    scored = _scored_candidates(s)
    if not scored:
        return None

    # Best candidate anchor (tie-breaking on earliest candidate order)
    best_cand = max(scored, key=lambda c: float(c["fitness"]))
    lin_best_id = s.get("lineage", {}).get("best_id")
    if isinstance(lin_best_id, str):
        for c in scored:
            if c["id"] == lin_best_id:
                best_cand = c
                break

    if guidance is not None:
        return str(best_cand["id"])

    if len(scored) == 1:
        return str(scored[0]["id"])

    progress, tau = _progress_temperature(s)
    fits = [float(c["fitness"]) for c in scored]
    min_f, max_f = min(fits), max(fits)
    span_f = max_f - min_f

    def norm_q(c: Mapping[str, Any]) -> float:
        return (float(c["fitness"]) - min_f) / span_f if span_f > 1e-12 else 1.0

    # Group scored candidates by lineage lane in deterministic order
    by_lane: dict[str, list[dict[str, Any]]] = {}
    lane_keys: list[str] = []
    for c in scored:
        lid = str(c.get("lane") or c["id"])
        if lid not in by_lane:
            by_lane[lid] = []
            lane_keys.append(lid)
        by_lane[lid].append(c)

    # Step 1: Lineage-share allocation across scored lineages
    lane_masses = {
        lid: sum(1 + int(c.get("children_visits", 0)) for c in by_lane[lid])
        for lid in lane_keys
    }
    total_mass = sum(lane_masses.values())
    ucb_scale = 0.25 * (1.0 - 0.55 * progress)

    lane_scores: list[float] = []
    for lid in lane_keys:
        lcands = by_lane[lid]
        best_q = max(norm_q(c) for c in lcands)
        ucb_bonus = ucb_scale * math.sqrt(math.log(1.0 + total_mass) / float(lane_masses[lid]))
        lane_scores.append(best_q + ucb_bonus)

    max_ls = max(lane_scores)
    lane_weights = [math.exp((ls - max_ls) / tau) for ls in lane_scores]
    chosen_lane = str(_weighted_pick(lane_keys, lane_weights, rng))

    # Step 2: Intra-lineage rank + local UCB + elite protection
    lane_pool = list(by_lane[chosen_lane])
    if len(lane_pool) == 1:
        return str(lane_pool[0]["id"])

    lane_pool.sort(key=lambda c: float(c["fitness"]), reverse=True)
    m = len(lane_pool)
    lane_visit_total = lane_masses[chosen_lane]
    local_ucb_scale = 0.18 * (1.0 - 0.60 * progress)

    cand_utils: list[float] = []
    for rank_idx, c in enumerate(lane_pool):
        q_val = norm_q(c)
        rank_score = 1.0 - (rank_idx / float(max(1, m - 1)))
        visits = 1 + int(c.get("children_visits", 0))
        loc_ucb = local_ucb_scale * math.sqrt(math.log(1.0 + lane_visit_total) / float(visits))
        elite_boost = 0.35 if rank_idx == 0 else (0.12 if rank_idx == 1 else 0.0)
        cand_utils.append(0.60 * q_val + 0.40 * rank_score + loc_ucb + elite_boost)

    max_cu = max(cand_utils)
    cand_weights = [math.exp((cu - max_cu) / tau) for cu in cand_utils]
    chosen_cand = _weighted_pick(lane_pool, cand_weights, rng)
    return str(chosen_cand["id"])


def references(
    s: dict[str, Any],
    parent_id: str | None,
    rng: random.Random,
    *,
    max_refs: int = DEFAULT_MAX_REFS,
    p_migrate: float = DEFAULT_P_MIGRATE,
) -> list[str]:
    """Select secondary inspiration candidate IDs with ``p_migrate = 0.1`` cross-lineage migration.

    - ``parent_id`` is excluded (it is already the primary anchor).
    - External migration pool strictly restricts each foreign lineage to its **top-2 elites**.
    - For each reference slot, migrates from external top-2 elites with probability ``p_migrate``,
      otherwise Boltzmann-samples within ``parent_id``'s own lineage.
    - Orders intra-lineage references first, followed by migrated external references.
    """
    if not parent_id or max_refs <= 0:
        return []

    cands_map = s.get("lineage", {}).get("cands", {})
    if not isinstance(cands_map, Mapping) or parent_id not in cands_map:
        return []

    parent_cand = cands_map[parent_id]
    parent_lane = str(parent_cand.get("lane") or parent_id)

    scored = [c for c in _scored_candidates(s) if c["id"] != parent_id]
    if not scored:
        return []

    _, tau = _progress_temperature(s)
    fits = [float(c["fitness"]) for c in scored]
    min_f, max_f = min(fits), max(fits)

    intra_pool = [c for c in scored if str(c.get("lane") or c["id"]) == parent_lane]

    ext_by_lane: dict[str, list[dict[str, Any]]] = {}
    ext_lane_order: list[str] = []
    for c in scored:
        lid = str(c.get("lane") or c["id"])
        if lid == parent_lane:
            continue
        if lid not in ext_by_lane:
            ext_by_lane[lid] = []
            ext_lane_order.append(lid)
        ext_by_lane[lid].append(c)

    # Top-2 primary elites per external lineage + best Stepping-Stone (secondary/cost breakthrough) if distinct
    sec_dirs: Mapping[str, str] = s.get("secondary_directions") or {}
    external_elites: list[dict[str, Any]] = []
    for lid in ext_lane_order:
        lane_cands = sorted(ext_by_lane[lid], key=lambda c: float(c["fitness"]), reverse=True)
        chosen_lane_elites = list(lane_cands[:2])
        chosen_ids = {c["id"] for c in chosen_lane_elites}
        for skey, sdir in sec_dirs.items():
            with_sec = [
                c
                for c in lane_cands
                if isinstance((c.get("metrics") or {}).get(skey), (int, float))
                and not isinstance((c.get("metrics") or {}).get(skey), bool)
            ]
            if with_sec:
                best_ss = (
                    min(with_sec, key=lambda c: float(c["metrics"][skey]))
                    if sdir == "min"
                    else max(with_sec, key=lambda c: float(c["metrics"][skey]))
                )
                if best_ss["id"] not in chosen_ids:
                    best_ss["is_stepping_stone"] = True
                    chosen_lane_elites.append(best_ss)
                    chosen_ids.add(best_ss["id"])
        external_elites.extend(chosen_lane_elites)

    picked_ids: set[str] = set()
    intra_refs: list[str] = []
    migrated_refs: list[str] = []

    for _ in range(max_refs):
        avail_intra = [c for c in intra_pool if c["id"] not in picked_ids]
        avail_ext = [c for c in external_elites if c["id"] not in picked_ids]
        if not avail_intra and not avail_ext:
            break

        want_migrate = rng.random() < p_migrate
        if want_migrate and avail_ext:
            chosen = _boltzmann_pick(avail_ext, min_fit=min_f, max_fit=max_f, tau=tau, rng=rng)
            cid = str(chosen["id"])
            picked_ids.add(cid)
            migrated_refs.append(cid)
        elif avail_intra:
            chosen = _boltzmann_pick(avail_intra, min_fit=min_f, max_fit=max_f, tau=tau, rng=rng)
            cid = str(chosen["id"])
            picked_ids.add(cid)
            intra_refs.append(cid)

    return intra_refs + migrated_refs


def mentioned(s: dict[str, Any], text: str) -> str | None:
    """Parse an explicit candidate mention (e.g. ``c0001``) from user ``Note`` text, or fall back to ``best_id``."""
    cands_map = s.get("lineage", {}).get("cands", {})
    if not isinstance(cands_map, Mapping):
        return None

    for match in _CAND_MENTION_RE.finditer(text or ""):
        raw_digits = match.group(1)
        exact_key = f"c{raw_digits.lower()}"
        norm_key = f"c{int(raw_digits):04d}"
        if exact_key in cands_map:
            return exact_key
        if norm_key in cands_map:
            return norm_key

    best_id = s.get("lineage", {}).get("best_id")
    return str(best_id) if (isinstance(best_id, str) and best_id in cands_map) else None


def evaluate_argv(evaluator: Sequence[str], artifact_file: str) -> list[str]:
    """Substitute ``$ARTIFACT`` in ``evaluator`` argv while preserving ``$OUTPUT_JSON`` for runtime binding."""
    art = str(artifact_file)
    return [str(arg).replace("$ARTIFACT", art) for arg in evaluator]


def _brief_mode_lines(cand: Mapping[str, Any], error: str | None) -> list[str]:
    cid = str(cand.get("id") or "c0000")
    attempt_no = int(cand.get("attempt", 1))
    max_att = int(cand.get("max_attempts", 3))
    if error is not None:
        lines = [
            f"## 模式：定点调试修复（TARGETED DEBUG MODE · 候选 `{cid}` · 第 {attempt_no}/{max_att} 次尝试）",
            "上一轮代码在客观评测或交付检查中失败。请定位并修复下述具体缺陷，"
            "**严禁推倒重写无关模块，严禁使用 `try ... except Exception:` 静默吞掉异常退回父代结果**！",
            "",
            "### 本次失败详情",
            f"```text\n{error.strip()}\n```",
        ]
        if cand.get("file"):
            lines.append(f"- 上一轮代码快照位置：`{cand['file']}`")
        return lines

    phase_label = "初始正交探索（Root Phase）" if cand.get("root") else "谱系演化变异（Evolution Phase）"
    return [
        f"## 模式：候选程序生成与演化（IMPLEMENT MODE · 候选 `{cid}` · {phase_label}"
        f" · 第 {attempt_no}/{max_att} 次尝试）",
        "请结合优化目标、锚点父代、参考实现与历史经验，完整实现核心优化策略（**严禁使用静默异常回退父代的伪实现**）。",
    ]


def _brief_lineage_lines(
    cand: Mapping[str, Any],
    cands_map: Mapping[str, Any],
    *,
    use_wt: bool,
) -> list[str]:
    parent_id = cand.get("parent")
    refs = list(cand.get("refs") or [])
    if not parent_id and not refs:
        return []

    lines: list[str] = ["", "## 锚点父代与参考实现"]
    if isinstance(parent_id, str) and parent_id in cands_map:
        pc = cands_map[parent_id]
        metrics_tail = f"，指标 `{pc.get('metrics')}`" if pc.get("metrics") else ""
        lines.append(
            f"- **主父代（Primary Parent）`{parent_id}`**"
            f"（谱系 `{pc.get('lane')}`，评分 `{pc.get('fitness')}`{metrics_tail}）"
        )
        if use_wt and pc.get("last_code_task"):
            lines.append(f"  - 父代永久变更补丁：`.grove/runs/$GROVE_RUN_ID/tasks/{pc['last_code_task']}/patch.diff`")
        elif pc.get("file"):
            lines.append(f"  - 父代代码路径：`{pc['file']}`")
        if pc.get("last_summary"):
            lines.append(f"  - 父代改动摘要：{pc['last_summary']}")
        if pc.get("commit_summary"):
            lines.append(f"  - 父代 Git 变更统计：{pc['commit_summary']}")

    for r_idx, ref_item in enumerate(refs, start=1):
        r_str = str(ref_item)
        if r_str in cands_map:
            rc = cands_map[r_str]
            cross = "跨谱系精英迁移" if rc.get("lane") != cand.get("lane") else "同谱系参考"
            if use_wt and rc.get("last_code_task"):
                ref_loc = f"，变更补丁：`.grove/runs/$GROVE_RUN_ID/tasks/{rc['last_code_task']}/patch.diff`"
            elif rc.get("file"):
                ref_loc = f"，代码路径：`{rc['file']}`"
            else:
                ref_loc = ""
            lines.append(f"- **参考候选 #{r_idx} `{r_str}`**（{cross}，评分 `{rc.get('fitness')}`{ref_loc}）")
        else:
            lines.append(f"- **起始参考程序**：`{r_str}`（可在宿主项目目录只读查阅）")
    return lines


def _brief_notes_lines(picked_notes: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    strat_notes = picked_notes.get("strategies", [])
    err_notes = picked_notes.get("errors", [])
    if strat_notes:
        lines.extend(["", "## 历史蒸馏策略经验（Distilled Strategy Notes）"])
        for sn in strat_notes:
            cat_badge = "正向借鉴" if sn.get("category") == "positive" else "退步规避"
            lines.append(
                f"- **[{cat_badge}] {sn.get('title')}** (置信度 {sn.get('confidence')}): "
                f"{sn.get('lesson')} → **行动建议**：{sn.get('actionable_guidance')}"
            )
    if err_notes:
        lines.extend(["", "## 近期故障防呆清单（Recent Error Guardrails）"])
        lines.extend(
            f"- **[故障防呆] {en.get('title')}**: {en.get('lesson')}"
            f" → **规避措施**：{en.get('actionable_guidance')}"
            for en in err_notes
        )
    return lines


def brief(
    s: dict[str, Any],
    inputs: Mapping[str, Any],
    cand: Mapping[str, Any],
    *,
    error: str | None = None,
    rng: random.Random | None = None,
) -> str:
    """Assemble a self-contained, uniform-shape work-order brief for ``executor`` (implement & debug)."""
    cid = str(cand.get("id") or "c0000")
    attempt_no = int(cand.get("attempt", 1))
    eff_rng = rng if rng is not None else random.Random(f"evotrias-brief:{cid}:{attempt_no}")

    use_wt = bool(s.get("research_mode") or inputs.get("use_worktree", False))
    rmode = bool(s.get("research_mode"))
    artifact = str(inputs.get("artifact") or "solution.py")
    rctx = s.get("research_ctx") if isinstance(s.get("research_ctx"), Mapping) else None
    goal = str(inputs.get("goal") or "").strip() or str(
        ((rctx or {}).get("limits") or {}).get("title") or "参见下方 research.md 任务目标与约束"
    )

    raw_cands = s.get("lineage", {}).get("cands", {})
    cands_map = raw_cands if isinstance(raw_cands, Mapping) else {}

    lines = _brief_mode_lines(cand, error)
    lines.extend(["", "## 优化目标与交付方式", f"- **核心目标**：{goal}"])
    if rmode:
        sk = str(s.get("effective_score_key") or inputs.get("score_key") or "fitness")
        sdir = str(s.get("effective_direction") or inputs.get("direction") or "max")
        lines.append(f"- **主优化指标**：`{sk}`（方向：`{sdir}`）")
        lines.append(
            "- **统一科研契约工作树模式**：直接在当前隔离 Git Worktree 中修改源码（严禁残留未跟踪临时文件，"
            "严禁改动冻结的 `fixed_paths`），并在本任务目录写入 `debrief.json`"
            "（`{\"action\": \"evaluate\"|\"abandon\", \"bottleneck\": \"...\", "
            "\"hypothesis\": \"...\", \"report\": \"...\"}`）。"
        )
        if rctx is not None:
            lines.append(f"- **预测量基线（`baseline/result.json`）**：`{rctx.get('baseline')}`")
            if rctx.get("baseline_std"):
                lines.append(f"- **基线种子底噪 $\\sigma_0$**：`{rctx['baseline_std']}`")
            if rctx.get("fixed"):
                lines.append(f"- **冻结只读路径**：`{rctx['fixed']}`")
            if str(inputs.get("guidance") or "").strip():
                lines.append(f"- **初始研究指导**：{str(inputs['guidance']).strip()}")
            body = str(rctx.get("research_body") or "").strip()
            if body:
                lines.extend(["", "## 研究任务与 Profiling 约束（`research.md`）", body[:2400]])
    elif use_wt:
        lines.append(
            f"- **多文件工作树模式（`use_worktree: true`）**：直接在当前任务隔离 Git 工作树中修改代码"
            f"（主入口提示：`{artifact}`），严禁触碰受保护的评测脚本。"
        )
    else:
        lines.append(
            f"- **单文件产物模式（`use_worktree: false`）**：将完整可运行的候选程序写入本任务目录下的 `{artifact}`。"
        )

    guidance = cand.get("guidance")
    direction = cand.get("direction")
    if isinstance(guidance, Mapping) and guidance.get("title"):
        lines.extend(
            [
                "",
                f"## 破局元指导（Meta-Guidance `{guidance.get('id', '')}` · 必须忠实落地）",
                f"- **策略标题**：{guidance.get('title')}",
                f"- **策略维度**：`{guidance.get('strategy_type', '')}`",
                f"- **停滞诊断**：{guidance.get('diagnosis', '')}",
                f"- **执行方案**：{guidance.get('actionable_plan', '')}",
            ]
        )
    elif isinstance(direction, str) and direction.strip():
        lines.extend(["", "## 本轮演化方向", direction.strip()])

    lines.extend(_brief_lineage_lines(cand, cands_map, use_wt=use_wt))

    parent_id = cand.get("parent")
    anchor_for_notes = str(parent_id) if isinstance(parent_id, str) else str(cand.get("lane") or cid)
    picked_notes = notes.select_for_brief(s, anchor_id=anchor_for_notes, rng=eff_rng)
    lines.extend(_brief_notes_lines(picked_notes))
    return "\n".join(lines)
