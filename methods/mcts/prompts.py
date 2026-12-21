"""Expansion focuses, score formatters, and work-order brief builders for MCTS."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from grove.api import ContextProtocol

from . import tree

_NODE_ID_RE = re.compile(r"\b(n\d{4,})\b", re.IGNORECASE)

_EXPANSION_FOCUSES: tuple[str, ...] = (
    "核心算法与结构范式突破：从问题数学本质出发重构主干求解机制，探索高上限新结构",
    "启发式搜索与自适应控制：引入动态步长、分阶段逼近或智能剪枝策略提升收敛效率",
    "关键参数机制与数值鲁棒性：精细优化核心权衡参数、归一化尺度与边界稳定性",
    "局部精修与互补算子融合：在继承父节点优势主干的基础上叠加高精度局部改进",
)


def _clip_text(text: object, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _focus_title(focus: object) -> str:
    """The short title in front of the colon of an expansion focus."""
    text = str(focus or "")
    return text.split("：", 1)[0].strip() if "：" in text else text.strip()


def _start_label(inputs: Mapping[str, Any]) -> str:
    """What the root of the tree holds, as the lineage's root and the table's parent column name it."""
    initial = str(inputs.get("initial_program") or "").strip().replace("\\", "/")
    if initial:
        return initial.rsplit("/", 1)[-1]
    return "HEAD" if inputs.get("use_worktree") else str(inputs.get("artifact") or "起点")


def _node_name(node: Mapping[str, Any]) -> str:
    """What the node set out to do, as the panels call it."""
    focus = str(node.get("focus") or "").strip()
    if node.get("tag") == "user":
        return _clip_text(f"人工指定：{focus}", 40) if focus else "人工指定"
    return _focus_title(focus) or "扩展"


def _node_summary(node: Mapping[str, Any]) -> str:
    """What came of the node in the agent's words; its stage while there is nothing yet."""
    if node.get("state") == "failed":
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
        init_prog = str(ctx.inputs.get("initial_program") or "").strip()
        if init_prog:
            return [
                f"- 起始基准程序：请先阅读 `{ctx.paths.project_dir}/{init_prog}`"
                f"（相对项目路径 `{init_prog}`）理解接口与基线逻辑"
            ]
        return ["- 起始状态：顶层根节点扩展（无预设起始程序，直接按目标构建完整实现）"]

    p_visits = int(parent["visits"])
    p_mean_q = (float(parent["value_sum"]) / p_visits) if p_visits > 0 else 0.0
    lines = [
        f"- 父节点基线：`{parent_id}`（`{score_key}={_fmt_score(parent.get('raw_score'))}`，"
        f"子树访问 `n={p_visits}`，归一化均值 `Q={p_mean_q:.3f}`）"
    ]
    if use_wt:
        lines.append(
            f"- 代码工作树继承：当前独立 Git Worktree 已直接从父节点 `{parent_id}` 的提交快照检出，"
            f"主入口为 `{artifact}`"
        )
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
    lines = [f"\n### 同父节点（`{parent_id}`）下已有兄弟分支（严禁重复相同策略）"]
    if not siblings:
        lines.append("- （当前为该父节点下的首个子分支）")
        return lines
    for sib in siblings:
        sib_summary = str(sib.get("action_summary") or "").strip()
        if sib_summary:
            lines.append(
                f"- `{sib['id']}` (状态={sib['state']}, "
                f"{score_key}={_fmt_score(sib.get('raw_score'))}): {sib_summary}"
            )
        else:
            lines.append(
                f"- `{sib['id']}` (状态={sib['state']} 并行在途, 分配方向): "
                f"{sib.get('focus') or '并行差异化探索'}"
            )
    return lines


def build_implement_brief(ctx: ContextProtocol, node: Mapping[str, Any]) -> str:
    s = ctx.state
    inp = ctx.inputs
    tr = s["tree"]
    nodes = tr["nodes"]

    goal = str(inp["goal"])
    score_key = str(inp["score_key"])
    direction = str(inp["direction"])
    dir_desc = "最大化（越大越优）" if direction == "max" else "最小化（越小越优）"
    artifact = str(inp["artifact"])
    use_wt = bool(inp.get("use_worktree"))
    parent_id = str(node.get("parent") or "root")
    parent = nodes[parent_id]

    lines: list[str] = [
        f"### MCTS 树节点扩展任务：{node['id']}（深度 depth={node['depth']}，所属主分支={node['branch']}）",
        f"- 优化目标：{goal}",
        f"- 主评估指标：`{score_key}`（方向：`{direction}` — {dir_desc}）",
        f"- 当前全局最优：`{_fmt_score(s['best_score'])}`（节点 `{s['best_node_id'] or '暂无'}`）",
        *_parent_baseline_lines(
            ctx,
            parent_id,
            parent,
            score_key=score_key,
            artifact=artifact,
            use_wt=use_wt,
        ),
        (
            f"- 交付要求：在当前代码工作树内直接编辑 `{artifact}` 及相关模块并保持工作树整洁"
            if use_wt
            else f"- 交付要求：将完整可运行的新候选写入本任务目录的 `{artifact}`"
        ),
        "\n### 祖先演化轨迹（root -> 当前父节点）",
    ]

    if parent_id == "root":
        lines.append("- （当前为第 1 层顶层主分支起点）")
    else:
        for anc in tree.trajectory_from_root(tr, parent_id):
            anc_summary = str(anc.get("action_summary") or anc.get("focus") or "基线候选")
            lines.append(
                f"- `{anc['id']}` (depth={anc['depth']}, "
                f"{score_key}={_fmt_score(anc.get('raw_score'))}): {anc_summary}"
            )

    siblings = [nodes[cid] for cid in parent["children"] if cid != node["id"]]
    lines.extend(_siblings_lines(parent_id, siblings, score_key))

    lines.append("\n### 本节点扩展方向与差异化要求")
    if node.get("tag") == "user":
        lines.append(f"- 【人工优先指令】：{node.get('focus')}")
    else:
        lines.append(f"- 分配探索视角：{node.get('focus')}")
    lines.append(
        "- 请务必提出与上述所有同父兄弟分支有实质区分度的改进方案，"
        "并在完工调用 `grove_done` 时用精炼的一句话总结核心策略。"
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
    score_key = str(inp["score_key"])
    direction = str(inp["direction"])
    artifact = str(inp["artifact"])
    use_wt = bool(inp.get("use_worktree"))

    lines: list[str] = [
        f"### MCTS 树节点定点修复任务：{node['id']}（第 {node['attempt']}/{node['max_debug_attempts']} 次 debug）",
        f"- 优化目标：{inp['goal']}",
        f"- 主评估指标：`{score_key}`（方向：`{direction}`）",
        f"- 本节点原定策略：{node.get('action_summary') or node.get('focus') or '保持当前分支改进核心意图'}",
    ]
    if use_wt:
        lines.append(
            f"- 待修复代码位置：当前独立 Git Worktree 已从上一轮失败快照检出，请直接修复 `{artifact}` 及相关代码"
        )
    else:
        if node.get("artifact_path"):
            lines.append(f"- 上一轮失败代码路径：`{node['artifact_path']}`（请先阅读定位根因）")
        lines.append(f"- 修复交付路径：将修复后的完整代码写入本任务目录下的 `{artifact}`")

    lines.extend(
        [
            "\n### 评测报错与失败详情",
            error_msg,
            "\n### 修复要求",
            "- 精准修复导致报错或无效指标的缺陷，保留本分支的核心算法策略，",
            "完成后调用 `grove_done` 简要说明修复根因。",
        ]
    )
    return "\n".join(lines)
