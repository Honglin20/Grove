"""Pure synchronous Grove v3.1 state machine for Parallel MCTS (UCT + Virtual Loss)."""

from __future__ import annotations

import math
import re
from typing import Any, Mapping

from grove.api import (
    Action,
    Attention,
    ContextProtocol,
    Event,
    Finish,
    Method,
    Note,
    Resumed,
    Started,
    Task,
    TaskDone,
    TaskFailed,
)

from . import tree

_NODE_ID_RE = re.compile(r"\b(n\d{4,})\b", re.IGNORECASE)
_PROGRESS_SAMPLE_CAP = 950
_NODE_SAMPLE_CAP = 1950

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


def _downsample_indices(total: int, cap: int, must_keep: set[int]) -> list[int]:
    """Deterministically select at most ``cap`` sorted indices in ``[0, total - 1]``."""
    if total <= cap:
        return list(range(total))
    chosen: set[int] = {0, total - 1}
    for idx in must_keep:
        if 0 <= idx < total and len(chosen) < cap:
            chosen.add(idx)
    remaining = cap - len(chosen)
    if remaining > 0:
        step = (total - 1) / float(remaining + 1)
        for k in range(1, remaining + 1):
            cand = min(total - 1, max(0, int(round(k * step))))
            chosen.add(cand)
        if len(chosen) < cap:
            for idx in range(total):
                if idx not in chosen:
                    chosen.add(idx)
                    if len(chosen) >= cap:
                        break
    return sorted(chosen)[:cap]


