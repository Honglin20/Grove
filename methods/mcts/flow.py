"""Pure synchronous Grove v3.1 state machine for Parallel MCTS (UCT + Virtual Loss)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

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
from .panels import _NODE_SAMPLE_CAP, _PROGRESS_SAMPLE_CAP, _downsample_indices, build_panels
from .prompts import (
    _EXPANSION_FOCUSES,
    _NODE_ID_RE,
    _extract_valid_score,
    _fmt_score,
    _is_better,
    _start_label,
    build_debug_brief,
    build_implement_brief,
)


class MCTS(Method):
    """Parallel Monte Carlo Tree Search method with scale-invariant UCT and Virtual Loss."""

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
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
        ctx.headline(f"MCTS 0/{ctx.inputs['max_total_tasks']} · 初始化并行搜索树", notify=False)
        return self.refill(ctx)

    def _on_resumed(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        nid = s.get("reevaluate")
        s["reevaluate"] = None
        nodes = s["tree"]["nodes"]
        if isinstance(nid, str) and nid in nodes and nid != "root":
            reeval_task = self._make_evaluate_task(ctx, nodes[nid])
            extra = self.refill(ctx)
            return [reeval_task, *[a for a in extra if isinstance(a, Task)]]
        return self.refill(ctx)

    def _on_code_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        node: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskFailed):
            return self._handle_failure(ctx, node, f"代码交付失败：{event.error}")

        node["code_task_id"] = event.task.id
        summary_clean = event.summary.strip()
        if summary_clean:
            if event.task.name == "implement" or not node.get("action_summary"):
                node["action_summary"] = summary_clean
            elif summary_clean not in str(node["action_summary"]):
                node["action_summary"] = f"{node['action_summary']}（修复：{summary_clean}）"

        artifact = str(ctx.inputs["artifact"])
        node["artifact_path"] = artifact if ctx.inputs.get("use_worktree") else f"{event.task.dir}/{artifact}"
        eval_task = self._make_evaluate_task(ctx, node)
        self._publish_panels(ctx)
        return [eval_task]

    def _on_evaluate_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        node: dict[str, Any],
    ) -> list[Action]:
        s = ctx.state
        out_map: Mapping[str, Any] = event.output_json if isinstance(event.output_json, Mapping) else {}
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
                    Attention(f"评测命令连续 5 次未产出含 {score_key} 的结果 JSON，请检查 evaluator 后恢复运行")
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

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state
        if isinstance(event, Started):
            return self._on_started(ctx)
        if isinstance(event, Note):
            note_txt = event.text.strip()
            if note_txt:
                s["inserts"].append(note_txt)
                ctx.log(f"Queued user Note for MCTS expansion: {note_txt}")
            return self.refill(ctx)
        if isinstance(event, Resumed):
            return self._on_resumed(ctx)
        if not isinstance(event, (TaskDone, TaskFailed)):
            return self.refill(ctx)

        task_name = event.task.name
        node_id = str(event.task.meta.get("node") or "")
        nodes = s["tree"]["nodes"]
        if not node_id or node_id not in nodes or node_id == "root":
            raise RuntimeError(f"MCTS received event for unknown search node {node_id!r} (task={task_name!r})")
        node = nodes[node_id]

        if task_name in ("implement", "debug"):
            return self._on_code_task(ctx, event, node)
        if task_name == "evaluate":
            return self._on_evaluate_task(ctx, event, node)
        raise RuntimeError(f"Unexpected task name in MCTS: {task_name!r}")

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if ctx.state.get("tree"):
            self._publish_panels(ctx)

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
        tree.backpropagate(s["tree"], node["id"], raw_score=None, direction=str(inp["direction"]))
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
                f"MCTS {s['completed']}/{inp['max_total_tasks']} · best {_fmt_score(s['best_score'])}",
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
            if (
                cand is not None
                and nid != "root"
                and (cand.get("code_task_id") is not None or cand.get("state") == "done")
            ):
                return nid
        best_id = s.get("best_node_id")
        if isinstance(best_id, str) and best_id in nodes and best_id != "root":
            return best_id
        return "root"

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
            meta={"node": node["id"], "attempt": node["attempt"]},
        )

    def _build_implement_brief(self, ctx: ContextProtocol, node: Mapping[str, Any]) -> str:
        return build_implement_brief(ctx, node)

    def _build_debug_brief(self, ctx: ContextProtocol, node: Mapping[str, Any], error_msg: str) -> str:
        return build_debug_brief(ctx, node, error_msg)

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

    def _publish_panels(self, ctx: ContextProtocol) -> None:
        ctx.publish(self._build_panels(ctx))

    def _build_panels(self, ctx: ContextProtocol) -> list[dict[str, Any]]:
        return build_panels(ctx)


__all__ = ["MCTS", "_NODE_SAMPLE_CAP", "_PROGRESS_SAMPLE_CAP", "_downsample_indices", "_start_label"]
