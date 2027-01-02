"""Event-driven state machine for Quest (first-principles multi-paradigm research with async training)."""

from __future__ import annotations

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
    set_baseline,
    thaw_json_value,
)

from . import memory, panels, prompts, research
from . import state as st


def _active_task_names(ctx: ContextProtocol) -> set[str]:
    lister = getattr(getattr(ctx, "tasks", None), "list", None)
    return {str(t.name) for t in lister(status=("ready", "running", "waiting"))} if callable(lister) else set()


def _publish(ctx: ContextProtocol) -> None:
    if ctx.state:
        memory.sync_memory_files(ctx)
        panels.publish_all(ctx)


class Quest(Method):
    """Quest: First-principles open-paradigm algorithm research method (Spec v3.2)."""

    protected_path_inputs = ("evaluator_path",)

    def adapt_watch_argv(
        self, argv: list[str], *, task_name: str, meta: Mapping[str, Any], work_dir: Path, cwd: Path
    ) -> list[str]:
        return memory.guard_watch_argv(argv, task_name=task_name, meta=meta, work_dir=work_dir)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        if ctx.state.get("phase") == "search" and not isinstance(event, Started):
            ctx.state.setdefault("verifying", {})
            research.record_load(ctx, event, self._open_explorer_slots(ctx))
            self._check_closing(ctx)
        if isinstance(event, Started):
            actions = self._on_started(ctx)
        elif isinstance(event, Note):
            actions = self._on_note(ctx, event)
        elif isinstance(event, Resumed):
            actions = self._on_resumed(ctx)
        elif isinstance(event, (TaskDone, TaskFailed)):
            actions = self._on_task_event(ctx, event)
        else:
            return []
        ctx.state["branches"] = research.branches(ctx.state)
        _publish(ctx)
        return actions

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        _publish(ctx)

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        ctx.state.clear()
        ctx.state.update(st.new_state(ctx.inputs))
        memory.init_workspace(ctx)
        ctx.headline("Quest 启动：Phase-0 勘察原始输入与评测契约")
        return [prompts.make_scout_task(ctx)]

    def _on_note(self, ctx: ContextProtocol, event: Note) -> list[Action]:
        s, txt = ctx.state, event.text.strip()
        if txt:
            s["notes"].append(txt)
            memory.add_journal(s, s["phase"], "note", txt)
        if "[finish]" in txt.lower() or "收尾" in txt:
            if s["closing"] is None:
                s["closing"] = "user"
            ctx.headline("收到收尾指令：停止新增探索，等待在途工作排空")
        elif txt:
            if "[critic]" in txt.lower() or "[follow-up]" in txt.lower():
                s["critic_requests"].append(txt)
            s["replan_needed"] = True
        return self._pump(ctx) if s.get("phase") == "search" else []

    def _on_resumed(self, ctx: ContextProtocol) -> list[Action]:
        s, active = ctx.state, _active_task_names(ctx)
        phase = s.get("phase")
        if phase == "bootstrap":
            if not s["contract"].get("evaluator"):
                return (
                    [prompts.make_scout_task(ctx, base_ref=s["contract"]["base_ref"])] if "scout" not in active else []
                )
            out: list[Action] = []
            if not s["m000_eval_done"] and "eval_m000" not in active:
                out.append(prompts.make_eval_task(ctx, "M000", task_name="eval_m000", stage="valid"))
            if not s["bootstrap_verified"] and "verify_bootstrap" not in active:
                out.append(prompts.make_verify_bootstrap_task(ctx))
            return out
        if phase == "search":
            if s["empty_plan_streak"] >= 2:
                s["empty_plan_streak"], s["replan_needed"] = 0, True
            return self._pump(ctx)
        if phase == "confirm":
            return self._pump_confirm(ctx)
        if phase == "report" and s["final_report_task"] is None and "reporter" not in active:
            return [prompts.make_reporter_task(ctx)]
        return []

    def _on_task_event(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        handlers = {
            "scout": self._handle_scout,
            "verify_bootstrap": self._handle_verify_bootstrap,
            "eval_m000": self._handle_eval_m000,
            "researcher": self._handle_researcher,
            "explore": self._handle_explore,
            "verify_direction": self._handle_direction,
            "train": self._handle_train,
            "review_tick": self._handle_review_tick,
            "review_train": self._handle_review_train,
            "eval": self._handle_eval,
            "critic": self._handle_critic,
            "eval_confirm": self._handle_eval_confirm,
            "reporter": self._handle_reporter,
        }
        fn = handlers.get(ev.task.name)
        return fn(ctx, ev) if fn is not None else []

    # --- Phase-0 Bootstrap ---

    def _retry_or_pause_scout(self, ctx: ContextProtocol, reason: str) -> list[Action]:
        s = ctx.state
        if int(s["contract"]["repairs"]) < max(0, int(ctx.inputs.get("max_repair", 2))):
            s["contract"]["repairs"] = int(s["contract"]["repairs"]) + 1
            return [prompts.make_scout_task(ctx, base_ref=s["contract"]["base_ref"], feedback=reason)]
        return [Attention(f"Phase-0 勘察或等价性核验未通过：{reason}")]

    def _handle_scout(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        if isinstance(ev, TaskFailed):
            return self._retry_or_pause_scout(ctx, str(ev.error))
        raw_c = ev.json("contract.json", default=None)
        try:
            contract = st.validate_contract(raw_c, ctx.inputs, ctx.paths.project_dir, prev=s["contract"])
        except ValueError as exc:
            return self._retry_or_pause_scout(ctx, str(exc))
        base_ref = f"task:{ev.task.id}" if ev.commit is not None else "HEAD"
        contract.update(scout_task=ev.task.id, base_ref=base_ref)
        if ev.commit is not None:
            contract["adapted"] = True
            s["candidates"]["M000"]["sha"] = ev.commit.head_commit
        s["contract"] = contract
        if (anat := ev.task.dir / "anatomy.md").is_file():
            memory.write_text_atomic(
                ctx.paths.work_dir / "anatomy.md", anat.read_text(encoding="utf-8", errors="replace")
            )
        if isinstance(raw_c, Mapping):
            for item in raw_c.get("shared_assumptions") or raw_c.get("questions") or ():
                st.register_question(s, item)
        s["m000_eval_done"], s["bootstrap_verified"] = False, False
        return [
            prompts.make_eval_task(ctx, "M000", task_name="eval_m000", stage="valid"),
            prompts.make_verify_bootstrap_task(ctx),
        ]

    def _handle_verify_bootstrap(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["contract"]["verifier_task"] = ev.task.id
        if isinstance(ev, TaskFailed):
            return self._retry_or_pause_scout(ctx, str(ev.error))
        ver = ev.json("verification.json", default=None)
        if (ev.task.dir / "verification.json").is_file() and not isinstance(ver, Mapping):
            return self._retry_or_pause_scout(ctx, "verification.json 格式非法")
        if isinstance(ver, Mapping) and ver.get("ok") is False:
            return self._retry_or_pause_scout(ctx, str(ver.get("reason") or "verifier rejected bootstrap"))
        s["bootstrap_verified"] = True
        return self._maybe_complete_bootstrap(ctx)

    def _handle_eval_m000(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        if (ev.task.meta or {}).get("base_ref") not in (None, s["contract"]["base_ref"]):
            return []
        m0 = s["candidates"]["M000"]
        m0["eval_task"] = ev.task.id
        if isinstance(ev, TaskDone):
            p_val, c_val, l_val, l_unit, aux = st.extract_eval_metrics(memory.read_eval_output(ev), s["contract"])
            if p_val is not None:
                m0.update(status="evaluated", latency_unit=l_unit)
                st.update_after_eval(s, "M000", p_val, c_val, l_val, aux)
                s["m000_eval_done"] = True
                return self._maybe_complete_bootstrap(ctx)
        err = str(ev.error) if isinstance(ev, TaskFailed) else f"缺少合法有限主指标 {s['contract']['primary_metric']!r}"
        m0.update(status="failed", error=err[:400])
        return [Attention(f"Phase-0 基线 M000 评测失败：{err}")]

    def _maybe_complete_bootstrap(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s["phase"] != "bootstrap" or not (s["m000_eval_done"] and s["bootstrap_verified"]):
            return []
        m0, contract = s["candidates"]["M000"], s["contract"]
        pm = contract["primary_metric"]
        base_m: dict[str, Any] = {pm: float(m0["valid_metric"])}
        if contract["complexity_metric"] and st.is_finite_num(m0.get("complexity")):
            base_m[contract["complexity_metric"]] = float(m0["complexity"])
        if contract["latency_metric"] and st.is_finite_num(m0.get("latency")):
            lu = m0.pop("latency_unit", None)
            base_m[contract["latency_metric"]] = (
                {"value": float(m0["latency"]), "unit": lu} if lu else float(m0["latency"])
            )
        set_baseline(ctx, "M000", base_m, task_id=m0.get("eval_task"))
        memory.record_candidate_dataset(ctx, "M000")
        s["phase"], s["replan_needed"] = "search", True
        s.setdefault("verifying", {})
        s["last_search_wall"] = ctx.wall_seconds
        ctx.headline(f"基线 M000 已锁定 ({pm}={m0['valid_metric']:.6g})，进入多范式探索")
        return self._pump(ctx)

    # --- Search Loop ---

    def _has_inflight_search(self, s: Mapping[str, Any]) -> bool:
        return bool(
            s["exploring"]
            or s["verifying"]
            or s["training"]
            or s["evaluating"]
            or s["planning"]
            or s["critic_active"]
            or s["reviewing_train"]
        )

    def _open_explorer_slots(self, ctx: ContextProtocol) -> int:
        s = ctx.state
        slots = max(0, max(1, int(ctx.inputs.get("max_concurrent_explorers") or 4)) - len(s["exploring"]))
        max_c = max(0, int(ctx.inputs.get("max_candidates") or 0))
        return min(slots, max(0, max_c - (len(s["cand_order"]) - 1))) if max_c > 0 else slots

    def _handle_researcher(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["planning"] = False
        if s["closing"]:
            return self._pump(ctx)
        raw_dec = ev.json("decision.json", default={}) if isinstance(ev, TaskDone) else {}
        dec = raw_dec if isinstance(raw_dec, Mapping) else {}
        for nq in dec.get("new_questions") or ():
            st.register_question(s, nq)
        if rev_q := str(dec.get("review") or "").strip():
            s["critic_requests"].append(rev_q)
        v_props = self._proposals(s, dec.get("proposals"))
        v_back = self._proposals(s, dec.get("backlog"))
        dispatched: list[Task] = []
        slots = self._open_explorer_slots(ctx)
        for prop in v_props[:slots]:
            cand = st.mint_candidate(s, prop)
            s["exploring"].append(cand["id"])
            dispatched.append(prompts.make_explore_task(ctx, cand))
        s["backlog"] = [*v_props[slots:], *v_back][:2]
        if not dispatched and not rev_q and not s["backlog"]:
            if self._has_inflight_search(s) and (
                s["replan_needed"] or s["empty_plan_streak"] or self._waiting_for(s, dec.get("wait_for"))
            ):
                s["empty_plan_streak"] = 0
                return self._pump(ctx)
            s["empty_plan_streak"] = int(s["empty_plan_streak"]) + 1
            if s["empty_plan_streak"] == 1:
                s["planning"] = True
                hint = (
                    str(ev.error)
                    if isinstance(ev, TaskFailed)
                    else "请独立开题或注明 wait_for。blank 仅用 M000，不含 sources。其他来源须已核验。"
                )
                return [
                    prompts.make_researcher_task(
                        ctx, open_slots=max(1, self._open_explorer_slots(ctx)), correction=hint
                    )
                ]
            return [Attention("Researcher 连续两次在空闲状态下未给出可执行探索提案，已暂停等待指引。")]
        s["empty_plan_streak"] = 0
        return self._pump(ctx, extra=dispatched)

    @staticmethod
    def _waiting_for(s: dict, key: Any) -> bool:
        return isinstance(key, str) and any(
            key in s[group] for group in ("exploring", "verifying", "training", "evaluating")
        )

    @staticmethod
    def _proposals(s: dict, items: Any) -> list[dict]:
        return [p for item in items if (p := st.validate_proposal(s, item))] if isinstance(items, list) else []

    def _handle_explore(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        cid = str((ev.task.meta or {}).get("cand") or "")
        if cid in s["exploring"]:
            s["exploring"].remove(cid)
        if not (cand := s["candidates"].get(cid)):
            return self._pump(ctx)
        cand["explorer_task"], s["replan_needed"] = ev.task.id, True
        if isinstance(ev, TaskFailed):
            cand.update(status="failed", error=str(ev.error)[:400], question_outcome="infra_blocked")
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            return self._pump(ctx)

        memory.harvest_explorer_notes(ctx, cid, ev.task.dir)
        raw_ho = ev.json("handoff.json", default=None)
        def_ho = {"mode": "disproved" if "[abandon]" in ev.summary.lower() else "evaluate"}
        ho = raw_ho if isinstance(raw_ho, Mapping) else def_ho
        if ho.get("mode") == "disproved" or "[abandon]" in ev.summary.lower():
            st.apply_handoff_meta(s, cand, ho, ev.summary, on_knowledge=memory.merge_knowledge)
            reason = ho.get("reason")
            disproved = (
                ho.get("mode") == "disproved"
                and cand["question_outcome"] == "tested"
                and isinstance(reason, str)
                and bool(reason.strip())
            )
            cand["status"] = "disproved" if disproved else "abandoned"
            if (
                (q := s["questions"].get(cand["assigned_question_id"]))
                and not cand["pivoted"]
                and q["status"] != "supported"
                and disproved
            ):
                q.update(status="falsified", evidence=reason)
            else:
                st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            memory.record_candidate_dataset(ctx, cid, outcome=cand["status"])
            return self._pump(ctx)
        if ev.commit is None or not research.has_experiment(s, cand, ev, ho):
            cand.update(status="failed", error="Explorer 未产生代码提交快照", question_outcome="infra_blocked")
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            return self._pump(ctx)
        if viol := memory.check_commit_integrity(
            ev.commit, s["contract"], ctx.inputs, worktree_hint=ctx.paths.project_dir
        ):
            cand.update(status="failed", error=f"Guard violation: {viol}")
            ctx.log(f"[guard_violation] {cid}: {viol}")
            memory.add_journal(s, s["phase"], "guard_violation", f"{cid}: {viol}")
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            return self._pump(ctx)
        cand["summary"] = ev.summary[:500]
        return self._pump(ctx, extra=[research.review(ctx, cand, ev, dict(ho))])

    def _handle_direction(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        cid = ev.task.meta["cand"]
        pending = s["verifying"].get(cid)
        if not pending or pending["sha"] != ev.task.meta.get("sha"):
            return []
        del s["verifying"][cid]
        cand = s["candidates"][cid]
        s["replan_needed"] = True
        if reason := research.verdict(s, cand, ev, training_only=pending.get("training_only", False)):
            # A rejected repair must not destroy the previously approved snapshot.
            cand.update(status="rejected", error=reason, rejected_by=ev.task.id)
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            memory.add_journal(s, s["phase"], "rejected", f"{cid}: {reason}")
            return self._pump(ctx)
        cand.update(code_task=pending["task"], sha=pending["sha"], verifier_task=ev.task.id, error="")
        ho = pending["handoff"]
        mode = st.apply_handoff_meta(s, cand, ho, cand["summary"], on_knowledge=memory.merge_knowledge)
        return self._enqueue_train(ctx, cand, ho) if mode == "train" else self._enqueue_eval(ctx, cand, ho)

    def _enqueue_train(self, ctx: ContextProtocol, cand: dict[str, Any], ho: Mapping[str, Any]) -> list[Action]:
        s = ctx.state
        t_cmd = [str(x).strip() for x in (ho.get("train_cmd") or ()) if isinstance(x, str) and x.strip()]
        if not t_cmd:
            cand.update(
                status="failed", error="handoff.json mode='train' 缺少非空 train_cmd", question_outcome="infra_blocked"
            )
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            return self._pump(ctx)
        att_dir = ctx.paths.work_dir / "attempts" / f"A{len(s['attempt_order']) + 1:03d}"
        att_dir.mkdir(parents=True, exist_ok=True)
        raw_res = ho.get("resources") if isinstance(ho.get("resources"), Mapping) else ctx.inputs.get("train_resources")
        rev_r = ho.get("review_after_seconds")
        rev_s = (
            float(rev_r)
            if st.is_finite_num(rev_r) and float(rev_r) > 0
            else float(ctx.inputs.get("review_interval_seconds") or 180)
        )
        att = st.mint_attempt(
            s,
            cand["id"],
            attempt_dir=str(att_dir),
            train_cmd=t_cmd,
            resources=prompts.clean_resources(raw_res),
            started_wall=float(ctx.wall_seconds),
            review_after=rev_s,
            expected_signal=str(ho.get("expected_signal") or "").strip(),
            expected_weights=[str(w) for w in (ho.get("expected_weights") or ()) if isinstance(w, str) and w.strip()],
        )
        att["weights"] = memory.scan_weights(att_dir)
        cand.update(status="training", attempt_id=att["id"], artifact_dir=str(att_dir), weights=list(att["weights"]))
        s["training"].append(att["id"])
        return self._pump(ctx, extra=[prompts.make_train_task(ctx, cand, att), *self._maybe_arm_tick(ctx)])

    def _enqueue_eval(self, ctx: ContextProtocol, cand: dict[str, Any], ho: Mapping[str, Any]) -> list[Action]:
        if raw_art := str(ho.get("artifact_dir") or "").strip():
            art_p = (Path(raw_art) if Path(raw_art).is_absolute() else (ctx.paths.work_dir / raw_art)).resolve()
            cand.update(artifact_dir=str(art_p), weights=memory.scan_weights(art_p))
        cand["status"] = "evaluating"
        ctx.state["evaluating"].append(cand["id"])
        return self._pump(ctx, extra=[prompts.make_eval_task(ctx, cand["id"], task_name="eval", stage="valid")])

    def _maybe_arm_tick(self, ctx: ContextProtocol) -> list[Task]:
        s = ctx.state
        if not s["training"] or s["tick_active"] or s["reviewing_train"]:
            return []
        now, iv = float(ctx.wall_seconds), max(1.0, float(ctx.inputs.get("review_interval_seconds") or 180))
        due = min(
            (float(s["attempts"][a]["next_review_wall"]) for a in s["training"] if a in s["attempts"]), default=now + iv
        )
        s["tick_active"] = True
        return [prompts.make_tick_task(max(0.0, min(iv, due - now)))]

    def _handle_review_tick(self, ctx: ContextProtocol, _ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["tick_active"] = False
        if s["phase"] != "search" or not s["training"]:
            return self._pump(ctx) if s["phase"] == "search" else []
        memory.refresh_attempt_readings(s)
        now = float(ctx.wall_seconds)
        due = [
            s["attempts"][a]
            for a in s["training"]
            if a in s["attempts"]
            and (not s["attempts"][a]["startup_verified"] or now >= float(s["attempts"][a]["next_review_wall"]))
        ]
        if due and not s["reviewing_train"]:
            s["reviewing_train"] = True
            return self._pump(ctx, extra=[prompts.make_review_train_task(ctx, due)])
        return self._pump(ctx, extra=self._maybe_arm_tick(ctx))

    def _handle_review_train(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["reviewing_train"] = False
        now, iv = float(ctx.wall_seconds), max(1.0, float(ctx.inputs.get("review_interval_seconds") or 180))
        obs = ev.json("observations.json", default={}) if isinstance(ev, TaskDone) else {}
        decisions = obs.get("decisions") if isinstance(obs, Mapping) else None
        seen: set[str] = set()
        for item in decisions if isinstance(decisions, list) else ():
            if not isinstance(item, Mapping):
                continue
            aid = str(item.get("attempt_id") or item.get("id") or "").strip()
            if not (att := s["attempts"].get(aid)):
                continue
            seen.add(aid)
            memory.merge_knowledge(s, item.get("findings"), from_cand=att["cand"])
            if item.get("last_reading"):
                att["last_reading"] = str(item["last_reading"]).strip()[:240]
            act = str(item.get("action") or item.get("decision") or "continue").strip().lower()
            rsn = str(item.get("reason") or "").strip()[:320]
            if act in ("early_stop", "early_stopped", "diagnose"):
                is_diag = act == "diagnose"
                att.update(decision="diagnose" if is_diag else "early_stopped", reason=rsn or act, needs_repair=is_diag)
                if aid in s["training"]:
                    memory.request_attempt_stop(att, f"diagnose: {att['reason']}" if is_diag else att["reason"])
                s["replan_needed"] = True
            else:
                nxt = item.get("next_review_seconds")
                step = float(nxt) if st.is_finite_num(nxt) and float(nxt) > 0 else iv
                att.update(
                    startup_verified=bool(item.get("startup_verified", True)),
                    next_review_wall=now + step,
                    decision="continue",
                    reason=rsn,
                )
        for aid in s["training"]:
            if aid not in seen and aid in s["attempts"]:
                s["attempts"][aid]["next_review_wall"] = max(float(s["attempts"][aid]["next_review_wall"]), now + iv)
        return self._pump(ctx, extra=self._maybe_arm_tick(ctx))

    def _finish_train_repair(
        self, ctx: ContextProtocol, cand: dict[str, Any] | None, att: dict[str, Any], cid: str
    ) -> list[Action]:
        s = ctx.state
        att["status"], s["replan_needed"] = "failed", True
        max_rep = max(0, int(ctx.inputs.get("max_repair", 2)))
        max_exp = max(1, int(ctx.inputs.get("max_concurrent_explorers") or 4))
        if cand and not s["closing"] and cand["repairs"] < max_rep and len(s["exploring"]) < max_exp:
            cand["repairs"] += 1
            cand.update(status="exploring", error=att["reason"])
            s["exploring"].append(cid)
            return self._pump(
                ctx,
                extra=[prompts.make_explore_task(ctx, cand, repair_error=att["reason"]), *self._maybe_arm_tick(ctx)],
            )
        if cand:
            cand.update(status="failed", error=att["reason"], question_outcome="infra_blocked")
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
        return self._pump(ctx, extra=self._maybe_arm_tick(ctx))

    def _handle_train(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        aid = str((ev.task.meta or {}).get("attempt_id") or "")
        att = s["attempts"].get(aid)
        cid = str((ev.task.meta or {}).get("cand") or (att["cand"] if att else ""))
        cand = s["candidates"].get(cid)
        if aid in s["training"]:
            s["training"].remove(aid)
            s["replan_needed"] = True
        if att:
            att["task_id"], att["weights"] = ev.task.id, memory.scan_weights(Path(att["attempt_dir"]))
            if cand:
                cand["weights"] = list(att["weights"])
        if att and att.get("needs_repair"):
            return self._finish_train_repair(ctx, cand, att, cid)
        out = thaw_json_value(ev.output_json) or {}
        stopped = (isinstance(out, Mapping) and out.get("status") == "early_stopped") or bool(
            att and ((Path(att["attempt_dir"]) / "stop.request").is_file() or att.get("decision") == "early_stopped")
        )
        if stopped:
            if att:
                att["status"] = "early_stopped"
            if cand:
                cand.update(
                    status="early_stopped", summary=(att["reason"] if att and att["reason"] else "后台训练定向早停")
                )
                memory.record_candidate_dataset(ctx, cid, outcome="early_stopped")
                st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            s["replan_needed"] = True
            return self._pump(ctx, extra=self._maybe_arm_tick(ctx))
        if isinstance(ev, TaskDone):
            return self._finish_train_done(ctx, cand, att, cid)
        err = str(ev.error)[:400]
        if att:
            att.update(status="failed", reason=err)
        if cand:
            cand.update(status="failed", error=err, question_outcome="infra_blocked")
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
        s["replan_needed"] = True
        return self._pump(ctx, extra=self._maybe_arm_tick(ctx))

    def _finish_train_done(
        self, ctx: ContextProtocol, cand: dict[str, Any] | None, att: dict[str, Any] | None, cid: str
    ) -> list[Action]:
        s = ctx.state
        exp_w = (att.get("expected_weights") or ()) if att else ()
        missing = [
            w
            for w in exp_w
            if att
            and not (Path(att["attempt_dir"]) / w).exists()
            and not any(e.get("rel_path") == w or Path(e["path"]).name == w for e in att["weights"])
        ]
        if missing:
            msg = f"Training exited 0 but expected weight artifact missing: {missing}"
            if att:
                att.update(status="failed", reason=msg)
            if cand:
                cand.update(status="failed", error=msg, question_outcome="infra_blocked")
                st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            s["replan_needed"] = True
            return self._pump(ctx, extra=self._maybe_arm_tick(ctx))
        if att:
            att.update(status="completed", startup_verified=True)
        if cand:
            cand["status"] = "evaluating"
            s["evaluating"].append(cid)
            return self._pump(
                ctx,
                extra=[prompts.make_eval_task(ctx, cid, task_name="eval", stage="valid"), *self._maybe_arm_tick(ctx)],
            )
        return self._pump(ctx, extra=self._maybe_arm_tick(ctx))

    def _handle_eval(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        cid = str((ev.task.meta or {}).get("cand") or "")
        if cid in s["evaluating"]:
            s["evaluating"].remove(cid)
        if not (cand := s["candidates"].get(cid)):
            return self._pump(ctx)
        cand["eval_task"], s["replan_needed"] = ev.task.id, True
        metrics = (
            st.extract_eval_metrics(memory.read_eval_output(ev), s["contract"])
            if isinstance(ev, TaskDone)
            else (None, None, None, None, {})
        )
        p_val, c_val, l_val, _lu, aux = metrics
        if p_val is None:
            err = str(ev.error) if isinstance(ev, TaskFailed) else f"缺少有限主指标 {s['contract']['primary_metric']!r}"
            cand.update(status="failed", error=err[:400], question_outcome="infra_blocked")
            st.reopen_question_if_unanswered(s, cand["assigned_question_id"])
            return self._pump(ctx)
        cand["status"] = "evaluated"
        if cand["question_outcome"] == "pending":
            cand["question_outcome"] = "tested"
        if st.update_after_eval(s, cid, p_val, c_val, l_val, aux):
            ctx.headline(f"新最佳候选 {cid} [{cand['paradigm']}]: {s['contract']['primary_metric']}={p_val:.6g}")
        st.compare_question(s, cid)
        memory.record_candidate_dataset(ctx, cid)
        if st.target_reached(p_val, s["contract"]["target"], s["contract"]["primary_direction"]):
            memory.add_journal(s, s["phase"], "milestone_target", f"{cid} reached {p_val:.6g}")
            if bool(ctx.inputs.get("stop_on_target", False)) and s["closing"] is None:
                s["closing"] = "target"
        eval_cnt = sum(
            1 for k in s["cand_order"] if k != "M000" and s["candidates"][k]["status"] in ("evaluated", "verified")
        )
        c_every = max(1, int(ctx.inputs.get("critic_every") or 4))
        want_c = (
            (eval_cnt == 1 and s["critic_last_eval_count"] == 0)
            or (eval_cnt - int(s["critic_last_eval_count"])) >= c_every
            or "[follow-up]" in (cand["summary"] or "").lower()
            or bool(s["critic_requests"])
        )
        extra: list[Task] = []
        self._check_closing(ctx)
        if want_c and not s["critic_active"] and not s["closing"]:
            s["critic_active"], s["critic_last_eval_count"] = True, eval_cnt
            extra.append(prompts.make_critic_task(ctx))
        return self._pump(ctx, extra=extra)

    def _handle_critic(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["critic_active"] = False
        s["critic_requests"].clear()
        if isinstance(ev, TaskDone):
            raw_c = ev.json("critique.json", default={}) or {}
            c_map = raw_c if isinstance(raw_c, Mapping) else {}
            rid = f"R{len(s['reviews']) + 1:02d}"
            if (rev_md := ev.task.dir / "review.md").is_file():
                memory.write_text_atomic(
                    ctx.paths.work_dir / "reviews" / f"{rid}.md", rev_md.read_text(encoding="utf-8", errors="replace")
                )
            for nq in c_map.get("new_questions") or ():
                st.register_question(s, nq)
            memory.apply_knowledge_updates(s, c_map.get("knowledge_updates"))
            s["reviews"].append(
                {
                    "id": rid,
                    "task_id": ev.task.id,
                    "eval_count": s["critic_last_eval_count"],
                    "summary": str(c_map.get("summary") or ev.summary or "")[:400],
                    "shared_blindspots": list(c_map.get("shared_blindspots") or ()),
                    "unexplained_phenomena": list(c_map.get("unexplained_phenomena") or ()),
                }
            )
            s["replan_needed"] = True
        return self._pump(ctx)

    # --- Pump, Confirm & Report ---

    def _check_closing(self, ctx: ContextProtocol) -> None:
        s = ctx.state
        soft_wt = int(ctx.inputs.get("soft_walltime_seconds") or 0)
        if soft_wt > 0 and float(ctx.wall_seconds) >= float(soft_wt) and s["closing"] is None:
            s["closing"] = "walltime"
        max_c = max(0, int(ctx.inputs.get("max_candidates") or 0))
        cand_idle = not (s["exploring"] or s["verifying"] or s["training"] or s["evaluating"])
        if max_c > 0 and (len(s["cand_order"]) - 1) >= max_c and cand_idle and s["closing"] is None:
            s["closing"] = "budget"

    def _pump(self, ctx: ContextProtocol, *, extra: Sequence[Task] = ()) -> list[Action]:
        s = ctx.state
        self._check_closing(ctx)
        if s["closing"] is not None:
            # Never discard a task whose in-flight state has already been registered.
            if jobs := [*extra, *self._maybe_arm_tick(ctx)]:
                return jobs
            return [] if self._has_inflight_search(s) else self._enter_confirm_phase(ctx)

        tasks: list[Task] = list(extra)
        while self._open_explorer_slots(ctx) > 0 and (prop := st.pop_next_backlog(s)) is not None:
            cand = st.mint_candidate(s, prop)
            s["exploring"].append(cand["id"])
            tasks.append(prompts.make_explore_task(ctx, cand))
        if s["critic_requests"] and not s["critic_active"]:
            s["critic_active"] = True
            tasks.append(prompts.make_critic_task(ctx))
        rem_slots = self._open_explorer_slots(ctx)
        if not s["planning"] and rem_slots > 0 and (s["replan_needed"] or not self._has_inflight_search(s)):
            s["planning"], s["replan_needed"] = True, False
            tasks.append(prompts.make_researcher_task(ctx, open_slots=rem_slots))
        if not any(t.name == "review_tick" for t in tasks):
            tasks.extend(self._maybe_arm_tick(ctx))
        return tasks

    def _enter_confirm_phase(self, ctx: ContextProtocol) -> list[Action]:
        ctx.state.update(phase="confirm", confirm_queue=st.select_confirm_queue(ctx.state), confirming=None)
        return self._pump_confirm(ctx)

    def _pump_confirm(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s["confirming"] is not None:
            return []
        if s["confirm_queue"]:
            cid = s["confirm_queue"].pop(0)
            s["confirming"] = cid
            if cid != "M000":
                s["candidates"][cid]["status"] = "confirming"
            ctx.headline(f"独立冻结复测 (QUEST_STAGE=confirm)：{cid}")
            return [prompts.make_eval_task(ctx, cid, task_name="eval_confirm", stage="confirm")]
        s["phase"] = "report"
        memory.write_final_manifests(ctx)
        ctx.headline("生成 Quest 最终研究里程碑与复现报告")
        return [prompts.make_reporter_task(ctx)]

    def _handle_eval_confirm(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        cid = str((ev.task.meta or {}).get("cand") or s.get("confirming") or "")
        if s.get("confirming") == cid:
            s["confirming"] = None
        if cand := s["candidates"].get(cid):
            cand["confirm_task"] = ev.task.id
            p_val = (
                st.extract_eval_metrics(memory.read_eval_output(ev), s["contract"])[0]
                if isinstance(ev, TaskDone)
                else None
            )
            if p_val is not None:
                cand["confirm_metric"] = float(p_val)
                if cid != "M000":
                    cand["status"] = "verified"
                if isinstance(s["best"], Mapping) and s["best"].get("id") == cid:
                    s["best"]["confirm_metric"] = float(p_val)
                for dep in s["deployment_candidates"]:
                    if dep["id"] == cid:
                        dep["confirm_metric"] = float(p_val)
                memory.record_candidate_dataset(ctx, cid)
            elif cid != "M000":
                cand["status"] = "evaluated"
        return self._pump_confirm(ctx)

    def _handle_reporter(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action]:
        s = ctx.state
        s["final_report_task"] = ev.task.id
        memory.archive_final_report(ctx, ev.task.dir if isinstance(ev, TaskDone) else None)
        s["phase"] = "done"
        best = s.get("best")
        win_id = str(best["id"]) if isinstance(best, Mapping) and best.get("id") in s["candidates"] else "M000"
        win = s["candidates"][win_id]
        win_tid = str(win["code_task"]) if (win_id != "M000" and win.get("code_task")) else None
        pm = s["contract"]["primary_metric"]
        cm_s = f", confirm={win['confirm_metric']:.6g}" if st.is_finite_num(win.get("confirm_metric")) else ""
        msg = (
            f"Quest 完成（{s.get('closing') or 'completed'}）：最佳方案 {win_id} ({pm}={win.get('valid_metric')}{cm_s})"
        )
        ctx.headline(msg, notify=True)
        return [Finish(reason="completed", summary=msg, task_id=win_tid)]
