"""BlockFit: pure event-driven state machine.

Phases: survey -> understand (parallel: baseline full x2, domain model, block latency + hardware map, fidelity
calibration) -> plan -> search (rolling, asynchronous, one pipeline per lineage) -> drain -> Finish.

The method never emits Finish before a candidate passes acceptance on the full original data. Attention is used
only when the baseline itself cannot be made to run (harness, latency measurement or full training).
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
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

from . import briefs, panels, scoring, selection
from .charter import bottleneck_diff, charter_text, ops_text, situation_text, tier_text
from .state import (
    auto_fidelity_plan,
    derive_config,
    fmt_lr,
    latency_target,
    missing_inputs,
    needed_gain,
    new_state,
    next_seq,
)

ACCEL_QUEUES = ("full", "base", "r2", "mech", "r1")
PRETRAIN_STAGES = {"propose", "check", "lat", "gate"}
FULL_STEPS = {"full", "mech", "base_cf", "base_full"}
OOM_ABORT_PATTERN = (
    r"(?:CUDA|NPU|XPU|MLU|MUSA|HIP|MPS|HBM|Device) out of memory|OutOfMemoryError|alloc device memory failed"
)
TRAIN_ABORT = [r"loss[\s:=]+nan", OOM_ABORT_PATTERN, r"NaN detected"]

_STEP_TO_NODE: dict[str, str] = {
    "survey": "prep_survey",
    "contract": "prep_survey",
    "domain": "prep_domain",
    "domain_check": "prep_domain",
    "base_export": "prep_hw",
    "base_lat": "prep_hw",
    "hw": "prep_hw",
    "calib": "prep_calib",
    "calib_plan": "prep_calib",
    "base_r2": "prep_calib",
    "base_cf": "prep_calib",
    "base_full": "prep_base_full",
    "diagnose": "prep_diag",
    "plan": "prep_diag",
    "notes": "prep_diag",
    "campaign": "prep_diag",
    "final": "final_report",
}


def _with_node_meta(meta: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(meta)
    if not out.get("node"):
        if out.get("cand"):
            out["node"] = str(out["cand"])
        else:
            mapped = _STEP_TO_NODE.get(str(out.get("step") or ""))
            if mapped:
                out["node"] = mapped
    return out


def _is_num(x: Any) -> bool:
    return scoring.is_num(x)


def _thaw(x: Any) -> Any:
    if isinstance(x, Mapping):
        return {str(k): _thaw(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_thaw(v) for v in x]
    return x


class BlockFit(Method):
    """Zero-prior, business-grounded, chip-aware search for one block; hot-resumable; never stops before acceptance."""

    # ------------------------------------------------------------------
    # Event routing
    # ------------------------------------------------------------------

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        if isinstance(event, Started):
            actions = self._start(ctx)
        elif isinstance(event, Resumed):
            actions = self._on_resume(ctx)
        elif isinstance(event, Note):
            txt = str(event.text or "").strip()
            if txt:
                notes = ctx.state.setdefault("user_notes", [])
                notes.append(txt[:1500])
                del notes[:-10]
                ctx.headline(f"BlockFit：已接收实时人工指导（共 {len(notes)} 条），将在后续任务生效")
            ctx.log(f"blockfit note: {txt[:200]}")
            panels.publish_all(ctx)
            return []
        elif isinstance(event, TaskDone):
            self._release(ctx, event.task.name)
            actions = self._on_done(ctx, event)
            if not any(isinstance(a, (Finish, Attention)) for a in actions):
                actions = actions + self._pump(ctx)
        elif isinstance(event, TaskFailed):
            self._release(ctx, event.task.name)
            actions = self._on_failed(ctx, event)
            if not any(isinstance(a, (Finish, Attention)) for a in actions):
                actions = actions + self._pump(ctx)
        else:
            return []
        panels.publish_all(ctx)
        return actions

    # ------------------------------------------------------------------
    # Small helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _s(ctx: ContextProtocol) -> dict[str, Any]:
        return ctx.state

    @staticmethod
    def _cfg(ctx: ContextProtocol) -> dict[str, Any]:
        return ctx.state["cfg"]

    @staticmethod
    def _art(ctx: ContextProtocol, *parts: str) -> str:
        return str(Path(ctx.paths.run_dir, "blockfit", *parts))

    @staticmethod
    def _script(ctx: ContextProtocol, name: str) -> str:
        return str(Path(ctx.paths.method_dir) / "scripts" / name)

    @staticmethod
    def _ref(ctx: ContextProtocol, name: str) -> str:
        return str(Path(ctx.paths.method_dir) / "references" / name)

    def _research_doc(self, ctx: ContextProtocol) -> str:
        doc = str(ctx.inputs.get("research_doc") or "research.md")
        p = Path(doc)
        return str(p if p.is_absolute() else Path(ctx.paths.project_dir) / p)

    def _skill_hint(self, ctx: ContextProtocol) -> str:
        return (
            f"The latency/profiling measurement skill is described in `{self._research_doc(ctx)}`. Open that file, "
            "find the path of the skill's SKILL.md, read SKILL.md and follow it with Bash. The skill has already been "
            "run successfully on this machine. Only the latency of the exported block is measured."
        )

    def _l_base(self, ctx: ContextProtocol) -> float | None:
        v = ctx.state["baseline"].get("latency_ms")
        return float(v) if _is_num(v) else None

    def _l_target(self, ctx: ContextProtocol) -> float | None:
        return latency_target(self._cfg(ctx), self._l_base(ctx))

    def _base_ref_value(self, ctx: ContextProtocol) -> float | None:
        b = ctx.state["baseline"]
        m, _ = scoring.best_baseline_full(b.get("full") or {}, self._cfg(ctx)["direction"])
        if m is not None:
            return m
        return float(b["r1"]) if _is_num(b.get("r1")) else None

    def _need(self, ctx: ContextProtocol) -> float:
        return needed_gain(self._cfg(ctx), self._base_ref_value(ctx))

    def _protocol(self, ctx: ContextProtocol) -> dict[str, Any]:
        return ctx.state["calib"].get("protocol") or {}

    def _kappa(self, ctx: ContextProtocol) -> float:
        return scoring.kappa_value(self._protocol(ctx), ctx.state.get("kappa_obs") or [])

    def _charter(self, ctx: ContextProtocol) -> str:
        cfg = self._cfg(ctx)
        return charter_text(
            block=str(ctx.inputs.get("block_target") or ""),
            metric=cfg["metric"],
            direction=cfg["direction"],
            need=self._need(ctx) if self._base_ref_value(ctx) is not None else None,
            acc_gain_mode=cfg["acc_gain_mode"],
            acc_gain=cfg["acc_gain"],
            l_target=self._l_target(ctx),
            l_base=self._l_base(ctx),
            min_novelty=cfg["min_novelty"],
        )

    def _business_summary(self, ctx: ContextProtocol) -> str:
        dm = ctx.state.get("domain", {}).get("model") or {}
        if not isinstance(dm, Mapping):
            return ""
        bc = dm.get("business_context") if isinstance(dm.get("business_context"), Mapping) else {}
        ta = dm.get("task_anatomy") if isinstance(dm.get("task_anatomy"), Mapping) else {}
        candidates = (
            (bc or {}).get("domain_and_scenario"),
            (bc or {}).get("business_problem") or (ta or {}).get("problem"),
            (bc or {}).get("baseline_block_mismatch") or (ta or {}).get("why_baseline_pipeline"),
        )
        parts = [str(val).strip() for val in candidates if val and str(val).strip()]
        return " | ".join(parts)[:600]

    def _wrap_brief(
        self,
        ctx: ContextProtocol,
        body: str,
        machine: Mapping[str, Any],
        situation: str = "",
    ) -> str:
        return briefs.wrap(
            self._charter(ctx),
            body,
            machine,
            situation=situation,
            user_notes=ctx.state.get("user_notes") or (),
        )

    def _cand_d(self, ctx: ContextProtocol, c: Mapping[str, Any], inherit: float | None = None) -> float | None:
        g, src = scoring.gain_estimate(c, self._kappa(ctx))
        if g is None and inherit is not None:
            g, src = inherit, "r1"
        sigma = scoring.sigma_for(src or "r1", self._protocol(ctx))
        return scoring.distance(g, c.get("latency"), self._need(ctx), sigma, self._l_target(ctx))

    def _base_d(self, ctx: ContextProtocol) -> float | None:
        sigma = scoring.sigma_for("r1", self._protocol(ctx))
        return scoring.distance(0.0, self._l_base(ctx), self._need(ctx), sigma, self._l_target(ctx))

    def _log_fail(self, ctx: ContextProtocol, text: str) -> None:
        log = ctx.state.setdefault("fail_log", [])
        log.append(text[:300])
        del log[:-40]
        ctx.log(text[:300])

    # ------------------------------------------------------------------
    # Task registration and queues
    # ------------------------------------------------------------------

    def _register(self, ctx: ContextProtocol, task: Task, accel: bool = False) -> Task:
        ctx.state["inflight"][task.name] = {
            "step": task.meta.get("step"),
            "cand": task.meta.get("cand"),
            "accel": accel,
        }
        return task

    def _release(self, ctx: ContextProtocol, name: str) -> None:
        ctx.state["inflight"].pop(name, None)

    def _agent(
        self,
        ctx: ContextProtocol,
        *,
        stem: str,
        role: str,
        title: str,
        brief: str,
        deliverables: Sequence[Any],
        meta: Mapping[str, Any],
        workdir: Mapping[str, Any] | None = None,
    ) -> Task:
        task = Task(
            kind="agent",
            name=f"{stem}-{next_seq(ctx.state)}",
            role=role,
            title=title[:80],
            brief=brief,
            deliverables=list(deliverables),
            workdir=dict(workdir) if workdir else None,
            meta=_with_node_meta(meta),
        )
        return self._register(ctx, task)

    def _enqueue(
        self,
        ctx: ContextProtocol,
        queue: str,
        *,
        stem: str,
        title: str,
        argv: Sequence[str],
        meta: Mapping[str, Any],
        cwd: str | None = None,
        accel: bool = True,
        timeout: str | None = None,
        watch: Mapping[str, Any] | None = None,
        max_retries: int = 0,
        out_dir: str | None = None,
    ) -> str:
        name = f"{stem}-{next_seq(ctx.state)}"
        argv_r = [a.replace("{job_dir}", out_dir or self._art(ctx, "jobs", name)) for a in argv]
        res = dict(self._cfg(ctx).get("train_resources") or {}) if accel else {}
        entry = {
            "name": name,
            "title": title[:80],
            "argv": argv_r,
            "cwd": cwd,
            "meta": _with_node_meta(meta),
            "accel": accel,
            "resources": res,
            "timeout": timeout,
            "watch": dict(watch) if watch else None,
            "max_retries": max_retries,
        }
        ctx.state["queues"].setdefault(queue, []).append(entry)
        return name

    def _script_task(
        self,
        ctx: ContextProtocol,
        *,
        stem: str,
        title: str,
        argv: Sequence[str],
        meta: Mapping[str, Any],
        cwd: str | None = None,
        timeout: str | None = "2h",
    ) -> Task:
        name = f"{stem}-{next_seq(ctx.state)}"
        argv_r = [a.replace("{job_dir}", self._art(ctx, "jobs", name)) for a in argv]
        task = Task(
            kind="script",
            name=name,
            title=title[:80],
            argv=argv_r,
            cwd=cwd,
            meta=_with_node_meta(meta),
            timeout=timeout,
        )
        return self._register(ctx, task)

    def _entry_to_task(self, entry: Mapping[str, Any]) -> Task:
        kwargs: dict[str, Any] = {
            "kind": "script",
            "name": entry["name"],
            "title": entry["title"],
            "argv": list(entry["argv"]),
            "meta": _with_node_meta(entry["meta"]),
            "max_retries": int(entry.get("max_retries") or 0),
        }
        if entry.get("cwd"):
            kwargs["cwd"] = entry["cwd"]
        res = entry.get("resources")
        if res is None and (entry.get("accel") or entry.get("gpu")):
            res = {"gpu": 1}
        if isinstance(res, Mapping) and res:
            kwargs["resources"] = dict(res)
        if entry.get("timeout"):
            kwargs["timeout"] = entry["timeout"]
        if entry.get("watch"):
            kwargs["watch"] = dict(entry["watch"])
        return Task(**kwargs)

    def _inflight_count(self, ctx: ContextProtocol, steps: set[str] | None = None, accel: bool | None = None) -> int:
        n = 0
        for info in ctx.state["inflight"].values():
            if steps is not None and info.get("step") not in steps:
                continue
            is_accel = bool(info.get("accel", info.get("gpu")))
            if accel is not None and is_accel != accel:
                continue
            n += 1
        return n

    def _dispatch(self, ctx: ContextProtocol, allowed: Sequence[str]) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        slots = int(cfg.get("train_slots") or cfg.get("gpu_slots") or 1)
        out: list[Action] = []
        free = slots - self._inflight_count(ctx, accel=True)
        for q in ACCEL_QUEUES:
            if q not in allowed:
                continue
            queue = s["queues"].setdefault(q, [])
            while queue and free > 0:
                if q == "full" and self._inflight_count(ctx, {"full", "base_full"}) >= cfg["full_slots"]:
                    break
                entry = queue.pop(0)
                task = self._entry_to_task(entry)
                self._register(ctx, task, accel=True)
                out.append(task)
                free -= 1
        # latency measurements: separate device pool, capped by max_profilers
        if "lat" in allowed:
            lat_q = s["queues"].setdefault("lat", [])
            while lat_q and self._inflight_count(ctx, {"lat", "base_lat"}) < cfg["max_profilers"]:
                entry = lat_q.pop(0)
                if entry.get("agent"):
                    task = Task(
                        kind="agent",
                        name=entry["name"],
                        role="profiler",
                        title=entry["title"],
                        brief=entry["brief"],
                        deliverables=[{"path": "latency.json", "kind": "json"}],
                        workdir=entry.get("workdir"),
                        meta=_with_node_meta(entry["meta"]),
                    )
                else:
                    task = self._entry_to_task(entry)
                self._register(ctx, task)
                out.append(task)
        return out

    # ------------------------------------------------------------------
    # Start
    # ------------------------------------------------------------------

    def _start(self, ctx: ContextProtocol) -> list[Action]:
        ctx.state.clear()
        ctx.state.update(new_state(ctx.inputs))
        missing = missing_inputs(ctx.inputs)
        if missing:
            return [Attention(f"BlockFit cannot start: missing or invalid inputs {missing}. Set them in grove.yml.")]
        ctx.state["campaign"]["start_wall"] = float(ctx.wall_seconds)
        ctx.headline(f"BlockFit 启动：优化 {ctx.inputs.get('block_target')}，阶段 0 工程适配")
        return [self._survey_task(ctx, None)]

    def _survey_task(self, ctx: ContextProtocol, feedback: str | None) -> Task:
        s = ctx.state
        cfg = self._cfg(ctx)
        prev = s["survey"].get("task_id")
        s["survey_note_seen"] = len(s.get("user_notes") or [])
        body = briefs.surveyor(
            self._research_doc(ctx),
            str(ctx.inputs.get("block_target")),
            cfg["metric"],
            bool(cfg.get("metric_explicit")),
            cfg["direction"],
            self._ref(ctx, "adapter_template.py"),
            s["full_train_cmd"],
            feedback,
            contract_check_script=self._script(ctx, "contract_check.py"),
        )
        brief = self._wrap_brief(ctx, body, {"role": "surveyor", "step": "survey", "attempt": s["survey"]["attempts"]})
        return self._agent(
            ctx,
            stem="survey",
            role="surveyor",
            title="阶段 0：工程勘察与适配（blockfit_harness）",
            brief=brief,
            deliverables=[{"path": "contract.json", "kind": "json"}],
            meta={"step": "survey"},
            workdir={"from": f"task:{prev}"} if prev else {"from": "HEAD"},
        )

    def _sync_inputs_on_resume(self, ctx: ContextProtocol) -> None:
        s = ctx.state
        old_cfg = dict(s.get("cfg") or {})
        fresh_cfg = derive_config(ctx.inputs)
        if not fresh_cfg.get("metric_explicit") and old_cfg.get("metric"):
            fresh_cfg["metric"] = old_cfg["metric"]
            fresh_cfg["direction"] = old_cfg.get("direction", fresh_cfg["direction"])
        if not fresh_cfg.get("user_fractions") and old_cfg.get("fractions"):
            fresh_cfg["fractions"] = old_cfg["fractions"]
        if fresh_cfg.get("full_timeout_auto") and old_cfg.get("full_timeout"):
            fresh_cfg["full_timeout"] = old_cfg["full_timeout"]
        s["cfg"] = fresh_cfg
        user_cmd = list(ctx.inputs.get("full_train_cmd") or [])
        if user_cmd:
            s["full_train_cmd"] = user_cmd

    def _has_queued_step(self, ctx: ContextProtocol, queue_name: str, steps: set[str]) -> bool:
        return any((e.get("meta") or {}).get("step") in steps for e in (ctx.state["queues"].get(queue_name) or ()))

    def _on_resume(self, ctx: ContextProtocol) -> list[Action]:
        """Hot-recover from any Attention pause (or normal resume) without restarting the run."""
        s = ctx.state
        if not s:
            return self._start(ctx)
        self._sync_inputs_on_resume(ctx)
        phase = s.get("phase")
        if phase == "done":
            return []
        if phase in (None, "survey"):
            if self._inflight_count(ctx) > 0:
                return []
            missing = missing_inputs(ctx.inputs)
            if missing:
                return [Attention(f"BlockFit cannot resume: missing or invalid inputs {missing}.")]
            s["phase"] = "survey"
            s["survey"]["attempts"] = 0
            notes_cnt = len(s.get("user_notes") or [])
            has_new_note = notes_cnt > int(s.get("survey_note_seen", 0))
            if s["survey"].get("task_id") and not has_new_note:
                ctx.headline("BlockFit 热恢复：重新执行阶段 0 契约校验（无需重开 run）")
                return [self._contract_task(ctx)]
            fb = "Operator resumed the run with updated guidance/environment; verify with contract_check.py."
            ctx.headline("BlockFit 热恢复：继续阶段 0 工程适配（继承已有工作树）")
            return [self._survey_task(ctx, fb if (s["survey"].get("task_id") or has_new_note) else None)]

        actions: list[Action] = []
        # 1. Recover failed baseline full training (lr == "1") if needed
        bf1 = (s["baseline"].get("full") or {}).get("1") or {}
        if (
            sum(1 for v in bf1.values() if _is_num(v)) < 2
            and self._inflight_count(ctx, {"base_full"}) == 0
            and not self._has_queued_step(ctx, "full", {"base_full"})
        ):
            self._enqueue_base_full(ctx, 1.0, missing_only=True)

        # 2. Recover failed baseline block latency measurement if needed
        b = s["baseline"]
        if (
            not _is_num(b.get("latency_ms"))
            and self._inflight_count(ctx, {"base_export", "base_lat", "hw"}) == 0
            and not self._has_queued_step(ctx, "lat", {"base_lat"})
        ):
            b["lat_attempts"] = 0
            if b.get("export_dir"):
                self._enqueue_latency(
                    ctx,
                    b["export_dir"],
                    b.get("export_items") or ["baseline"],
                    self._survey_cwd(ctx),
                    {"step": "base_lat"},
                    s["survey"]["task_id"],
                    "基线 block 时延（热恢复）",
                )
            else:
                actions.append(self._base_export_task(ctx))

        # 3. Recover stalled/failed calibration if needed
        c = s["calib"]
        if (
            not c.get("done")
            and int(c.get("pending", 0)) == 0
            and self._inflight_count(ctx, {"calib", "calib_plan"}) == 0
            and not self._has_queued_step(ctx, "base", {"calib"})
        ):
            self._enqueue_calib_grid(ctx)

        # 4. Recover failed baseline rung2 if calibration finished
        if c.get("done"):
            ver = str(s.get("proto_ver") or 1)
            if (
                self._base_r2_mean(ctx, ver) is None
                and self._inflight_count(ctx, {"base_r2"}) == 0
                and not self._has_queued_step(ctx, "base", {"base_r2"})
            ):
                s["baseline"]["r2_best_lr"].pop(ver, None)
                self._enqueue_base_r2(ctx, int(ver))

        if phase == "understand":
            actions += self._maybe_diagnose(ctx)
        elif phase == "plan" and self._inflight_count(ctx, {"plan"}) == 0:
            s["plan"]["attempts"] = 0
            actions.append(self._plan_task(ctx, None))

        actions += self._pump(ctx)
        return actions

    def _contract_task(self, ctx: ContextProtocol) -> Task:
        s = ctx.state
        cfg = self._cfg(ctx)
        return self._script_task(
            ctx,
            stem="contract",
            title="阶段 0：适配层契约与吞吐预估校验",
            argv=[
                sys.executable,
                self._script(ctx, "contract_check.py"),
                "--block-target",
                str(ctx.inputs.get("block_target")),
                "--metric",
                cfg["metric"],
                "--full-train-cmd",
                json.dumps(s["full_train_cmd"]),
                "--fractions",
                json.dumps(cfg["fractions"]),
                "--out",
                "{job_dir}",
            ],
            cwd=f"task:{s['survey']['task_id']}",
            meta={"step": "contract"},
        )

    # ------------------------------------------------------------------
    # Done / failed routing
    # ------------------------------------------------------------------

    def _on_done(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        step = str(ev.task.meta.get("step") or "")
        handler = getattr(self, f"_done_{step}", None)
        if handler is None:
            ctx.log(f"blockfit: unhandled done step {step!r}")
            return []
        return handler(ctx, ev)

    def _on_failed(self, ctx: ContextProtocol, ev: TaskFailed) -> list[Action]:
        step = str(ev.task.meta.get("step") or "")
        reason = f"{ev.error.reason}: {ev.error.message or ev.error.matched_line or ''}"
        self._log_fail(ctx, f"{ev.task.name} failed ({reason})")
        handler = getattr(self, f"_failed_{step}", None)
        if handler is None:
            return []
        return handler(ctx, ev, reason)

    # ---- survey / contract -------------------------------------------

    def _done_survey(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        s["survey"]["task_id"] = ev.task.id
        if ev.commit is not None:
            s["survey"]["commit"] = ev.commit.head_commit
        contract = _thaw(ev.json("contract.json", default={}) or {})
        if isinstance(contract, Mapping):
            s["survey"]["contract"] = dict(contract)
            cmd = contract.get("full_train_cmd")
            if isinstance(cmd, list) and cmd and all(isinstance(a, str) for a in cmd):
                s["full_train_cmd"] = list(cmd)
            disc_metric = str(contract.get("primary_metric") or "").strip()
            if disc_metric and not cfg.get("metric_explicit"):
                cfg["metric"] = disc_metric
                disc_dir = str(contract.get("direction") or "").strip().lower()
                if disc_dir in ("min", "max"):
                    cfg["direction"] = disc_dir
        return [self._contract_task(ctx)]

    def _failed_survey(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._survey_retry(ctx, f"surveyor task failed: {reason}")

    def _survey_retry(self, ctx: ContextProtocol, feedback: str) -> list[Action]:
        s = ctx.state
        s["survey"]["attempts"] += 1
        if s["survey"]["attempts"] >= self._cfg(ctx)["max_repair"]:
            return [
                Attention(
                    "BlockFit: the baseline harness still does not run after "
                    f"{s['survey']['attempts']} attempts. You can fix the environment (or send guidance via "
                    "`grove note`) and `grove resume` in-place without restarting the run. Last problem:\n"
                    f"{feedback[:1800]}"
                )
            ]
        return [self._survey_task(ctx, feedback)]

    def _done_contract(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        rep = _thaw(ev.output_json or {})
        s["survey"]["report"] = rep
        if not rep.get("passed"):
            fails = "\n".join(str(x) for x in (rep.get("failures") or ["contract check produced no report"]))
            return self._survey_retry(ctx, fails)
        return self._start_understand(ctx)

    def _failed_contract(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._survey_retry(ctx, f"contract_check crashed: {reason}")

    # ------------------------------------------------------------------
    # Understand phase
    # ------------------------------------------------------------------

    def _survey_cwd(self, ctx: ContextProtocol) -> str:
        return f"task:{ctx.state['survey']['task_id']}"

    def _train_argv(
        self,
        ctx: ContextProtocol,
        *,
        fraction: float,
        epochs: int,
        seed: int,
        lr: float,
        ablation: str | None = None,
        transform: str | None = None,
        init_eval: bool = False,
    ) -> list[str]:
        argv = [
            sys.executable,
            self._script(ctx, "bf_train.py"),
            "--out",
            "{job_dir}",
            "--fraction",
            f"{fraction:g}",
            "--epochs",
            str(int(epochs)),
            "--seed",
            str(int(seed)),
            "--lr-scale",
            fmt_lr(lr),
            "--metric",
            self._cfg(ctx)["metric"],
        ]
        if ablation:
            argv += ["--ablation", ablation]
        if transform:
            argv += ["--transform", transform]
        binner = str((ctx.state.get("domain", {}).get("check") or {}).get("condition_binner") or "")
        if binner:
            argv += ["--binner", binner]
        if init_eval:
            argv.append("--init-eval")
        return argv

    def _train_watch(self) -> dict[str, Any]:
        return {"abort_regex": list(TRAIN_ABORT), "idle_timeout": "45m"}

    def _full_argv(self, ctx: ContextProtocol, out_dir: str, seed: int, lr: float) -> list[str]:
        subs = {"{out_dir}": out_dir, "{seed}": str(seed), "{lr_scale}": fmt_lr(lr), "{python}": sys.executable}
        out = []
        for raw_arg in ctx.state["full_train_cmd"]:
            arg = raw_arg
            for k, v in subs.items():
                arg = arg.replace(k, v)
            out.append(arg)
        if out and out[0] in ("python", "python3", "$GROVE_PYTHON"):
            out[0] = sys.executable
        return out

    def _full_watch(self, ctx: ContextProtocol) -> dict[str, Any]:
        metric = re.escape(self._cfg(ctx)["metric"])
        return {
            "abort_regex": [OOM_ABORT_PATTERN],
            "output_regex": rf"(?<![A-Za-z0-9_]){metric}[\s:=]+(?P<metric>-?[0-9][0-9.eE+-]*)",
        }

    def _enqueue_calib_grid(self, ctx: ContextProtocol) -> None:
        s = ctx.state
        rep = s["survey"]["report"]
        grid = s["calib"]["grid"]
        ablations = [a for a in (rep.get("ablations") or []) if isinstance(a, Mapping) and a.get("name")]
        jobs: dict[str, str] = {}
        first = True
        for idx, pt in enumerate(grid):
            seeds = [0] if pt.get("ref") else [0, 1, 2]
            runs: list[tuple[str, str | None, int]] = [("base", None, sd) for sd in seeds]
            runs += [(f"abl:{a['name']}", str(a["name"]), 0) for a in ablations]
            for label, abl, sd in runs:
                key = f"{label}|{idx}|{sd}"
                timeout = f"{int(max(1800, 4 * float(pt['cost_s'])))}s"
                name = self._enqueue(
                    ctx,
                    "base",
                    stem="calib",
                    title=f"标定 {label} f={pt['fraction']:g} e={pt['epochs']} s{sd}",
                    argv=self._train_argv(
                        ctx,
                        fraction=pt["fraction"],
                        epochs=pt["epochs"],
                        seed=sd,
                        lr=1.0,
                        ablation=abl,
                        init_eval=first and label == "base",
                    ),
                    cwd=self._survey_cwd(ctx),
                    meta={"step": "calib", "key": key},
                    timeout=timeout,
                    watch=self._train_watch(),
                    max_retries=1,
                )
                first = False
                jobs[key] = self._art(ctx, "jobs", name, "metrics.json")
        s["calib"]["jobs"] = jobs
        s["calib"]["pending"] = len(jobs)
        s["calib"]["ablations"] = [dict(a) for a in ablations]

    def _start_understand(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        s["phase"] = "understand"
        rep = s["survey"]["report"]
        plan = auto_fidelity_plan(rep, cfg)
        cfg["fractions"] = plan["fractions"]
        cfg["full_timeout"] = plan["full_timeout"]
        s["calib"]["auto_plan"] = plan
        s["calib"]["grid"] = plan["grid"]
        s["calib"]["epochs_full"] = max(1, int(rep.get("epochs_full") or 20))
        s["calib"]["sec_epoch_full"] = float(rep.get("sec_epoch_full") or 60.0)
        ctx.headline(
            f"BlockFit 阶段 0：预估全量耗时 {plan['t_full_est_s']}s（{plan['regime']}），"
            "并行启动基线全量、代码逆向业务挖掘、单 block 测时与多保真标定"
        )
        # 1. baseline full training x2 seeds (background)
        self._enqueue_base_full(ctx, 1.0)
        # 2. zero-prior codebase business context & communication-principle excavation
        actions: list[Action] = [self._domain_task(ctx, None, None)]
        # 3. block export (+ diagnostic ablations) -> latency -> hardware map
        actions.append(self._base_export_task(ctx))
        # 4. fidelity calibration grid
        self._enqueue_calib_grid(ctx)
        return actions

    def _enqueue_base_full(self, ctx: ContextProtocol, lr: float, *, missing_only: bool = False) -> None:
        s = ctx.state
        key = fmt_lr(lr)
        if key in s["baseline"]["full"] and not missing_only:
            return
        existing = s["baseline"]["full"].setdefault(key, {})
        for seed in (0, 1):
            if missing_only and _is_num(existing.get(str(seed))):
                continue
            existing.pop(str(seed), None)
            out_dir = self._art(ctx, "jobs", f"base-full-lr{key}-s{seed}")
            self._enqueue(
                ctx,
                "full",
                stem=f"base-full-lr{key}-s{seed}",
                title=f"基线全量训练 lr×{key} seed {seed}",
                argv=self._full_argv(ctx, out_dir, seed, lr),
                cwd=self._survey_cwd(ctx),
                meta={"step": "base_full", "lr": key, "seed": seed, "out_dir": out_dir},
                timeout=self._cfg(ctx)["full_timeout"],
                watch=self._full_watch(ctx),
                max_retries=1,
                out_dir=out_dir,
            )

    def _metric_from(self, ctx: ContextProtocol, ev: TaskDone, out_dir: str | None) -> float | None:
        """Full-training metric: output_regex capture, GROVE_OUTPUT_JSON, or {out_dir}/metrics.json (read only)."""
        name = self._cfg(ctx)["metric"]
        out = ev.output_json or {}
        for key in ("metric", name):
            if _is_num(out.get(key)):
                return float(out[key])
        if out_dir:
            try:
                data = json.loads(Path(out_dir, "metrics.json").read_text(encoding="utf-8"))
                for key in (name, "metric"):
                    if _is_num(data.get(key)):
                        return float(data[key])
            except (OSError, ValueError, AttributeError):
                return None
        return None

    def _done_base_full(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        lr, seed = str(ev.task.meta.get("lr")), str(ev.task.meta.get("seed"))
        m = self._metric_from(ctx, ev, ev.task.meta.get("out_dir"))
        if m is None:
            return self._baseline_full_broken(ctx, lr, f"no `{self._cfg(ctx)['metric']}` found in the output")
        s["baseline"]["full"].setdefault(lr, {})[seed] = m
        return self._check_accept(ctx)

    def _failed_base_full(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._baseline_full_broken(ctx, str(ev.task.meta.get("lr")), reason)

    def _baseline_full_broken(self, ctx: ContextProtocol, lr: str, reason: str) -> list[Action]:
        if lr == "1":
            return [
                Attention(
                    "BlockFit: the baseline full training (original recipe) failed, so acceptance can never be "
                    f"judged. Fix full_train_cmd and resume. Reason: {reason[:800]}"
                )
            ]
        ctx.state["baseline"]["full"].pop(lr, None)
        self._log_fail(ctx, f"baseline full training with lr×{lr} failed; ignoring that variant")
        return []

    # ---- domain ------------------------------------------------------

    def _domain_task(self, ctx: ContextProtocol, refresh: str | None, feedback: str | None) -> Task:
        body = briefs.domain_analyst(
            self._research_doc(ctx),
            str(ctx.inputs.get("block_target")),
            "The harness is `blockfit_harness/adapter.py` in this worktree (read-only for you).",
            refresh,
            feedback,
        )
        brief = self._wrap_brief(ctx, body, {"role": "domain_analyst", "step": "domain", "refresh": bool(refresh)})
        return self._agent(
            ctx,
            stem="domain",
            role="domain_analyst",
            title="代码逆向挖掘业务背景与通信机理" if not refresh else "业务背景与通信机理增量更新",
            brief=brief,
            deliverables=[
                {"path": "domain_model.json", "kind": "json"},
                {"path": "domain_probe.py", "kind": "code"},
                {"path": "counterfactuals.py", "kind": "code"},
                {"path": "invariants.py", "kind": "code"},
            ],
            meta={"step": "domain", "refresh": bool(refresh)},
            workdir={"from": f"task:{ctx.state['survey']['task_id']}"},
        )

    def _done_domain(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        d = ctx.state["domain"]
        d["pending_dir"] = str(ev.task.dir)
        d["pending_refresh"] = bool(ev.task.meta.get("refresh"))
        model = _thaw(ev.json("domain_model.json", default={}) or {})
        d["pending_model"] = dict(model) if isinstance(model, Mapping) else {}
        return [
            self._script_task(
                ctx,
                stem="domain-check",
                title="检验业务背景剖析、通信机理探针与工况分档",
                argv=[
                    sys.executable,
                    self._script(ctx, "domain_check.py"),
                    "--domain-dir",
                    str(ev.task.dir),
                    "--block-target",
                    str(ctx.inputs.get("block_target")),
                    "--fraction",
                    f"{min(self._cfg(ctx)['fractions']):g}",
                    "--out",
                    "{job_dir}",
                ],
                cwd=self._survey_cwd(ctx),
                meta={"step": "domain_check", "refresh": bool(ev.task.meta.get("refresh"))},
            )
        ]

    def _failed_domain(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._domain_retry(ctx, f"domain analyst failed: {reason}", bool(ev.task.meta.get("refresh")))

    def _domain_retry(self, ctx: ContextProtocol, feedback: str, refresh: bool) -> list[Action]:
        d = ctx.state["domain"]
        d["attempts"] += 1
        if d["attempts"] < self._cfg(ctx)["max_repair"]:
            return [self._domain_task(ctx, d.get("refresh_text") if refresh else None, feedback)]
        d["attempts"] = 0
        if not d.get("done"):
            d["done"] = True
            d["degraded"] = True
            self._log_fail(ctx, "domain model task failed repeatedly; continuing with direct codebase inspection")
            return self._maybe_diagnose(ctx)
        return []

    def _done_domain_check(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        d = ctx.state["domain"]
        chk = _thaw(ev.output_json or {})
        confirmed = [str(x) for x in (chk.get("confirmed") or [])]
        d["dir"] = d.get("pending_dir")
        d["model"] = d.get("pending_model") or {}
        d["check"] = chk
        d["attempts"] = 0
        d["version"] = int(d.get("version", 0)) + 1
        first = not d.get("done")
        d["done"] = True
        if first:
            return self._maybe_diagnose(ctx)
        ctx.headline(f"BlockFit：领域理解与推导链已更新到 v{d['version']}（实测确认 {len(confirmed)} 条）")
        return []

    def _failed_domain_check(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._domain_retry(ctx, f"domain_check crashed: {reason}", bool(ev.task.meta.get("refresh")))

    def _confirmed(self, ctx: ContextProtocol) -> list[str]:
        return [str(x) for x in (ctx.state["domain"].get("check") or {}).get("confirmed") or []]

    def _refuted(self, ctx: ContextProtocol) -> list[str]:
        return [str(x) for x in (ctx.state["domain"].get("check") or {}).get("refuted") or []]

    # ---- baseline block latency + hardware map -----------------------

    def _base_export_task(self, ctx: ContextProtocol) -> Task:
        return self._script_task(
            ctx,
            stem="base-export",
            title="导出基线 block 与消融 block（静态 ONNX）",
            argv=[
                sys.executable,
                self._script(ctx, "export_block.py"),
                "--block-target",
                str(ctx.inputs.get("block_target")),
                "--all-ablations",
                "--out",
                "{job_dir}",
            ],
            cwd=self._survey_cwd(ctx),
            meta={"step": "base_export"},
        )

    def _done_base_export(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        out = _thaw(ev.output_json or {})
        export_dir = str(out.get("export_dir") or "")
        if not export_dir:
            return self._base_latency_retry(ctx, "export produced no export_dir")
        ctx.state["baseline"]["export_dir"] = export_dir
        ctx.state["baseline"]["export_items"] = list(out.get("items") or ["baseline"])
        self._enqueue_latency(
            ctx,
            export_dir,
            list(out.get("items") or ["baseline"]),
            self._survey_cwd(ctx),
            {"step": "base_lat"},
            ctx.state["survey"]["task_id"],
            "基线 block 时延与 profiling",
        )
        return []

    def _failed_base_export(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._base_latency_retry(ctx, f"baseline block export failed: {reason}")

    def _base_latency_retry(self, ctx: ContextProtocol, reason: str) -> list[Action]:
        b = ctx.state["baseline"]
        b["lat_attempts"] = int(b.get("lat_attempts", 0)) + 1
        if b["lat_attempts"] >= self._cfg(ctx)["max_repair"]:
            return [
                Attention(f"BlockFit: the baseline block latency cannot be measured. Last problem: {reason[:1200]}")
            ]
        if b.get("export_dir"):
            self._enqueue_latency(
                ctx,
                b["export_dir"],
                b.get("export_items") or ["baseline"],
                self._survey_cwd(ctx),
                {"step": "base_lat"},
                ctx.state["survey"]["task_id"],
                "基线 block 时延（重试）",
            )
            return []
        return [self._base_export_task(ctx)]

    def _enqueue_latency(
        self,
        ctx: ContextProtocol,
        export_dir: str,
        items: Sequence[str],
        cwd: str,
        meta: Mapping[str, Any],
        worktree_task: str | None,
        title: str,
    ) -> None:
        name = f"{meta.get('step')}-{meta.get('cand') or 'base'}-{next_seq(ctx.state)}"
        meta = {**dict(meta), "export_dir": export_dir}
        if self._cfg(ctx)["use_latency_cmd"]:
            entry = {
                "name": name,
                "title": title,
                "argv": [
                    sys.executable,
                    self._script(ctx, "latency_run.py"),
                    "--export-dir",
                    export_dir,
                    "--cmd",
                    json.dumps(list(ctx.inputs.get("latency_cmd") or [])),
                    "--out",
                    self._art(ctx, "jobs", name),
                ],
                "cwd": cwd,
                "meta": meta,
                "accel": False,
                "resources": dict(self._cfg(ctx).get("latency_resources") or {}),
                "timeout": "2h",
                "watch": None,
                "max_retries": 1,
            }
        else:
            body = briefs.profiler(self._skill_hint(ctx), export_dir, list(items))
            entry = {
                "name": name,
                "title": title,
                "agent": True,
                "brief": self._wrap_brief(ctx, body, {"role": "profiler", **meta}),
                "workdir": {"from": f"task:{worktree_task}"} if worktree_task else None,
                "meta": meta,
            }
        ctx.state["queues"].setdefault("lat", []).append(entry)

    @staticmethod
    def _latency_payload(ev: TaskDone) -> dict[str, Any]:
        out = _thaw(ev.output_json or {})
        if not (isinstance(out, Mapping) and out.get("items")):
            out = _thaw(ev.json("latency.json", default={}) or {})
        items = out.get("items") if isinstance(out, Mapping) else None
        return dict(items) if isinstance(items, Mapping) else {}

    def _done_base_lat(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        b = ctx.state["baseline"]
        items = self._latency_payload(ev)
        base = items.get("baseline") or {}
        if not _is_num(base.get("latency_ms")) or float(base["latency_ms"]) <= 0:
            return self._base_latency_retry(
                ctx, f"latency.json has no positive items.baseline.latency_ms: {str(items)[:400]}"
            )
        b["latency_ms"] = float(base["latency_ms"])
        b["ops"] = list(base.get("ops") or [])
        b["abl_latency"] = {
            k[4:] if k.startswith("abl_") else k: float(v["latency_ms"])
            for k, v in items.items()
            if k != "baseline" and isinstance(v, Mapping) and _is_num(v.get("latency_ms"))
        }
        b["latency_json"] = str((ev.output_json or {}).get("latency_json") or Path(ev.task.dir) / "latency.json")
        lt = self._l_target(ctx)
        ctx.headline(f"BlockFit：基线 block 时延 {b['latency_ms']:.4g} ms，目标 ≤ {lt:.4g} ms")
        return [self._hw_task(ctx, None)]

    def _failed_base_lat(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._base_latency_retry(ctx, reason)

    def _hw_task(self, ctx: ContextProtocol, feedback: str | None) -> Task:
        b = ctx.state["baseline"]
        body = briefs.hw_analyst(
            self._skill_hint(ctx),
            str(b.get("latency_json")),
            str(b.get("export_dir")),
            str(ctx.inputs.get("block_target")),
        )
        if feedback:
            body += f"\n\nThe previous attempt was invalid:\n```text\n{feedback[:1000]}\n```"
        return self._agent(
            ctx,
            stem="hw",
            role="hw_analyst",
            title="芯片瓶颈图与硬件亲和规则",
            brief=self._wrap_brief(ctx, body, {"role": "hw_analyst", "step": "hw"}),
            deliverables=[{"path": "bottleneck_map.json", "kind": "json"}, {"path": "hw_rules.json", "kind": "json"}],
            meta={"step": "hw"},
            workdir={"from": f"task:{ctx.state['survey']['task_id']}"},
        )

    def _done_hw(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        hw = ctx.state["hw"]
        bmap = _thaw(ev.json("bottleneck_map.json", default={}) or {})
        rules = _thaw(ev.json("hw_rules.json", default={}) or {})
        rule_list = rules.get("rules") if isinstance(rules, Mapping) else None
        valid_rules = []
        for r in rule_list or []:
            chk = r.get("check") if isinstance(r, Mapping) else None
            if isinstance(chk, Mapping) and chk.get("type") in ("dim_multiple", "forbid_op", "max_op_count"):
                valid_rules.append(dict(r))
        hw["dir"] = str(ev.task.dir)
        hw["bottleneck"] = dict(bmap) if isinstance(bmap, Mapping) else {}
        hw["rules"] = valid_rules
        hw["rules_path"] = str(Path(ev.task.dir) / "hw_rules.json")
        hw["done"] = True
        return self._maybe_diagnose(ctx)

    def _failed_hw(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        hw = ctx.state["hw"]
        hw["attempts"] += 1
        if hw["attempts"] < self._cfg(ctx)["max_repair"]:
            return [self._hw_task(ctx, reason)]
        hw["done"] = True
        hw["degraded"] = True
        return self._maybe_diagnose(ctx)

    # ---- calibration -------------------------------------------------

    def _done_calib(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        return self._calib_progress(ctx)

    def _failed_calib(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        key = str(ev.task.meta.get("key"))
        ctx.state["calib"]["jobs"].pop(key, None)
        return self._calib_progress(ctx)

    def _calib_progress(self, ctx: ContextProtocol) -> list[Action]:
        c = ctx.state["calib"]
        c["pending"] = max(0, int(c.get("pending", 0)) - 1)
        if c["pending"] > 0:
            return []
        if not any(k.startswith("base|") for k in c["jobs"]):
            return [
                Attention("BlockFit: every baseline calibration training failed; the harness training loop is broken.")
            ]
        argv = [
            sys.executable,
            self._script(ctx, "calib_plan.py"),
            "--grid",
            json.dumps(c["grid"]),
            "--direction",
            self._cfg(ctx)["direction"],
            "--ablations",
            json.dumps(c.get("ablations") or []),
            "--out",
            "{job_dir}",
        ]
        for key, path in sorted(c["jobs"].items()):
            argv += ["--result", f"{key}={path}"]
        return [
            self._script_task(
                ctx, stem="calib-plan", title="选择保真度阶梯并冻结协议", argv=argv, meta={"step": "calib_plan"}
            )
        ]

    def _done_calib_plan(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        proto = _thaw(ev.output_json or {})
        if not proto.get("rung1") or not _is_num(proto.get("baseline_r1")):
            return [Attention(f"BlockFit: calibration produced no usable protocol: {str(proto)[:800]}")]
        proto["ver"] = 1
        s["calib"]["protocol"] = proto
        s["calib"]["done"] = True
        s["calib"]["protocol_path"] = str(Path(self._art(ctx, "jobs", ev.task.name, "protocol.json")))
        s["baseline"]["r1"] = float(proto["baseline_r1"])
        self._enqueue_base_r2(ctx, 1)
        return self._maybe_diagnose(ctx)

    def _failed_calib_plan(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return [Attention(f"BlockFit: calib_plan crashed: {reason[:800]}")]

    def _enqueue_base_r2(self, ctx: ContextProtocol, ver: int) -> None:
        proto = self._protocol(ctx)
        r2 = proto["rung2"]
        ctx.state["baseline"]["r2"][str(ver)] = {}
        for lr in self._cfg(ctx)["lr_scales"]:
            self._enqueue(
                ctx,
                "base",
                stem=f"base-r2-v{ver}-lr{fmt_lr(lr)}-s0",
                title=f"基线 rung2 lr×{fmt_lr(lr)} seed 0",
                argv=self._train_argv(ctx, fraction=r2["fraction"], epochs=r2["epochs"], seed=0, lr=lr),
                cwd=self._survey_cwd(ctx),
                meta={"step": "base_r2", "ver": ver, "lr": fmt_lr(lr), "seed": 0},
                timeout=f"{int(max(3600, 4 * float(r2.get('cost_s') or 900)))}s",
                watch=self._train_watch(),
                max_retries=1,
            )

    def _done_base_r2(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        ver = str(ev.task.meta.get("ver"))
        lr, seed = str(ev.task.meta.get("lr")), str(ev.task.meta.get("seed"))
        out = ev.output_json or {}
        m = out.get("metric")
        table = s["baseline"]["r2"].setdefault(ver, {})
        table.setdefault(lr, {})[seed] = float(m) if _is_num(m) else None
        bd = _thaw(out.get("breakdown") or {})
        if isinstance(bd, Mapping) and bd and _is_num(m):
            bd_map = s["baseline"].setdefault("breakdown2", {})
            if seed == "1" or lr not in bd_map:
                bd_map[lr] = {str(k): float(v) for k, v in bd.items() if _is_num(v)}
        return self._base_r2_progress(ctx, ver)

    def _failed_base_r2(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        ver = str(ev.task.meta.get("ver"))
        lr, seed = str(ev.task.meta.get("lr")), str(ev.task.meta.get("seed"))
        ctx.state["baseline"]["r2"].setdefault(ver, {}).setdefault(lr, {})[seed] = None
        return self._base_r2_progress(ctx, ver)

    def _base_r2_progress(self, ctx: ContextProtocol, ver: str) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        table = s["baseline"]["r2"].get(ver) or {}
        lrs = [fmt_lr(x) for x in cfg["lr_scales"]]
        seed0 = {lr: (table.get(lr) or {}).get("0", "missing") for lr in lrs}
        if any(v == "missing" for v in seed0.values()):
            return []
        if ver in s["baseline"]["r2_best_lr"]:
            best = s["baseline"]["r2_best_lr"][ver]
            if "1" in (table.get(best) or {}):
                return self._on_base_r2_ready(ctx, ver)
            return []
        valid = {lr: v for lr, v in seed0.items() if _is_num(v)}
        if not valid:
            return [Attention("BlockFit: the baseline fails to train at rung2 for every learning-rate scale.")]
        pick = min if cfg["direction"] == "min" else max
        best_lr = pick(valid, key=lambda k: valid[k])
        s["baseline"]["r2_best_lr"][ver] = best_lr
        r2 = self._protocol(ctx)["rung2"]
        self._enqueue(
            ctx,
            "base",
            stem=f"base-r2-v{ver}-lr{best_lr}-s1",
            title=f"基线 rung2 lr×{best_lr} seed 1",
            argv=self._train_argv(ctx, fraction=r2["fraction"], epochs=r2["epochs"], seed=1, lr=float(best_lr)),
            cwd=self._survey_cwd(ctx),
            meta={"step": "base_r2", "ver": int(ver), "lr": best_lr, "seed": 1},
            timeout=f"{int(max(3600, 4 * float(r2.get('cost_s') or 900)))}s",
            watch=self._train_watch(),
            max_retries=1,
        )
        if ver == "1" and best_lr != "1":
            self._enqueue_base_full(ctx, float(best_lr))
        return []

    def _base_r2_mean(self, ctx: ContextProtocol, ver: str) -> float | None:
        s = ctx.state
        best = s["baseline"]["r2_best_lr"].get(ver)
        if best is None:
            return None
        seeds = (s["baseline"]["r2"].get(ver) or {}).get(best) or {}
        if "1" not in seeds:
            return None
        return scoring.mean(v for v in seeds.values() if _is_num(v))

    def _on_base_r2_ready(self, ctx: ContextProtocol, ver: str) -> list[Action]:
        for cid in list(ctx.state["cand_order"]):
            c = ctx.state["cands"][cid]
            if c.get("stage") == "r2_wait" and str(c.get("proto_ver")) == ver:
                self._finish_r2(ctx, c)
        return []

    # ---- diagnosis + plan --------------------------------------------

    def _maybe_diagnose(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s["phase"] != "understand" or s["diagnosis"].get("emitted"):
            return []
        if not (s["domain"].get("done") and s["hw"].get("done") and s["calib"].get("done")):
            return []
        s["diagnosis"]["emitted"] = True
        d = s["domain"]
        argv = [
            sys.executable,
            self._script(ctx, "diagnose.py"),
            "--research-doc",
            self._research_doc(ctx),
            "--block-target",
            str(ctx.inputs.get("block_target")),
            "--contract",
            json.dumps(s["survey"].get("report") or {})[:20000],
            "--auto-plan",
            json.dumps(s["calib"].get("auto_plan") or {})[:5000],
            "--domain-model",
            str(Path(d["dir"]) / "domain_model.json") if d.get("dir") else "",
            "--domain-check",
            json.dumps(d.get("check") or {})[:20000],
            "--bottleneck",
            str(Path(s["hw"]["dir"]) / "bottleneck_map.json") if s["hw"].get("dir") else "",
            "--hw-rules",
            str(s["hw"].get("rules_path") or ""),
            "--latency-json",
            str(s["baseline"].get("latency_json") or ""),
            "--protocol",
            str(s["calib"].get("protocol_path") or ""),
            "--l-base",
            str(self._l_base(ctx)),
            "--l-target",
            str(self._l_target(ctx)),
            "--out",
            "{job_dir}",
        ]
        return [
            self._script_task(
                ctx, stem="diagnose", title="汇总诊断书 diagnosis.md", argv=argv, meta={"step": "diagnose"}
            )
        ]

    def _done_diagnose(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        out = _thaw(ev.output_json or {})
        s["diagnosis"]["path"] = str(out.get("diagnosis_md") or self._art(ctx, "jobs", ev.task.name, "diagnosis.md"))
        s["diagnosis"]["text"] = str(out.get("headline") or "")
        s["diagnosis"]["done"] = True
        s["phase"] = "plan"
        return [self._plan_task(ctx, None)]

    def _failed_diagnose(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        s = ctx.state
        s["diagnosis"]["path"] = ""
        s["diagnosis"]["done"] = True
        s["phase"] = "plan"
        return [self._plan_task(ctx, None)]

    def _plan_task(self, ctx: ContextProtocol, feedback: str | None) -> Task:
        cfg = self._cfg(ctx)
        body = briefs.planner(
            str(ctx.state["diagnosis"].get("path") or "(diagnosis unavailable: inspect codebase directly)"),
            cfg["lineages"],
            selection.CHANGE_CATEGORIES[:-1],
            self._confirmed(ctx),
            self._business_summary(ctx),
        )
        if feedback:
            body += f"\n\nThe previous directions.json was invalid:\n```text\n{feedback[:1200]}\n```"
        return self._agent(
            ctx,
            stem="plan",
            role="planner",
            title=f"立项：{cfg['lineages']} 条业务原创搜索方向",
            brief=self._wrap_brief(ctx, body, {"role": "planner", "step": "plan", "n": cfg["lineages"]}),
            deliverables=[{"path": "directions.json", "kind": "json"}],
            meta={"step": "plan"},
        )

    def _fallback_dirs(
        self, ctx: ContextProtocol, n: int, used_titles: Sequence[str] = (), radical_first: bool = False
    ) -> list[dict[str, Any]]:
        s = ctx.state
        return selection.fallback_directions(
            n,
            used_titles,
            radical_first=radical_first,
            domain_model=s["domain"].get("model"),
            confirmed_ids=self._confirmed(ctx),
            bottleneck=s["hw"].get("bottleneck"),
        )

    def _done_plan(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        raw = _thaw(ev.json("directions.json", default={}) or {})
        dirs, problems = selection.validate_directions(raw, cfg["lineages"], self._confirmed(ctx))
        if not dirs:
            s["plan"]["attempts"] += 1
            if s["plan"]["attempts"] < cfg["max_repair"]:
                return [self._plan_task(ctx, "\n".join(problems))]
        if len(dirs) < cfg["lineages"]:
            dirs = dirs + self._fallback_dirs(ctx, cfg["lineages"] - len(dirs), [d["title"] for d in dirs])
        return self._start_search(ctx, dirs)

    def _failed_plan(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        s = ctx.state
        s["plan"]["attempts"] += 1
        if s["plan"]["attempts"] < self._cfg(ctx)["max_repair"]:
            return [self._plan_task(ctx, reason)]
        return self._start_search(ctx, self._fallback_dirs(ctx, self._cfg(ctx)["lineages"]))

    def _start_search(self, ctx: ContextProtocol, dirs: Sequence[Mapping[str, Any]]) -> list[Action]:
        s = ctx.state
        s["plan"]["directions"] = [dict(d) for d in dirs]
        for d in dirs:
            self._add_lineage(ctx, d)
        s["phase"] = "search"
        s["campaign"]["start_wall"] = float(ctx.wall_seconds)
        s["campaign"]["start_eval"] = int(s["evaluated"])
        ctx.headline(f"BlockFit：进入搜索，{len(dirs)} 条谱系：" + "；".join(str(d["title"]) for d in dirs)[:200])
        return []

    def _add_lineage(self, ctx: ContextProtocol, direction: Mapping[str, Any]) -> str:
        s = ctx.state
        lid = f"L{len(s['lineage_order']) + 1}"
        s["lineages"][lid] = {
            "id": lid,
            "direction": dict(direction),
            "status": "active",
            "cands": [],
            "stall": 0,
            "n_eval": 0,
            "campaign": int(s["campaign"]["index"]),
        }
        s["lineage_order"].append(lid)
        return lid

    # ------------------------------------------------------------------
    # Search: minting proposals
    # ------------------------------------------------------------------

    def _active_lineages(self, ctx: ContextProtocol) -> list[dict[str, Any]]:
        s = ctx.state
        return [s["lineages"][lid] for lid in s["lineage_order"] if s["lineages"][lid]["status"] == "active"]

    def _mint(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        slots = int(cfg.get("train_slots") or cfg.get("gpu_slots") or 1)
        out: list[Action] = []
        if s["phase"] != "search":
            return out
        backlog = len(s["queues"].get("r1") or [])
        if backlog >= 2 * slots:
            return out
        active = self._active_lineages(ctx)
        in_lin_cap = max(2, math.ceil(slots / max(1, len(active))) + 1)
        for lin in active:
            pre = sum(1 for cid in lin["cands"] if s["cands"][cid].get("stage") in PRETRAIN_STAGES)
            unscored = sum(1 for cid in lin["cands"] if s["cands"][cid].get("stage") in (PRETRAIN_STAGES | {"r1"}))
            while pre < 2 and unscored < in_lin_cap:
                out.append(self._new_candidate(ctx, lin))
                pre += 1
                unscored += 1
        # merge candidates (combination of proven, orthogonal gains)
        if not any(c.get("stage") in PRETRAIN_STAGES and c.get("mode") == "merge" for c in s["cands"].values()):
            pair = selection.find_merge_pair(s["cands"], s["merged_pairs"])
            if pair and ctx.rng.random() < float(s["campaign"].get("merge_p", 0.3)):
                s["merged_pairs"].append(list(pair))
                a = s["cands"][pair[0]]
                lin = s["lineages"].get(a["lineage"])
                if lin and lin["status"] == "active":
                    out.append(self._new_candidate(ctx, lin, parent=pair[0], ref=pair[1], mode="merge"))
        return out

    def _parent_options(self, ctx: ContextProtocol, lin: Mapping[str, Any]) -> list[tuple[str, float]]:
        s = ctx.state
        opts: list[tuple[str, float]] = []
        base_d = self._base_d(ctx)
        opts.append(("base", float(base_d) if base_d is not None else 5.0))
        front = set(panels.front_ids(ctx))
        for cid in lin["cands"]:
            c = s["cands"][cid]
            if c.get("outcome") in selection.BAD_OUTCOMES or c.get("latency") is None:
                continue
            if c.get("stage") in PRETRAIN_STAGES:
                continue
            d = c.get("d")
            penalty = 0.0
            if d is None:
                if c.get("outcome") not in ("too_slow", "parked"):
                    continue
                parent = s["cands"].get(str(c.get("parent")))
                inherit = scoring.gain_estimate(parent, self._kappa(ctx))[0] if parent else 0.0
                d = self._cand_d(ctx, c, inherit=inherit if inherit is not None else 0.0)
                penalty = 2.0 if c.get("tier") == "D" else 1.0
            if d is None:
                continue
            if cid in front:
                penalty -= 0.5
            opts.append((cid, float(d) + penalty))
        return opts

    def _new_candidate(
        self,
        ctx: ContextProtocol,
        lin: dict[str, Any],
        parent: str | None = None,
        ref: str | None = None,
        mode: str = "propose",
    ) -> Task:
        s = ctx.state
        if parent is None:
            parent = selection.choose_parent(self._parent_options(ctx, lin), int(lin["n_eval"]), ctx.rng)
            if ctx.rng.random() < 0.15:
                others = [
                    c
                    for c in s["cands"].values()
                    if c.get("lineage") != lin["id"] and c.get("d") is not None and c.get("arch_task")
                ]
                if others:
                    ref = min(others, key=lambda c: float(c["d"]))["id"]
        cid = f"c{len(s['cand_order']) + 1:04d}"
        pc = s["cands"].get(parent) if parent != "base" else None
        cand = {
            "id": cid,
            "lineage": lin["id"],
            "parent": parent,
            "ref": ref,
            "mode": mode,
            "gen": (int(pc.get("gen", 0)) + 1) if pc else 1,
            "stage": "propose",
            "outcome": None,
            "arch_task": None,
            "repairs": 0,
            "hyp": {},
            "title": "",
            "category": "merge" if mode == "merge" else str(lin["direction"].get("category") or ""),
            "latency": None,
            "ops": [],
            "tier": "?",
            "review": None,
            "gain1": None,
            "m1": None,
            "r2": {},
            "gain2": None,
            "best_lr": None,
            "proto_ver": int(s["proto_ver"]),
            "full": {},
            "gain_full": None,
            "mech_status": "pending",
            "mech": {},
            "d": None,
            "step": None,
            "graph_hash": None,
            "params": None,
            "macs": None,
            "lint": [],
            "full_priority": 0,
            "campaign": int(s["campaign"]["index"]),
        }
        s["cands"][cid] = cand
        s["cand_order"].append(cid)
        lin["cands"].append(cid)
        return self._architect_task(ctx, cand, mode, None)

    def _situation(self, ctx: ContextProtocol, cand: Mapping[str, Any]) -> str:
        s = ctx.state
        cfg = self._cfg(ctx)
        proto = self._protocol(ctx)
        sigma1 = scoring.sigma_for("r1", proto)
        lb, lt, need = self._l_base(ctx), self._l_target(ctx), self._need(ctx)
        lines = [
            f"Baseline block latency {lb:.4g} ms; latency target {lt:.4g} ms; required accuracy gain {need:.4g} "
            f"({cfg['metric']}, {'lower' if cfg['direction'] == 'min' else 'higher'} is better); "
            f"required business-grounded novelty >= {cfg['min_novelty']}/5; noise sigma at rung1 = {sigma1:.3g}."
            if _is_num(lb) and _is_num(lt)
            else f"Baseline latency not measured yet; required business-grounded novelty >= {cfg['min_novelty']}/5.",
        ]
        biz_sum = self._business_summary(ctx)
        if biz_sum:
            lines.append(f"Excavated codebase business context: {biz_sum}")
        best = panels.best_candidate(ctx)
        if best:
            lines.append(
                f"Best candidate so far: {best['id']} (gain {best.get('gain_txt')}, "
                f"latency {best.get('latency'):.4g} ms, d = {best.get('d')})."
            )
        parent = str(cand.get("parent"))
        if parent == "base":
            lines.append("Your parent is the baseline block (gain 0).")
            if _is_num(lb) and _is_num(lt):
                lines.append(f"Baseline distance to acceptance d = {self._base_d(ctx)}.")
            lines.append(f"Parent bottlenecks: {ops_text(s['baseline'].get('ops') or [])}")
        else:
            pc = s["cands"].get(parent) or {}
            g, src = scoring.gain_estimate(pc, self._kappa(ctx))
            acc_gap, lat_gap = scoring.distance_parts(
                g, pc.get("latency"), need, scoring.sigma_for(src or "r1", proto), lt
            )
            lines.append(
                f"Your parent {parent}: {pc.get('title') or ''} - gain {g if g is None else round(g, 4)} "
                f"(from {src or 'none'}), latency {pc.get('latency')} ms, {tier_text(str(pc.get('tier')))}."
            )
            if not math.isnan(acc_gap):
                lines.append(
                    f"Parent distance to acceptance: accuracy short by {acc_gap:.4g}, latency short by "
                    f"{lat_gap * 100:.0f}% -> d = {pc.get('d')}."
                )
            lines.append(f"Parent bottlenecks: {ops_text(pc.get('ops') or [])}")
            if pc.get("tier") == "D" or pc.get("outcome") in ("too_slow", "parked"):
                lines.append(
                    "The parent is too slow. Your first priority is to cut its latency while keeping its idea."
                )
            if pc.get("lint"):
                lines.append(f"Hardware-rule warnings on the parent: {'; '.join(map(str, pc['lint']))[:300]}")
        lin = s["lineages"].get(str(cand.get("lineage"))) or {}
        rejected_notes = []
        for scid in (lin.get("cands") or ())[-8:]:
            sc = s["cands"].get(scid) or {}
            if sc.get("outcome") == "rejected":
                rv = sc.get("review") or {}
                why = rv.get("reject_reason") or rv.get("comment") or "ungrounded or generic design"
                rejected_notes.append(f"{scid} ({sc.get('title') or 'untitled'}): {str(why)[:180]}")
        if rejected_notes:
            lines.append(
                "Recent pre-training review rejections in this lineage (do NOT repeat generic/ungrounded tweaks): "
                + " | ".join(rejected_notes[-3:])
            )
        siblings = [
            f"{scid} ({s['cands'][scid].get('title') or s['cands'][scid].get('stage')})"
            for scid in (lin.get("cands") or ())
            if scid != cand.get("id")
            and s["cands"][scid].get("outcome") is None
            and s["cands"][scid].get("stage") != "closed"
        ]
        if siblings:
            lines.append(
                "In-flight sibling experiments running asynchronously in this same lineage: "
                + ", ".join(siblings[-5:])
                + " — explore a distinct variation or mechanism so concurrent runs do not duplicate each other."
            )
        lines.append(f"Lineage {lin.get('id')}: stall counter {lin.get('stall', 0)}/4 (non-forward steps in a row).")
        return situation_text(lines)

    def _architect_task(self, ctx: ContextProtocol, cand: dict[str, Any], mode: str, feedback: str | None) -> Task:
        s = ctx.state
        lin = s["lineages"][cand["lineage"]]
        parent = str(cand["parent"])
        if mode == "repair":
            src_task = cand["arch_task"]
        elif parent == "base":
            src_task = s["survey"]["task_id"]
        else:
            src_task = s["cands"][parent]["arch_task"]
        parents = [src_task]
        ref_desc = ""
        ref = cand.get("ref")
        if ref and ref in s["cands"]:
            rc = s["cands"][ref]
            parents.append(rc["arch_task"])
            ref_desc = (
                f"Reference candidate {ref} ({rc.get('title')}): gain {rc.get('gain2') or rc.get('gain1')}, "
                f"latency {rc.get('latency')} ms. Its patch: `{rc.get('patch') or 'n/a'}`, its plan: "
                f"`{rc.get('plan_path') or 'n/a'}`."
            )
        pc = s["cands"].get(parent) if parent != "base" else None
        parent_desc = (
            "baseline block" if pc is None else f"{parent} {pc.get('title') or ''} (plan: `{pc.get('plan_path')}`)"
        )
        hint = (
            f"Diagnosis (excavated business context, data-pipeline clues & chip bottlenecks): "
            f"`{s['diagnosis'].get('path')}`. Domain model: "
            f"`{Path(s['domain']['dir']) / 'domain_model.json' if s['domain'].get('dir') else 'n/a'}` "
            f"(confirmed derivations: {', '.join(self._confirmed(ctx)) or 'none'}; refuted: "
            f"{', '.join(self._refuted(ctx)) or 'none'}). Chip hardware rules: `{s['hw'].get('rules_path') or 'n/a'}`. "
            f"Chip-friendly execution rules: `{self._ref(ctx, 'hw_friendly_rules.md')}`. Structural categories: "
            f"`{self._ref(ctx, 'change_categories.md')}`. "
            f"{self._skill_hint(ctx)} You may use the skill for a quick local check of your block."
        )
        body = briefs.architect(
            mode,
            cand["id"],
            str(ctx.inputs.get("block_target")),
            lin["direction"],
            parent_desc,
            ref_desc,
            [f"when {n.get('trigger')}, {n.get('action')} ({n.get('evidence')})" for n in s.get("notes") or []],
            selection.CHANGE_CATEGORIES,
            hint,
            feedback,
        )
        brief = self._wrap_brief(
            ctx,
            body,
            {"role": "architect", "step": "propose", "cand": cand["id"], "mode": mode, "parent": parent, "ref": ref},
            situation=self._situation(ctx, cand),
        )
        title = {"repair": f"修复 {cand['id']}", "merge": f"合并候选 {cand['id']}"}.get(mode, f"设计候选 {cand['id']}")
        cand["stage"] = "propose"
        return self._agent(
            ctx,
            stem=f"{mode}-{cand['id']}",
            role="architect",
            title=f"{title}（{lin['id']} {lin['direction'].get('title', '')}）",
            brief=brief,
            deliverables=[{"path": "plan.md", "kind": "markdown"}, {"path": "hypothesis.json", "kind": "json"}],
            meta={"step": "propose", "cand": cand["id"], "mode": mode},
            workdir={"from": f"task:{src_task}", "parents": [p for p in parents if p]},
        )

    # ------------------------------------------------------------------
    # Search: candidate pipeline
    # ------------------------------------------------------------------

    def _cand(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> dict[str, Any] | None:
        cid = ev.task.meta.get("cand")
        return ctx.state["cands"].get(str(cid)) if cid else None

    def _done_propose(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        c["arch_task"] = ev.task.id
        hyp = _thaw(ev.json("hypothesis.json", default={}) or {})
        if isinstance(hyp, Mapping):
            c["hyp"] = dict(hyp)
            c["title"] = str(hyp.get("title") or c.get("title") or "")[:80]
            cat = str(hyp.get("category") or "").strip()
            if cat and c.get("mode") != "merge":
                c["category"] = cat
        c["plan_path"] = str(Path(ev.task.dir) / "plan.md")
        c["hyp_path"] = str(Path(ev.task.dir) / "hypothesis.json")
        if ev.commit is not None and ev.commit.patch_path is not None:
            c["patch"] = str(ev.commit.patch_path)
        actions: list[Action] = [self._check_task(ctx, c)]
        if c.get("review") is None and not c.get("review_inflight"):
            c["review_inflight"] = True
            actions.append(self._review_task(ctx, c))
        return actions

    def _failed_propose(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        if c.get("arch_task") and c["repairs"] < self._cfg(ctx)["max_repair"]:
            c["repairs"] += 1
            return [self._architect_task(ctx, c, "repair", f"Your previous repair attempt failed: {reason}")]
        self._close(ctx, c, "failed")
        return []

    def _check_task(self, ctx: ContextProtocol, c: dict[str, Any]) -> Task:
        s = ctx.state
        d = s["domain"]
        inv = [
            str(Path(d["dir"]) / str(item))
            for item in ((d.get("check") or {}).get("hard_invariants") or ())
            if d.get("dir")
        ]
        known = sorted(
            {str(o["graph_hash"]) for o in s["cands"].values() if o.get("graph_hash") and o["id"] != c["id"]}
        )
        c["stage"] = "check"
        return self._script_task(
            ctx,
            stem=f"check-{c['id']}",
            title=f"{c['id']} 范围/形状/导出/不变量/硬件规则检查",
            argv=[
                sys.executable,
                self._script(ctx, "cand_check.py"),
                "--block-target",
                str(ctx.inputs.get("block_target")),
                "--base-commit",
                str(s["survey"].get("commit") or ""),
                "--fingerprint",
                str(s["survey"]["report"].get("fingerprint") or ""),
                "--hw-rules",
                str(s["hw"].get("rules_path") or ""),
                "--invariants",
                json.dumps(inv),
                "--domain-dir",
                str(d.get("dir") or ""),
                "--known-hashes",
                json.dumps(known[-400:]),
                "--fraction",
                f"{min(self._cfg(ctx)['fractions']):g}",
                "--out",
                "{job_dir}",
            ],
            cwd=f"task:{c['arch_task']}",
            meta={"step": "check", "cand": c["id"]},
            timeout="1h",
        )

    def _done_check(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        out = _thaw(ev.output_json or {})
        c["params"] = out.get("params")
        c["macs"] = out.get("macs")
        c["lint"] = list(out.get("lint") or [])[:8]
        if not out.get("ok"):
            outcome = "violation" if out.get("violation") else "failed"
            return self._repair_or_close(ctx, c, str(out.get("message") or "candidate check failed"), outcome)
        gh = str(out.get("graph_hash") or "")
        dup = next(
            (o["id"] for o in ctx.state["cands"].values() if gh and o.get("graph_hash") == gh and o["id"] != c["id"]),
            None,
        )
        if dup:
            return self._repair_or_close(
                ctx,
                c,
                f"The exported block graph is identical to candidate {dup}. Make a substantively different change.",
                "duplicate",
            )
        c["graph_hash"] = gh
        c["stage"] = "lat"
        self._enqueue_latency(
            ctx,
            str(out.get("export_dir")),
            ["cand"],
            f"task:{c['arch_task']}",
            {"step": "lat", "cand": c["id"]},
            c["arch_task"],
            f"{c['id']} block 时延与 profiling",
        )
        return []

    def _failed_check(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        return self._repair_or_close(ctx, c, f"cand_check crashed: {reason}", "failed")

    def _repair_or_close(self, ctx: ContextProtocol, c: dict[str, Any], message: str, outcome: str) -> list[Action]:
        if c["repairs"] < self._cfg(ctx)["max_repair"] and c.get("arch_task"):
            c["repairs"] += 1
            return [self._architect_task(ctx, c, "repair", message)]
        self._close(ctx, c, outcome)
        return []

    def _close(self, ctx: ContextProtocol, c: dict[str, Any], outcome: str) -> None:
        c["outcome"] = outcome
        c["stage"] = "closed"
        lin = ctx.state["lineages"].get(c["lineage"])
        if lin is not None and outcome in selection.BAD_OUTCOMES | {"too_slow", "parked"}:
            lin["stall"] = int(lin.get("stall", 0)) + 1

    def _review_task(self, ctx: ContextProtocol, c: Mapping[str, Any]) -> Task:
        s = ctx.state
        d = s["domain"]
        cfg = self._cfg(ctx)
        body = briefs.reviewer(
            c["id"],
            str(c.get("plan_path")),
            str(c.get("hyp_path")),
            str(c.get("patch") or "(see the worktree diff)"),
            str(Path(d["dir"]) / "domain_model.json") if d.get("dir") else "n/a",
            str(s["diagnosis"].get("path") or "n/a"),
            self._refuted(ctx),
            min_novelty=cfg["min_novelty"],
        )
        return self._agent(
            ctx,
            stem=f"review-{c['id']}",
            role="reviewer",
            title=f"{c['id']} 算力前业务贴合与创新评审",
            brief=self._wrap_brief(ctx, body, {"role": "reviewer", "step": "review", "cand": c["id"]}),
            deliverables=[{"path": "review.json", "kind": "json"}],
            meta={"step": "review", "cand": c["id"]},
        )

    def _done_review(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        rv = ev.json("review.json", default={}) or {}
        verdict = str(rv.get("verdict") or "pass").lower() if isinstance(rv, Mapping) else "pass"
        raw_nov = rv.get("novelty") if isinstance(rv, Mapping) else None
        novelty = int(float(raw_nov)) if _is_num(raw_nov) else None
        review_rec: dict[str, Any] = {
            "verdict": "reject" if verdict == "reject" else "pass",
            "physics_ok": bool(rv.get("physics_ok", True)) if isinstance(rv, Mapping) else True,
            "business_fit": bool(rv.get("business_fit", True)) if isinstance(rv, Mapping) else True,
            "novelty": novelty,
            "comment": str(rv.get("comment") or "")[:300] if isinstance(rv, Mapping) else "",
        }
        ok_rv, why_rv = scoring.review_passes_gate(review_rec, min_novelty=self._cfg(ctx)["min_novelty"])
        if not ok_rv:
            review_rec["verdict"] = "reject"
            review_rec["reject_reason"] = why_rv[:300]
        c["review"] = review_rec
        c["review_inflight"] = False
        self._gate(ctx, c)
        return []

    def _failed_review(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        c["review"] = {
            "verdict": "pass",
            "physics_ok": True,
            "business_fit": True,
            "novelty": None,
            "comment": "review unavailable",
        }
        c["review_inflight"] = False
        self._gate(ctx, c)
        return []

    def _done_lat(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        items = self._latency_payload(ev)
        item = items.get("cand") or (next(iter(items.values())) if items else {})
        if not isinstance(item, Mapping) or not _is_num(item.get("latency_ms")) or float(item["latency_ms"]) <= 0:
            return self._repair_or_close(
                ctx, c, "The block latency could not be measured (export or measurement error).", "latency_failed"
            )
        c["latency"] = float(item["latency_ms"])
        c["ops"] = list(item.get("ops") or [])[:12]
        c["tier"] = scoring.tier(c["latency"], self._l_target(ctx), self._l_base(ctx))
        parent = ctx.state["cands"].get(str(c.get("parent")))
        c["bneck_diff"] = bottleneck_diff(
            c["ops"], parent.get("ops") if parent else ctx.state["baseline"].get("ops") or []
        )
        c["stage"] = "gate"
        self._gate(ctx, c)
        return []

    def _failed_lat(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        return self._repair_or_close(ctx, c, f"Block latency measurement failed: {reason}", "latency_failed")

    def _gate(self, ctx: ContextProtocol, c: dict[str, Any]) -> None:
        if c.get("stage") != "gate" or c.get("review") is None:
            return
        ok_rv, _ = scoring.review_passes_gate(c["review"], min_novelty=self._cfg(ctx)["min_novelty"])
        if not ok_rv:
            self._close(ctx, c, "rejected")
            return
        if c["tier"] == "D":
            self._close(ctx, c, "too_slow")
            return
        if c["tier"] == "C":
            trained = [o for o in ctx.state["cands"].values() if o.get("r1_started")]
            n_c = sum(1 for o in trained if o.get("tier") == "C")
            if n_c + 1 > max(1, int(self._cfg(ctx)["stone_ratio"] * (len(trained) + 1))):
                self._close(ctx, c, "parked")
                return
        proto = self._protocol(ctx)["rung1"]
        c["stage"] = "r1"
        c["r1_started"] = True
        self._enqueue(
            ctx,
            "r1",
            stem=f"r1-{c['id']}",
            title=f"{c['id']} rung1 训练",
            argv=self._train_argv(ctx, fraction=proto["fraction"], epochs=proto["epochs"], seed=0, lr=1.0),
            cwd=f"task:{c['arch_task']}",
            meta={"step": "r1", "cand": c["id"]},
            timeout=f"{int(max(1800, 4 * float(proto.get('cost_s') or 600)))}s",
            watch=self._train_watch(),
            max_retries=1,
        )

    def _done_r1(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        c = self._cand(ctx, ev)
        if c is None:
            return []
        m = (ev.output_json or {}).get("metric")
        if not _is_num(m):
            return self._repair_or_close(
                ctx, c, "Training at rung1 produced no metric (diverged or crashed).", "train_failed"
            )
        cfg = self._cfg(ctx)
        c["m1"] = float(m)
        c["gain1"] = scoring.gain(float(m), float(s["baseline"]["r1"]), cfg["direction"])
        c["breakdown1"] = _thaw((ev.output_json or {}).get("breakdown") or {})
        c["d"] = self._cand_d(ctx, c)
        s["evaluated"] += 1
        lin = s["lineages"][c["lineage"]]
        lin["n_eval"] += 1
        sigma1 = scoring.sigma_for("r1", self._protocol(ctx))
        parent = s["cands"].get(str(c["parent"]))
        p_point = (
            (float(parent["latency"]), float(scoring.gain_estimate(parent, 1.0)[0] or 0.0))
            if parent and _is_num(parent.get("latency"))
            else (float(self._l_base(ctx) or c["latency"]), 0.0)
        )
        c["step"] = scoring.step_direction((float(c["latency"]), float(c["gain1"])), p_point, sigma1)
        lin["stall"] = 0 if c["step"] == "forward" else int(lin.get("stall", 0)) + 1
        s["history"].append(
            {
                "idx": s["evaluated"],
                "cand": c["id"],
                "d": c["d"],
                "gain": c["gain1"],
                "latency": c["latency"],
                "title": c.get("title"),
            }
        )
        del s["history"][:-500]
        # promotion to rung2
        pool = {
            cid: o
            for cid, o in s["cands"].items()
            if o.get("campaign") == c.get("campaign") and _is_num(o.get("gain1"))
        }
        promoted = [o for o in s["cands"].values() if o.get("r2_started")]
        ok, why = scoring.promote_to_rung2(
            c["id"],
            pool,
            sigma1,
            list(self._protocol(ctx).get("slow_start") or []),
            sum(1 for o in promoted if o.get("promote_reason") == "slow-start category quota"),
            len(promoted),
            {cid: o.get("d") for cid, o in pool.items()},
        )
        c["promote_reason"] = why
        if ok:
            self._enqueue_r2(ctx, c)
        else:
            c["stage"] = "closed"
            c["outcome"] = "r1_done"
        actions: list[Action] = []
        actions += self._maybe_notes(ctx)
        actions += self._maybe_campaign(ctx)
        return actions

    def _failed_r1(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        return self._repair_or_close(ctx, c, f"Training at rung1 failed: {reason}", "train_failed")

    def _enqueue_r2(self, ctx: ContextProtocol, c: dict[str, Any]) -> None:
        r2 = self._protocol(ctx)["rung2"]
        c["stage"] = "r2"
        c["r2_started"] = True
        c["proto_ver"] = int(ctx.state["proto_ver"])
        c["r2"] = {}
        for lr in self._cfg(ctx)["lr_scales"]:
            self._enqueue_r2_job(ctx, c, lr, 0, r2)

    def _enqueue_r2_job(
        self, ctx: ContextProtocol, c: dict[str, Any], lr: float, seed: int, r2: Mapping[str, Any]
    ) -> None:
        self._enqueue(
            ctx,
            "r2",
            stem=f"r2-{c['id']}-lr{fmt_lr(lr)}-s{seed}",
            title=f"{c['id']} rung2 lr×{fmt_lr(lr)} seed {seed}",
            argv=self._train_argv(ctx, fraction=r2["fraction"], epochs=r2["epochs"], seed=seed, lr=lr),
            cwd=f"task:{c['arch_task']}",
            meta={"step": "r2", "cand": c["id"], "lr": fmt_lr(lr), "seed": seed},
            timeout=f"{int(max(3600, 4 * float(r2.get('cost_s') or 900)))}s",
            watch=self._train_watch(),
            max_retries=1,
        )

    def _done_r2(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        m = (ev.output_json or {}).get("metric")
        lr, seed = str(ev.task.meta.get("lr")), str(ev.task.meta.get("seed"))
        c["r2"].setdefault(lr, {})[seed] = float(m) if _is_num(m) else None
        if seed == "1" and _is_num(m):
            c["breakdown2"] = _thaw((ev.output_json or {}).get("breakdown") or {})
        return self._r2_progress(ctx, c)

    def _failed_r2(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        lr, seed = str(ev.task.meta.get("lr")), str(ev.task.meta.get("seed"))
        c["r2"].setdefault(lr, {})[seed] = None
        return self._r2_progress(ctx, c)

    def _r2_progress(self, ctx: ContextProtocol, c: dict[str, Any]) -> list[Action]:
        cfg = self._cfg(ctx)
        lrs = [fmt_lr(x) for x in cfg["lr_scales"]]
        seed0 = {lr: (c["r2"].get(lr) or {}).get("0", "missing") for lr in lrs}
        if any(v == "missing" for v in seed0.values()):
            return []
        if c.get("best_lr") is None:
            valid = {lr: v for lr, v in seed0.items() if _is_num(v)}
            if not valid:
                self._close(ctx, c, "train_failed")
                return []
            pick = min if cfg["direction"] == "min" else max
            c["best_lr"] = pick(valid, key=lambda k: valid[k])
            self._enqueue_r2_job(ctx, c, float(c["best_lr"]), 1, self._protocol(ctx)["rung2"])
            return []
        if "1" not in (c["r2"].get(c["best_lr"]) or {}):
            return []
        self._finish_r2(ctx, c)  # merges are minted in _mint once a valid pair exists
        return []

    def _finish_r2(self, ctx: ContextProtocol, c: dict[str, Any]) -> None:
        s = ctx.state
        ver = str(c.get("proto_ver"))
        base_mean = self._base_r2_mean(ctx, ver)
        if base_mean is None:
            c["stage"] = "r2_wait"
            return
        vals = [v for v in (c["r2"].get(c["best_lr"]) or {}).values() if _is_num(v)]
        if not vals:
            self._close(ctx, c, "train_failed")
            return
        m = sum(vals) / len(vals)
        cfg = self._cfg(ctx)
        c["m2"] = m
        c["gain2"] = scoring.gain(m, base_mean, cfg["direction"])
        c["d"] = self._cand_d(ctx, c)
        parent = s["cands"].get(str(c["parent"]))
        sigma2 = scoring.sigma_for("r2", self._protocol(ctx))
        if parent and _is_num(parent.get("gain2")) and _is_num(parent.get("latency")):
            c["step"] = scoring.step_direction(
                (float(c["latency"]), float(c["gain2"])), (float(parent["latency"]), float(parent["gain2"])), sigma2
            )
        r2_pool = {cid: o for cid, o in s["cands"].items() if _is_num(o.get("gain2"))}
        prio = scoring.full_priority(
            c, r2_pool, needed_gain(cfg, base_mean), self._kappa(ctx), float(self._l_base(ctx) or 0)
        )
        c["full_priority"] = prio
        if prio == 1:
            self._enqueue_full(ctx, c)
        elif prio == 2:
            c["stage"] = "full_backlog"
            s["full_backlog"].append(c["id"])
        else:
            c["stage"] = "closed"
            c["outcome"] = "r2_done"

    # ---- full training + mechanism check ------------------------------

    def _enqueue_full(self, ctx: ContextProtocol, c: dict[str, Any]) -> None:
        c["stage"] = "full"
        c["full"] = {}
        lr = float(c.get("best_lr") or 1.0)
        for seed in (0, 1):
            out_dir = self._art(ctx, "jobs", f"full-{c['id']}-s{seed}")
            self._enqueue(
                ctx,
                "full",
                stem=f"full-{c['id']}-s{seed}",
                title=f"{c['id']} 全量训练 seed {seed}（lr×{fmt_lr(lr)}）",
                argv=self._full_argv(ctx, out_dir, seed, lr),
                cwd=f"task:{c['arch_task']}",
                meta={"step": "full", "cand": c["id"], "seed": seed, "out_dir": out_dir},
                timeout=self._cfg(ctx)["full_timeout"],
                watch=self._full_watch(ctx),
                max_retries=1,
                out_dir=out_dir,
            )
        self._start_mech(ctx, c)

    def _counterfactual_for(self, ctx: ContextProtocol, c: Mapping[str, Any]) -> tuple[str, str] | None:
        d = ctx.state["domain"]
        if not d.get("dir"):
            return None
        confirmed = set(self._confirmed(ctx))
        cited = [str(x) for x in (c.get("hyp") or {}).get("derivation_ids") or []]
        derivs = {
            str(x.get("id")): x for x in (d.get("model") or {}).get("derivations") or [] if isinstance(x, Mapping)
        }
        usable = set((d.get("check") or {}).get("counterfactuals_ok") or [])
        for did in cited:
            if did in confirmed and did in derivs and derivs[did].get("counterfactual"):
                ref = str(derivs[did]["counterfactual"])
                if usable and ref not in usable:
                    continue
                return did, str(Path(d["dir"]) / ref)
        return None

    def _start_mech(self, ctx: ContextProtocol, c: dict[str, Any]) -> None:
        s = ctx.state
        cf = self._counterfactual_for(ctx, c)
        if cf is None:
            rv = c.get("review") or {}
            c["mech_status"] = (
                "theory" if rv.get("verdict") == "pass" and rv.get("physics_ok", True) else "no_counterfactual"
            )
            return
        did, ref = cf
        c["mech"] = {"derivation": did, "cf": ref}
        c["mech_status"] = "running"
        proto = self._protocol(ctx)["rung1"]
        timeout = f"{int(max(1800, 4 * float(proto.get('cost_s') or 600)))}s"
        self._enqueue(
            ctx,
            "mech",
            stem=f"mech-{c['id']}",
            title=f"{c['id']} 机理检验（反事实 {did}）",
            argv=self._train_argv(
                ctx, fraction=proto["fraction"], epochs=proto["epochs"], seed=0, lr=1.0, transform=ref
            ),
            cwd=f"task:{c['arch_task']}",
            meta={"step": "mech", "cand": c["id"], "cf": ref},
            timeout=timeout,
            watch=self._train_watch(),
            max_retries=1,
        )
        cf_state = s["baseline"]["cf"]
        if ref not in cf_state:
            cf_state[ref] = "pending"
            self._enqueue(
                ctx,
                "mech",
                stem="base-cf",
                title=f"基线反事实训练（{did}）",
                argv=self._train_argv(
                    ctx, fraction=proto["fraction"], epochs=proto["epochs"], seed=0, lr=1.0, transform=ref
                ),
                cwd=self._survey_cwd(ctx),
                meta={"step": "base_cf", "cf": ref},
                timeout=timeout,
                watch=self._train_watch(),
                max_retries=1,
            )

    def _done_mech(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        m = (ev.output_json or {}).get("metric")
        c["mech"]["m_cf"] = float(m) if _is_num(m) else None
        self._resolve_mech(ctx)
        return self._check_accept(ctx)

    def _failed_mech(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        c["mech"]["m_cf"] = None
        c["mech"]["error"] = reason[:200]
        self._resolve_mech(ctx)
        return self._check_accept(ctx)

    def _done_base_cf(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        m = (ev.output_json or {}).get("metric")
        ctx.state["baseline"]["cf"][str(ev.task.meta.get("cf"))] = float(m) if _is_num(m) else None
        self._resolve_mech(ctx)
        return self._check_accept(ctx)

    def _failed_base_cf(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        ctx.state["baseline"]["cf"][str(ev.task.meta.get("cf"))] = None
        self._resolve_mech(ctx)
        return self._check_accept(ctx)

    def _resolve_mech(self, ctx: ContextProtocol) -> None:
        s = ctx.state
        sigma1 = scoring.sigma_for("r1", self._protocol(ctx))
        for c in s["cands"].values():
            if c.get("mech_status") != "running" or "m_cf" not in c["mech"]:
                continue
            base_cf = s["baseline"]["cf"].get(c["mech"]["cf"])
            if base_cf == "pending":
                continue
            rv = c.get("review") or {}
            theory_ok = rv.get("verdict") == "pass" and rv.get("physics_ok", True)
            if not _is_num(base_cf) or not _is_num(c["mech"].get("m_cf")) or not _is_num(c.get("gain1")):
                c["mech_status"] = "theory" if theory_ok else "error"
                continue
            g_cf = scoring.gain(float(c["mech"]["m_cf"]), float(base_cf), self._cfg(ctx)["direction"])
            drop = float(c["gain1"]) - g_cf
            c["mech"].update({"gain_cf": g_cf, "drop": drop, "need": 1.5 * sigma1})
            c["mech_status"] = "pass" if drop >= 1.5 * sigma1 else "fail"

    def _done_full(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        m = self._metric_from(ctx, ev, ev.task.meta.get("out_dir"))
        c["full"][str(ev.task.meta.get("seed"))] = m
        return self._full_progress(ctx, c)

    def _failed_full(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        c = self._cand(ctx, ev)
        if c is None:
            return []
        c["full"][str(ev.task.meta.get("seed"))] = None
        return self._full_progress(ctx, c)

    def _full_progress(self, ctx: ContextProtocol, c: dict[str, Any]) -> list[Action]:
        if len(c["full"]) < 2:
            return []
        vals = [v for v in c["full"].values() if _is_num(v)]
        if len(vals) < 2:
            c["stage"] = "closed"
            c["outcome"] = "full_failed"
            return []
        base_mean, _ = scoring.best_baseline_full(ctx.state["baseline"]["full"], self._cfg(ctx)["direction"])
        if base_mean is not None:
            self._set_full_gain(ctx, c, base_mean)
        c["stage"] = "full_done"
        return self._check_accept(ctx)

    def _set_full_gain(self, ctx: ContextProtocol, c: dict[str, Any], base_mean: float) -> None:
        if c.get("gain_full") is not None:
            return
        vals = [float(v) for v in c["full"].values() if _is_num(v)]
        c["gain_full"] = scoring.gain(sum(vals) / len(vals), base_mean, self._cfg(ctx)["direction"])
        c["d"] = self._cand_d(ctx, c)
        sigma2 = scoring.sigma_for("r2", self._protocol(ctx))
        if _is_num(c.get("gain2")) and abs(float(c["gain2"])) > sigma2:
            ctx.state["kappa_obs"].append(float(c["gain_full"]) / float(c["gain2"]))
        if c.get("full_priority") == 1 and float(c["gain_full"]) < self._need(ctx):
            ctx.state["drift"] = int(ctx.state.get("drift", 0)) + 1

    def _check_accept(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        base_mean, _ = scoring.best_baseline_full(s["baseline"]["full"], cfg["direction"])
        if base_mean is None:
            return []
        for c in s["cands"].values():
            if c.get("stage") != "full_done" or c.get("accept_result") is not None:
                continue
            if c.get("mech_status") in ("pending", "running"):
                continue
            self._set_full_gain(ctx, c, base_mean)
            res = scoring.acceptance(
                c,
                base_mean,
                needed_gain(cfg, base_mean),
                self._l_target(ctx),
                cfg["direction"],
                min_novelty=cfg["min_novelty"],
            )
            c["accept_result"] = res
            c["stage"] = "closed"
            c["outcome"] = "accepted" if res["accepted"] else "full_done"
            if res["accepted"]:
                s["accepted"].append(c["id"])
                if s["phase"] != "drain":
                    self._enter_drain(ctx)
                    ctx.headline(
                        f"BlockFit 验收通过：{c['id']} {c.get('title') or ''}（增益 {res['gain']:.4g}，"
                        f"block 时延 {c['latency']:.4g} ms）；等待在飞的全量训练结束后收尾",
                        notify=True,
                    )
        return []

    def _enter_drain(self, ctx: ContextProtocol) -> None:
        """Stop minting; keep only queued jobs that complete full trainings already running (and their mech checks)."""
        s = ctx.state
        s["phase"] = "drain"
        running = {str(info.get("cand")) for info in s["inflight"].values() if info.get("step") == "full"}
        running |= {
            c["id"] for c in s["cands"].values() if c.get("stage") == "full_done" and c.get("accept_result") is None
        }
        keep_cf = {
            str(e["meta"].get("cf")) for e in s["queues"].get("mech") or [] if str(e["meta"].get("cand")) in running
        }
        for q in list(s["queues"]):
            kept = []
            for e in s["queues"][q]:
                meta = e.get("meta") or {}
                if (q in ("full", "mech") and str(meta.get("cand")) in running) or (
                    q == "mech" and meta.get("step") == "base_cf" and str(meta.get("cf")) in keep_cf
                ):
                    kept.append(e)
            s["queues"][q] = kept
        s["full_backlog"] = []

    # ---- notes + campaigns -------------------------------------------

    def _maybe_notes(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s["phase"] != "search" or s.get("notes_inflight") or s["evaluated"] < int(s.get("notes_due", 6)):
            return []
        s["notes_due"] = s["evaluated"] + 6
        s["notes_inflight"] = True
        return [
            self._agent(
                ctx,
                stem="notes",
                role="notes_writer",
                title="蒸馏经验规则（触发→动作）",
                brief=self._wrap_brief(
                    ctx,
                    briefs.notes_writer(panels.candidate_table_text(ctx, 30)),
                    {"role": "notes_writer", "step": "notes"},
                ),
                deliverables=[{"path": "notes.json", "kind": "json"}],
                meta={"step": "notes"},
            )
        ]

    def _done_notes(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        s["notes_inflight"] = False
        data = ev.json("notes.json", default={}) or {}
        notes = data.get("notes") if isinstance(data, Mapping) else None
        if isinstance(notes, list):
            clean = [
                {
                    "trigger": str(n.get("trigger"))[:200],
                    "action": str(n.get("action"))[:200],
                    "evidence": str(n.get("evidence") or "")[:200],
                }
                for n in notes
                if isinstance(n, Mapping) and n.get("trigger") and n.get("action")
            ]
            if clean:
                s["notes"] = clean[:12]
        return []

    def _failed_notes(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        ctx.state["notes_inflight"] = False
        return []

    def _maybe_campaign(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        camp = s["campaign"]
        if s["phase"] != "search" or camp.get("inflight"):
            return []
        elapsed = float(ctx.wall_seconds) - float(camp.get("start_wall") or 0.0)
        n = int(s["evaluated"]) - int(camp.get("start_eval") or 0)
        if elapsed < cfg["campaign_seconds"] and n < cfg["campaign_candidates"]:
            return []
        camp["inflight"] = True
        k_next = int(camp["index"]) + 1
        body = briefs.campaign_lead(
            panels.campaign_summary_text(ctx),
            cfg["lineages"],
            selection.CHANGE_CATEGORIES[:-1],
            self._confirmed(ctx),
            need_radical=k_next >= 5,
        )
        return [
            self._agent(
                ctx,
                stem=f"campaign{camp['index']}",
                role="campaign_lead",
                title=f"战役 {camp['index']} 复盘与升级",
                brief=self._wrap_brief(
                    ctx, body, {"role": "campaign_lead", "step": "campaign", "index": camp["index"]}
                ),
                deliverables=[{"path": "campaign.json", "kind": "json"}],
                meta={"step": "campaign", "index": camp["index"]},
            )
        ]

    def _done_campaign(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        data = ev.json("campaign.json", default={}) or {}
        return self._apply_campaign(ctx, dict(data) if isinstance(data, Mapping) else {})

    def _failed_campaign(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        return self._apply_campaign(ctx, {})

    def _apply_campaign(self, ctx: ContextProtocol, data: Mapping[str, Any]) -> list[Action]:
        s = ctx.state
        cfg = self._cfg(ctx)
        camp = s["campaign"]
        camp["inflight"] = False
        k_next = int(camp["index"]) + 1
        actions: list[Action] = []
        if s["phase"] != "search":
            camp["index"] = k_next
            return actions
        active = {lin["id"]: lin for lin in self._active_lineages(ctx)}
        retire = [str(x) for x in (data.get("retire") or []) if str(x) in active]
        if k_next >= 2:
            retire += [lid for lid, lin in active.items() if int(lin.get("stall", 0)) >= 4 and lid not in retire]
        retire = retire[: max(0, len(active) - 1)] if len(retire) >= len(active) and len(active) > 1 else retire
        for lid in retire:
            s["lineages"][lid]["status"] = "retired"
        n_new = cfg["lineages"] - (len(active) - len(retire))
        existing = [s["lineages"][lid]["direction"] for lid in s["lineage_order"]]
        new_dirs, _ = selection.validate_directions(data, max(0, n_new), self._confirmed(ctx), existing)
        new_dirs = new_dirs[: max(0, n_new)]
        if k_next >= 5 and n_new > 0 and not any(d.get("radical") for d in new_dirs):
            rad = self._fallback_dirs(ctx, 1, [d.get("title", "") for d in existing], radical_first=True)[0]
            rad["radical"] = True
            new_dirs = [rad, *new_dirs][:n_new]
        if len(new_dirs) < n_new:
            new_dirs += self._fallback_dirs(ctx, n_new - len(new_dirs), [d.get("title", "") for d in existing])
        for d in new_dirs:
            self._add_lineage(ctx, d)
        if k_next >= 2:
            camp["merge_p"] = 0.6
        if (k_next == 3 or data.get("domain_refresh")) and not self._inflight_count(ctx, {"domain", "domain_check"}):
            refresh = panels.campaign_summary_text(ctx)
            s["domain"]["refresh_text"] = refresh
            actions.append(self._domain_task(ctx, refresh, None))
        if k_next >= 4 and int(s.get("drift", 0)) >= 2:
            self._upgrade_fidelity(ctx)
        camp["index"] = k_next
        camp["start_wall"] = float(ctx.wall_seconds)
        camp["start_eval"] = int(s["evaluated"])
        front = panels.best_candidate(ctx)
        best_txt = f"最佳 {front['id']} d={front.get('d')}" if front else "暂无评估结果"
        ctx.headline(
            f"BlockFit 战役 {k_next - 1} 结束（未验收，继续）：{best_txt}；"
            f"退休 {len(retire)} 条，新立 {len(new_dirs)} 条",
            notify=True,
        )
        return actions

    def _upgrade_fidelity(self, ctx: ContextProtocol) -> None:
        s = ctx.state
        proto = s["calib"]["protocol"]
        r2 = dict(proto["rung2"])
        epochs_full = int(s["calib"].get("epochs_full") or r2["epochs"])
        new_e = min(epochs_full, max(int(r2["epochs"]) + 1, math.ceil(int(r2["epochs"]) * 1.5)))
        if new_e == int(r2["epochs"]) and float(r2["fraction"]) < 1.0:
            r2["fraction"] = min(1.0, float(r2["fraction"]) * 2)
        r2["cost_s"] = float(r2.get("cost_s") or 0) * new_e / max(1, int(r2["epochs"]))
        r2["epochs"] = new_e
        proto["rung2"] = r2
        s["proto_ver"] = int(s["proto_ver"]) + 1
        proto["ver"] = s["proto_ver"]
        s["drift"] = 0
        self._enqueue_base_r2(ctx, int(s["proto_ver"]))
        ctx.headline(f"BlockFit：检测到保真度漂移，rung2 升级为 {r2['fraction']:g} 数据 × {r2['epochs']} epoch")

    # ---- final -------------------------------------------------------

    def _final_task(self, ctx: ContextProtocol) -> Task:
        data = panels.final_summary(ctx)
        return self._script_task(
            ctx,
            stem="final-report",
            title="最终报告与帕累托前沿",
            argv=[
                sys.executable,
                self._script(ctx, "final_report.py"),
                "--data",
                json.dumps(data)[:120000],
                "--out",
                "{job_dir}",
            ],
            meta={"step": "final"},
            timeout="30m",
        )

    def _best_accepted(self, ctx: ContextProtocol) -> dict[str, Any]:
        s = ctx.state
        accepted = [s["cands"][cid] for cid in (s.get("accepted") or []) if cid in s["cands"]]
        if not accepted:
            return {}
        return sorted(
            accepted,
            key=lambda c: (
                0 if c.get("mech_status") == "pass" else 1,
                -int((c.get("review") or {}).get("novelty") or 0),
                -float(c.get("gain_full") or 0.0),
                float(c.get("latency") or 1e9),
            ),
        )[0]

    def _done_final(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        s["final"]["report_path"] = str((ev.output_json or {}).get("report") or "")
        s["phase"] = "done"
        acc = s["accepted"]
        best = self._best_accepted(ctx)
        summary = (
            f"Accepted {', '.join(acc)}. Best: {best.get('id')} {best.get('title') or ''} - "
            f"gain {(best.get('accept_result') or {}).get('gain')}, block latency {best.get('latency')} ms "
            f"(target {self._l_target(ctx)}). Report: {s['final']['report_path']}"
        )
        return [Finish(reason="accepted", summary=summary[:1500], task_id=best.get("arch_task") or None)]

    def _failed_final(self, ctx: ContextProtocol, ev: TaskFailed, reason: str) -> list[Action]:
        ctx.state["phase"] = "done"
        best = self._best_accepted(ctx)
        return [
            Finish(
                reason="accepted",
                summary=f"Accepted {', '.join(ctx.state['accepted'])} (final report failed: {reason[:200]})",
                task_id=best.get("arch_task") or None,
            )
        ]

    # ------------------------------------------------------------------
    # Pump: dispatch queued jobs, mint proposals, drain
    # ------------------------------------------------------------------

    def _pump(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        phase = s.get("phase")
        if phase in (None, "survey", "done"):
            return []
        if phase == "drain":
            actions = self._dispatch(ctx, ("full", "mech"))
            busy = (
                self._inflight_count(ctx, FULL_STEPS)
                + len(s["queues"].get("mech") or [])
                + len(s["queues"].get("full") or [])
            )
            if busy == 0 and not s["final"]["emitted"]:
                s["final"]["emitted"] = True
                actions.append(self._final_task(ctx))
            return actions
        actions: list[Action] = []
        if phase == "search":
            actions += self._mint(ctx)
            # promote backlog items into free full-training slots
            cfg = self._cfg(ctx)
            busy_full = self._inflight_count(ctx, {"full", "base_full"}) + len(s["queues"].get("full") or [])
            while s["full_backlog"] and busy_full + 2 <= max(2, cfg["full_slots"]):
                pool = [s["cands"][cid] for cid in s["full_backlog"] if s["cands"][cid].get("stage") == "full_backlog"]
                s["full_backlog"] = [c["id"] for c in pool]
                if not pool:
                    break
                best = max(pool, key=lambda c: float(c.get("gain2") or 0.0))
                s["full_backlog"].remove(best["id"])
                self._enqueue_full(ctx, best)
                busy_full += 2
            actions += self._maybe_campaign(ctx)
        actions += self._dispatch(ctx, ("full", "base", "r2", "mech", "r1", "lat"))
        return actions
