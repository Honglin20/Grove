"""SimBridge: pure synchronous 7-island speculative tree search, early-stop train, staged sim & Proxy state machine."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grove.api import (
    Action,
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
    parse_duration_seconds,
    set_baseline,
)

from . import briefs, charter, islands, panels, scoring
from . import operations as ops
from . import state as st
from .lifecycle import JobLifecycle

_REPORT_NOTE_TRIGGERS = ("[report]", "阶段报告", "立即汇报", "milestone report")
_FINISH_NOTE_TRIGGERS = ("[finish]", "收尾", "结束并出报告", "wrap up", "stop and report")


def _vault_dir(ctx: ContextProtocol) -> str:
    return str(Path(ctx.paths.run_dir) / "simbridge")


def _script_path(ctx: ContextProtocol, name: str) -> str:
    return str(Path(ctx.paths.method_dir) / "scripts" / name)


def _thaw(val: Any) -> Any:
    if isinstance(val, Mapping):
        return {str(k): _thaw(v) for k, v in val.items()}
    if isinstance(val, (list, tuple)):
        return [_thaw(v) for v in val]
    return val


def _merge_hypotheses(state: dict[str, Any], incoming: Any) -> None:
    if not isinstance(incoming, (list, tuple)):
        return
    by_id = {str(h.get("id")): h for h in state["hypotheses"] if isinstance(h, Mapping) and h.get("id")}
    for item in incoming:
        if not isinstance(item, Mapping):
            continue
        hid = str(item.get("id") or f"H{len(by_id) + 1:02d}").strip()
        claim = str(item.get("claim") or item.get("hypothesis") or "").strip()
        if not claim:
            continue
        by_id[hid] = {
            "id": hid,
            "claim": claim[:300],
            "status": str(item.get("status") or "investigating").strip(),
            "evidence": str(item.get("evidence") or "")[:300],
        }
    state["hypotheses"] = list(by_id.values())[-28:]


def _retire_proxies(state: dict[str, Any], raw_ids: Any) -> list[str]:
    if not isinstance(raw_ids, (list, tuple)):
        return []
    retired: list[str] = []
    for item in raw_ids:
        pid = str(item or "").strip()
        if pid and pid in state["proxies"] and state["proxies"][pid].get("status") != "disabled":
            state["proxies"][pid]["status"] = "disabled"
            retired.append(pid)
    return retired


def _update_island_weights(state: dict[str, Any], raw_weights: Any) -> None:
    if not isinstance(raw_weights, Mapping):
        return
    for k, v in raw_weights.items():
        iid = str(k).strip()
        if iid in state["cfg"]["enabled_islands"] and scoring.is_num(v):
            state["island_weights"][iid] = max(0.2, min(5.0, float(v)))


def _sync_discovered_proxies(
    state: dict[str, Any],
    discovered: Any,
    source_exp: str | None = None,
    reactivate: set[str] | None = None,
) -> None:
    if not isinstance(discovered, (list, tuple)):
        return
    revive = reactivate or set()
    for raw in discovered:
        if not isinstance(raw, Mapping) or not raw.get("id"):
            continue
        pid = str(raw["id"]).strip()
        existing = state["proxies"].get(pid)
        if existing is None:
            existing = {"id": pid, "scores": {}, "stats": {}, "source_exp": source_exp, "has_skill_task": False}
            state["proxies"][pid] = existing
            state["proxy_order"].append(pid)
        for key in ("name", "kind", "direction", "hypothesis", "skill_file", "dir"):
            if raw.get(key) is not None:
                existing[key] = _thaw(raw[key])
        if source_exp and not existing.get("source_exp"):
            existing["source_exp"] = source_exp
        if existing.get("status") != "disabled" or pid in revive:
            existing["status"] = "active"


def _eval_proxies_env(state: Mapping[str, Any]) -> dict[str, str]:
    sims = st.simulated_models(state)
    s_dir = str((state.get("plumb") or {}).get("sim_direction") or state["cfg"]["sim_direction"])
    ranked = sorted(sims, key=lambda m: scoring.orient(float(m["sim_gain"]), s_dir), reverse=True)
    tier_by_id: dict[str, str] = {}
    for idx, m in enumerate(ranked):
        tier_by_id[str(m["id"])] = "high" if idx == 0 else ("low" if idx == len(ranked) - 1 else "mid")
    meta = [
        {
            "id": mid,
            "anon_artifact_dir": state["models"][mid]["anon_artifact_dir"],
            "tier_hint": tier_by_id.get(mid, ""),
        }
        for mid in state.get("model_order") or ()
        if state["models"][mid].get("anon_artifact_dir")
    ]
    proxies = state.get("proxies") or {}
    disabled = [pid for pid, p in proxies.items() if isinstance(p, Mapping) and p.get("status") == "disabled"]
    scored = {
        pid: sorted(str(k) for k in (p.get("scores") or {}))
        for pid, p in proxies.items()
        if isinstance(p, Mapping) and p.get("scores")
    }
    return {
        "SIMBRIDGE_MODELS_META": json.dumps(meta, ensure_ascii=False),
        "SIMBRIDGE_DISABLED_PROXIES": json.dumps(disabled, ensure_ascii=False),
        "SIMBRIDGE_EXISTING_SCORES": json.dumps(scored, ensure_ascii=False),
    }


def _milestone_snapshot(state: dict[str, Any], prev_sim_count: int) -> dict[str, Any]:
    sims = st.simulated_models(state)
    plumb = state.get("plumb") or {}
    cfg = state["cfg"]
    s_met = str(plumb.get("sim_metric") or cfg["sim_metric"] or "sim_gain")
    s_dir = str(plumb.get("sim_direction") or cfg["sim_direction"])
    t_met = str(plumb.get("train_metric") or cfg["train_metric"] or "train_metric")
    t_dir = str(plumb.get("train_direction") or cfg["train_direction"])
    board = st.refresh_proxy_leaderboard(state)
    best_m = st.best_sim_model(state)
    compact_sims = [
        {
            "id": str(m["id"]),
            "island": str(m.get("island") or "baseline"),
            "title": str(m.get("change_tag") or m.get("title") or m["id"]),
            "delta_vs_base": str(m.get("delta_vs_base") or m.get("change_tag") or ""),
            "parent": m.get("parent"),
            "intent": str(m.get("intent") or "baseline"),
            "train_val": m.get("train_val"),
            "latency_ms": m.get("latency_ms"),
            "sim_gain": float(m["sim_gain"]),
            "all_cases_pass": st.case_regression_summary(state, m)["all_non_regressing"],
            "prereg": _thaw(m.get("prereg") or {}),
            "verdict_tag": str(m.get("verdict_tag") or ""),
        }
        for m in sims
    ]
    merged_ids = [str(m["id"]) for m in sims[max(0, prev_sim_count) :]] or ([str(sims[-1]["id"])] if sims else [])
    return _thaw(
        {
            "simulated_count": len(sims),
            "fast_sim_count": len(st.fast_sim_models(state)),
            "early_stopped_count": sum(1 for m in state["models"].values() if m.get("stage") == "early_stopped"),
            "total_models": len(state.get("model_order") or ()),
            "explorations_count": len(state.get("exp_order") or ()),
            "sim_metric": s_met,
            "sim_direction": s_dir,
            "train_metric": t_met,
            "train_direction": t_dir,
            "target_latency_ms": st.target_latency_ms(state),
            "raw_gap": st.raw_train_gap_stats(state),
            "best_model": best_m,
            "best_latency_compliant": st.best_sim_model(state, latency_compliant_only=True),
            "baseline_model": st.baseline_model(state),
            "wb_baseline": state.get("wb_baseline") or {},
            "beats_wb_baseline": st.beats_wb_baseline(state, best_m),
            "islands": islands.island_leaderboard(state),
            "simulated_models": compact_sims,
            "merged_models": merged_ids,
            "proxies": board,
            "case_shares": scoring.case_variance_shares(sims, sim_direction=s_dir),
            "inversions": scoring.rank_inversion_pairs(sims, train_direction=t_dir, sim_direction=s_dir, limit=5),
            "hypotheses": state.get("hypotheses") or [],
        }
    )


class SimBridge(JobLifecycle, Method):
    """High-concurrency 7-island speculative tree search, early-stop full-train, staged sim & Proxy state machine."""

    protected_path_inputs = ("sim_dir",)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        if ctx.state:
            ctx.state.setdefault("jobs", {})
            ctx.state.setdefault("case_ids", sorted((st.baseline_model(ctx.state) or {}).get("cases", {})))
            ctx.state.setdefault("capacity", {"window": 1, "peak": 0, "stable": 1})
            ctx.state["cfg"].setdefault("poll_seconds", 60)
        if isinstance(event, Started):
            actions = self._on_started(ctx)
        elif isinstance(event, Resumed):
            actions = self._pump(ctx)
        elif isinstance(event, Note):
            actions = self._on_note(ctx, event)
        elif isinstance(event, TaskDone):
            actions = self._on_done(ctx, event)
            if not any(isinstance(a, (Finish, Attention)) for a in actions):
                actions.extend(self._pump(ctx))
        elif isinstance(event, TaskFailed):
            actions = self._on_failed(ctx, event)
            if not any(isinstance(a, (Finish, Attention)) for a in actions):
                actions.extend(self._pump(ctx))
        else:
            return []
        cap = ctx.state["capacity"]
        if cap.pop("dirty", False):
            payload = {**cap, "signature": ctx.state["plumb"].get("signature")}
            actions.append(self._make_cache_sync_task(ctx, mode="capacity", payload=payload))
        # Grove accepts an Attention only as a standalone action. Let archive tasks
        # from this batch finish before requesting human intervention.
        issues = [a.message for a in actions if isinstance(a, Attention)]
        if issues:
            ctx.state["pending_attention"] = "\n".join(issues)
            actions = [a for a in actions if isinstance(a, Task)]
        if ctx.state.get("pending_attention") and not actions:
            actions = [Attention(ctx.state.pop("pending_attention"))]
        panels.publish_all(ctx)
        return actions

    # ------------------------------------------------------------------
    # Lifecycle & Note handling
    # ------------------------------------------------------------------

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        ctx.state.clear()
        ctx.state.update(st.new_state(ctx.inputs))
        cfg = ctx.state["cfg"]
        has_wb_spec = bool(cfg.get("sim_wb_cmd") or cfg.get("sim_wb_baseline"))
        if cfg["train_cmd"] and cfg["sim_cmd"] and (has_wb_spec or not cfg.get("sim_wb_hint")):
            return [self._make_plumb_check_task(ctx, contract_json="")]
        return [self._make_plumb_task(ctx)]

    def _on_note(self, ctx: ContextProtocol, event: Note) -> list[Action]:
        s = ctx.state
        text = event.text.strip()
        if not text:
            return []
        s["notes"].append(text)
        lower = text.lower()
        if any(tok in lower for tok in _FINISH_NOTE_TRIGGERS):
            s["closing"] = True
            s["finish_reason"] = "user_requested_finish"
        elif any(tok in lower for tok in _REPORT_NOTE_TRIGGERS):
            s["force_report"] = True
        st.push_notice(s, "user_note", f"User guidance: {text}")
        return self._pump(ctx)

    # ------------------------------------------------------------------
    # Task builders
    # ------------------------------------------------------------------

    def _make_plumb_task(self, ctx: ContextProtocol, error_hint: str = "") -> Task:
        return Task(
            kind="agent",
            name="plumb",
            role="plumber",
            title="勘察双库/Skill契约与基线入口",
            brief=briefs.plumber_brief(ctx, error_hint=error_hint),
            deliverables=["contract.json"],
            meta={"node_id": "plumb"},
        )

    def _make_plumb_check_task(self, ctx: ContextProtocol, contract_json: str) -> Task:
        argv = [
            "$GROVE_PYTHON",
            _script_path(ctx, "plumb_check.py"),
            "--project-dir",
            str(ctx.paths.project_dir),
            "--work-dir",
            str(ctx.paths.work_dir),
            "--vault-dir",
            _vault_dir(ctx),
            "--out",
            "$OUTPUT_JSON",
        ]
        if contract_json:
            argv.extend(["--contract-json", contract_json])
        return Task(
            kind="script",
            name="plumb_check",
            title="校验契约·复用/定标双基线缓存·初始化阅览室",
            argv=argv,
            timeout="10m",
            env={"SIMBRIDGE_CFG_JSON": json.dumps(ctx.state["cfg"], ensure_ascii=False)},
            meta={"node_id": "plumb"},
        )

    def _make_domain_task(self, ctx: ContextProtocol, focus: str = "") -> Task:
        dom = ctx.state["domain_bg"]
        dom["busy"] = True
        dom["has_task"] = True
        dom["state"] = "running"
        ver = int(dom.get("version") or 0) + 1
        return Task(
            kind="agent",
            name="domain_survey",
            role="domain_analyst",
            title=f"整理共享多Block业务与物理背景 (v{ver})",
            brief=briefs.domain_analyst_brief(ctx, focus=focus),
            deliverables=[
                {
                    "path": "domain_background.md",
                    "kind": "markdown",
                    "label": "共享业务与物理背景分析 (domain_background.md)",
                },
                "domain_map.json",
            ],
            meta={"node_id": "domain_bg", "version": ver},
        )

    def _make_cache_sync_task(
        self,
        ctx: ContextProtocol,
        *,
        mode: str,
        task_dir: str = "",
        payload: Mapping[str, Any] | None = None,
        node_id: str = "plumb",
    ) -> Task:
        argv = [
            "$GROVE_PYTHON",
            _script_path(ctx, "cache_sync.py"),
            "--mode",
            mode,
            "--project-dir",
            str(ctx.paths.project_dir),
            "--work-dir",
            str(ctx.paths.work_dir),
            "--out",
            "$OUTPUT_JSON",
        ]
        if task_dir:
            argv.extend(["--task-dir", task_dir])
        env = {"SIMBRIDGE_SYNC_JSON": json.dumps(dict(payload or {}), ensure_ascii=False)} if payload else None
        return Task(
            kind="script",
            name="cache_sync",
            title="同步共享业务背景与跨Run基线缓存",
            argv=argv,
            timeout="3m",
            max_retries=2,
            env=env,
            meta={"node_id": node_id, "sync_mode": mode},
        )

    def _make_explore_task(self, ctx: ContextProtocol, exp: dict[str, Any]) -> Task:
        exp["state"] = "running"
        return Task(
            kind="agent",
            name="explore",
            role="scientist",
            title=f"Proxy实验室 {exp['id']} · {exp.get('title', '根因与通用Proxy挖掘')}",
            brief=briefs.scientist_brief(ctx, exp),
            deliverables=["outcome.json", {"path": "lab_note.md", "kind": "markdown", "label": "探索手记"}],
            meta={"exp_id": exp["id"]},
        )

    def _make_backfill_task(self, ctx: ContextProtocol, source_exp: str = "") -> Task:
        t_sec = parse_duration_seconds(ctx.state["cfg"]["proxy_timeout"])
        meta: dict[str, Any] = {"source_exp": source_exp}
        if source_exp:
            meta["exp_id"] = source_exp
        return Task(
            kind="script",
            name="proxy_backfill",
            title="扫描离线实验室并回测通用候选 Proxy",
            argv=[
                "$GROVE_PYTHON",
                _script_path(ctx, "eval_proxies.py"),
                "--mode",
                "backfill",
                "--work-dir",
                str(ctx.paths.work_dir),
                "--vault-dir",
                _vault_dir(ctx),
                "--timeout-sec",
                str(t_sec),
                "--out",
                "$OUTPUT_JSON",
            ],
            timeout="30m",
            env=_eval_proxies_env(ctx.state),
            meta=meta,
        )

    def _make_propose_task(
        self,
        ctx: ContextProtocol,
        model: dict[str, Any],
        *,
        error_hint: str = "",
        gate_rejection_hint: str = "",
    ) -> Task:
        model["stage"] = "proposed"
        isl_id = str(model.get("island") or "arch_nas")
        spec = islands.get_island_spec(isl_id)
        last_code = model.get("code_task")
        if last_code:
            wdir = {"from": f"task:{last_code}", "parents": [last_code]}
        else:
            parent_id = model.get("parent")
            parent_m = (ctx.state["models"].get(parent_id) if parent_id else None) or {}
            p_task = parent_m.get("code_task")
            wdir = {"from": f"task:{p_task}", "parents": [p_task]} if p_task else {"from": "HEAD"}
        act_tag = "修复守门驳回" if gate_rejection_hint else ("修复静态检查" if error_hint else spec["short"])
        tag_lbl = model.get("change_tag") or model.get("title") or "候选方案"
        return Task(
            kind="agent",
            name="propose",
            role="architect",
            title=f"[{act_tag}] 实现 {model['id']} · {tag_lbl}",
            brief=briefs.architect_brief(
                ctx,
                model,
                error_hint=error_hint,
                gate_rejection_hint=gate_rejection_hint,
            ),
            deliverables=["proposal.json"],
            workdir=wdir,
            meta={"model_id": model["id"], "island": isl_id, "dispatch_priority": 60 if error_hint else 0},
        )

    def _make_cand_check_task(self, ctx: ContextProtocol, model: dict[str, Any]) -> Task:
        model["stage"] = "checking"
        s = ctx.state
        cfg = s["cfg"]
        plumb = s["plumb"]
        isl_id = str(model.get("island") or "arch_nas")
        allowed = islands.island_editable_scope(cfg, isl_id)
        sim_path = Path(plumb["sim_dir"]) if plumb.get("sim_dir") else None
        readonly = ""
        if sim_path and sim_path.is_relative_to(ctx.paths.project_dir):
            readonly = str(sim_path.relative_to(ctx.paths.project_dir))
        pack_direct = not bool(model.get("needs_train", True)) or bool(model.get("skip_train"))
        lat_cmd = plumb.get("latency_cmd") or cfg.get("latency_cmd") or []
        reported_lat = float(model["latency_ms"]) if scoring.is_num(model.get("latency_ms")) else 0.0
        # Never block intermediate Pareto latency stepping stones before training!
        max_lat = 0.0

        code_tid = str(model["code_task"])
        return Task(
            kind="script",
            name="cand_check",
            title=f"岛规与免训打包校验 {model['id']}" if pack_direct else f"岛规与自报时延校验 {model['id']}",
            cwd=f"task:{code_tid}",
            argv=[
                "$GROVE_PYTHON",
                _script_path(ctx, "cand_check.py"),
                "--model-id",
                str(model["id"]),
                "--island",
                isl_id,
                "--title",
                str(model.get("change_tag") or model.get("title") or model["id"]),
                "--pack-bundle",
                "1" if pack_direct else "0",
                "--vault-dir",
                _vault_dir(ctx),
                "--work-dir",
                str(ctx.paths.work_dir),
                "--out",
                "$OUTPUT_JSON",
            ],
            timeout="10m",
            env={
                "SIMBRIDGE_READONLY": readonly,
                "SIMBRIDGE_EDITABLE_JSON": json.dumps(allowed, ensure_ascii=False),
                "SIMBRIDGE_LATENCY_CMD": json.dumps(lat_cmd, ensure_ascii=False),
                "SIMBRIDGE_REPORTED_LATENCY_MS": str(reported_lat),
                "SIMBRIDGE_MAX_LATENCY_MS": str(max_lat),
                "SIMBRIDGE_TRAIN_CMD": json.dumps(plumb.get("train_cmd") or [], ensure_ascii=False),
            },
            meta={"model_id": model["id"], "island": isl_id},
        )

    def _make_train_task(self, ctx: ContextProtocol, model: dict[str, Any]) -> Task:
        model["stage"] = "training"
        plumb = ctx.state["plumb"]
        cfg = ctx.state["cfg"]
        mid = str(model["id"])
        code_tid = model.get("code_task")
        use_agent_train = bool(plumb.get("use_agent_train") or cfg.get("agentic_train") or not plumb.get("train_cmd"))

        model["attempt"] = model.get("attempt", 0) + 1
        attempt = f"train-{model['attempt']}"
        model["submission_key"] = f"{ctx.paths.run_dir.name}/{mid}/{attempt}"
        if use_agent_train:
            m_vault = Path(_vault_dir(ctx)) / "models" / mid
            art_dir = str(m_vault / "train_out" / "artifact")
            anon_dir = str(m_vault / "anon_artifact")
            comm_dir = str(Path(ctx.paths.work_dir) / "commons" / "bundles" / mid)
            local_argv = (
                [
                    sys.executable,
                    _script_path(ctx, "run_train.py"),
                    "--model-id",
                    mid,
                    "--seed",
                    str(int(model.get("seed") or 0)),
                    "--vault-dir",
                    _vault_dir(ctx),
                    "--work-dir",
                    str(ctx.paths.work_dir),
                    "--out",
                    str(m_vault / "train_verified.json"),
                ]
                if plumb.get("train_cmd")
                else []
            )
            w_kw: dict[str, Any] = (
                {"workdir": {"from": f"task:{code_tid}", "parents": [code_tid]}}
                if code_tid
                else {"workdir": {"from": "HEAD"}}
            )
            return Task(
                kind="agent",
                name="train_runner",
                role="train_runner",
                title=f"提交训练并登记作业 {mid} · {model.get('change_tag') or model.get('title', '')}",
                brief=briefs.train_runner_brief(
                    ctx,
                    model,
                    artifact_dir=art_dir,
                    anon_artifact_dir=anon_dir,
                    commons_bundle_dir=comm_dir,
                    local_train_argv=local_argv,
                    cluster_claim_script=_script_path(ctx, "cluster_claim.py"),
                ),
                deliverables=["train_result.json"],
                timeout="10m",
                env={
                    "SIMBRIDGE_TRAIN_CMD": json.dumps(plumb.get("train_cmd") or [], ensure_ascii=False),
                    "SIMBRIDGE_TRAIN_METRIC": str(plumb.get("train_metric") or ""),
                    "SIMBRIDGE_ISLAND": str(model.get("island") or "baseline"),
                    "SIMBRIDGE_TITLE": str(model.get("change_tag") or model.get("title") or mid),
                },
                meta={"model_id": mid, "island": str(model.get("island") or "baseline"), "dispatch_priority": 25},
                **w_kw,
            )

        return self._local_train(ctx, model)

    def _local_train(self, ctx: ContextProtocol, model: dict[str, Any], placement: Mapping | None = None) -> Task:
        cfg = ctx.state["cfg"]
        plumb = ctx.state["plumb"]
        code_tid = model.get("code_task")
        mid = model["id"]
        attempt = f"train-{model['attempt']}"
        ops.local_job(ctx, model, attempt)
        device_env = {}
        if placement:
            device = str(placement["device"])
            accelerator = str(placement["accelerator"])
            variable = "CUDA_VISIBLE_DEVICES" if accelerator == "gpu" else "ASCEND_RT_VISIBLE_DEVICES"
            device_env = {
                variable: device,
                "SIMBRIDGE_DEVICE": device,
                "SIMBRIDGE_LOCAL_CLAIM": str(placement["backend"]),
            }
            ctx.state["jobs"][mid].update(device=device, backend=str(placement["backend"]))
        res = None if placement else cfg["train_resources"] or None
        kwargs: dict[str, Any] = {"cwd": f"task:{code_tid}"} if code_tid else {"workdir": {"from": "HEAD"}}
        return Task(
            kind="script",
            name="model_train",
            title=f"完整训练并导出产物包 {mid} · {model.get('change_tag') or model.get('title', '')}",
            argv=[
                "$GROVE_PYTHON",
                _script_path(ctx, "run_train.py"),
                "--model-id",
                mid,
                "--seed",
                str(int(model.get("seed") or 0)),
                "--vault-dir",
                _vault_dir(ctx),
                "--work-dir",
                str(ctx.paths.work_dir),
                "--out",
                "$OUTPUT_JSON",
            ],
            resources=res,
            timeout=cfg["train_timeout"],
            watch={"abort_regex": [r"CUDA out of memory", r"NaN detected"]},
            env={
                **device_env,
                "SIMBRIDGE_ATTEMPT": attempt,
                "SIMBRIDGE_TRAIN_CMD": json.dumps(plumb["train_cmd"], ensure_ascii=False),
                "SIMBRIDGE_TRAIN_METRIC": str(plumb["train_metric"]),
                "SIMBRIDGE_ISLAND": str(model.get("island") or "baseline"),
                "SIMBRIDGE_TITLE": str(model.get("change_tag") or model.get("title") or mid),
            },
            meta={"model_id": mid, "island": str(model.get("island") or "baseline")},
            **kwargs,
        )

    def _make_prereg_task(self, ctx: ContextProtocol, model: dict[str, Any]) -> Task:
        model["stage"] = "prereg"
        t_sec = parse_duration_seconds(ctx.state["cfg"]["proxy_timeout"])
        return Task(
            kind="script",
            name="prereg_eval",
            title=f"进仿真前离线军令状盲评 {model['id']}",
            argv=[
                "$GROVE_PYTHON",
                _script_path(ctx, "eval_proxies.py"),
                "--mode",
                "prereg",
                "--model-id",
                str(model["id"]),
                "--work-dir",
                str(ctx.paths.work_dir),
                "--vault-dir",
                _vault_dir(ctx),
                "--timeout-sec",
                str(t_sec),
                "--out",
                "$OUTPUT_JSON",
            ],
            timeout="30m",
            env=_eval_proxies_env(ctx.state),
            meta={"model_id": model["id"]},
        )

    def _make_skill_prereg_task(self, ctx: ContextProtocol, model: dict[str, Any], proxy_id: str) -> Task:
        proxy = ctx.state["proxies"][proxy_id]
        proxy["has_skill_task"] = True
        return Task(
            kind="agent",
            name="prereg_skill",
            role="blind_assessor",
            title=f"盲评 LLM Skill Proxy {proxy_id} → {model['id']}",
            brief=briefs.blind_assessor_brief(
                ctx,
                model=model,
                proxy=proxy,
                anon_artifact_dir=str(model["anon_artifact_dir"]),
                blind_pack_path=str(model.get("blind_pack_path") or ""),
            ),
            deliverables=["prediction.json"],
            meta={"model_id": model["id"], "proxy_id": proxy_id},
        )

    def _make_sim_gate_task(self, ctx: ContextProtocol, model: dict[str, Any]) -> Task:
        model["stage"] = "gating"
        return Task(
            kind="agent",
            name="sim_gate",
            role="sim_gatekeeper",
            title=f"仿真准入把关 {model['id']} ({model.get('island')})",
            brief=briefs.sim_gatekeeper_brief(ctx, model),
            deliverables=["gate_decision.json"],
            meta={"model_id": model["id"], "island": str(model.get("island") or "")},
        )

    def _sim_job_dict(
        self,
        ctx: ContextProtocol,
        model: Mapping[str, Any],
        *,
        sim_tier: str,
        sentinel_cases: list[str],
    ) -> dict[str, Any]:
        plumb = ctx.state["plumb"]
        return {
            "sim_tier": sim_tier,
            "cases_filter": sentinel_cases if sim_tier == "fast" else [],
            "sim_cmd": plumb.get("sim_cmd") or [],
            "sim_fast_cmd": plumb.get("sim_fast_cmd") or [],
            "sim_metric": plumb.get("sim_metric") or "",
            "artifact_dir": model.get("artifact_dir") or "",
            "island": model.get("island") or "baseline",
            "train_val": model.get("train_val"),
            "latency_ms": model.get("latency_ms"),
            "prereg": model.get("prereg") or {},
            "title": model.get("change_tag") or model.get("title"),
            "parent": model.get("parent"),
            "intent": model.get("intent"),
        }

    def _make_sim_exec_or_monitor_task(self, ctx: ContextProtocol, model: dict[str, Any]) -> Task:
        plumb = ctx.state["plumb"]
        cfg = ctx.state["cfg"]
        mid = str(model["id"])
        is_fast = model.get("stage") == "ready_fast_sim"
        sim_tier = "fast" if is_fast else "full"
        sentinels = st.pick_sentinel_cases(ctx.state) if is_fast else []
        sim_job = self._sim_job_dict(ctx, model, sim_tier=sim_tier, sentinel_cases=sentinels)
        has_local_cmd = bool(plumb.get("sim_cmd")) and not bool(plumb.get("use_sim_skill"))

        model["expected_cases"] = sentinels if is_fast else ctx.state["case_ids"]
        model["sim_attempt"] = model.get("sim_attempt", 0) + 1
        model["submission_key"] = f"{ctx.paths.run_dir.name}/{mid}/{sim_tier}-{model['sim_attempt']}"
        if has_local_cmd:
            model["stage"] = "fast_simulating" if is_fast else "simulating"
            return Task(
                kind="script",
                name="sim_fast" if is_fast else "model_sim",
                title=(
                    f"哨兵Case快速初筛仿真 {mid} ({','.join(sentinels)})"
                    if is_fast
                    else f"全场景完整无线仿真 {mid} · {model.get('change_tag') or ''}"
                ),
                argv=[
                    "$GROVE_PYTHON",
                    _script_path(ctx, "run_sim.py"),
                    "--model-id",
                    mid,
                    "--sim-dir",
                    str(plumb.get("sim_dir") or ""),
                    "--project-dir",
                    str(ctx.paths.project_dir),
                    "--vault-dir",
                    _vault_dir(ctx),
                    "--work-dir",
                    str(ctx.paths.work_dir),
                    "--sim-tier",
                    sim_tier,
                    "--cases",
                    ",".join(sentinels),
                    "--out",
                    "$OUTPUT_JSON",
                ],
                resources=cfg["sim_resources"] or None,
                timeout=cfg["sim_timeout"],
                env={"SIMBRIDGE_SIM_JOB_JSON": json.dumps(sim_job, ensure_ascii=False)},
                meta={"model_id": mid, "island": str(model.get("island") or "baseline"), "sim_tier": sim_tier},
            )

        model["stage"] = "fast_simulating" if is_fast else "monitoring"
        return Task(
            kind="agent",
            name="sim_fast" if is_fast else "sim_monitor",
            role="sim_monitor",
            title=(
                f"哨兵Case初筛仿真 {mid} · {model.get('change_tag') or ''}"
                if is_fast
                else f"全场景Full仿真监控 {mid} · {model.get('change_tag') or ''}"
            ),
            brief=briefs.sim_monitor_brief(
                ctx,
                model,
                sim_tier=sim_tier,
                sentinel_cases=sentinels,
            ),
            deliverables=["sim_monitor.json"],
            timeout="10m",
            env={"SIMBRIDGE_SIM_JOB_JSON": json.dumps(sim_job, ensure_ascii=False)},
            meta={
                "model_id": mid,
                "island": str(model.get("island") or "baseline"),
                "sim_tier": sim_tier,
                "dispatch_priority": 30,
            },
        )

    def _make_sim_analyze_task(self, ctx: ContextProtocol, model: dict[str, Any]) -> Task:
        model["stage"] = "analyzing"
        return Task(
            kind="agent",
            name="sim_analyze",
            role="sim_analyst",
            title=f"多维仿真归因与全场景对账 {model['id']}",
            brief=briefs.sim_analyst_brief(ctx, model),
            deliverables=[
                "attribution.json",
                {"path": "attribution.md", "kind": "markdown", "label": "多维度仿真复盘报告"},
            ],
            meta={"model_id": model["id"], "island": str(model.get("island") or "baseline")},
        )

    def _make_milestone_stats_task(self, ctx: ContextProtocol, is_final: bool = False) -> Task:
        s = ctx.state
        rid = st.next_id(s, "R", width=2)
        prev_sims = int(s.get("last_report_sims") or 0)
        snap = _milestone_snapshot(s, prev_sims)
        sim_n = int(snap["simulated_count"])
        title = f"终版多岛战役结项汇报 {rid} (N={sim_n})" if is_final else f"阶段性多岛里程碑汇报 {rid} (N={sim_n})"
        s["milestones"][rid] = {
            "id": rid,
            "title": title,
            "state": "running",
            "is_final": is_final,
            "headline": f"正在汇总七岛 N={sim_n} 实测对账与下一步判断…",
            "next_judgment": "",
            "next_priorities": [],
            "markdown": "",
            "snapshot": snap,
        }
        s["milestone_order"].append(rid)
        s["report_busy"] = True
        s["force_report"] = False
        s["dirty_since_report"] = False
        s["last_report_sims"] = len(st.fully_closed_sim_models(s))
        s["last_report_wall"] = float(ctx.wall_seconds)
        return Task(
            kind="script",
            name="milestone_stats",
            title=f"汇总多岛客观统计账本 {rid}",
            argv=[
                "$GROVE_PYTHON",
                _script_path(ctx, "milestone_digest.py"),
                "--milestone-id",
                rid,
                "--is-final",
                "1" if is_final else "0",
                "--work-dir",
                str(ctx.paths.work_dir),
                "--vault-dir",
                _vault_dir(ctx),
                "--out",
                "$OUTPUT_JSON",
            ],
            timeout="5m",
            env={"SIMBRIDGE_SNAPSHOT_JSON": json.dumps(snap, ensure_ascii=False)},
            meta={"milestone_id": rid, "is_final": is_final},
        )

    def _make_wb_sim_task(self, ctx: ContextProtocol) -> Task:
        ctx.state["wb_sim_busy"] = True
        ctx.state["wb_pending"] = False
        return Task(
            kind="agent",
            name="wb_sim",
            role="sim_monitor",
            title="并行实测仿真内置白盒基线 WB_BASE",
            brief=briefs.wb_sim_brief(ctx),
            deliverables=["sim_monitor.json"],
            timeout="10m",
            meta={"node_id": "plumb", "dispatch_priority": 20},
        )

    # ------------------------------------------------------------------
    # Event completion handlers
    # ------------------------------------------------------------------

    def _on_done(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        name = ev.task.name
        if name == "plumb":
            return [self._make_plumb_check_task(ctx, str(ev.task.dir / "contract.json"))]
        if name == "cache_sync":
            return []
        if name == "watch_tick":
            live = list(ev.output_json.get("live", [])) if ev.task.meta.get("local_only") else None
            return ops.inspect_jobs(ctx, live)
        if name == "inspect_jobs":
            return self._done_inspection(ctx, ev)
        if name in ("train_runner", "sim_fast", "model_sim", "sim_monitor", "wb_sim"):
            return self._submission(ctx, ev)
        table = {
            "plumb_check": self._done_plumb_check,
            "domain_survey": self._done_domain_survey,
            "explore": self._done_explore,
            "proxy_backfill": self._done_backfill,
            "direct": self._done_direct,
            "propose": self._done_propose,
            "cand_check": self._done_cand_check,
            "model_train": self._done_train,
            "prereg_eval": self._done_prereg_eval,
            "prereg_skill": self._done_prereg_skill,
            "sim_gate": self._done_sim_gate,
            "sim_analyze": self._done_sim_analyze,
            "milestone_stats": self._done_milestone,
            "milestone_report": self._done_milestone,
        }
        handler = table.get(name)
        return handler(ctx, ev) if handler is not None else []

    def _done_plumb_check(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        o = _thaw(ev.output_json) if isinstance(ev.output_json, Mapping) else {}
        if not o.get("ok"):
            return self._retry_or_halt_plumb(ctx, str(o.get("error") or "plumb_check failed"))

        wb = o.pop("wb_baseline", None)
        if isinstance(wb, dict) and wb.get("ready") and scoring.is_num(wb.get("sim_gain")):
            s["wb_baseline"] = wb
        cached_m0 = o.pop("cached_m000", None)
        cached_dom = o.pop("cached_domain", None)
        base_lat_hint = o.pop("base_latency_ms", None)
        obs_free = o.pop("observed_free_devices", None)
        run_wb_async = bool(o.get("run_wb_async"))
        if scoring.is_num(obs_free) and int(obs_free) >= 0:
            s["cluster"]["observed_free_slots"] = int(obs_free)
            s["cluster"]["saturated"] = int(obs_free) == 0

        s["plumb"] = {**o, "ready": True, "attempts": s["plumb"]["attempts"]}
        stable = int(o.get("stable_sim_slots") or 1)
        s["capacity"].update(window=stable, stable=stable)
        s["case_ids"] = list(s["cfg"].get("case_ids") or o.get("case_ids") or [])
        for ref in (cached_m0, s.get("wb_baseline")):
            cases = (ref or {}).get("cases") or {}
            if cases and s["case_ids"] and set(cases) != set(s["case_ids"]):
                return [Attention("Cached baseline case IDs differ from the frozen simulation manifest.")]
            if cases:
                s["case_ids"] = sorted(cases)
        ops.resources(s, o, ctx.wall_seconds)
        if s["cluster"]["saturated"]:
            s["cluster"]["probe"] = True
        s["phase"] = "co_evolving"
        s["wake_director"] = True

        if isinstance(cached_dom, dict) and cached_dom.get("ready"):
            s["domain_bg"].update(
                {
                    "state": "done",
                    "version": 1,
                    "path": str(cached_dom.get("path") or ""),
                    "summary": str(cached_dom.get("summary") or ""),
                    "blocks": cached_dom.get("blocks") or [],
                    "sentinel_cases": cached_dom.get("sentinel_cases") or s["domain_bg"]["sentinel_cases"],
                    "busy": False,
                }
            )
        else:
            s["domain_bg"]["state"] = "queued"

        self._init_or_reuse_m000(ctx, ev.task.id, cached_m0=cached_m0, base_lat_hint=base_lat_hint)
        self._seed_initial_explorations(s)
        if run_wb_async and not s["wb_baseline"].get("ready"):
            return [self._make_wb_sim_task(ctx)]
        return []

    def _done_wb_sim(self, ctx: ContextProtocol, rep: Mapping) -> list[Action]:
        s = ctx.state
        s["wb_sim_busy"] = False
        if scoring.is_num(rep.get("sim_gain")):
            wb_payload = {
                "ready": True,
                "name": str(rep.get("name") or "仿真内置白盒基线"),
                "sim_gain": float(rep["sim_gain"]),
                "cases": {str(k): float(v) for k, v in (rep.get("cases") or {}).items() if scoring.is_num(v)},
                "reused_cache": False,
            }
            s["wb_baseline"] = wb_payload
            st.push_notice(
                s,
                "wb_baseline_ready",
                f"Built-in white-box baseline WB_BASE measured asynchronously: "
                f"sim_gain={charter.fmt_num(wb_payload['sim_gain'])}",
            )
            return [self._make_cache_sync_task(ctx, mode="wb_baseline", payload=wb_payload, node_id="plumb")]
        return []

    def _init_or_reuse_m000(
        self,
        ctx: ContextProtocol,
        task_id: str,
        *,
        cached_m0: Any,
        base_lat_hint: Any,
    ) -> None:
        s = ctx.state
        s_met = str(s["plumb"].get("sim_metric") or s["cfg"]["sim_metric"] or "sim_gain")
        t_met = str(s["plumb"].get("train_metric") or s["cfg"]["train_metric"] or "train_metric")
        lat_v = float(base_lat_hint) if scoring.is_num(base_lat_hint) else None

        if isinstance(cached_m0, dict) and scoring.is_num(cached_m0.get("sim_gain")):
            c_lat = float(cached_m0["latency_ms"]) if scoring.is_num(cached_m0.get("latency_ms")) else lat_v
            s["models"]["M000"] = {
                "id": "M000",
                "seq": 0,
                "island": "baseline",
                "needs_train": True,
                "full_trained": True,
                "reused_cache": True,
                "change_tag": "起始基线 (缓存复用)",
                "delta_vs_base": "起始基线 M000",
                "title": "起始训练仓基线 (缓存秒级复用)",
                "parent": None,
                "intent": "baseline",
                "inspired_by": [],
                "stage": "simulated",
                "sim_seq": 1,
                "train_val": float(cached_m0["train_val"]) if scoring.is_num(cached_m0.get("train_val")) else None,
                "latency_ms": c_lat,
                "sim_gain": float(cached_m0["sim_gain"]),
                "cases": {str(k): float(v) for k, v in (cached_m0.get("cases") or {}).items() if scoring.is_num(v)},
                "artifact_dir": str(cached_m0.get("artifact_dir") or ""),
                "anon_artifact_dir": str(cached_m0.get("anon_artifact_dir") or ""),
                "prereg": {},
                "pending_skills": [],
                "repairs": 0,
                "gate_rejections": 0,
                "verdict_tag": "CACHED_BASE",
                "analysis_summary": f"自动复用历史基线缓存：{s_met}={charter.fmt_num(cached_m0['sim_gain'])}",
            }
            s["model_order"].append("M000")
            base_metrics: dict[str, float] = {s_met: float(cached_m0["sim_gain"])}
            if scoring.is_num(cached_m0.get("train_val")):
                base_metrics[t_met] = float(cached_m0["train_val"])
            set_baseline(ctx, "基线：起始训练仓 M000 (复用缓存)", base_metrics, task_id=task_id)
            st.push_notice(
                s,
                "baseline_reused",
                f"Baseline M000 loaded from cache: {s_met}={charter.fmt_num(cached_m0['sim_gain'])}, "
                f"latency_ms={charter.fmt_num(c_lat)}",
            )
            return

        s["models"]["M000"] = {
            "id": "M000",
            "seq": 0,
            "island": "baseline",
            "needs_train": True,
            "full_trained": False,
            "reused_cache": False,
            "change_tag": "起始训练仓基线",
            "delta_vs_base": "起始基线 M000",
            "title": "起始训练仓基线 (HEAD)",
            "parent": None,
            "intent": "baseline",
            "inspired_by": [],
            "stage": "ready_train",
            "latency_ms": lat_v,
            "prereg": {},
            "pending_skills": [],
            "repairs": 0,
            "gate_rejections": 0,
        }
        s["model_order"].append("M000")

    def _seed_initial_explorations(self, s: dict[str, Any]) -> None:
        seeds = [
            (
                "白盒审计链路差异与构建首代通用 Proxy",
                "Compare training repo vs downstream simulation (and built-in white-box baseline): signal chain, "
                "quantization/clipping, aging/delay, and decoding metric. Build diagnostic tools and register a "
                "universal bundle-level Script or LLM Skill Proxy in `work/lab/proxies/`.",
            ),
            (
                "拆解多场景方差特征与离线恶化探针集",
                "Analyze simulation scenarios/cases vs training distribution and construct reusable offline probe "
                "datasets in `work/lab/datasets/` targeting high-variance waterfall scenarios.",
            ),
        ]
        for title, focus in seeds[: int(s["cfg"]["parallel_scientists"])]:
            eid = st.next_id(s, "E", width=3)
            s["explorations"][eid] = {
                "id": eid,
                "title": title,
                "focus": focus,
                "parent_exp": None,
                "state": "pending",
                "summary": "",
                "registered_proxies": [],
                "next_ideas": [],
            }
            s["exp_order"].append(eid)

    def _done_domain_survey(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        dom = s["domain_bg"]
        dom["busy"] = False
        dom["state"] = "done"
        dom["version"] = int(ev.task.meta.get("version") or (int(dom.get("version") or 0) + 1))
        dom_path = str(Path(ctx.paths.work_dir) / "commons" / "domain_background.md")
        dom["path"] = dom_path

        dmap = ev.json("domain_map.json", default={})
        dmap = dmap if isinstance(dmap, Mapping) else {}
        dom["summary"] = str(dmap.get("summary") or ev.summary or "业务与多Block物理背景已更新")[:220]
        if isinstance(dmap.get("blocks"), (list, tuple)):
            dom["blocks"] = _thaw(dmap["blocks"])[:16]
        if isinstance(dmap.get("sentinel_cases"), (list, tuple)) and not s["cfg"].get("sentinel_cases"):
            sents = [str(x).strip() for x in dmap["sentinel_cases"] if str(x).strip()]
            if sents:
                dom["sentinel_cases"] = sents[:2]
        st.push_notice(
            s,
            "domain_updated",
            f"Shared domain_background.md (v{dom['version']}) ready: {dom['summary']}",
        )
        return [
            self._make_cache_sync_task(
                ctx,
                mode="domain",
                task_dir=str(ev.task.dir),
                node_id="domain_bg",
            )
        ]

    def _done_explore(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        eid = str(ev.task.meta["exp_id"])
        exp = s["explorations"].get(eid)
        out = ev.json("outcome.json", default={})
        out = out if isinstance(out, Mapping) else {}
        summary = str(out.get("summary") or ev.summary or "Exploration completed")[:240]
        reg_raw = out.get("registered_proxies")
        reg_proxies = [str(x).strip() for x in reg_raw if str(x).strip()] if isinstance(reg_raw, (list, tuple)) else []
        ideas_raw = out.get("next_ideas")
        ideas = (
            [str(x).strip()[:200] for x in ideas_raw if str(x).strip()][:5]
            if isinstance(ideas_raw, (list, tuple))
            else []
        )
        _retire_proxies(s, out.get("retire_proxies"))
        if exp is not None:
            exp["state"] = "done"
            exp["summary"] = summary
            exp["registered_proxies"] = reg_proxies
            exp["next_ideas"] = ideas
        _merge_hypotheses(s, out.get("hypotheses"))
        idea_sfx = f" | next_ideas={ideas}" if ideas else ""
        st.push_notice(s, "scientist_done", f"{eid} ({exp.get('title', '') if exp else ''}): {summary}{idea_sfx}")
        return [self._make_backfill_task(ctx, source_exp=eid)]

    def _done_backfill(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        o = ev.output_json if isinstance(ev.output_json, Mapping) else {}
        src_exp = str(ev.task.meta.get("source_exp") or "") or None
        revive = set((s["explorations"].get(src_exp) or {}).get("registered_proxies") or ()) if src_exp else set()
        _sync_discovered_proxies(s, o.get("discovered_proxies"), source_exp=src_exp, reactivate=revive)
        bf = o.get("backfill_scores")
        if isinstance(bf, Mapping):
            for pid, mmap in bf.items():
                if pid in s["proxies"] and isinstance(mmap, Mapping):
                    for mid, val in mmap.items():
                        if scoring.is_num(val):
                            s["proxies"][pid]["scores"][str(mid)] = float(val)
        self._record_proxy_progress(s)
        return []

    def _done_direct(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        s["director_busy"] = False
        through = int(ev.task.meta.get("through_seq") or 0)
        s["inbox"] = [m for m in s["inbox"] if int(m["seq"]) > through]
        d = ev.json("decision.json", default={})
        d = d if isinstance(d, Mapping) else {}
        _merge_hypotheses(s, d.get("hypotheses"))
        _update_island_weights(s, d.get("island_weights"))
        if isinstance(d.get("sentinel_cases"), (list, tuple)):
            sents = [str(x).strip() for x in d["sentinel_cases"] if str(x).strip()]
            if sents:
                s["domain_bg"]["sentinel_cases"] = sents[:2]
        retired = _retire_proxies(s, d.get("retire_proxies"))
        mode = str(d.get("mode") or "dispatch").strip().lower()
        if mode == "attention" and d.get("message"):
            return [Attention(str(d["message"]))]
        if mode == "finish" and float(s["cfg"]["target_rank_corr"]) > 0.0 and st.convergence_reached(s):
            s["closing"] = True
            s["finish_reason"] = "director_confirmed_convergence"
            return []

        tags = self._apply_director_actions(ctx, d.get("actions") or ())
        if retired:
            tags.append(f"淘汰{','.join(retired)}")
        if tags:
            s["director_summary"] = f"第 {s['director_turn']} 轮：派发 {' · '.join(tags[:7])}"
            s["empty_direct"] = 0
            return []
        s["empty_direct"] = int(s.get("empty_direct") or 0) + 1
        if s["empty_direct"] >= 2 and not (s["jobs"] or s.get("watch_pending")):
            return [Attention("Director emitted no actions for 2 consecutive turns while pools were open.")]
        return []

    def _apply_director_actions(self, ctx: ContextProtocol, raw_actions: Any) -> list[str]:
        s = ctx.state
        if not isinstance(raw_actions, (list, tuple)):
            return []
        tags: list[str] = []
        for act in raw_actions:
            if not isinstance(act, Mapping):
                continue
            kind = str(act.get("type") or act.get("action") or "").strip().lower()
            if kind == "explore":
                eid = st.next_id(s, "E", width=3)
                p_exp = str(act.get("parent_exp") or act.get("follows") or "").strip()
                clean_title = st.clean_change_tag(act.get("title"), fallback="根因与通用Proxy探索", max_len=28)
                s["explorations"][eid] = {
                    "id": eid,
                    "title": clean_title,
                    "focus": str(
                        act.get("focus")
                        or act.get("brief")
                        or "Explore train-to-sim gap and build/refine universal offline proxy."
                    ),
                    "parent_exp": p_exp if p_exp in s["explorations"] else None,
                    "state": "pending",
                    "summary": "",
                    "registered_proxies": [],
                    "next_ideas": [],
                }
                s["exp_order"].append(eid)
                tags.append(eid)
            elif kind == "propose_model":
                mid, isl = self._enqueue_model_proposal(ctx, act)
                tags.append(f"{mid}[{isl}]")
            elif kind == "refine_domain":
                if not s["domain_bg"].get("busy"):
                    s["domain_bg"]["state"] = "queued"
                    s["domain_bg"]["focus"] = str(act.get("focus") or act.get("brief") or "")[:240]
                    tags.append("更新业务背景")
            elif kind == "milestone_report":
                s["force_report"] = True
                tags.append("阶段汇报")
        return tags

    def _enqueue_model_proposal(self, ctx: ContextProtocol, act: Mapping[str, Any]) -> tuple[str, str]:
        state = ctx.state
        mid = st.next_id(state, "M", width=3)
        seq_n = int(state["seq"]["M"])
        enabled = state["cfg"]["enabled_islands"]
        req_isl = str(act.get("island") or "").strip()
        isl_id = req_isl if req_isl in enabled else islands.pick_least_explored_island(state)
        spec = islands.get_island_spec(isl_id)

        insp_raw = act.get("inspired_by")
        inspired = [str(x).strip() for x in insp_raw if str(x).strip()] if isinstance(insp_raw, (list, tuple)) else []

        # Strict intra-island Git parent lineage (also allowing speculative branching off in-flight same-island nodes!)
        req_parent = str(act.get("parent") or "").strip()
        if req_parent in state["models"]:
            p_isl = state["models"][req_parent].get("island")
            if req_parent == "M000" or p_isl == isl_id:
                parent = req_parent
            else:
                if req_parent not in inspired:
                    inspired.append(req_parent)
                parent = islands.select_island_parent(state, isl_id, ctx.rng) or "M000"
        else:
            parent = islands.select_island_parent(state, isl_id, ctx.rng) or (
                "M000" if "M000" in state["models"] else ""
            )

        intent = str(act.get("intent") or "gain").strip().lower()
        if intent not in ("gain", "falsify"):
            intent = "gain"
        raw_title = str(act.get("change_tag") or act.get("title") or f"{spec['short']}方案")
        c_tag = st.clean_change_tag(raw_title, fallback=f"{spec['short']}改动", max_len=18)
        d_tag = st.clean_change_tag(act.get("delta_vs_base") or raw_title, fallback=c_tag, max_len=20)
        req_tier = str(act.get("novelty_tier") or "").strip().lower()

        state["models"][mid] = {
            "id": mid,
            "seq": seq_n,
            "island": isl_id,
            "needs_train": bool(spec.get("needs_train", True)),
            "skip_train": False,
            "full_trained": not bool(spec.get("needs_train", True)),
            "novelty_tier": req_tier if req_tier in ("novel", "refinement") else "",
            "novelty_axis": str(act.get("novelty_axis") or "")[:32],
            "change_tag": c_tag,
            "delta_vs_base": d_tag,
            "title": c_tag,
            "parent": parent or None,
            "intent": intent,
            "inspired_by": inspired,
            "borrowed_bundles": [],
            "brief": str(act.get("brief") or act.get("hypothesis") or spec["paradigm"]),
            "seed": int(act.get("seed") or 0),
            "stage": "need_code",
            "prereg": {},
            "pending_skills": [],
            "repairs": 0,
            "gate_rejections": 0,
        }
        state["model_order"].append(mid)
        return mid, isl_id

    @staticmethod
    def _apply_proposal_tags_and_novelty(s: dict[str, Any], m: dict[str, Any], prop: Mapping[str, Any]) -> str:
        """Agents judge the mechanism. Check their declaration before spending training or simulation slots."""
        raw_c = prop.get("change_tag") or prop.get("title")
        if raw_c:
            m["change_tag"] = st.clean_change_tag(raw_c, fallback=m.get("change_tag", ""), max_len=18)
            m["title"] = m["change_tag"]
        raw_d = prop.get("delta_vs_base") or raw_c
        if raw_d:
            m["delta_vs_base"] = st.clean_change_tag(raw_d, fallback=m["change_tag"], max_len=22)
        tier = str(prop.get("novelty_tier") or "").strip().lower()
        if m.get("repair_of") and m.get("novelty_tier") and m.get("hypothesis"):
            if tier and tier != m["novelty_tier"]:
                return "Repair the training fault only. Preserve the original novelty_tier and hypothesis."
            return ""
        if tier not in ("novel", "refinement"):
            return "Judge the implemented mechanism and declare novelty_tier as novel or refinement in proposal.json."
        m["novelty_tier"] = tier
        if prop.get("novelty_axis"):
            m["novelty_axis"] = str(prop["novelty_axis"])[:32]
        hypothesis = prop.get("hypothesis")
        m["hypothesis"] = hypothesis.strip()[:240] if isinstance(hypothesis, str) else ""
        if tier == "refinement" and not any(p["id"] == m.get("parent") for p in st.breakthrough_models(s)):
            return (
                f"Parent {m.get('parent')} is locked for refinement. Redesign the mechanism, explain the prior "
                "limitation and give a falsifiable prediction in hypothesis. Changing the label alone is insufficient."
            )
        if not m["hypothesis"]:
            return "Write a short hypothesis explaining the evidence, mechanism and falsifiable prediction."
        return ""

    def _done_propose(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        mid = str(ev.task.meta["model_id"])
        m = s["models"][mid]
        m["code_task"] = ev.task.id
        prop = ev.json("proposal.json", default={})
        if not isinstance(prop, Mapping):
            return self._repair_or_fail_model(ctx, m, "Expected an object in proposal.json.")
        error = self._apply_proposal_tags_and_novelty(s, m, prop)
        if error:
            return self._repair_or_fail_model(ctx, m, error)
        if scoring.is_num(prop.get("latency_ms")) and float(prop["latency_ms"]) > 0.0:
            m["latency_ms"] = float(prop["latency_ms"])
        if prop.get("hw_info"):
            m["hw_info"] = str(prop["hw_info"])[:40]
        if scoring.is_num(prop.get("baseline_latency_ms")) and float(prop["baseline_latency_ms"]) > 0.0:
            m0 = s["models"].get("M000")
            if m0 is not None and not scoring.is_num(m0.get("latency_ms")):
                m0["latency_ms"] = float(prop["baseline_latency_ms"])
        spec = islands.get_island_spec(str(m.get("island") or ""))
        if spec.get("allow_skip_train") and isinstance(prop.get("skip_train"), bool):
            m["skip_train"] = bool(prop["skip_train"])
            if m["skip_train"]:
                m["full_trained"] = True
        b_raw = prop.get("borrowed_bundles")
        if isinstance(b_raw, (list, tuple)) and spec.get("allow_cross_bundles"):
            borrowed = [str(x).strip() for x in b_raw if str(x).strip()]
            m["borrowed_bundles"] = borrowed
            insp = list(m.get("inspired_by") or ())
            for bid in borrowed:
                if bid not in insp:
                    insp.append(bid)
            m["inspired_by"] = insp
        return [self._make_cand_check_task(ctx, m)]

    def _done_cand_check(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        mid = str(ev.task.meta["model_id"])
        m = ctx.state["models"][mid]
        o = ev.output_json if isinstance(ev.output_json, Mapping) else {}
        if scoring.is_num(o.get("latency_ms")) and float(o["latency_ms"]) > 0.0:
            m["latency_ms"] = float(o["latency_ms"])
        if not o.get("ok"):
            return self._repair_or_fail_model(ctx, m, str(o.get("error") or "cand_check failed"))
        if not bool(m.get("needs_train", True)) or bool(m.get("skip_train")):
            m["full_trained"] = True
            m["artifact_dir"] = str(o["artifact_dir"])
            m["anon_artifact_dir"] = str(o["anon_artifact_dir"])
            return [self._make_prereg_task(ctx, m)]
        m["stage"] = "ready_train"
        s = ctx.state
        if int(s["cfg"]["train_slots"]) <= 0:
            still_coding = any(x.get("stage") in ("need_code", "proposed", "checking") for x in s["models"].values())
            sim_in_flight = any(
                x.get("stage")
                in ("prereg", "gating", "ready_fast_sim", "fast_simulating", "ready_sim", "simulating", "monitoring")
                for x in s["models"].values()
            )
            if not still_coding and not sim_in_flight:
                st.push_notice(
                    s,
                    "wave_in_training",
                    f"Wave through {mid} [{m.get('island')}] launched into full training; "
                    "code snapshots ready if more parallel branches should be expanded.",
                )
        return []

    def _done_train(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        s["cluster"]["saturated"] = False
        mid = str(ev.task.meta["model_id"])
        s["jobs"].pop(mid, None)
        m = s["models"][mid]
        o = ev.output_json if isinstance(ev.output_json, Mapping) else {}
        if o.get("status") == "early_stopped":
            return self._done_train_runner(ctx, ev, mid, o)
        if (
            o.get("ok") is not True
            or not scoring.is_num(o.get("train_val"))
            or not o.get("artifact_dir")
            or not o.get("anon_artifact_dir")
        ):
            return self._training_failure(ctx, m, "Missing verified training result")
        m["train_val"] = float(o["train_val"])
        m["full_trained"] = True
        m["artifact_dir"] = str(o["artifact_dir"])
        m["anon_artifact_dir"] = str(o["anon_artifact_dir"])
        if scoring.is_num(o.get("latency_ms")) and float(o["latency_ms"]) > 0.0:
            m["latency_ms"] = float(o["latency_ms"])
        if not s["plumb"].get("train_metric") and o.get("train_metric"):
            s["plumb"]["train_metric"] = str(o["train_metric"])
        return [self._make_prereg_task(ctx, m)]

    def _done_train_runner(self, ctx: ContextProtocol, ev: TaskDone, mid: str, res: Mapping) -> list[Action]:
        s = ctx.state
        m = s["models"][mid]
        if scoring.is_num(res.get("latency_ms")) and float(res["latency_ms"]) > 0.0:
            m["latency_ms"] = float(res["latency_ms"])
        if scoring.is_num(res.get("observed_free_devices")) and int(res["observed_free_devices"]) >= 0:
            s["cluster"]["observed_free_slots"] = int(res["observed_free_devices"])

        status = str(res.get("status") or "").strip().lower()
        if status == "local":
            if not (
                s["plumb"].get("train_cmd")
                and res.get("backend")
                and str(res.get("device", "")).isdigit()
                and res.get("accelerator") in ("gpu", "npu")
            ):
                return [Attention(f"Invalid local placement for {mid}. Check device, backend and training command.")]
            s["cluster"].update(saturated=False, defer_count=0)
            return [self._local_train(ctx, m, res)]
        if status in ops.DEFERRED:
            s["cluster"]["probe"] = False
            m["stage"] = "ready_train"
            s["cluster"]["saturated"] = True
            s["cluster"]["observed_free_slots"] = 0
            s["cluster"]["defer_count"] = int(s["cluster"].get("defer_count") or 0) + 1
            reason = str(res.get("reason") or "All shared GPUs/NPUs temporarily occupied by other users")[:200]
            st.push_notice(
                s,
                "cluster_deferred",
                f"{mid} [{m.get('island')}] deferred for lack of compatible resources: {reason}. "
                "Continue monitoring jobs, repairing failures or preparing independent experiments.",
            )
            return []

        s["cluster"]["saturated"] = False
        if status in ("early_stopped", "killed", "aborted", "cancelled"):
            m["stage"] = "early_stopped"
            m["full_trained"] = False
            m["early_stop_reason"] = str(res.get("reason") or ev.summary or "Early-stopped mid-training")[:220]
            insight = str(res.get("insight") or "")[:200]
            st.push_notice(
                s,
                "train_early_stopped",
                f"{mid} [{m.get('island')}] early-stopped to free GPU/NPU: {m['early_stop_reason']}"
                + (f" | insight={insight}" if insight else ""),
            )
            m["analysis_summary"] = f"{m['early_stop_reason']} {insight}"
            return self._reflection(ctx, m, "early_stop")
        if (
            status != "completed"
            or res.get("ok") is False
            or res.get("full_trained") is not True
            or not scoring.is_num(res.get("train_val"))
            or not res.get("artifact_dir")
            or not res.get("anon_artifact_dir")
        ):
            return self._training_failure(ctx, m, str(res.get("reason") or "Unverified full training receipt"))
        m.update(
            full_trained=True,
            train_val=float(res["train_val"]),
            artifact_dir=str(res["artifact_dir"]),
            anon_artifact_dir=str(res["anon_artifact_dir"]),
        )
        return [self._make_prereg_task(ctx, m)]

    def _enter_gate_or_sim(self, ctx: ContextProtocol, m: dict[str, Any]) -> list[Action]:
        # Iron Rule: NEVER allow an incomplete / non-full-trained neural model into simulation!
        if bool(m.get("needs_train", True)) and not bool(m.get("skip_train")) and not bool(m.get("full_trained")):
            m["stage"] = "failed"
            st.push_notice(ctx.state, "full_train_gate_blocked", f"Blocked {m['id']}: full_trained is False")
            return []
        if m["id"] == "M000":
            m["stage"] = "ready_sim"
            return []
        return [self._make_sim_gate_task(ctx, m)]

    def _done_prereg_eval(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        mid = str(ev.task.meta["model_id"])
        m = s["models"][mid]
        o = ev.output_json if isinstance(ev.output_json, Mapping) else {}
        _sync_discovered_proxies(s, o.get("discovered_proxies"))
        sc_map = o.get("script_scores")
        if isinstance(sc_map, Mapping):
            for pid, entry in sc_map.items():
                if isinstance(entry, Mapping) and scoring.is_num(entry.get("score")):
                    val = float(entry["score"])
                    m["prereg"][str(pid)] = val
                    if str(pid) in s["proxies"]:
                        s["proxies"][str(pid)]["scores"][mid] = val
        m["blind_pack_path"] = str(o.get("blind_pack_path") or "")
        pending = [
            str(pid)
            for pid in (o.get("pending_skills") or ())
            if str(pid) in s["proxies"] and s["proxies"][str(pid)].get("status") != "disabled"
        ]
        m["pending_skills"] = pending
        if not pending:
            return self._enter_gate_or_sim(ctx, m)
        return [self._make_skill_prereg_task(ctx, m, pid) for pid in pending]

    def _done_prereg_skill(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        mid = str(ev.task.meta["model_id"])
        pid = str(ev.task.meta["proxy_id"])
        m = s["models"][mid]
        pred = ev.json("prediction.json", default={})
        if isinstance(pred, Mapping) and scoring.is_num(pred.get("proxy_score")):
            val = float(pred["proxy_score"])
            m["prereg"][pid] = val
            if pid in s["proxies"]:
                s["proxies"][pid]["scores"][mid] = val
        m["pending_skills"] = [x for x in m.get("pending_skills") or () if x != pid]
        if not m["pending_skills"] and m.get("stage") == "prereg":
            return self._enter_gate_or_sim(ctx, m)
        return []

    def _done_sim_gate(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        mid = str(ev.task.meta["model_id"])
        m = s["models"][mid]
        gd = ev.json("gate_decision.json", default={})
        gd = gd if isinstance(gd, Mapping) else {}
        decision = str(gd.get("decision") or "reject").strip().lower()
        reason = str(gd.get("reason") or ev.summary or "Reviewed by sim_gatekeeper").strip()[:240]
        fix = str(gd.get("fix_instructions") or "").strip()[:320]

        if decision != "approve":
            m["gate_rejections"] = int(m.get("gate_rejections") or 0) + 1
            m["last_gate_rejection"] = f"{reason}" + (f"\nFix instructions: {fix}" if fix else "")
            if m["gate_rejections"] > int(s["cfg"]["max_gate_rejections"]):
                m["stage"] = "failed"
                st.push_notice(
                    s,
                    "gate_rejected_final",
                    f"{mid} [{m.get('island')}] discarded after {m['gate_rejections']} gate rejections: {reason}",
                )
                return []
            m["prereg"] = {}
            return [self._make_propose_task(ctx, m, gate_rejection_hint=m["last_gate_rejection"])]

        m["gate_note"] = reason
        has_case_anchor = bool(
            (st.baseline_model(s) or {}).get("cases")
            or (st.wb_baseline(s) or {}).get("cases")
            or st.simulated_models(s)
        )
        sim_busy = any(
            x.get("stage") in ("ready_fast_sim", "fast_simulating", "ready_sim", "simulating", "monitoring")
            for x in s["models"].values()
        )
        use_staged = (
            bool(s["cfg"].get("enable_staged_sim", True))
            and bool(st.pick_sentinel_cases(s))
            and (has_case_anchor or sim_busy)
            and (
                s["plumb"].get("use_sim_skill")
                or s["plumb"].get("sim_fast_cmd")
                or any("{cases}" in tok for tok in s["plumb"].get("sim_cmd", []))
            )
        )
        m["stage"] = "ready_fast_sim" if use_staged else "ready_sim"
        return []

    def _done_sim_fast(self, ctx: ContextProtocol, mid: str, o: Mapping) -> list[Action]:
        s = ctx.state
        m = s["models"][mid]
        fast_gain = float(o["sim_gain"])
        fast_cases = {str(k): float(v) for k, v in (o.get("cases") or {}).items() if scoring.is_num(v)}
        m["fast_sim_gain"] = fast_gain
        m["fast_sim_cases"] = fast_cases
        if scoring.is_num(o.get("latency_ms")) and float(o["latency_ms"]) > 0.0:
            m["latency_ms"] = float(o["latency_ms"])

        rec_raw = o.get("recommend_full_sim")
        rec_override = rec_raw if isinstance(rec_raw, bool) else None
        promote, promo_reason = st.should_promote_fast_sim(
            s,
            m,
            fast_gain=fast_gain,
            fast_cases=fast_cases,
            recommend_override=rec_override,
        )
        if promote:
            m["analysis_summary"] = f"哨兵晋级全量仿真 · {promo_reason}"
            m["stage"] = "ready_sim"
            return self._reflection(ctx, m, "sentinel")

        m["stage"] = "fast_sim_stopped"
        m["verdict_tag"] = "FAST_STOP"
        m["analysis_summary"] = f"哨兵初筛止损 ({charter.fmt_num(fast_gain)})：{promo_reason}"[:220]
        st.push_notice(
            s,
            "fast_sim_stopped",
            f"{mid} [{m.get('island')}] (`{m.get('change_tag')}`) stopped at Stage-1 Sentinel Sim: {promo_reason}",
        )
        return self._reflection(ctx, m, "sentinel")

    def _done_sim_execution(self, ctx: ContextProtocol, ev: TaskDone, mid: str, o: Mapping) -> list[Action]:
        s = ctx.state
        m = s["models"][mid]
        prev_sim_n = len(st.simulated_models(s))
        m["sim_gain"] = float(o["sim_gain"])
        m["cases"] = {str(k): float(v) for k, v in (o.get("cases") or {}).items() if scoring.is_num(v)}
        if scoring.is_num(o.get("latency_ms")) and float(o["latency_ms"]) > 0.0:
            m["latency_ms"] = float(o["latency_ms"])
        m["sim_health"] = str(o.get("notes") or o.get("health_status") or "healthy")[:200]
        m["sim_seq"] = prev_sim_n + 1
        m["stage"] = "simulated" if mid == "M000" else "analyzing"

        s_met = str(s["plumb"].get("sim_metric") or s["cfg"]["sim_metric"] or "sim_gain")
        t_met = str(s["plumb"].get("train_metric") or s["cfg"]["train_metric"] or "train_metric")
        if mid == "M000":
            base_metrics: dict[str, float] = {s_met: float(m["sim_gain"])}
            if scoring.is_num(m.get("train_val")):
                base_metrics[t_met] = float(m["train_val"])
            set_baseline(ctx, "基线：起始训练仓 M000", base_metrics, task_id=ev.task.id)

        collect_records(
            ctx,
            CollectRecord(
                key=mid,
                source_task_id=m.get("code_task"),
                eval_task_ids=[ev.task.id],
                parent_key=m.get("parent"),
                tags=[str(m.get("island") or "baseline")],
                fields={
                    "island": m.get("island"),
                    "change_tag": m.get("change_tag"),
                    "train_val": m.get("train_val"),
                    "latency_ms": m.get("latency_ms"),
                    "sim_gain": m["sim_gain"],
                    "cases": m["cases"],
                    "prereg": m.get("prereg") or {},
                },
            ),
        )
        self._record_proxy_progress(s)

        sync_payload = {
            "id": mid,
            "island": m.get("island") or "baseline",
            "title": m.get("change_tag") or m.get("title") or mid,
            "parent": m.get("parent"),
            "intent": m.get("intent") or "gain",
            "train_val": m.get("train_val"),
            "latency_ms": m.get("latency_ms"),
            "prereg": m.get("prereg") or {},
            "sim_gain": m["sim_gain"],
            "cases": m["cases"],
            "artifact_dir": m.get("artifact_dir") or "",
        }
        sync_payload["sim_duration_sec"] = o.get("duration_sec")
        extra_acts = [self._make_cache_sync_task(ctx, mode="sim_record", payload=sync_payload, node_id=mid)]

        if mid == "M000":
            m["verdict_tag"] = "BASELINE"
            m["analysis_summary"] = f"起始基线实测完成：{s_met}={charter.fmt_num(m['sim_gain'])}"
            st.push_notice(
                s,
                "baseline_simulated",
                f"Baseline M000 simulated: {s_met}={charter.fmt_num(m['sim_gain'])}, "
                f"latency_ms={charter.fmt_num(m.get('latency_ms'))}",
            )
            return extra_acts
        return [*extra_acts, self._make_sim_analyze_task(ctx, m)]

    def _done_sim_analyze(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        mid = str(ev.task.meta["model_id"])
        m = s["models"][mid]
        an = ev.json("attribution.json", default={})
        an = an if isinstance(an, Mapping) else {}
        if any(not isinstance(an.get(k), str) or not an[k].strip() for k in ("summary", "verdict_tag")):
            return self._analysis_failure(ctx, m, "Missing verdict_tag or summary in attribution.json")
        m["verdict_tag"] = an["verdict_tag"][:24]
        m["analysis_summary"] = an["summary"][:280]
        m["island_next_hint"] = str(an.get("island_next_hint") or "")[:240]
        m["proxy_feedback"] = str(an.get("proxy_feedback") or "")[:240]
        m["stage"] = "simulated"
        _merge_hypotheses(s, an.get("hypotheses"))

        s_met = str(s["plumb"].get("sim_metric") or s["cfg"]["sim_metric"] or "sim_gain")
        best_m = st.best_sim_model(s)
        c_chk = st.case_regression_summary(s, m)
        c_txt = f" · cases>={c_chk['passed_n']}/{c_chk['checked_n']}" if c_chk["checked_n"] else ""
        ctx.headline(
            f"Full-sim {len(st.fully_closed_sim_models(s))} solutions · best {s_met}="
            f"{charter.fmt_num(best_m['sim_gain'] if best_m else None)}{c_txt}",
            notify=True,
        )
        st.push_notice(
            s,
            "sim_analyzed",
            f"{mid} [{m.get('island')}] (`{m.get('change_tag')}`) {m['verdict_tag']}: "
            f"{s_met}={charter.fmt_num(m['sim_gain'])}{c_txt} | {m['analysis_summary']}",
        )
        if st.convergence_reached(s):
            s["closing"] = True
            s["finish_reason"] = "target_reached"
        return self._reflection(ctx, m, "attribution", str(ev.task.dir))

    def _done_milestone(self, ctx: ContextProtocol, ev: TaskDone) -> list[Action]:
        s = ctx.state
        rid = str(ev.task.meta["milestone_id"])
        is_final = bool(ev.task.meta.get("is_final"))
        ms = s["milestones"][rid]
        if ev.task.name == "milestone_stats":
            o = ev.output_json if isinstance(ev.output_json, Mapping) else {}
            if o.get("auto_markdown"):
                auto_md = str(o["auto_markdown"])
                ms["markdown"] = auto_md
                s["latest_report_md"] = auto_md
            if o.get("next_judgment"):
                ms["next_judgment"] = str(o["next_judgment"])[:320]
            if isinstance(o.get("next_priorities"), (list, tuple)):
                ms["next_priorities"] = _thaw(o["next_priorities"])
            stats_path = str(o.get("stats_path") or "")
            return [
                Task(
                    kind="agent",
                    name="milestone_report",
                    role="reporter",
                    title=f"撰写{'终版多岛战役报告' if is_final else '阶段性多岛里程碑报告'} {rid}",
                    brief=briefs.reporter_brief(ctx, milestone=ms, stats_json_path=stats_path, is_final=is_final),
                    deliverables=[
                        {"path": "milestone.md", "kind": "markdown", "label": "阶段里程碑报告"},
                        "digest.json",
                    ],
                    meta={"milestone_id": rid, "is_final": is_final},
                )
            ]

        dig = ev.json("digest.json", default={})
        dig = dig if isinstance(dig, Mapping) else {}
        if dig.get("markdown"):
            md_txt = str(dig["markdown"])
            ms["markdown"] = md_txt
            s["latest_report_md"] = md_txt
        if dig.get("next_judgment"):
            ms["next_judgment"] = str(dig["next_judgment"])[:320]
        if isinstance(dig.get("next_priorities"), (list, tuple)) and dig["next_priorities"]:
            ms["next_priorities"] = _thaw(dig["next_priorities"])
        headline = str(dig.get("headline") or ev.summary or f"Milestone {rid} published")[:200]
        ms["state"] = "done"
        ms["headline"] = headline
        s["report_busy"] = False
        if is_final:
            s["final_reported"] = True
            best_m = st.best_sim_model(s)
            best_tid = best_m.get("code_task") if best_m else None
            return [Finish(s.get("finish_reason") or "completed", summary=headline, task_id=best_tid)]
        ctx.headline(f"Milestone {rid} ready · {headline}", notify=True)
        return []

    # ------------------------------------------------------------------
    # Failure containment & self-healing
    # ------------------------------------------------------------------

    def _on_failed(self, ctx: ContextProtocol, ev: TaskFailed) -> list[Action]:
        s = ctx.state
        name = ev.task.name
        err_str = str(ev.error)
        if name in ("plumb", "plumb_check"):
            return self._retry_or_halt_plumb(ctx, err_str)
        handled = self._on_operation_failed(ctx, ev)
        if handled is not None:
            return handled
        if name == "domain_survey":
            s["domain_bg"]["busy"] = False
            s["domain_bg"]["state"] = "failed"
            s["domain_bg"]["summary"] = f"Failed: {err_str[:120]}"
            return []
        if name == "explore":
            eid = str(ev.task.meta["exp_id"])
            if eid in s["explorations"]:
                s["explorations"][eid]["state"] = "failed"
                s["explorations"][eid]["summary"] = f"Failed: {err_str[:120]}"
            st.push_notice(s, "scientist_failed", f"{eid} failed: {err_str}")
            return []
        if name == "direct":
            s["director_busy"] = False
            s["wake_director"] = True
            return []
        if "model_id" in ev.task.meta:
            return self._on_model_task_failed(ctx, ev, err_str)
        if name in ("milestone_stats", "milestone_report"):
            rid = str(ev.task.meta["milestone_id"])
            s["milestones"][rid]["state"] = "failed"
            s["report_busy"] = False
            if ev.task.meta.get("is_final"):
                best_m = st.best_sim_model(s)
                return [
                    Finish(
                        s.get("finish_reason") or "completed",
                        summary="Completed (final report fallback)",
                        task_id=best_m.get("code_task") if best_m else None,
                    )
                ]
        return []

    def _on_model_task_failed(self, ctx: ContextProtocol, ev: TaskFailed, err_str: str) -> list[Action]:
        s = ctx.state
        name = ev.task.name
        mid = str(ev.task.meta["model_id"])
        m = s["models"][mid]
        if name in ("propose", "cand_check"):
            return self._repair_or_fail_model(ctx, m, err_str)
        if name in ("train_runner", "model_train"):
            s["jobs"].pop(mid, None)
            return self._training_failure(ctx, m, f"{err_str} (logs: {ev.task.dir})")
        if name == "sim_gate":
            m["gate_rejections"] += 1
            if m["gate_rejections"] <= s["cfg"]["max_gate_rejections"]:
                return [self._make_sim_gate_task(ctx, m)]
            m.update(stage="failed", gate_note=f"Gate unavailable: {err_str}")
            st.push_notice(s, "gate_failed", f"{mid} blocked: {err_str}")
        elif name in ("prereg_eval", "sim_fast", "model_sim", "sim_monitor"):
            m.update(stage="failed", analysis_summary=err_str[:300])
            st.push_notice(s, f"{name}_failed", f"Candidate {mid} failed in {name}: {err_str}")
            if mid == "M000":
                return [Attention(f"Baseline failed in {name}: {err_str}")]
        elif name == "sim_analyze":
            return self._analysis_failure(ctx, m, err_str)
        elif name == "prereg_skill":
            pid = str(ev.task.meta["proxy_id"])
            m["pending_skills"] = [x for x in m.get("pending_skills") or () if x != pid]
            if not m["pending_skills"] and m.get("stage") == "prereg":
                return self._enter_gate_or_sim(ctx, m)
        return []

    def _analysis_failure(self, ctx: ContextProtocol, m: dict, reason: str) -> list[Action]:
        m["analysis_attempts"] = m.get("analysis_attempts", 0) + 1
        if m["analysis_attempts"] < ctx.state["cfg"]["max_repair"]:
            return [self._make_sim_analyze_task(ctx, m)]
        m.update(stage="analysis_failed", analysis_summary=reason[:300])
        st.push_notice(ctx.state, "analysis_failed", f"{m['id']} pending review: {reason}")
        return self._reflection(ctx, m, "analysis_failure")

    def _retry_or_halt_plumb(self, ctx: ContextProtocol, error_msg: str) -> list[Action]:
        p = ctx.state["plumb"]
        p["attempts"] = int(p.get("attempts") or 0) + 1
        p["error"] = error_msg
        if p["attempts"] >= int(ctx.state["cfg"]["max_repair"]):
            p["failed"] = True
            return [Attention(f"SimBridge plumbing failed after {p['attempts']} attempts: {error_msg}")]
        return [self._make_plumb_task(ctx, error_hint=error_msg)]

    def _repair_or_fail_model(self, ctx: ContextProtocol, model: dict[str, Any], error_msg: str) -> list[Action]:
        model["repairs"] = int(model.get("repairs") or 0) + 1
        if model["repairs"] >= int(ctx.state["cfg"]["max_repair"]):
            model["stage"] = "failed"
            st.push_notice(
                ctx.state,
                "model_check_failed",
                f"{model['id']} [{model.get('island')}] discarded after {model['repairs']} tries: {error_msg}",
            )
            return []
        return [self._make_propose_task(ctx, model, error_hint=error_msg)]

    def _record_proxy_progress(self, state: dict[str, Any]) -> None:
        board = st.refresh_proxy_leaderboard(state)
        champ = board[0] if board else None
        if champ is None:
            return
        cst = champ.get("stats") or {}
        corr = cst.get("effective_corr")
        if scoring.is_num(corr):
            step = len(state["proxy_history"]) + 1
            gap = st.raw_train_gap_stats(state)
            per_proxy = {
                str(p["id"]): round(float((p.get("stats") or {})["effective_corr"]), 4)
                for p in board[:8]
                if scoring.is_num((p.get("stats") or {}).get("effective_corr"))
            }
            state["proxy_history"].append(
                {
                    "step": step,
                    "best_corr": float(corr),
                    "proxy_id": str(champ["id"]),
                    "proxy_name": st.clean_change_tag(champ.get("name"), fallback=str(champ["id"]), max_len=18),
                    "proxy_kind": str(champ.get("kind") or "script"),
                    "tier": str(cst.get("tier") or "calibrating"),
                    "prospective_pairs": list(cst.get("prospective_pairs") or [0, 0]),
                    "raw_tau": float(gap["tau"]) if scoring.is_num(gap.get("tau")) else None,
                    "per_proxy": per_proxy,
                }
            )

    # ------------------------------------------------------------------
    # Elastic high-concurrency multi-island & staged-sim scheduler pump
    # ------------------------------------------------------------------

    def _pump(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s.get("pending_attention") or not s["plumb"].get("ready"):
            return []
        if s.get("closing"):
            return ops.arm(ctx) if s["jobs"] else self._pump_closing(ctx)

        out: list[Action] = []
        if s["domain_bg"].get("state") == "queued" and not s["domain_bg"].get("busy"):
            focus = str(s["domain_bg"].pop("focus", "") or "")
            out.append(self._make_domain_task(ctx, focus=focus))
        out.extend(self._pump_models_and_explorations(ctx))
        out.extend(ops.arm(ctx))
        if st.should_trigger_milestone(s, ctx.wall_seconds):
            out.append(self._make_milestone_stats_task(ctx, is_final=False))
        out.extend(self._pump_director(ctx, already_scheduled=len(out)))
        return out

    def _pump_models_and_explorations(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        cfg = s["cfg"]
        out: list[Action] = []

        # Keep the design queue short. Live experiments do not reserve a design turn.
        designing = {m["island"] for m in s["models"].values() if m["stage"] == "proposed"}
        for mid in s["model_order"]:
            m = s["models"][mid]
            if m["stage"] != "need_code":
                continue
            isl = str(m.get("island") or "")
            if isl in designing:
                continue
            designing.add(isl)
            out.append(self._make_propose_task(ctx, m))

        # 2. Fill GPU/NPU Training Pool (train_slots == 0 means UNLIMITED elastic parallel launches!)
        train_cap = int(cfg["train_slots"])
        running_train = sum(1 for m in s["models"].values() if m["stage"] == "training")
        cluster = s["cluster"]
        ready = [s["models"][mid] for mid in s["model_order"] if s["models"][mid]["stage"] == "ready_train"]
        if cluster["saturated"] and ready:
            # A candidate may need a different backend. Rotate the one probe allowed by each watch tick.
            index = cluster["defer_count"] % len(ready)
            ready = [ready[index]] if cluster.get("probe") else []
        for m in ready:
            if train_cap > 0 and running_train >= train_cap:
                break
            cluster["probe"] = False
            out.append(self._make_train_task(ctx, m))
            running_train += 1

        out.extend(self._schedule_sims(ctx))

        # 4. Fill Parallel Proxy-Lab Scientist Slots
        running_sci = sum(1 for e in s["explorations"].values() if e["state"] == "running")
        for eid in s["exp_order"]:
            if running_sci >= int(cfg["parallel_scientists"]):
                break
            exp = s["explorations"][eid]
            if exp["state"] == "pending":
                out.append(self._make_explore_task(ctx, exp))
                running_sci += 1
        return out

    def _schedule_sims(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        cfg = s["cfg"]
        limit = cfg["sim_slots"] or s["capacity"]["window"]
        room = limit - ops.sim_count(s)
        out: list[Action] = []
        if (
            room <= 0
            or s.get("sim_paused")
            or any(j["status"] == "queued" and j["name"] != "train_runner" for j in s["jobs"].values())
        ):
            return out
        if s.get("wb_pending"):
            out.append(self._make_wb_sim_task(ctx))
        ready = [m for m in s["models"].values() if m["stage"] in ("ready_fast_sim", "ready_sim")]
        per_island = cfg["per_island_sim_queue_cap"]
        for m in st.schedule_ready_sims(s, ready):
            if len(out) >= room:
                break
            if m["id"] != "M000" and not s["case_ids"]:
                continue
            active = sum(x["stage"] in ops.SIM_STAGES and x["island"] == m["island"] for x in s["models"].values())
            if per_island and active >= per_island:
                continue
            out.append(self._make_sim_exec_or_monitor_task(ctx, m))
        return out

    def _pump_director(self, ctx: ContextProtocol, already_scheduled: int) -> list[Action]:
        s = ctx.state
        cfg = s["cfg"]
        if s.get("director_busy"):
            return []

        active_sci = [e["id"] for e in s["explorations"].values() if e["state"] in ("pending", "running")]
        active_train = sum(
            1
            for m in s["models"].values()
            if m.get("needs_train", True)
            and not m.get("skip_train")
            and m["stage"] in ("need_code", "proposed", "checking", "ready_train", "training")
        )
        active_sim = sum(
            1
            for m in s["models"].values()
            if m["stage"]
            in (
                "prereg",
                "gating",
                "ready_fast_sim",
                "fast_simulating",
                "ready_sim",
                "simulating",
                "monitoring",
                "analyzing",
            )
        )
        active_notrain = sum(
            1
            for m in s["models"].values()
            if (not m.get("needs_train", True) or m.get("skip_train"))
            and m["stage"] in ("need_code", "proposed", "checking")
        )
        dom_busy = bool(s["domain_bg"].get("busy"))
        wb_busy = bool(s.get("wb_sim_busy"))
        free_sci = max(0, int(cfg["parallel_scientists"]) - len(active_sci))
        unlimited_train = int(cfg["train_slots"]) <= 0
        clus = s.get("cluster") or {}
        obs_free = clus.get("observed_free_slots")
        if clus.get("saturated"):
            free_train = 0
        elif unlimited_train:
            # Elastic capacity driven by live cluster telemetry (never artificially capped at 14!)
            free_train = (
                int(obs_free)
                if (obs_free is not None and int(obs_free) >= 0)
                else max(8, len(cfg["enabled_islands"]) * 2)
            )
        else:
            free_train = max(0, int(cfg["train_slots"]) * 2 - active_train)

        has_notrain_island = any(
            not islands.get_island_spec(isl).get("needs_train", True)
            or islands.get_island_spec(isl).get("allow_skip_train", False)
            for isl in cfg["enabled_islands"]
        )
        sim_hungry = has_notrain_island and not wb_busy and active_sim == 0 and active_notrain == 0

        all_idle = (
            already_scheduled == 0
            and not dom_busy
            and not wb_busy
            and not active_sci
            and active_train == 0
            and active_notrain == 0
            and active_sim == 0
        )
        should_wake = (bool(s.get("wake_director")) and (free_sci > 0 or free_train > 0 or sim_hungry)) or all_idle
        if not should_wake:
            return []

        s["director_busy"] = True
        s["wake_director"] = False
        s["director_turn"] = int(s.get("director_turn") or 0) + 1
        through_seq = max((int(m["seq"]) for m in s["inbox"]), default=0)
        return [
            Task(
                kind="agent",
                name="direct",
                role="director",
                title=f"首席规划官第 {s['director_turn']} 轮七岛并发统筹",
                brief=briefs.director_brief(
                    ctx,
                    free_scientists=free_sci,
                    free_train_slots=free_train,
                    unlimited_train=unlimited_train,
                    sim_hungry=sim_hungry,
                    active_explorations=active_sci,
                ),
                deliverables=["decision.json"],
                meta={"turn": s["director_turn"], "through_seq": through_seq},
            )
        ]

    def _pump_closing(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s.get("watch_pending"):
            return []
        in_flight = ctx.tasks.list(status=("ready", "running"))
        if in_flight or s.get("report_busy"):
            return []
        if not s.get("final_reported"):
            return [self._make_milestone_stats_task(ctx, is_final=True)]
        best_m = st.best_sim_model(s)
        return [
            Finish(
                s.get("finish_reason") or "completed",
                summary="SimBridge multi-island campaign finished",
                task_id=best_m.get("code_task") if best_m else None,
            )
        ]
