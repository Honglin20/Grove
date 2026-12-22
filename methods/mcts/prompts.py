"""First-principles inquiry slots, causal trajectory builders, and scoring helpers for MCTS."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol

from . import tree

_NODE_ID_RE = re.compile(r"\b(n\d{4,})\b", re.IGNORECASE)

_EXPANSION_FOCUSES: tuple[str, ...] = (
    "主瓶颈因果突破：基于父节点实测与 Profiling 证据锁定第一物理瓶颈，提出可证伪的结构改造假设",
    "关键路径与拓扑精简：消减或融合非关键计算/访存路径，在保护主指标的前提下突破效率或时延约束",
    "表征容量重分配：将低敏感度模块的冗余容量迁移至高敏感度瓶颈阶段（或在低时延踏脚石骨架上恢复精度）",
    "正交机制与单变量消融：探索与兄弟节点完全正交的结构假设，建立超越种子底噪的清晰因果归因",
)


def is_research_contract(inputs: Mapping[str, Any]) -> bool:
    ev = inputs.get("evaluator") or ()
    return "{output_dir}" in [str(x) for x in ev]


def effective_score_key(ctx: ContextProtocol) -> str:
    return str(ctx.state.get("effective_score_key") or ctx.inputs.get("score_key") or "fitness")


def effective_direction(ctx: ContextProtocol) -> str:
    return str(ctx.state.get("effective_direction") or ctx.inputs.get("direction") or "max")


def effective_use_worktree(ctx: ContextProtocol) -> bool:
    return bool(ctx.state.get("research_mode") or ctx.inputs.get("use_worktree"))


def effective_max_total(ctx: ContextProtocol) -> int:
    rctx = ctx.state.get("research_ctx")
    if isinstance(rctx, Mapping):
        lim = (rctx.get("limits") or {}).get("max_proposals")
        if isinstance(lim, int) and lim > 0:
            return lim
    return max(0, int(ctx.inputs["max_total_tasks"]))


def _clip_text(text: object, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _focus_title(focus: object) -> str:
    text = str(focus or "")
    return text.split("：", 1)[0].strip() if "：" in text else text.strip()


def _start_label(inputs: Mapping[str, Any]) -> str:
    if is_research_contract(inputs):
        return str(inputs.get("baseline_dir") or "baseline")
    initial = str(inputs.get("initial_program") or "").strip().replace("\\", "/")
    if initial:
        return initial.rsplit("/", 1)[-1]
    return "HEAD" if inputs.get("use_worktree") else str(inputs.get("artifact") or "起点")


def _node_name(node: Mapping[str, Any]) -> str:
    focus = str(node.get("focus") or "").strip()
    if node.get("tag") == "user":
        return _clip_text(f"人工指定：{focus}", 40) if focus else "人工指定"
    prefix = "🪨踏脚石·" if node.get("is_stepping_stone") else ""
    return _clip_text(f"{prefix}{_focus_title(focus) or '扩展'}", 40)


def _node_summary(node: Mapping[str, Any]) -> str:
    if node.get("state") == "failed":
        if node.get("outcome") == "abandoned":
            return _clip_text(f"主动止损：{node.get('action_summary') or node.get('last_error') or '已放弃'}", 120)
        return _clip_text(node.get("last_error") or "失败", 120)
    if str(node.get("action_summary") or "").strip():
        return _clip_text(node["action_summary"], 120)
    stage = str(node.get("stage") or "")
    if stage == "debug":
        return f"调试中（第 {int(node.get('attempt', 0))}/{int(node.get('max_debug_attempts', 0))} 次）"
    if stage == "evaluate":
        return "评测中"
    return "实现中"


def _extract_valid_score(output_json: Mapping[str, Any], score_key: str) -> float | None:
    raw = output_json.get(score_key)
    if raw is None and isinstance(output_json.get("metrics"), Mapping):
        m_obj = output_json["metrics"]
        if isinstance(m_obj.get("primary"), Mapping):
            raw = m_obj["primary"].get(score_key)
        if raw is None:
            raw = m_obj.get(score_key)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    return val if math.isfinite(val) else None


def _is_better(candidate_score: float, incumbent_score: float | None, direction: str) -> bool:
    if incumbent_score is None:
        return True
    if direction == "min":
        return candidate_score < incumbent_score
    return candidate_score > incumbent_score


def _fmt_score(val: float | None) -> str:
    if val is None or not math.isfinite(float(val)):
        return "—"
    return f"{float(val):.6g}"


def _research_block_lines(ctx: ContextProtocol) -> list[str]:
    rctx = ctx.state.get("research_ctx")
    if not isinstance(rctx, Mapping):
        return []
    lines = ["\n### 基线实测证据、种子底噪与冻结边界"]
    if isinstance(rctx.get("baseline"), Mapping):
        lines.append(f"- 预测量基线（`baseline/result.json`）：`{json.dumps(rctx['baseline'], ensure_ascii=False)}`")
    std_map = rctx.get("baseline_std")
    if isinstance(std_map, Mapping) and std_map:
        std_txt = ", ".join(f"{k}: ±{float(v):.4g}" for k, v in std_map.items())
        lines.append(f"- 基线随机种子底噪 $\\sigma_0$：{std_txt}（结构改进幅度需显著大于底噪）")
    fixed = rctx.get("fixed")
    if isinstance(fixed, Sequence) and fixed:
        lines.append(f"- 冻结只读路径（严禁改动）：`{', '.join(str(x) for x in fixed)}`")
    guidance = str(ctx.inputs.get("guidance") or "").strip()
    if guidance:
        lines.append(f"- 初始研究指导：{guidance}")
    body = str(rctx.get("research_body") or "").strip()
    if body:
        lines.append(f"\n### 研究任务与 Profiling 约束（`research.md`）\n{body[:2400]}")
    return lines


def _parent_baseline_lines(
    ctx: ContextProtocol,
    parent_id: str,
    parent: Mapping[str, Any],
    *,
    score_key: str,
    artifact: str,
    use_wt: bool,
) -> list[str]:
    if parent_id == "root":
        if ctx.state.get("research_mode"):
            b_sc = _fmt_score(ctx.state.get("baseline_score"))
            return [
                f"- 顶层根节点基线（`HEAD`）：预测量 `{score_key}={b_sc}`，当前独立 Git Worktree 已从 `HEAD` 检出"
            ]
        init_prog = str(ctx.inputs.get("initial_program") or "").strip()
        if init_prog:
            return [
                f"- 起始基准程序：请先阅读 `{ctx.paths.project_dir}/{init_prog}`"
                f"（相对项目路径 `{init_prog}`）理解接口与基线逻辑"
            ]
        return ["- 起始状态：顶层根节点扩展（无预设起始程序，直接按目标构建完整实现）"]

    p_visits = int(parent["visits"])
    p_mean_q = (float(parent["value_sum"]) / p_visits) if p_visits > 0 else 0.0
    ss_tag = (
        " · 【多目标踏脚石节点：保持其低成本/低时延骨架优势并补强主指标！】"
        if parent.get("is_stepping_stone")
        else ""
    )
    lines = [
        f"- 父节点基线：`{parent_id}`（`{score_key}={_fmt_score(parent.get('raw_score'))}`，"
        f"子树访问 `n={p_visits}`，归一化均值 `Q={p_mean_q:.3f}`）{ss_tag}"
    ]
    if parent.get("metrics"):
        lines.append(f"- 父节点多维指标明细：`{json.dumps(parent['metrics'], ensure_ascii=False)}`")
    if use_wt:
        lines.append(f"- 代码工作树继承：当前独立 Git Worktree 已直接从父节点 `{parent_id}` 的提交快照检出")
    elif parent.get("artifact_path"):
        lines.append(
            f"- 父节点代码文件：请先读取 `{parent['artifact_path']}`，"
            f"在其基础上演进并将新实现写入本任务目录下的 `{artifact}`"
        )
    return lines


def _siblings_lines(
    parent_id: str,
    siblings: Sequence[Mapping[str, Any]],
    score_key: str,
) -> list[str]:
    lines = [f"\n### 同父节点（`{parent_id}`）下已有兄弟分支（严禁重复相同假设）"]
    if not siblings:
        lines.append("- （当前为该父节点下的首个子分支）")
        return lines
    for sib in siblings:
        sib_summary = str(sib.get("hypothesis") or sib.get("action_summary") or "").strip()
        outcome_lbl = "主动止损" if sib.get("outcome") == "abandoned" else str(sib.get("state"))
        if sib_summary:
            lines.append(
                f"- `{sib['id']}` (状态={outcome_lbl}, "
                f"{score_key}={_fmt_score(sib.get('raw_score'))}): {sib_summary}"
            )
        else:
            lines.append(
                f"- `{sib['id']}` (状态={outcome_lbl} 并行在途, 调查视角): "
                f"{sib.get('focus') or '并行正交探索'}"
            )
    return lines


def build_implement_brief(ctx: ContextProtocol, node: Mapping[str, Any]) -> str:
    s = ctx.state
    inp = ctx.inputs
    tr = s["tree"]
    nodes = tr["nodes"]

    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    dir_desc = "最大化（越大越优）" if direction == "max" else "最小化（越小越优）"
    artifact = str(inp["artifact"])
    use_wt = effective_use_worktree(ctx)
    rmode = bool(s.get("research_mode"))
    goal = str(inp.get("goal") or "").strip() or str(
        ((s.get("research_ctx") or {}).get("limits") or {}).get("title") or "参见下方 research.md 任务目标与约束"
    )
    parent_id = str(node.get("parent") or "root")
    parent = nodes[parent_id]

    lines: list[str] = [
        f"### MCTS 第一性原理树节点扩展：{node['id']}（深度 depth={node['depth']}，主分支={node['branch']}）",
        f"- 优化目标：{goal}",
        f"- 主评估指标：`{score_key}`（方向：`{direction}` — {dir_desc}）",
        f"- 当前全局最优：`{_fmt_score(s['best_score'])}`（节点 `{s['best_node_id'] or 'baseline'}`）",
        *_parent_baseline_lines(
            ctx,
            parent_id,
            parent,
            score_key=score_key,
            artifact=artifact,
            use_wt=use_wt,
        ),
    ]
    if rmode:
        lines.append(
            "- 交付要求：在当前 Git Worktree 内完成干净的结构修改（不留任何未跟踪临时文件），"
            "并在本任务目录写入 `debrief.json`（`{\"action\": \"evaluate\"|\"abandon\", "
            "\"bottleneck\": \"...\", \"hypothesis\": \"...\", \"report\": \"...\"}`）"
        )
    else:
        lines.append(
            f"- 交付要求：在当前代码工作树内直接编辑 `{artifact}` 及相关模块并保持工作树整洁"
            if use_wt
            else f"- 交付要求：将完整可运行的新候选写入本任务目录的 `{artifact}`"
        )
    lines.extend(_research_block_lines(ctx))
    lines.append("\n### 祖先因果假设与指标轨迹（root -> 当前父节点）")

    if parent_id == "root":
        lines.append("- （当前为第 1 层顶层主分支起点）")
    else:
        for anc in tree.trajectory_from_root(tr, parent_id):
            anc_hyp = str(anc.get("hypothesis") or anc.get("action_summary") or anc.get("focus") or "基线候选")
            m_extra = f", metrics={json.dumps(anc['metrics'], ensure_ascii=False)}" if anc.get("metrics") else ""
            ss_mark = " [踏脚石]" if anc.get("is_stepping_stone") else ""
            lines.append(
                f"- `{anc['id']}`{ss_mark} (depth={anc['depth']}, "
                f"{score_key}={_fmt_score(anc.get('raw_score'))}{m_extra}): {anc_hyp}"
            )

    siblings = [nodes[cid] for cid in parent["children"] if cid != node["id"]]
    lines.extend(_siblings_lines(parent_id, siblings, score_key))

    lines.append("\n### 本节点正交假设槽位与打卡要求")
    if node.get("tag") == "user":
        lines.append(f"- 【人工优先指令】：{node.get('focus')}")
    else:
        lines.append(f"- 分配调查视角：{node.get('focus')}")
    lines.append(
        "- 请基于真实瓶颈证据提出与上述同父兄弟分支严格正交的可证伪结构假设，"
        "完工调用 `grove_done` 时用一句话总结所针对的瓶颈与因果改动。"
    )

    if node.get("last_error"):
        lines.append(f"\n### 上一轮交付异常提示（请一并规避）\n{node['last_error']}")

    return "\n".join(lines)


def build_debug_brief(
    ctx: ContextProtocol,
    node: Mapping[str, Any],
    error_msg: str,
) -> str:
    inp = ctx.inputs
    score_key = effective_score_key(ctx)
    direction = effective_direction(ctx)
    artifact = str(inp["artifact"])
    use_wt = effective_use_worktree(ctx)
    rmode = bool(ctx.state.get("research_mode"))
    goal = str(inp.get("goal") or "").strip() or "参见 research.md 契约修复候选"

    lines: list[str] = [
        f"### MCTS 树节点定点修复任务：{node['id']}（第 {node['attempt']}/{node['max_debug_attempts']} 次 debug）",
        f"- 优化目标：{goal}",
        f"- 主评估指标：`{score_key}`（方向：`{direction}`）",
        f"- 本节点原定因果假设：{node.get('hypothesis') or node.get('action_summary') or node.get('focus')}",
    ]
    if use_wt:
        lines.append("- 待修复代码位置：当前独立 Git Worktree 已从上一轮失败快照检出，请直接修复并清理残留临时文件")
    else:
        if node.get("artifact_path"):
            lines.append(f"- 上一轮失败代码路径：`{node['artifact_path']}`（请先阅读定位根因）")
        lines.append(f"- 修复交付路径：将修复后的完整代码写入本任务目录下的 `{artifact}`")

    lines.extend(
        [
            "\n### 评测报错与失败详情",
            error_msg[:2000],
            "\n### 修复要求",
            "- 精准修复导致报错、脏工作树或无效指标的缺陷，保留本分支的核心因果结构假设，",
            (
                "- 更新 `<task_dir>/debrief.json` 后调用 `grove_done` 说明修复根因。"
                if rmode
                else "- 完成后调用 `grove_done` 简要说明修复根因。"
            ),
        ]
    )
    return "\n".join(lines)