class MCTS(Method):
    """Parallel Monte Carlo Tree Search method with scale-invariant UCT and Virtual Loss."""

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state

        if isinstance(event, Started):
            s.clear()
            s.update(
                tree=tree.new_tree(),
                inserts=[],
                minted=0,
                completed=0,
                best_score=None,
                best_node_id=None,
                baseline_score=None,
                attempts_log=[],
                bare=0,
                reevaluate=None,
            )
            ctx.headline(
                f"MCTS 0/{ctx.inputs['max_total_tasks']} · 初始化并行搜索树",
                notify=False,
            )
            return self.refill(ctx)

        if isinstance(event, Note):
            note_txt = event.text.strip()
            if note_txt:
                s["inserts"].append(note_txt)
                ctx.log(f"Queued user Note for MCTS expansion: {note_txt}")
            return self.refill(ctx)

        if isinstance(event, Resumed):
            nid = s.get("reevaluate")
            s["reevaluate"] = None
            nodes = s["tree"]["nodes"]
            if isinstance(nid, str) and nid in nodes and nid != "root":
                reeval_task = self._make_evaluate_task(ctx, nodes[nid])
                extra = self.refill(ctx)
                return [reeval_task, *[a for a in extra if isinstance(a, Task)]]
            return self.refill(ctx)

        task_name = event.task.name
        node_id = str(event.task.meta.get("node") or "")
        nodes = s["tree"]["nodes"]
        if not node_id or node_id not in nodes or node_id == "root":
            raise RuntimeError(f"MCTS received event for unknown search node {node_id!r} (task={task_name!r})")
        node = nodes[node_id]

        if task_name in ("implement", "debug"):
            if isinstance(event, TaskFailed):
                return self._handle_failure(
                    ctx,
                    node,
                    f"代码交付失败：{event.error}",
                )

            node["code_task_id"] = event.task.id
            summary_clean = event.summary.strip()
            if summary_clean:
                if task_name == "implement" or not node.get("action_summary"):
                    node["action_summary"] = summary_clean
                elif summary_clean not in str(node["action_summary"]):
                    node["action_summary"] = f"{node['action_summary']}（修复：{summary_clean}）"

            artifact = str(ctx.inputs["artifact"])
            node["artifact_path"] = (
                artifact if ctx.inputs.get("use_worktree") else f"{event.task.dir}/{artifact}"
            )
            eval_task = self._make_evaluate_task(ctx, node)
            self._publish_panels(ctx)
            return [eval_task]

        if task_name == "evaluate":
            out_map: Mapping[str, Any] = (
                event.output_json if isinstance(event.output_json, Mapping) else {}
            )
            score_key = str(ctx.inputs["score_key"])
            val = _extract_valid_score(out_map, score_key)

            if isinstance(event, TaskDone) and val is not None:
                s["bare"] = 0
                return self._handle_success(ctx, node, val, out_map)

            if score_key not in out_map:
                s["bare"] = int(s.get("bare", 0)) + 1
                if int(s["bare"]) >= 5:
                    s["reevaluate"] = node["id"]
                    s["bare"] = 0
                    self._publish_panels(ctx)
                    return [
                        Attention(
                            f"评测命令连续 5 次未产出含 {score_key} 的结果 JSON，请检查 evaluator 后恢复运行"
                        )
                    ]
            else:
                s["bare"] = 0

            raw_err = out_map.get("error")
            if isinstance(raw_err, str) and raw_err.strip():
                err_msg = raw_err.strip()
            elif isinstance(event, TaskFailed):
                err_msg = str(event.error)
            else:
                err_msg = f"评测输出未包含有效有限数值字段 {score_key!r}"
            return self._handle_failure(ctx, node, err_msg)

        raise RuntimeError(f"Unexpected task name in MCTS: {task_name!r}")

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if ctx.state.get("tree"):
            self._publish_panels(ctx)

    # ------------------------------------------------------------------
    # Rollout Completion, Retry & Rolling Parallel Refill
    # ------------------------------------------------------------------

    def _handle_success(
        self,
        ctx: ContextProtocol,
        node: dict[str, Any],
        score_val: float,
        output_json: Mapping[str, Any],
    ) -> list[Action]:
        s = ctx.state
        inp = ctx.inputs
        direction = str(inp["direction"])

        metrics = output_json.get("metrics")
        if isinstance(metrics, Mapping):
            node["metrics"] = {
                str(k): v
                for k, v in metrics.items()
                if v is None or isinstance(v, (bool, int, float, str))
            }
        node["outcome"] = "repaired" if int(node.get("attempt", 0)) > 0 else "success"
        node["last_error"] = None

        tree.backpropagate(s["tree"], node["id"], raw_score=score_val, direction=direction)

        s["completed"] = int(s["completed"]) + 1
        if s["baseline_score"] is None:
            s["baseline_score"] = score_val

        is_new_best = _is_better(score_val, s["best_score"], direction)
        if is_new_best:
            s["best_score"] = score_val
            s["best_node_id"] = node["id"]

        s["attempts_log"].append(
            {
                "seq": int(s["completed"]),
                "node": node["id"],
                "score": score_val,
                "tag": node.get("tag", "planned"),
                "is_best": is_new_best,
            }
        )

        should_notify = bool(is_new_best or (int(s["completed"]) % 5 == 0))
        ctx.headline(
            f"MCTS {s['completed']}/{inp['max_total_tasks']} · "
            f"best {_fmt_score(s['best_score'])} ({s['best_node_id']})",
            notify=should_notify,
        )
        return self.refill(ctx)

    def _handle_failure(
        self,
        ctx: ContextProtocol,
        node: dict[str, Any],
        error_msg: str,
    ) -> list[Action]:
        s = ctx.state
        inp = ctx.inputs
        node["last_error"] = error_msg

        if int(node["attempt"]) < int(node["max_debug_attempts"]):
            node["attempt"] = int(node["attempt"]) + 1
            retry_task = (
                self._make_debug_task(ctx, node, error_msg)
                if node.get("code_task_id")
                else self._make_implement_task(ctx, node)
            )
            self._publish_panels(ctx)
            return [retry_task]

        node["outcome"] = "all_failed"
        tree.backpropagate(
            s["tree"],
            node["id"],
            raw_score=None,
            direction=str(inp["direction"]),
        )
        s["completed"] = int(s["completed"]) + 1
        s["attempts_log"].append(
            {
                "seq": int(s["completed"]),
                "node": node["id"],
                "score": None,
                "tag": node.get("tag", "planned"),
                "is_best": False,
            }
        )
        if int(s["completed"]) % 5 == 0:
            ctx.headline(
                f"MCTS {s['completed']}/{inp['max_total_tasks']} · "
                f"best {_fmt_score(s['best_score'])}",
                notify=True,
            )
        return self.refill(ctx)

    def refill(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        inp = ctx.inputs
        tr = s["tree"]
        out: list[Action] = []

        max_concurrent = max(1, int(inp["max_concurrent_tasks"]))
        max_total = max(0, int(inp["max_total_tasks"]))
        max_children = max(1, int(inp["max_children_per_node"]))
        max_debug = max(0, int(inp["max_debug_attempts"]))
        exploration_c = float(inp["exploration_c"])
        virtual_loss = float(inp["virtual_loss"])

        while tree.in_flight_count(tr) < max_concurrent:
            if s["inserts"]:
                note_text = str(s["inserts"].pop(0))
                parent_id = self._resolve_note_parent(ctx, note_text)
                node = tree.expand_node(
                    tr,
                    parent_id=parent_id,
                    tag="user",
                    focus=note_text,
                    max_debug_attempts=max_debug,
                )
                out.append(self._make_implement_task(ctx, node))
                continue

            if int(s["minted"]) >= max_total:
                break

            planned_root_children = [
                cid for cid in tr["nodes"]["root"]["children"] if tr["nodes"][cid].get("tag") != "user"
            ]
            root_target = min(max_children, max_total)
            if len(planned_root_children) >= root_target and any(
                bool(tr["nodes"][cid].get("inflight")) for cid in planned_root_children
            ):
                break

            parent_id = tree.select_expansion_parent(
                tr,
                exploration_c=exploration_c,
                virtual_loss=virtual_loss,
                max_children_per_node=max_children,
                rng=ctx.rng,
            )
            if parent_id is None:
                break

            parent_node = tr["nodes"][parent_id]
            slot_idx = len(parent_node["children"])
            focus = _EXPANSION_FOCUSES[slot_idx % len(_EXPANSION_FOCUSES)]

            s["minted"] = int(s["minted"]) + 1
            node = tree.expand_node(
                tr,
                parent_id=parent_id,
                tag="planned",
                focus=focus,
                max_debug_attempts=max_debug,
            )
            out.append(self._make_implement_task(ctx, node))

        self._publish_panels(ctx)

        if not out and tree.in_flight_count(tr) == 0 and s.get("reevaluate") is None:
            return [
                Finish(
                    "completed",
                    summary=self._build_finish_summary(ctx),
                    task_id=self._best_code_task_id(s),
                )
            ]
        return out

    def _resolve_note_parent(self, ctx: ContextProtocol, note_text: str) -> str:
        s = ctx.state
        nodes = s["tree"]["nodes"]
        for raw_match in _NODE_ID_RE.findall(note_text):
            nid = raw_match.lower()
            cand = nodes.get(nid)
            if cand is not None and nid != "root":
                if cand.get("code_task_id") is not None or cand.get("state") == "done":
                    return nid
        best_id = s.get("best_node_id")
        if isinstance(best_id, str) and best_id in nodes and best_id != "root":
            return best_id
        return "root"

    # ------------------------------------------------------------------
    # Atomic Task & Brief Construction (Single-File + Git Worktree Modes)
    # ------------------------------------------------------------------

    def _build_workdir(
        self,
        ctx: ContextProtocol,
        node: Mapping[str, Any],
        *,
        from_last_attempt: bool,
    ) -> dict[str, Any] | None:
        if not ctx.inputs.get("use_worktree"):
            return None
        if from_last_attempt and node.get("code_task_id"):
            last_tid = str(node["code_task_id"])
            return {"from": f"task:{last_tid}", "parents": [last_tid]}

        parent_id = str(node.get("parent") or "root")
        parent = ctx.state["tree"]["nodes"].get(parent_id)
        parent_tid = parent.get("code_task_id") if (parent and parent_id != "root") else None
        if parent_tid:
            ptid = str(parent_tid)
            return {"from": f"task:{ptid}", "parents": [ptid]}
        return {"from": "HEAD", "parents": []}

    def _make_implement_task(self, ctx: ContextProtocol, node: dict[str, Any]) -> Task:
        node["stage"] = "implement"
        use_wt = bool(ctx.inputs.get("use_worktree"))
        deliverables = [] if use_wt else [str(ctx.inputs["artifact"])]
        return Task(
            kind="agent",
            name="implement",
            role="expander",
            tag=str(node.get("tag") or "planned"),
            brief=self._build_implement_brief(ctx, node),
            deliverables=deliverables,
            workdir=self._build_workdir(ctx, node, from_last_attempt=False),
            meta={
                "node": node["id"],
                "parent": node["parent"],
                "depth": node["depth"],
                "attempt": node["attempt"],
            },
        )

    def _make_debug_task(
        self,
        ctx: ContextProtocol,
        node: dict[str, Any],
        error_msg: str,
    ) -> Task:
        node["stage"] = "debug"
        use_wt = bool(ctx.inputs.get("use_worktree"))
        deliverables = [] if use_wt else [str(ctx.inputs["artifact"])]
        return Task(
            kind="agent",
            name="debug",
            role="expander",
            tag=str(node.get("tag") or "planned"),
            brief=self._build_debug_brief(ctx, node, error_msg),
            deliverables=deliverables,
            workdir=self._build_workdir(ctx, node, from_last_attempt=True),
            meta={
                "node": node["id"],
                "parent": node["parent"],
                "depth": node["depth"],
                "attempt": node["attempt"],
            },
        )

    def _make_evaluate_task(self, ctx: ContextProtocol, node: dict[str, Any]) -> Task:
        node["stage"] = "evaluate"
        inp = ctx.inputs
        use_wt = bool(inp.get("use_worktree"))
        artifact_arg = str(node.get("artifact_path") or inp["artifact"])
        argv = [str(tok).replace("$ARTIFACT", artifact_arg) for tok in inp["evaluator"]]
        cwd = f"task:{node['code_task_id']}" if (use_wt and node.get("code_task_id")) else None
        raw_res = inp.get("eval_resources")
        resources = dict(raw_res) if (isinstance(raw_res, Mapping) and len(raw_res) > 0) else None
        return Task(
            kind="script",
            name="evaluate",
            argv=argv,
            cwd=cwd,
            resources=resources,
            timeout=inp["eval_timeout"],
            meta={
                "node": node["id"],
                "attempt": node["attempt"],
            },
        )

    def _build_implement_brief(self, ctx: ContextProtocol, node: Mapping[str, Any]) -> str:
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
        ]

        if parent_id == "root":
            init_prog = str(inp.get("initial_program") or "").strip()
            if init_prog:
                lines.append(
                    f"- 起始基准程序：请先阅读 `{ctx.paths.project_dir}/{init_prog}`（相对项目路径 `{init_prog}`）理解接口与基线逻辑"
                )
            else:
                lines.append("- 起始状态：顶层根节点扩展（无预设起始程序，直接按目标构建完整实现）")
        else:
            p_visits = int(parent["visits"])
            p_mean_q = (float(parent["value_sum"]) / p_visits) if p_visits > 0 else 0.0
            lines.append(
                f"- 父节点基线：`{parent_id}`（`{score_key}={_fmt_score(parent.get('raw_score'))}`，"
                f"子树访问 `n={p_visits}`，归一化均值 `Q={p_mean_q:.3f}`）"
            )
            if use_wt:
                lines.append(
                    f"- 代码工作树继承：当前独立 Git Worktree 已直接从父节点 `{parent_id}` 的提交快照检出，主入口为 `{artifact}`"
                )
            elif parent.get("artifact_path"):
                lines.append(
                    f"- 父节点代码文件：请先读取 `{parent['artifact_path']}`，在其基础上演进并将新实现写入本任务目录下的 `{artifact}`"
                )

        if not use_wt:
            lines.append(f"- 交付要求：将完整可运行的新候选写入本任务目录的 `{artifact}`")
        else:
            lines.append(f"- 交付要求：在当前代码工作树内直接编辑 `{artifact}` 及相关模块并保持工作树整洁")

        # Ancestor trajectory from root -> parent
        lines.append("\n### 祖先演化轨迹（root -> 当前父节点）")
        if parent_id == "root":
            lines.append("- （当前为第 1 层顶层主分支起点）")
        else:
            for anc in tree.trajectory_from_root(tr, parent_id):
                anc_summary = str(anc.get("action_summary") or anc.get("focus") or "基线候选")
                lines.append(
                    f"- `{anc['id']}` (depth={anc['depth']}, {score_key}={_fmt_score(anc.get('raw_score'))}): {anc_summary}"
                )

        # Existing completed & in-flight siblings under the same parent
        siblings = [nodes[cid] for cid in parent["children"] if cid != node["id"]]
        lines.append(f"\n### 同父节点（`{parent_id}`）下已有兄弟分支（严禁重复相同策略）")
        if not siblings:
            lines.append("- （当前为该父节点下的首个子分支）")
        else:
            for sib in siblings:
                sib_summary = str(sib.get("action_summary") or "").strip()
                if sib_summary:
                    lines.append(
                        f"- `{sib['id']}` (状态={sib['state']}, {score_key}={_fmt_score(sib.get('raw_score'))}): {sib_summary}"
                    )
                else:
                    lines.append(
                        f"- `{sib['id']}` (状态={sib['state']} 并行在途, 分配方向): {sib.get('focus') or '并行差异化探索'}"
                    )

        lines.append("\n### 本节点扩展方向与差异化要求")
        if node.get("tag") == "user":
            lines.append(f"- 【人工优先指令】：{node.get('focus')}")
        else:
            lines.append(f"- 分配探索视角：{node.get('focus')}")
        lines.append(
            "- 请务必提出与上述所有同父兄弟分支有实质区分度的改进方案，并在完工调用 `grove_done` 时用精炼的一句话总结核心策略。"
        )

        if node.get("last_error"):
            lines.append(f"\n### 上一轮交付异常提示（请一并规避）\n{node['last_error']}")

        return "\n".join(lines)

    def _build_debug_brief(
        self,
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
                "- 精准修复导致报错或无效指标的缺陷，保留本分支的核心算法策略，完成后调用 `grove_done` 简要说明修复根因。",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _best_code_task_id(state: Mapping[str, Any]) -> str | None:
        best_nid = state.get("best_node_id")
        nodes = state.get("tree", {}).get("nodes", {})
        if not isinstance(best_nid, str) or not isinstance(nodes, Mapping):
            return None
        best_node = nodes.get(best_nid)
        if not isinstance(best_node, Mapping):
            return None
        tid = best_node.get("code_task_id")
        return str(tid) if isinstance(tid, str) and tid.strip() else None

    def _build_finish_summary(self, ctx: ContextProtocol) -> str:
        s = ctx.state
        inp = ctx.inputs
        nodes = s["tree"]["nodes"]
        non_root = [n for nid, n in nodes.items() if nid != "root"]
        max_depth = max((int(n["depth"]) for n in non_root), default=0)
        done_cnt = sum(1 for n in non_root if n.get("state") == "done")
        fail_cnt = sum(1 for n in non_root if n.get("state") == "failed")
        best_tid = self._best_code_task_id(s)
        tid_suffix = f", task={best_tid}" if best_tid else ""
        return (
            f"MCTS 搜索完成：共评估 {s['completed']} 个节点（成功 {done_cnt}，失败 {fail_cnt}，最大树深 {max_depth}），"
            f"最优 {inp['score_key']}={_fmt_score(s['best_score'])}（节点 {s['best_node_id'] or '无'}{tid_suffix}）。"
        )

    # ------------------------------------------------------------------
    # Four Canonical Web Panels (panel-contract.md §2–§7)
    # ------------------------------------------------------------------

    def _publish_panels(self, ctx: ContextProtocol) -> None:
        ctx.publish(self._build_panels(ctx))

    def _build_panels(self, ctx: ContextProtocol) -> list[dict[str, Any]]:
        s = ctx.state
        inp = ctx.inputs
        tr = s["tree"]
        nodes: Mapping[str, dict[str, Any]] = tr["nodes"]

        score_key = str(inp["score_key"])
        direction = str(inp["direction"])
        max_total = max(0, int(inp["max_total_tasks"]))
        completed = int(s.get("completed", 0))
        minted = int(s.get("minted", 0))
        best_score = s.get("best_score")
        best_node_id = s.get("best_node_id")

        search_nodes = [
            nodes[nid]
            for nid in sorted(nodes.keys())
            if nid != "root"
        ]
        inflight_cnt = sum(1 for n in search_nodes if bool(n.get("inflight")))
        done_cnt = sum(1 for n in search_nodes if n.get("state") == "done")
        failed_cnt = sum(1 for n in search_nodes if n.get("state") == "failed")
        max_depth = max((int(n["depth"]) for n in search_nodes), default=0)

        # Top-visited depth-1 branch
        root_branches = [nodes[cid] for cid in nodes["root"]["children"] if cid in nodes]
        top_branch_val = "—"
        top_branch_cmp = "尚无完成模拟"
        if root_branches:
            top_b = max(
                root_branches,
                key=lambda b: (
                    int(b["visits"]),
                    (float(b["value_sum"]) / int(b["visits"])) if int(b["visits"]) > 0 else -1.0,
                ),
            )
            tb_visits = int(top_b["visits"])
            if tb_visits > 0:
                tb_q = float(top_b["value_sum"]) / tb_visits
                top_branch_val = f"{top_b['id']} (n={tb_visits})"
                top_branch_cmp = f"子树均值 Q={tb_q:.2f}"
            else:
                top_branch_val = f"{top_b['id']} (在途)"
                top_branch_cmp = f"虚拟在途 v={top_b['virtual_inflight']}"

        # 1. mcts-stats (2 pinned items: best_score & rollout_progress)
        best_stat_val: float | str = (
            round(float(best_score), 6) if isinstance(best_score, (int, float)) else "—"
        )
        stats_panel: dict[str, Any] = {
            "id": "mcts-stats",
            "type": "stats",
            "title": "搜索树核心指标",
            "overline": "mcts · 概览",
            "span": 2,
            "data": {
                "items": [
                    {
                        "id": "best_score",
                        "value": best_stat_val,
                        "unit": "",
                        "caption": f"当前最优 ({score_key})",
                        "compare": (
                            f"节点 {best_node_id} · 方向 {direction}"
                            if best_node_id
                            else f"方向 {direction} · 等待首个评分"
                        ),
                        "pin": True,
                    },
                    {
                        "id": "rollout_progress",
                        "value": f"{completed}/{max_total}",
                        "unit": "",
                        "caption": "模拟进度",
                        "compare": f"计划已铸 {minted} · 在途 {inflight_cnt}",
                        "pin": True,
                    },
                    {
                        "id": "max_tree_depth",
                        "value": max_depth,
                        "unit": "层",
                        "caption": "最大搜索树深",
                        "compare": f"成功 {done_cnt} · 失败 {failed_cnt}",
                        "pin": False,
                    },
                    {
                        "id": "top_visited_branch",
                        "value": top_branch_val,
                        "unit": "",
                        "caption": "最高访问主分支",
                        "compare": top_branch_cmp,
                        "pin": False,
                    },
                ]
            },
        }

        # 2. mcts-progress (best step curve + rollout attempts, strictly <= 2000 points)
        attempts_log: list[dict[str, Any]] = list(s.get("attempts_log") or [])
        must_keep_idx = {
            idx for idx, entry in enumerate(attempts_log) if entry.get("is_best") or entry.get("tag") == "user"
        }
        sampled_indices = _downsample_indices(len(attempts_log), _PROGRESS_SAMPLE_CAP, must_keep_idx)
        progress_sampled = len(sampled_indices) < len(attempts_log)

        running_best: float | None = None
        full_best_by_idx: dict[int, float] = {}
        for idx, entry in enumerate(attempts_log):
            sc = entry.get("score")
            if isinstance(sc, (int, float)) and not isinstance(sc, bool):
                sc_f = float(sc)
                if _is_better(sc_f, running_best, direction):
                    running_best = sc_f
            if running_best is not None:
                full_best_by_idx[idx] = running_best

        best_points: list[list[float]] = []
        attempt_points: list[list[float | None]] = []
        user_marks: list[dict[str, Any]] = []
        for idx in sampled_indices:
            entry = attempts_log[idx]
            x_seq = int(entry["seq"])
            sc = entry.get("score")
            sc_clean = float(sc) if (isinstance(sc, (int, float)) and not isinstance(sc, bool)) else None
            attempt_points.append([x_seq, sc_clean])
            if idx in full_best_by_idx:
                best_points.append([x_seq, full_best_by_idx[idx]])
            if entry.get("tag") == "user" and sc_clean is not None and len(user_marks) < 8:
                user_marks.append(
                    {
                        "x": x_seq,
                        "y": sc_clean,
                        "label": str(entry["node"]),
                        "role": "amber",
                    }
                )

        x_axis: dict[str, Any] = {"label": "模拟完成次序", "kind": "index"}
        if not best_points:
            x_axis["range"] = [0, max(1, max_total)]

        progress_data: dict[str, Any] = {
            "x": x_axis,
            "y": {"label": score_key, "direction": direction},
            "series": [
                {
                    "id": "best",
                    "name": "历史最优",
                    "role": "primary",
                    "draw": "step",
                    "points": best_points,
                }
            ],
            "attempts": attempt_points,
        }
        baseline_sc = s.get("baseline_score")
        if isinstance(baseline_sc, (int, float)) and not isinstance(baseline_sc, bool):
            progress_data["refs"] = [{"value": float(baseline_sc), "label": "首轮基线"}]
        if user_marks:
            progress_data["marks"] = user_marks

        progress_caption = "阶梯主线为截至该次模拟的全局最优值；空心圆为各节点单次客观得分，底部 × 为失败尝试。"
        if progress_sampled:
            progress_caption += "（已抽样）"

        progress_panel: dict[str, Any] = {
            "id": "mcts-progress",
            "type": "progress",
            "title": "最优目标收敛曲线",
            "overline": "mcts · 进程",
            "span": 2,
            "height": 320,
            "caption": progress_caption,
            "data": progress_data,
        }

        # 3. mcts-lineage (MCTS search tree with n=... and Q=... badges + ref={"meta": {"node": nid}})
        must_keep_nodes: set[int] = set()
        if best_node_id:
            best_ancestors = set(tree.ancestor_chain(tr, str(best_node_id)))
            for idx, nd in enumerate(search_nodes):
                if nd["id"] in best_ancestors or nd.get("tag") == "user":
                    must_keep_nodes.add(idx)
        kept_node_indices = _downsample_indices(len(search_nodes), _NODE_SAMPLE_CAP - 1, must_keep_nodes)  # + the root
        lineage_sampled = len(kept_node_indices) < len(search_nodes)
        kept_nodes = [search_nodes[i] for i in kept_node_indices]
        kept_ids = {str(nd["id"]) for nd in kept_nodes}

        start_label = _start_label(inp)
        start_name = (
            "起点：还没改过的初始代码"
            if (str(inp.get("initial_program") or "").strip() or inp.get("use_worktree"))
            else "起点：没有起始程序，各分支直接构建实现"
        )
        lanes = [{"id": "root", "label": "起点", "role": "dim"}]
        lanes.extend(
            {"id": str(b["id"]), "label": f"分支 {b['id']} · {_focus_title(b.get('focus'))}"}
            for b in root_branches
            if str(b["id"]) in kept_ids
        )
        # The root is the code (or the empty start) every branch grows out of: no task was dispatched for it and
        # it was never scored, so there is nothing to inspect.
        lineage_nodes: list[dict[str, Any]] = [
            {
                "id": "root",
                "label": start_label,
                "name": start_name,
                "summary": f"{len(lanes) - 1} 条主分支从这里展开 · 未评分",
                "gen": 0,
                "lane": "root",
                "parent": None,
                "order": 0,
                "quality": None,
                "state": "done",
                "badges": [],
                "insp": [],
                "clickable": False,
            }
        ]
        for nd in kept_nodes:
            nid = str(nd["id"])
            raw_parent = nd.get("parent")
            # The nearest drawn ancestor: a node whose parent was left out by sampling hangs off the root
            lin_parent = (
                str(raw_parent)
                if (isinstance(raw_parent, str) and raw_parent != "root" and raw_parent in kept_ids)
                else "root"
            )
            n_vis = int(nd["visits"])
            q_badge = f"Q={float(nd['value_sum']) / n_vis:.2f}" if n_vis > 0 else "Q=—"
            raw_sc = nd.get("raw_score")
            badges = [f"深{int(nd['depth'])}", f"n={n_vis}", q_badge]
            if isinstance(raw_sc, (int, float)) and not isinstance(raw_sc, bool):
                badges.append(_fmt_score(raw_sc))
            if nd.get("tag") == "user":
                badges.append("user")

            self_q = nd.get("self_q")
            quality = (
                min(1.0, max(0.0, float(self_q)))
                if (nd.get("state") == "done" and isinstance(self_q, (int, float)))
                else None
            )
            lineage_nodes.append(
                {
                    "id": nid,
                    "label": nid,
                    "name": _node_name(nd),
                    "summary": _node_summary(nd),
                    "gen": int(nd["depth"]),  # the root is generation 0
                    "lane": str(nd.get("branch") or nid),
                    "parent": lin_parent,
                    "order": int(nd.get("order", 1)),
                    "quality": quality,
                    "state": str(nd.get("state") or "running"),
                    "badges": badges,
                    "insp": [],
                    "ref": {"meta": {"node": nid}},
                }
            )

        lineage_caption = (
            "按顶层主分支与树深度展开 MCTS 搜索树；徽标展示子树访问次数 n 与归一化价值均值 Q，点击节点可检视关联工单。"
        )
        if lineage_sampled:
            lineage_caption += "（已抽样）"

        lineage_panel: dict[str, Any] = {
            "id": "mcts-lineage",
            "type": "lineage",
            "title": "MCTS 搜索树拓扑与价值分布",
            "overline": "mcts · 谱系树",
            "span": 2,
            "height": 420,
            "caption": lineage_caption,
            "data": {
                "lanes": lanes,
                "best": best_node_id if (best_node_id in kept_ids) else None,
                "nodes": lineage_nodes,
            },
        }

        # 4. mcts-table (rank nodes by raw score, mean Q, visits n, depth)
        def _table_sort_key(nd: Mapping[str, Any]) -> tuple[int, float, float, int, str]:
            sc = nd.get("raw_score")
            n_vis = int(nd["visits"])
            mean_q = (float(nd["value_sum"]) / n_vis) if n_vis > 0 else -1.0
            if isinstance(sc, (int, float)) and not isinstance(sc, bool):
                primary = float(sc) if direction == "min" else -float(sc)
                return (0, primary, -mean_q, -n_vis, str(nd["id"]))
            if nd.get("state") in ("running", "pending"):
                return (1, 0.0, -mean_q, -n_vis, str(nd["id"]))
            return (2, 0.0, -mean_q, -n_vis, str(nd["id"]))

        ranked_nodes = sorted(search_nodes, key=_table_sort_key)
        table_sampled = len(ranked_nodes) > _NODE_SAMPLE_CAP
        if table_sampled:
            ranked_nodes = ranked_nodes[:_NODE_SAMPLE_CAP]

        table_rows: list[list[Any]] = []
        for nd in ranked_nodes:
            n_vis = int(nd["visits"])
            mean_q_cell: float | None = round(float(nd["value_sum"]) / n_vis, 4) if n_vis > 0 else None
            raw_sc = nd.get("raw_score")
            sc_cell: float | None = (
                float(raw_sc) if (isinstance(raw_sc, (int, float)) and not isinstance(raw_sc, bool)) else None
            )
            summary_cell = str(nd.get("action_summary") or nd.get("focus") or "—")
            if len(summary_cell) > 96:
                summary_cell = summary_cell[:93] + "..."
            table_rows.append(
                [
                    str(nd["id"]),
                    str(nd.get("parent") or _start_label(inp)),
                    str(nd.get("branch") or nd["id"]),
                    int(nd["depth"]),
                    sc_cell,
                    mean_q_cell,
                    n_vis,
                    str(nd.get("state") or "running"),
                    summary_cell,
                ]
            )

        table_caption = "按客观指标、子树归一化均值 Q、访问次数 n 与树深综合排序。"
        if table_sampled:
            table_caption += "（已抽样）"

        table_panel: dict[str, Any] = {
            "id": "mcts-table",
            "type": "table",
            "title": "搜索节点价值与访问排行榜",
            "overline": "mcts · 排行表",
            "span": 2,
            "caption": table_caption,
            "data": {
                "columns": [
                    "节点",
                    "父节点",
                    "主分支",
                    "深度",
                    score_key,
                    "均值 Q",
                    "访问 n",
                    "状态",
                    "策略摘要",
                ],
                "rows": table_rows,
                "highlight": 4,
                "direction_col": 4,
                "direction": direction,
            },
        }

        return [stats_panel, progress_panel, lineage_panel, table_panel]


__all__ = ["MCTS"]
