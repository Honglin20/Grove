"""Pure synchronous event-driven state machine for First-Principles EvoTrias (Spec v3.2)."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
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

from . import lineage, meta, notes, plateau, selection

ROOT_ATTEMPTS = 10
EVO_ATTEMPTS = 3
BARE_EVAL_CIRCUIT_BREAKER = 5
AUX = ((notes, "notes_writer"), (meta, "meta_writer"))
_RUNNER_ARGV = ("$GROVE_PYTHON", "-m", "grove.runtime._experiment_runner")
# The name of what was measured of the starting code before the run, on every chart of the run
_BASELINE_LABEL = "基线：起始代码"


def is_research_contract(inputs: Mapping[str, Any]) -> bool:
    ev = inputs.get("evaluator") or ()
    return "{output_dir}" in [str(x) for x in ev]


def effective_score_key(ctx: ContextProtocol) -> str:
    return str(ctx.state.get("effective_score_key") or ctx.inputs.get("score_key") or "fitness")


def effective_direction(ctx: ContextProtocol) -> str:
    return str(ctx.state.get("effective_direction") or ctx.inputs.get("direction") or "max")


def effective_use_worktree(ctx: ContextProtocol) -> bool:
    return bool(ctx.state.get("research_mode") or ctx.inputs.get("use_worktree"))


def score(o: Mapping[str, Any], score_key: str = "fitness") -> float | None:
    """Extract objective finite numeric scalar for ``score_key`` (direct or nested ``metrics.primary``)."""
    v = o.get(score_key)
    if v is None and isinstance(o.get("metrics"), Mapping):
        m_obj = o["metrics"]
        if isinstance(m_obj.get("primary"), Mapping):
            v = m_obj["primary"].get(score_key)
        if v is None:
            v = m_obj.get(score_key)
    return float(v) if type(v) in (int, float) and math.isfinite(float(v)) else None


def _parse_directions(ev: Event, root_count: int) -> list[str]:
    fallback = ["自由探索"] * max(1, int(root_count))
    if not isinstance(ev, TaskDone):
        return fallback
    payload = ev.json("directions.json")
    if not isinstance(payload, Mapping):
        return fallback
    raw_dirs = payload.get("directions")
    if not isinstance(raw_dirs, list):
        return fallback
    cleaned = [d.strip() for d in raw_dirs if isinstance(d, str) and d.strip()]
    return cleaned if cleaned else fallback


def _compose_cand_report(ctx: ContextProtocol, cand: Mapping[str, Any], outcome: str) -> str:
    sk = effective_score_key(ctx)
    raw_val = cand.get("raw_score", cand.get("fitness"))
    hyp = str(cand.get("hypothesis") or cand.get("last_summary") or cand.get("direction") or "N/A").strip()
    lines = [
        f"# EvoTrias Candidate `{cand['id']}` — Outcome: `{outcome}`",
        f"- **Lineage**: `{cand.get('lane')}` (parent=`{cand.get('parent') or 'baseline'}`, refs=`{cand.get('refs')}`)",
        f"- **Hypothesis**: {hyp}",
        f"- **Measured `{sk}`**: `{raw_val}`",
    ]
    if cand.get("metrics"):
        lines.append(f"- **Metrics**: `{json.dumps(cand['metrics'], ensure_ascii=False)}`")
    if cand.get("last_error"):
        lines.append(f"- **Diagnostic**: `{cand['last_error']}`")
    if cand.get("pre_report"):
        lines.extend(["", str(cand["pre_report"])])
    return "\n".join(lines)


class Evotrias(Method):
    """Lineage-aware evolutionary optimization state machine supporting Unified Research Contract."""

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

    def _make_archive_task(self, cand: Mapping[str, Any], report_text: str, status: str) -> Task:
        req = {"status": status, "report_text": report_text}
        return Task(
            kind="script",
            name="archive",
            title=f"归档演化个体 {cand['id']}",
            cwd=".",
            argv=[*_RUNNER_ARGV, "archive"],
            env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
            meta={"cand": cand["id"], "status": status},
        )

    def _build_explore_task(self, ctx: ContextProtocol) -> Task:
        s = ctx.state
        root_num = int(ctx.inputs["lineage_root_number"])
        rctx = s.get("research_ctx")
        if isinstance(rctx, Mapping):
            sk = effective_score_key(ctx)
            sdir = effective_direction(ctx)
            body = str(rctx.get("research_body") or "").strip()[:2400]
            explore_brief = (
                f"基于以下实测基线证据与研究约束，设计 {root_num} 条因果机制互相正交、针对不同物理瓶颈的初始谱系方向，"
                f"写入本任务目录的 `directions.json`（格式：`{{\"directions\": [\"方向1\", ...]}}`）：\n\n"
                f"- 主评估指标：`{sk}`（方向：`{sdir}`）\n"
                f"- 预测量基线（`baseline/result.json`）：`{json.dumps(rctx.get('baseline'), ensure_ascii=False)}`\n"
                f"- 基线随机底噪 $\\sigma_0$：`{json.dumps(rctx.get('baseline_std') or {}, ensure_ascii=False)}`\n"
                f"- `research.md` 正文：\n{body}\n"
            )
            return self.agent("explore", "explorer", explore_brief, ["directions.json"])

        init_line = (
            f"- 起始参考程序：`{ctx.inputs['initial_program']}`\n"
            if ctx.inputs.get("initial_program")
            else ""
        )
        explore_brief = (
            f"围绕以下优化目标，设计 {root_num} 个在算法路径上互相正交、彼此独立的初始探索方向，"
            f"写入本任务目录的 `directions.json`（格式：`{{\"directions\": [\"方向1\", ...]}}`）：\n\n"
            f"- 优化目标：{ctx.inputs['goal']}\n"
            f"{init_line}"
        )
        return self.agent("explore", "explorer", explore_brief, ["directions.json"])

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        rmode = is_research_contract(ctx.inputs)
        root_num = int(ctx.inputs["lineage_root_number"])
        s.update(
            research_mode=rmode,
            research_ctx=None,
            effective_score_key=effective_score_key(ctx),
            effective_direction=effective_direction(ctx),
            secondary_directions={},
            baseline=None,
            lineage=lineage.empty(),
            notes=notes.empty(),
            meta=meta.empty(),
            watch=plateau.empty(),
            aux={"prepare": True} if rmode else {"explore": True},
            inserts=[],
            directions=[],
            minted=0,
            completed=0,
            max_total_tasks=int(ctx.inputs["max_total_tasks"]),
            lineage_root_number=root_num,
            best_fitness=None,
            best_raw_score=None,
            bare=0,
        )
        if not rmode:
            pre = get_baseline(ctx)
            if pre is not None:
                s["baseline"] = dict(pre["values"])
                found = resolve_metric(pre["values"], effective_score_key(ctx))
                if found is not None:
                    v = float(found.value)
                    s["best_raw_score"] = v
                    s["best_fitness"] = -v if effective_direction(ctx) == "min" else v
        ctx.publish(lineage.panels(s))
        if rmode:
            return [self._make_prepare_task(ctx)]
        return [self._build_explore_task(ctx)]

    def _on_prepare_task(self, ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["aux"].pop("prepare", None)
        if isinstance(event, TaskFailed):
            err = event.output_json.get("error") or str(event.error)
            return [Attention(f"EvoTrias 基线准备校验失败：{err}")]
        data = thaw_json_value(event.output_json)
        s["research_ctx"] = data
        lim_prop = (data.get("limits") or {}).get("max_proposals")
        if isinstance(lim_prop, int) and lim_prop > 0:
            s["max_total_tasks"] = lim_prop
        spec = data["spec"]
        pri_keys = list(spec["metrics_schema"]["properties"]["primary"]["properties"].keys())
        sk = pri_keys[0]
        sdir = str(spec["directions"][sk])
        s["effective_score_key"] = sk
        s["effective_direction"] = sdir
        s["secondary_directions"] = {k: str(d) for k, d in spec["directions"].items() if k != sk}
        # What was measured of the starting code before the run is what every candidate is read against
        s["baseline"] = prepare_baseline(data)
        set_baseline(ctx, _BASELINE_LABEL, s["baseline"], task_id=event.task.id)
        s["aux"]["explore"] = True
        ctx.publish(lineage.panels(s))
        return [self._build_explore_task(ctx)]

    def _on_archive_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskDone):
            collect_records(
                ctx,
                CollectRecord(
                    key=cand["id"],
                    source_task_id=cand.get("last_code_task"),
                    eval_task_ids=[*([cand["eval_task_id"]] if cand.get("eval_task_id") else []), event.task.id],
                    parent_key=cand.get("parent") or ("baseline" if ctx.state.get("research_mode") else None),
                    outcome=str(cand.get("outcome") or "completed"),
                    artifacts={"report": ArtifactSource(path="report.md", task_id=event.task.id, optional=True)},
                    merge=True,
                ),
            )
        return self.refill(ctx)

    def _on_aux_task(self, ctx: ContextProtocol, event: TaskDone | TaskFailed, name: str) -> list[Action]:
        s = ctx.state
        if name == "prepare":
            return self._on_prepare_task(ctx, event)
        if name == "explore":
            s["aux"].pop("explore", None)
            s["directions"] = _parse_directions(event, int(ctx.inputs["lineage_root_number"]))
            return self.refill(ctx)

        mod = notes if name == "notes" else meta
        s["aux"].pop(name, None)
        if isinstance(event, TaskDone):
            committed = mod.commit(s, event.json(f"{name}.json"))
            if name == "meta" and committed:
                ctx.headline(
                    f"Progress {s['completed']}/{s['max_total_tasks']} · meta-guidance updated",
                    notify=True,
                )
        else:
            mod.drop(s)
        return self.refill(ctx)

    def _handle_abandoned_cand(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        debrief: Mapping[str, Any],
    ) -> list[Action]:
        s = ctx.state
        reason_txt = "Abandoned after in-turn smoke/profile falsification"
        lineage.attempt(s, cand, fitness=None, error=reason_txt)
        lineage.finish(s, cand, outcome="all_failed")
        cand["abandoned"] = True
        s["completed"] = int(s.get("completed", 0)) + 1
        meta.observe_candidate(s, cand)
        self.ask_notes(ctx, cand)
        collect_records(
            ctx,
            CollectRecord(
                key=cand["id"],
                source_task_id=cand.get("last_code_task"),
                parent_key=cand.get("parent") or "baseline",
                outcome="abandoned",
                fields={
                    "hypothesis": cand.get("hypothesis") or cand.get("last_summary"),
                    "bottleneck": str(debrief.get("bottleneck") or ""),
                },
                merge=True,
            ),
        )
        arch_task = self._make_archive_task(cand, _compose_cand_report(ctx, cand, "abandoned"), "abandoned")
        next_acts = self.refill(ctx)
        if next_acts and isinstance(next_acts[0], Finish):
            return [arch_task]
        return [arch_task, *next_acts]

    def _on_code_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        if isinstance(event, TaskFailed):
            return self.failed(ctx, cand, f"代码交付失败：{event.error}")
        cand["last_code_task"] = event.task.id
        if event.commit is not None:
            if event.commit.head_commit:
                cand["head_commit"] = event.commit.head_commit
            if event.commit.diff_stat:
                cand["commit_summary"] = event.commit.diff_stat
        if event.summary:
            cand["last_summary"] = event.summary

        if ctx.state.get("research_mode"):
            debrief = event.json("debrief.json", default={})
            if isinstance(debrief, Mapping):
                if isinstance(debrief.get("hypothesis"), str) and debrief["hypothesis"].strip():
                    cand["hypothesis"] = debrief["hypothesis"].strip()
                if isinstance(debrief.get("report"), str) and debrief["report"].strip():
                    cand["pre_report"] = debrief["report"].strip()
                if str(debrief.get("action") or "").strip() == "abandon":
                    return self._handle_abandoned_cand(ctx, cand, debrief)

        cand["file"] = (
            f"{ctx.inputs['artifact']}"
            if effective_use_worktree(ctx)
            else f"{event.task.dir}/{ctx.inputs['artifact']}"
        )
        ev_task = self.evaluate(ctx, cand)
        ctx.publish(lineage.panels(ctx.state))
        return [ev_task]

    def _on_evaluate_task(
        self,
        ctx: ContextProtocol,
        event: TaskDone | TaskFailed,
        cand: dict[str, Any],
    ) -> list[Action]:
        s = ctx.state
        o: Mapping[str, Any] = event.output_json if isinstance(event.output_json, Mapping) else {}
        sk = effective_score_key(ctx)
        v = score(o, sk)
        if isinstance(event, TaskDone) and v is not None:
            s["bare"] = 0
            cand["eval_task_id"] = event.task.id
            return self.succeeded(ctx, cand, v, o)

        if not s.get("research_mode") and sk not in o:
            s["bare"] = int(s.get("bare", 0)) + 1
            if s["bare"] >= BARE_EVAL_CIRCUIT_BREAKER:
                s["reevaluate"] = str(event.task.meta["cand"])
                s["bare"] = 0
                ctx.publish(lineage.panels(s))
                return [
                    Attention(f"评测命令连续 5 次未产出含 {sk} 的结果 JSON，请检查 evaluator 后恢复运行")
                ]
        else:
            s["bare"] = 0

        err_msg = str(o.get("error") or getattr(event, "error", "") or "候选程序无效")
        return self.failed(ctx, cand, err_msg)

    def _dispatch_task_event(self, ctx: ContextProtocol, event: TaskDone | TaskFailed) -> list[Action]:
        name = event.task.name
        if name in ("prepare", "explore", "notes", "meta"):
            return self._on_aux_task(ctx, event, name)
        cand = lineage.get(ctx.state, str(event.task.meta["cand"]))
        if name == "archive":
            return self._on_archive_task(ctx, event, cand)
        if name in ("implement", "debug"):
            return self._on_code_task(ctx, event, cand)
        if name == "evaluate":
            return self._on_evaluate_task(ctx, event, cand)
        raise RuntimeError(f"未预期的任务名：{name}")

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state
        if isinstance(event, Started):
            return self._on_started(ctx)
        if isinstance(event, Note):
            if event.text.strip():
                s.setdefault("inserts", []).append(event.text.strip())
            if s.get("aux", {}).get("explore") or s.get("aux", {}).get("prepare"):
                ctx.publish(lineage.panels(s))
                return []
            return self.refill(ctx)
        if isinstance(event, Resumed):
            cid = s.pop("reevaluate", None)
            if cid:
                return [self.evaluate(ctx, lineage.get(s, str(cid)))]
            if s.get("aux", {}).get("explore") or s.get("aux", {}).get("prepare"):
                return []
            return self.refill(ctx)
        if isinstance(event, (TaskDone, TaskFailed)):
            return self._dispatch_task_event(ctx, event)
        return self.refill(ctx)

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if "lineage" in ctx.state:
            ctx.publish(lineage.panels(ctx.state))

    def succeeded(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        v: float,
        o: Mapping[str, Any],
    ) -> list[Action]:
        s = ctx.state
        sk = effective_score_key(ctx)
        sdir = effective_direction(ctx)
        signed_fit = -v if sdir == "min" else v
        cand["raw_score"] = v

        raw_metrics = o.get("metrics")
        if isinstance(raw_metrics, Mapping) and isinstance(raw_metrics.get("primary"), Mapping):
            cand["primary_metrics"] = thaw_json_value(raw_metrics["primary"])
            cand["auxiliary_metrics"] = thaw_json_value(raw_metrics.get("auxiliary") or {})
            metrics_map: Mapping[str, Any] = {**cand["primary_metrics"], **cand["auxiliary_metrics"]}
        else:
            metrics_map = raw_metrics if isinstance(raw_metrics, Mapping) else {}

        lineage.attempt(s, cand, fitness=signed_fit, metrics=metrics_map)
        outcome = "repaired" if int(cand["attempt"]) > 1 else "success"
        lineage.finish(s, cand, outcome=outcome)
        s["completed"] = int(s.get("completed", 0)) + 1

        new_best = s["best_fitness"] is None or signed_fit > float(s["best_fitness"])
        if new_best:
            s["best_fitness"] = signed_fit
            s["best_raw_score"] = v
        meta.observe_candidate(s, cand)

        collect_records(
            ctx,
            CollectRecord(
                key=cand["id"],
                source_task_id=cand.get("last_code_task"),
                eval_task_ids=[cand["eval_task_id"]] if cand.get("eval_task_id") else (),
                parent_key=cand.get("parent") or ("baseline" if s.get("research_mode") else None),
                outcome=outcome,
                tags=["stepping_stone"] if cand.get("is_stepping_stone") else (),
                fidelity={"profile": cand.get("profile") or "default"},
                fields={
                    "primary_metrics": cand.get("primary_metrics") or {sk: v},
                    "auxiliary_metrics": cand.get("auxiliary_metrics") or cand.get("metrics") or {},
                    sk: v,
                    "lineage": cand.get("lane"),
                    "references": list(cand.get("refs") or ()),
                    "hypothesis": cand.get("hypothesis") or cand.get("last_summary") or "",
                },
                merge=True,
            ),
        )

        disp_best = float(s["best_raw_score"]) if s.get("best_raw_score") is not None else float(s["best_fitness"])
        if new_best or s["completed"] % 5 == 0:
            ctx.headline(
                f"Progress {s['completed']}/{s['max_total_tasks']} · best {disp_best:.6g}",
                notify=True,
            )
        self.ask_notes(ctx, cand)
        plateau.observe(s, signed_fit)
        next_acts = self.refill(ctx)
        if s.get("research_mode"):
            arch_task = self._make_archive_task(cand, _compose_cand_report(ctx, cand, outcome), "completed")
            if next_acts and isinstance(next_acts[0], Finish):
                return [arch_task]
            return [arch_task, *next_acts]
        return next_acts

    def failed(self, ctx: ContextProtocol, cand: dict[str, Any], error: str) -> list[Action]:
        s = ctx.state
        lineage.attempt(s, cand, fitness=None, error=error)
        if int(cand["attempt"]) >= int(cand["max_attempts"]):
            lineage.finish(s, cand, outcome="all_failed")
            s["completed"] = int(s.get("completed", 0)) + 1
            meta.observe_candidate(s, cand)
            if s["completed"] % 5 == 0:
                raw_b = s.get("best_raw_score") if s.get("best_raw_score") is not None else s.get("best_fitness")
                best_str = f"{float(raw_b):.6g}" if raw_b is not None else "—"
                ctx.headline(
                    f"Progress {s['completed']}/{s['max_total_tasks']} · best {best_str}",
                    notify=True,
                )
            self.ask_notes(ctx, cand)
            return self.refill(ctx)

        cand["attempt"] = int(cand["attempt"]) + 1
        if not cand.get("last_code_task"):
            retry_task = self.implement(ctx, cand, selection.brief(s, ctx.inputs, cand, rng=ctx.rng))
        else:
            retry_task = self.debug(ctx, cand, error)
        ctx.publish(lineage.panels(s))
        return [retry_task]

    def ask_notes(self, ctx: ContextProtocol, cand: dict[str, Any]) -> None:
        if ctx.inputs.get("notes_enabled", True):
            notes.enqueue(ctx.state, lineage.note_requests(ctx.state, cand))

    def refill(self, ctx: ContextProtocol) -> list[Action]:
        s, inp = ctx.state, ctx.inputs
        if s.get("aux", {}).get("prepare") or s.get("aux", {}).get("explore"):
            return []
        out: list[Action] = []

        max_conc = int(inp["max_concurrent_tasks"])
        max_total = int(s.get("max_total_tasks") or inp["max_total_tasks"])
        root_num = int(inp["lineage_root_number"])

        if (
            inp.get("meta_evolve_enabled", True)
            and (int(s.get("minted", 0)) < max_total or bool(s.get("inserts")))
            and plateau.should_request(s)
        ):
            meta.request(s)

        for mod, role in AUX:
            pending_brief = mod.pending(s)
            if mod.KIND not in s["aux"] and pending_brief:
                s["aux"][mod.KIND] = True
                out.append(self.agent(mod.KIND, role, pending_brief, [f"{mod.KIND}.json"]))

        while lineage.in_flight(s) < max_conc and not meta.pending(s):
            if s["inserts"]:
                user_text = str(s["inserts"].pop(0))
                out.append(self.open(ctx, "user", text=user_text))
            elif int(s["minted"]) >= max_total or lineage.root_barrier(s, root_num):
                break
            else:
                s["minted"] = int(s["minted"]) + 1
                out.append(self.open(ctx, "planned", root=lineage.in_root_phase(s, root_num)))

        ctx.publish(lineage.panels(s))
        pending_archives = bool(ctx.tasks.list(status=("ready", "running"), name="archive"))
        if not out and lineage.in_flight(s) == 0 and not s["aux"] and not pending_archives:
            return [
                Finish(
                    "budget_spent",
                    summary=lineage.summary(s),
                    task_id=lineage.best_task_id(s),
                )
            ]
        return out

    def open(
        self,
        ctx: ContextProtocol,
        tag: str,
        *,
        root: bool = False,
        text: str | None = None,
    ) -> Task:
        s, inp = ctx.state, ctx.inputs
        if text is not None:
            parent_id = selection.mentioned(s, text)
            cand = lineage.open(
                s,
                tag,
                parent=parent_id,
                refs=selection.references(s, parent_id, ctx.rng) if parent_id else [],
                direction=text,
                attempts=EVO_ATTEMPTS,
            )
        elif root:
            dirs: list[str] = s.get("directions") or ["自由探索"]
            dir_text = dirs[lineage.roots(s) % len(dirs)]
            init_prog = str(inp.get("initial_program") or "").strip()
            cand = lineage.open(
                s,
                tag,
                root=True,
                parent=None,
                refs=[init_prog] if init_prog else [],
                direction=dir_text,
                attempts=ROOT_ATTEMPTS,
            )
        else:
            guidance = meta.assign(s)
            parent_id = selection.parent(s, ctx.rng, guidance=guidance)
            refs = selection.references(s, parent_id, ctx.rng)
            cand = lineage.open(
                s,
                tag,
                parent=parent_id,
                refs=refs,
                direction=None,
                attempts=EVO_ATTEMPTS,
                guidance=guidance,
            )
        return self.implement(ctx, cand, selection.brief(s, inp, cand, rng=ctx.rng))

    def _workdir(
        self,
        ctx: ContextProtocol,
        cand: Mapping[str, Any],
        *,
        from_last_attempt: bool = False,
    ) -> dict[str, Any] | None:
        if not effective_use_worktree(ctx):
            return None
        if from_last_attempt and cand.get("last_code_task"):
            last_tid = str(cand["last_code_task"])
            return {"from": f"task:{last_tid}", "parents": [last_tid]}

        parent_task = lineage.code_task_of(ctx.state, cand.get("parent"))
        ref_tasks: list[str] = []
        for r in cand.get("refs", []):
            rt = lineage.code_task_of(ctx.state, str(r))
            if rt and rt != parent_task and rt not in ref_tasks:
                ref_tasks.append(rt)

        base = f"task:{parent_task}" if parent_task else "HEAD"
        parents = ([parent_task] if parent_task else []) + ref_tasks
        return {"from": base, "parents": parents}

    def _deliverables(self, ctx: ContextProtocol) -> Sequence[str]:
        if ctx.state.get("research_mode"):
            return ("debrief.json",)
        return () if effective_use_worktree(ctx) else (str(ctx.inputs["artifact"]),)

    def implement(self, ctx: ContextProtocol, cand: dict[str, Any], brief: str) -> Task:
        cand["stage"] = "implement"
        dir_raw = str(cand.get("direction") or cand.get("lane") or "谱系演化").strip()
        dir_short = dir_raw if len(dir_raw) <= 26 else f"{dir_raw[:25]}…"
        return Task(
            kind="agent",
            name="implement",
            role="executor",
            title=f"实现演化个体 {cand['id']}（{dir_short}）",
            tag=str(cand["tag"]),
            brief=brief,
            deliverables=self._deliverables(ctx),
            workdir=self._workdir(ctx, cand, from_last_attempt=False),
            meta={"cand": cand["id"], "attempt": int(cand["attempt"])},
        )

    def debug(self, ctx: ContextProtocol, cand: dict[str, Any], error: str) -> Task:
        cand["stage"] = "debug"
        return Task(
            kind="agent",
            name="debug",
            role="executor",
            title=f"修复演化个体 {cand['id']}（第 {int(cand['attempt'])} 次尝试）",
            tag=str(cand["tag"]),
            brief=selection.brief(ctx.state, ctx.inputs, cand, error=error, rng=ctx.rng),
            deliverables=self._deliverables(ctx),
            workdir=self._workdir(ctx, cand, from_last_attempt=True),
            meta={"cand": cand["id"], "attempt": int(cand["attempt"])},
        )

    def evaluate(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        cand["stage"] = "evaluate"
        eval_title = f"评测演化个体 {cand['id']}"
        raw_res = ctx.inputs.get("eval_resources")
        resources = dict(raw_res) if isinstance(raw_res, Mapping) and len(raw_res) > 0 else None
        if ctx.state.get("research_mode"):
            rctx = ctx.state["research_ctx"]
            profiles = thaw_json_value(ctx.inputs.get("profiles") or {})
            prof_name = "full" if "full" in profiles else (next(iter(profiles)) if profiles else None)
            cand["profile"] = prof_name or "default"
            params = list(profiles[prof_name]) if prof_name else []
            lim_timeout = (rctx.get("limits") or {}).get("evaluation_timeout_seconds")
            timeout_val: Any = (
                float(lim_timeout) if isinstance(lim_timeout, (int, float)) else ctx.inputs["eval_timeout"]
            )
            req = {
                "number": 1,
                "argv": thaw_json_value(ctx.inputs["evaluator"]),
                "parameters": params,
                "root": rctx["root"],
                "commit": cand.get("head_commit"),
                "fixed": rctx["fixed"],
                "spec": ctx.inputs["spec"],
            }
            code_tid = str(cand["last_code_task"])
            return Task(
                kind="script",
                name="evaluate",
                title=eval_title,
                workdir={"from": f"task:{code_tid}", "parents": [code_tid]},
                timeout=timeout_val,
                resources=resources,
                argv=[*_RUNNER_ARGV, "evaluate"],
                env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
                meta={"cand": cand["id"], "attempt": int(cand["attempt"])},
            )

        cwd = f"task:{cand['last_code_task']}" if effective_use_worktree(ctx) else None
        return Task(
            kind="script",
            name="evaluate",
            title=eval_title,
            cwd=cwd,
            timeout=ctx.inputs["eval_timeout"],
            resources=resources,
            argv=selection.evaluate_argv(ctx.inputs["evaluator"], str(cand["file"])),
            meta={"cand": cand["id"], "attempt": int(cand["attempt"])},
        )

    def agent(self, name: str, role: str, brief: str, deliverables: Sequence[str]) -> Task:
        aux_titles = {
            "explore": "规划初始正交演化谱系方向",
            "notes": "提炼近期实验经验笔记",
            "meta": "更新全局演化元策略指导",
        }
        return Task(
            kind="agent",
            name=name,
            role=role,
            title=aux_titles.get(name, f"执行演化辅助任务 {name}"),
            brief=brief,
            deliverables=deliverables,
        )
