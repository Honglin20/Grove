"""Pure synchronous Grove v3.2 state machine for First-Principles Parallel MCTS with Stepping-Stones."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

from grove.api import (
    Action,
    ArtifactSource,
    Attention,
    CollectRecord,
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
    collect_records,
    get_baseline,
    prepare_baseline,
    resolve_metric,
    set_baseline,
    thaw_json_value,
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
    effective_direction,
    effective_max_total,
    effective_score_key,
    effective_use_worktree,
    is_research_contract,
)

_RUNNER_ARGV = ("$GROVE_PYTHON", "-m", "grove.runtime._experiment_runner")
# The name of what was measured of the starting code before the run, on every chart of the run
_BASELINE_LABEL = "基线：起始代码"


def _flatten_metrics(raw: Mapping[str, Any]) -> dict[str, Any]:
    return {
        str(k): v
        for k, v in raw.items()
        if v is None or isinstance(v, (bool, int, str)) or (isinstance(v, float) and math.isfinite(v))
    }


def _compose_node_report(ctx: ContextProtocol, node: Mapping[str, Any], outcome: str) -> str:
    sk = effective_score_key(ctx)
    hyp = str(node.get("hypothesis") or node.get("action_summary") or node.get("focus") or "N/A").strip()
    lines = [
        f"# MCTS Node `{node['id']}` — Outcome: `{outcome}`",
        f"- **Parent**: `{node.get('parent') or 'root'}` (depth={node.get('depth')}, branch=`{node.get('branch')}`)",
        f"- **Stepping-Stone**: `{bool(node.get('is_stepping_stone'))}`",
        f"- **Hypothesis**: {hyp}",
        f"- **Measured `{sk}`**: `{_fmt_score(node.get('raw_score'))}`",
    ]
    if node.get("metrics"):
        lines.append(f"- **Metrics**: `{json.dumps(node['metrics'], ensure_ascii=False)}`")
    if node.get("last_error"):
        lines.append(f"- **Diagnostic**: `{node['last_error']}`")
    if node.get("pre_report"):
        lines.extend(["", str(node["pre_report"])])
    return "\n".join(lines)


class MCTS(Method):
    """Parallel Monte Carlo Tree Search method with scale-invariant UCT, Virtual Loss, and Stepping-Stones."""

    def _make_prepare_task(self, ctx: ContextProtocol) -> Task:
        req = {
            k: thaw_json_value(ctx.inputs[k])
            for k in ("research", "spec", "baseline_dir", "evaluator", "profiles", "fixed_paths")
            if k in ctx.inputs
        }
        return Task(
            kind="script",
            name="prepare",
            title="校验研究协议与基线证据",
            workdir={"from": "HEAD"},
            argv=[*_RUNNER_ARGV, "prepare"],
            env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
        )

    def _make_archive_task(self, node: Mapping[str, Any], report_text: str, status: str) -> Task:
        req = {"status": status, "report_text": report_text}
        return Task(
            kind="script",
            name="archive",
            title=f"归档搜索节点 {node['id']}",
            cwd=".",
            argv=[*_RUNNER_ARGV, "archive"],
            env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
            meta={"node": node["id"], "status": status},
        )

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        rmode = is_research_contract(ctx.inputs)
        tr = tree.new_tree()
        tr["stepping_stone_floor"] = float(ctx.inputs.get("stepping_stone_floor", 0.75))
        s.clear()
        s.update(
            research_mode=rmode,
            preparing=rmode,
            research_ctx=None,
            effective_score_key=None,
            effective_direction=None,
            tree=tr,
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
        if rmode:
            return [self._make_prepare_task(ctx)]
        pre = get_baseline(ctx)
        if pre is not None:
            s["tree"]["nodes"]["root"]["metrics"] = dict(pre["values"])
            found = resolve_metric(pre["values"], effective_score_key(ctx))
            if found is not None:
                s["baseline_score"] = float(found.value)
                s["best_score"] = float(found.value)
        return self.refill(ctx)

    def _on_prepare_task(self, ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["preparing"] = False
        if isinstance(event, TaskFailed):
            err = event.output_json.get("error") or str(event.error)
            return [Attention(f"MCTS 基线准备校验失败：{err}")]
        data = thaw_json_value(event.output_json)
        s["research_ctx"] = data
        spec = data["spec"]
        pri_keys = list(spec["metrics_schema"]["properties"]["primary"]["properties"].keys())
        sk = pri_keys[0]
        s["effective_score_key"] = sk
        s["effective_direction"] = str(spec["directions"][sk])
        s["tree"]["metric_directions"] = dict(spec["directions"])
        base_res = data["baseline"]
        base_val = float(base_res["primary"][sk])
        s["baseline_score"] = base_val
        s["best_score"] = base_val
        s["tree"]["nodes"]["root"]["metrics"] = {
            **_flatten_metrics(base_res["primary"]),
            **_flatten_metrics(base_res["auxiliary"]),
        }
        # What was measured of the starting code before the run is what every node is read against
        set_baseline(ctx, _BASELINE_LABEL, prepare_baseline(data), task_id=event.task.id)
        return self.refill(ctx)

    def _on_archive_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        node: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskDone):
            parent_id = str(node.get("parent") or "root")
            p_key = ("baseline" if ctx.state.get("research_mode") else None) if parent_id == "root" else parent_id
            eval_ids = [*([node["eval_task_id"]] if node.get("eval_task_id") else []), event.task.id]
            collect_records(
                ctx,
                CollectRecord(
                    key=node["id"],
                    source_task_id=node.get("code_task_id"),
                    eval_task_ids=eval_ids,
                    parent_key=p_key,
                    outcome=str(node.get("outcome") or "completed"),
                    artifacts={"report": ArtifactSource(path="report.md", task_id=event.task.id, optional=True)},
                    merge=True,
                ),
            )
        return self.refill(ctx)

    def _on_resumed(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s.get("research_mode") and s.get("research_ctx") is None and not s.get("preparing"):
            s["preparing"] = True
            return [self._make_prepare_task(ctx)]
        if s.get("preparing"):
            return []
        nid = s.get("reevaluate")
        s["reevaluate"] = None
        nodes = s["tree"]["nodes"]
        if isinstance(nid, str) and nid in nodes and nid != "root":
            reeval_task = self._make_evaluate_task(ctx, nodes[nid])
            extra = self.refill(ctx)
            return [reeval_task, *[a for a in extra if isinstance(a, Task)]]
        return self.refill(ctx)

    def _handle_abandoned_node(
        self,
        ctx: ContextProtocol,
        node: dict[str, Any],
        debrief: Mapping[str, Any],
    ) -> list[Action]:
        s = ctx.state
        node["last_error"] = "Abandoned after in-turn smoke/profile falsification"
        tree.backpropagate(
            s["tree"],
            node["id"],
            raw_score=None,
            direction=effective_direction(ctx),
            outcome_override="abandoned",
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
        parent_id = str(node.get("parent") or "root")
        p_key = "baseline" if parent_id == "root" else parent_id
        collect_records(
            ctx,
            CollectRecord(
                key=node["id"],
                source_task_id=node.get("code_task_id"),
                parent_key=p_key,
                outcome="abandoned",
                fields={
                    "hypothesis": node.get("hypothesis") or node.get("action_summary"),
                    "bottleneck": str(debrief.get("bottleneck") or ""),
                },
                merge=True,
            ),
        )
        arch_task = self._make_archive_task(node, _compose_node_report(ctx, node, "abandoned"), "abandoned")
        next_acts = self.refill(ctx)
        if next_acts and isinstance(next_acts[0], Finish):
            return [arch_task]
        return [arch_task, *next_acts]

    def _on_code_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        node: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskFailed):
            return self._handle_failure(ctx, node, f"代码交付失败：{event.error}")

        node["code_task_id"] = event.task.id
        if event.commit is not None and event.commit.head_commit:
            node["head_commit"] = event.commit.head_commit
        summary_clean = event.summary.strip()
        if summary_clean:
            if event.task.name == "implement" or not node.get("action_summary"):
                node["action_summary"] = summary_clean
            elif summary_clean not in str(node["action_summary"]):
                node["action_summary"] = f"{node['action_summary']}（修复：{summary_clean}）"

        if ctx.state.get("research_mode"):
            debrief = event.json("debrief.json", default={})
            if isinstance(debrief, Mapping):
                if isinstance(debrief.get("hypothesis"), str) and debrief["hypothesis"].strip():
                    node["hypothesis"] = debrief["hypothesis"].strip()
                if isinstance(debrief.get("report"), str) and debrief["report"].strip():
                    node["pre_report"] = debrief["report"].strip()
                if str(debrief.get("action") or "").strip() == "abandon":
                    return self._handle_abandoned_node(ctx, node, debrief)

        artifact = str(ctx.inputs["artifact"])
        node["artifact_path"] = artifact if effective_use_worktree(ctx) else f"{event.task.dir}/{artifact}"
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
        score_key = effective_score_key(ctx)
        val = _extract_valid_score(out_map, score_key)

        if isinstance(event, TaskDone) and val is not None:
            s["bare"] = 0
            node["eval_task_id"] = event.task.id
            return self._handle_success(ctx, node, val, out_map)

        if not s.get("research_mode") and score_key not in out_map:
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

    def _dispatch_task_event(self, ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Action]:
        task_name = event.task.name
        if task_name == "prepare":
            return self._on_prepare_task(ctx, event)
        node_id = str(event.task.meta.get("node") or "")
        nodes = ctx.state["tree"]["nodes"]
        if not node_id or node_id not in nodes or node_id == "root":
            raise RuntimeError(f"MCTS received event for unknown search node {node_id!r} (task={task_name!r})")
        node = nodes[node_id]
        if task_name == "archive":
            return self._on_archive_task(ctx, event, node)
        if task_name in ("implement", "debug"):
            return self._on_code_task(ctx, event, node)
        if task_name == "evaluate":
            return self._on_evaluate_task(ctx, event, node)
        raise RuntimeError(f"Unexpected task name in MCTS: {task_name!r}")

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state
        if isinstance(event, Started):
            return self._on_started(ctx)
        if isinstance(event, Note):
            note_txt = event.text.strip()
            if note_txt:
                s["inserts"].append(note_txt)
                ctx.log(f"Queued user Note for MCTS expansion: {note_txt}")
            return [] if s.get("preparing") else self.refill(ctx)
        if isinstance(event, Resumed):
            return self._on_resumed(ctx)
        if isinstance(event, (TaskDone, TaskFailed)):
            return self._dispatch_task_event(ctx, event)
        return self.refill(ctx)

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
        direction = effective_direction(ctx)
        sk = effective_score_key(ctx)

        metrics = output_json.get("metrics")
        if isinstance(metrics, Mapping):
            if isinstance(metrics.get("primary"), Mapping):
                node["primary_metrics"] = thaw_json_value(metrics["primary"])
                node["auxiliary_metrics"] = thaw_json_value(metrics.get("auxiliary") or {})
                node["metrics"] = {
                    **_flatten_metrics(node["primary_metrics"]),
                    **_flatten_metrics(node["auxiliary_metrics"]),
                }
            else:
                node["metrics"] = _flatten_metrics(metrics)
                if len(node["metrics"]) >= 2 and not s["tree"].get("metric_directions"):
                    s["tree"]["metric_directions"] = {sk: direction}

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

        parent_id = str(node.get("parent") or "root")
        p_key = ("baseline" if s.get("research_mode") else None) if parent_id == "root" else parent_id
        tags = ["stepping_stone"] if node.get("is_stepping_stone") else []
        collect_records(
            ctx,
            CollectRecord(
                key=node["id"],
                source_task_id=node.get("code_task_id"),
                eval_task_ids=[node["eval_task_id"]] if node.get("eval_task_id") else (),
                parent_key=p_key,
                outcome=str(node["outcome"]),
                tags=tags,
                fidelity={"profile": node.get("profile") or "default"},
                fields={
                    "primary_metrics": node.get("primary_metrics") or {sk: score_val},
                    "auxiliary_metrics": node.get("auxiliary_metrics") or node.get("metrics") or {},
                    sk: score_val,
                    "hypothesis": node.get("hypothesis") or node.get("action_summary") or "",
                    "is_stepping_stone": bool(node.get("is_stepping_stone")),
                },
                merge=True,
            ),
        )

        should_notify = bool(is_new_best or node.get("is_stepping_stone") or (int(s["completed"]) % 5 == 0))
        max_tot = effective_max_total(ctx)
        ctx.headline(
            f"MCTS {s['completed']}/{max_tot} · "
            f"best {_fmt_score(s['best_score'])} ({s['best_node_id'] or 'baseline'})",
            notify=should_notify,
        )
        next_acts = self.refill(ctx)
        if s.get("research_mode"):
            rep = _compose_node_report(ctx, node, str(node["outcome"]))
            arch_task = self._make_archive_task(node, rep, "completed")
            if next_acts and isinstance(next_acts[0], Finish):
                return [arch_task]
            return [arch_task, *next_acts]
        return next_acts

    def _handle_failure(
        self,
        ctx: ContextProtocol,
        node: dict[str, Any],
        error_msg: str,
    ) -> list[Action]:
        s = ctx.state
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
        tree.backpropagate(s["tree"], node["id"], raw_score=None, direction=effective_direction(ctx))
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
                f"MCTS {s['completed']}/{effective_max_total(ctx)} · best {_fmt_score(s['best_score'])}",
                notify=True,
            )
        return self.refill(ctx)

    def refill(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s.get("preparing"):
            return []
        inp = ctx.inputs
        tr = s["tree"]
        out: list[Action] = []

        max_concurrent = max(1, int(inp["max_concurrent_tasks"]))
        max_total = effective_max_total(ctx)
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
        pending_archives = bool(ctx.tasks.list(status=("ready", "running"), name="archive"))
        if not out and tree.in_flight_count(tr) == 0 and s.get("reevaluate") is None and not pending_archives:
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
        if not effective_use_worktree(ctx):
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

    def _deliverables_for_code_task(self, ctx: ContextProtocol) -> list[str]:
        if ctx.state.get("research_mode"):
            return ["debrief.json"]
        return [] if effective_use_worktree(ctx) else [str(ctx.inputs["artifact"])]

    def _make_implement_task(self, ctx: ContextProtocol, node: dict[str, Any]) -> Task:
        node["stage"] = "implement"
        focus_raw = str(node.get("focus") or "搜索扩展").strip()
        focus_short = focus_raw if len(focus_raw) <= 26 else f"{focus_raw[:25]}…"
        return Task(
            kind="agent",
            name="implement",
            role="expander",
            title=f"扩展搜索节点 {node['id']}（深度 {node['depth']} · {focus_short}）",
            tag=str(node.get("tag") or "planned"),
            brief=self._build_implement_brief(ctx, node),
            deliverables=self._deliverables_for_code_task(ctx),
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
        return Task(
            kind="agent",
            name="debug",
            role="expander",
            title=f"修复搜索节点 {node['id']}（第 {max(1, int(node.get('attempt') or 1))} 次重试）",
            tag=str(node.get("tag") or "planned"),
            brief=self._build_debug_brief(ctx, node, error_msg),
            deliverables=self._deliverables_for_code_task(ctx),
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
        eval_title = f"评测搜索节点 {node['id']}"
        inp = ctx.inputs
        raw_res = inp.get("eval_resources")
        resources = dict(raw_res) if (isinstance(raw_res, Mapping) and len(raw_res) > 0) else None
        if ctx.state.get("research_mode"):
            rctx = ctx.state["research_ctx"]
            profiles = thaw_json_value(inp.get("profiles") or {})
            prof_name = "full" if "full" in profiles else (next(iter(profiles)) if profiles else None)
            node["profile"] = prof_name or "default"
            params = list(profiles[prof_name]) if prof_name else []
            lim_timeout = (rctx.get("limits") or {}).get("evaluation_timeout_seconds")
            timeout_val: Any = float(lim_timeout) if isinstance(lim_timeout, (int, float)) else inp["eval_timeout"]
            req = {
                "number": 1,
                "argv": thaw_json_value(inp["evaluator"]),
                "parameters": params,
                "root": rctx["root"],
                "commit": node.get("head_commit"),
                "fixed": rctx["fixed"],
                "spec": inp["spec"],
            }
            code_tid = str(node["code_task_id"])
            return Task(
                kind="script",
                name="evaluate",
                title=eval_title,
                argv=[*_RUNNER_ARGV, "evaluate"],
                workdir={"from": f"task:{code_tid}", "parents": [code_tid]},
                resources=resources,
                timeout=timeout_val,
                env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
                meta={"node": node["id"], "attempt": node["attempt"]},
            )

        use_wt = effective_use_worktree(ctx)
        artifact_arg = str(node.get("artifact_path") or inp["artifact"])
        argv = [str(tok).replace("$ARTIFACT", artifact_arg) for tok in inp["evaluator"]]
        cwd = f"task:{node['code_task_id']}" if (use_wt and node.get("code_task_id")) else None
        return Task(
            kind="script",
            name="evaluate",
            title=eval_title,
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
        sk = effective_score_key(ctx)
        nodes = s["tree"]["nodes"]
        non_root = [n for nid, n in nodes.items() if nid != "root"]
        max_depth = max((int(n["depth"]) for n in non_root), default=0)
        done_cnt = sum(1 for n in non_root if n.get("state") == "done")
        fail_cnt = sum(1 for n in non_root if n.get("state") == "failed")
        best_tid = self._best_code_task_id(s)
        tid_suffix = f", task={best_tid}" if best_tid else ""
        best_lbl = s["best_node_id"] or ("baseline" if s.get("research_mode") else "无")
        return (
            f"MCTS 搜索完成：共评估 {s['completed']} 个节点"
            f"（成功 {done_cnt}，失败 {fail_cnt}，最大树深 {max_depth}），"
            f"最优 {sk}={_fmt_score(s['best_score'])}（节点 {best_lbl}{tid_suffix}）。"
        )

    def _publish_panels(self, ctx: ContextProtocol) -> None:
        ctx.publish(self._build_panels(ctx))

    def _build_panels(self, ctx: ContextProtocol) -> list[dict[str, Any]]:
        return build_panels(ctx)


__all__ = ["MCTS", "_NODE_SAMPLE_CAP", "_PROGRESS_SAMPLE_CAP", "_downsample_indices", "_start_label"]
