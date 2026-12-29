"""Event-driven parallel execution engine for XAI (Pure White-Box Discovery & Anti-Stagnation Method)."""

from __future__ import annotations

import json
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
    set_baseline,
    thaw_json_value,
)

from . import briefs, charter, islands, panels, scoring
from . import state as st


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _init_workspace(ctx: ContextProtocol) -> None:
    commons = ctx.paths.work_dir / "commons"
    for sub in ("commons", "gates", "evals", "harness", "reports"):
        (ctx.paths.work_dir / sub).mkdir(parents=True, exist_ok=True)
    ops_file = commons / "whitebox_ops.py"
    if not ops_file.is_file():
        ops_file.write_text(
            '"""Shared verified pure white-box mathematical operators compounded across XAI directions."""\n\n'
            "from __future__ import annotations\n",
            encoding="utf-8",
        )
    for doc_name, header in (
        ("problem_anatomy.md", "# 任务信号机理与参考神经网络解剖图谱\n\n*(Stage-0 `scout` 勘察生成中…)*\n"),
        ("strategic_review.md", "# 全局瓶颈审视、局部最优禁忌表与新方向挖掘\n\n*(等待首轮演化评测…)*\n"),
        ("bulletin.md", "# 跨方向纯白盒实证战报\n"),
    ):
        target = commons / doc_name
        if not target.is_file():
            target.write_text(header, encoding="utf-8")


def _register_m000_slot(state: dict[str, Any]) -> None:
    state["candidates"]["M000"] = {
        "id": "M000",
        "seq": 0,
        "eval_seq": 0,
        "direction_id": "baseline",
        "mode": "baseline",
        "parent": None,
        "inspired_by": [],
        "avoid_ids": [],
        "stage": "evaluating",
        "title": "参考神经网络基线 M000",
        "change_tag": "参考神经网络基线",
        "paradigm_family": "neural_reference_baseline",
        "equation_summary": "Pretrained black-box neural network baseline (target to surpass with pure white-box)",
        "physical_constants": [],
        "is_pure_whitebox": False,
        "n_white_params": 0,
        "n_neural_params": None,
        "ast_nodes": 0,
        "ast_novelty": 0.0,
        "ast_shingles": [],
        "operator_profile": dict.fromkeys(st.OPERATOR_AXES, 0.0),
        "splits": st.empty_splits(),
        "train_metric": None,
        "valid_metric": None,
        "test_metric": None,
        "raw_metric": None,
        "nmse_db": None,
        "gain_db_vs_m000": 0.0,
        "test_gain_db_vs_m000": 0.0,
        "gen_gap_db": None,
        "parent_delta_db": 0.0,
        "aux_metrics": {},
        "eval_seconds": None,
        "deepen_children": 0,
        "basin_exhausted": False,
        "is_breakthrough": False,
        "code_task": None,
        "gate_task": None,
        "eval_task": None,
        "repairs": 0,
        "error_hint": "",
    }
    if "M000" not in state["cand_order"]:
        state["cand_order"].append("M000")


def _hydrate_eval_splits(cand: dict[str, Any], out: Mapping[str, Any], m_scale: str) -> None:
    """Populate `splits`, `train/valid/test_metric`, and `gen_gap_db` from `run_eval.py` output."""
    splits = st.empty_splits()
    in_splits = out.get("splits") if isinstance(out.get("splits"), Mapping) else {}
    for sp in st.SPLIT_NAMES:
        sp_obj = in_splits.get(sp) if isinstance(in_splits.get(sp), Mapping) else {}
        rv = sp_obj.get("raw") if scoring.is_num(sp_obj.get("raw")) else out.get(f"{sp}_metric")
        if sp == "valid" and not scoring.is_num(rv) and scoring.is_num(out.get("raw_metric")):
            rv = out["raw_metric"]
        if scoring.is_num(rv):
            fv = float(rv)
            splits[sp]["raw"] = fv
            splits[sp]["db"] = scoring.to_db(fv, m_scale)
            cand[f"{sp}_metric"] = fv
        else:
            cand[f"{sp}_metric"] = None

    cand["splits"] = splits
    valid_v = splits["valid"]["raw"]
    raw_v = float(valid_v) if scoring.is_num(valid_v) else float(out["raw_metric"])
    cand["raw_metric"] = raw_v
    cand["nmse_db"] = scoring.to_db(raw_v, m_scale)
    v_db, t_db = splits["valid"]["db"], splits["test"]["db"]
    both_ok = scoring.is_num(v_db) and scoring.is_num(t_db)
    cand["gen_gap_db"] = round(float(t_db) - float(v_db), 4) if both_ok else None


def _refresh_cand_vs_m000(cand: dict[str, Any], m0: Mapping[str, Any], *, m_dir: str, m_scale: str) -> None:
    splits = cand.setdefault("splits", st.empty_splits())
    for sp in st.SPLIT_NAMES:
        c_raw = st.cand_split_raw(cand, sp)
        b_raw = st.cand_split_raw(m0, sp)
        if c_raw is not None:
            splits[sp]["raw"] = c_raw
            splits[sp]["db"] = scoring.to_db(c_raw, m_scale)
        if c_raw is not None and b_raw is not None:
            splits[sp]["gain_db_vs_m000"] = scoring.gain_db(c_raw, b_raw, direction=m_dir, scale=m_scale)
    if scoring.is_num(cand.get("raw_metric")) and scoring.is_num(m0.get("raw_metric")):
        cand["nmse_db"] = scoring.to_db(float(cand["raw_metric"]), m_scale)
        cand["gain_db_vs_m000"] = scoring.gain_db(
            float(cand["raw_metric"]), float(m0["raw_metric"]), direction=m_dir, scale=m_scale
        )
    cand["test_gain_db_vs_m000"] = splits["test"]["gain_db_vs_m000"]


def _refresh_all_baseline_deltas(state: dict[str, Any]) -> None:
    m0 = st.baseline_cand(state) or {}
    if not scoring.is_num(m0.get("raw_metric")):
        return
    base_v = float(m0["raw_metric"])
    _, m_dir, m_scale = st.resolved_metric_info(state)
    m0["nmse_db"] = scoring.to_db(base_v, m_scale)
    m0_splits = m0.setdefault("splits", st.empty_splits())
    if m0_splits["valid"]["raw"] is None:
        m0_splits["valid"]["raw"] = base_v
        m0_splits["valid"]["db"] = m0["nmse_db"]
    for cid in state.get("cand_order") or ():
        if cid == "M000":
            continue
        cand = state["candidates"].get(cid)
        if cand:
            _refresh_cand_vs_m000(cand, m0, m_dir=m_dir, m_scale=m_scale)
    for did in state.get("direction_order") or ():
        d_obj = state["directions"].get(did)
        if d_obj and d_obj.get("best_cand_id") in state["candidates"]:
            bc = state["candidates"][str(d_obj["best_cand_id"])]
            d_obj["best_db"] = bc.get("nmse_db")
            d_obj["best_gain_db"] = bc.get("gain_db_vs_m000")
            d_obj["best_test_metric"] = st.cand_split_raw(bc, "test")
            d_obj["best_test_db"] = st.cand_split_db(bc, "test", m_scale)
            d_obj["best_test_gain_db"] = bc.get("test_gain_db_vs_m000")


def _append_bulletin(ctx: ContextProtocol, cand: Mapping[str, Any]) -> None:
    """Append separated Train / Valid / Test empirical digest + checklist score to bulletin.md."""
    b_path = ctx.paths.work_dir / "commons" / "bulletin.md"
    badge = "BREAKTHROUGH" if cand.get("is_breakthrough") else "EVAL"
    splits = cand.get("splits") or {}
    tr_s = charter.fmt_db((splits.get("train") or {}).get("db"))
    va_s = charter.fmt_db(cand.get("nmse_db"))
    te_s = charter.fmt_db((splits.get("test") or {}).get("db"))
    g_val = cand.get("test_gain_db_vs_m000")
    if not scoring.is_num(g_val):
        g_val = cand.get("gain_db_vs_m000")
    g_s = f"{float(g_val):+.2f} dB" if scoring.is_num(g_val) else "n/a"
    cl_n = cand.get("checklist_passed", 5)
    line = (
        f"- **[{badge}] `{cand['id']}`** (`{cand.get('direction_id')}` · `{cand.get('mode')}` · "
        f"`{cand.get('change_tag')}`): Train=`{tr_s}`, Valid=`{va_s}`, Test=`{te_s}`, "
        f"Δ_vs_M000=`{g_s}`, checklist=`{cl_n}/5`, constants=`{cand.get('n_white_params', 0)}`, "
        f"eq=`{cand.get('equation_summary', '')[:105]}`\n"
    )
    with b_path.open("a", encoding="utf-8") as fp:
        fp.write(line)


class Xai(Method):
    """Goal-driven divergent pure white-box discovery engine escaping local optima to surpass neural networks."""

    protected_path_inputs = ("eval_dir",)

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        if isinstance(event, Started):
            ctx.state.clear()
            ctx.state.update(st.new_state(ctx.inputs))
            _init_workspace(ctx)
            _register_m000_slot(ctx.state)
            actions = [self._make_scout_task(ctx)]
            panels.publish_all(ctx)
            return actions

        if isinstance(event, Note):
            txt = event.text.strip()
            if txt:
                ctx.state["notes"].append(txt)
            if "[finish]" in txt.lower():
                ctx.state["finish_requested"] = True
                ctx.state["closing"] = True
            actions = self._pump(ctx)
            panels.publish_all(ctx)
            return actions

        if isinstance(event, Resumed):
            actions = self._pump(ctx)
            panels.publish_all(ctx)
            return actions

        if isinstance(event, (TaskDone, TaskFailed)):
            urgent = self._dispatch_task_event(ctx, event)
            if urgent is not None:
                panels.publish_all(ctx)
                return urgent
            actions = self._pump(ctx)
            panels.publish_all(ctx)
            return actions

        return []

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if ctx.state:
            panels.publish_all(ctx)

    def _dispatch_task_event(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        t_name = ev.task.name
        handlers = {
            "scout": self._handle_scout,
            "contract_check": self._handle_contract_check,
            "eval_baseline": self._handle_eval_baseline,
            "explore": self._handle_explore,
            "cand_gate": self._handle_cand_gate,
            "evaluate": self._handle_evaluate,
            "critic": self._handle_critic,
            "milestone_digest": self._handle_digest,
            "reporter": self._handle_reporter,
        }
        handler = handlers.get(t_name)
        if handler is None:
            return None
        return handler(ctx, ev)

    def _make_scout_task(self, ctx: ContextProtocol, error_hint: str = "") -> Task:
        return Task(
            kind="agent",
            name="scout",
            role="scout",
            title="Stage-0 仓库勘察、数据/模型机理破译与正交方向立项",
            brief=briefs.scout_brief(ctx, error_hint=error_hint),
            deliverables=[
                "contract.json",
                {"path": "problem_anatomy.md", "kind": "markdown", "label": "信号机理与参考模型剖析"},
            ],
        )

    def _handle_scout(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        if isinstance(ev, TaskFailed):
            if int(s["seq"]["scout_repairs"]) < int(s["cfg"]["max_repair"]):
                s["seq"]["scout_repairs"] = int(s["seq"]["scout_repairs"]) + 1
                return [self._make_scout_task(ctx, error_hint=str(ev.error))]
            return [Attention(f"Stage-0 scout 勘察失败，请检查仓库或配置：{ev.error}")]

        anat_src = ev.task.dir / "problem_anatomy.md"
        if anat_src.is_file():
            (ctx.paths.work_dir / "commons" / "problem_anatomy.md").write_text(
                anat_src.read_text(encoding="utf-8", errors="ignore"),
                encoding="utf-8",
            )
        out_json = ctx.paths.work_dir / "harness" / "contract_checked.json"
        script = ctx.paths.method_dir / "scripts" / "contract_check.py"
        return [
            Task(
                kind="script",
                name="contract_check",
                title="校验离线评测契约与隔离边界",
                argv=[
                    "$GROVE_PYTHON",
                    str(script),
                    "--contract",
                    str(ev.task.dir / "contract.json"),
                    "--project-dir",
                    str(ctx.paths.project_dir),
                    "--out",
                    str(out_json),
                ],
                timeout="2m",
            )
        ]

    def _handle_contract_check(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        out = thaw_json_value(ev.output_json) or {}
        if isinstance(ev, TaskFailed) or not out.get("ok"):
            errs = "; ".join(str(x) for x in (out.get("errors") or ())) or str(getattr(ev, "error", "contract invalid"))
            if int(s["seq"]["scout_repairs"]) < int(s["cfg"]["max_repair"]):
                s["seq"]["scout_repairs"] = int(s["seq"]["scout_repairs"]) + 1
                return [self._make_scout_task(ctx, error_hint=errs)]
            return [Attention(f"离线评测契约校验未通过：{errs}")]

        contract = dict(out.get("contract") or {})
        s["contract"] = contract
        s["phase"] = "search"
        m0 = s["candidates"]["M000"]
        if contract.get("baseline_neural_params"):
            m0["n_neural_params"] = int(contract["baseline_neural_params"])
        wb_cfg = contract.get("wb_baseline")
        if isinstance(wb_cfg, Mapping) and scoring.is_num(wb_cfg.get("raw_metric")):
            wb_raw = float(wb_cfg["raw_metric"])
            _, _, m_scale = st.resolved_metric_info(s)
            s["wb_baseline"] = {
                "name": str(wb_cfg.get("name") or "Classical WB"),
                "raw_metric": wb_raw,
                "nmse_db": scoring.to_db(wb_raw, m_scale),
            }
        if scoring.is_num(contract.get("baseline_metric")):
            b_val = float(contract["baseline_metric"])
            m0["raw_metric"] = b_val
            m_name, _, _ = st.resolved_metric_info(s)
            _refresh_all_baseline_deltas(s)
            set_baseline(ctx, "参考神经网络基线 M000", {m_name: b_val})

        for sd in contract.get("seed_directions") or ():
            if isinstance(sd, Mapping) and sd.get("title"):
                st.register_direction(
                    s,
                    title=str(sd["title"]),
                    short=str(sd.get("short") or sd["title"]),
                    family=str(sd.get("family") or "whitebox_paradigm"),
                    epistemology=str(sd.get("epistemology") or ""),
                    hypothesis=str(sd.get("hypothesis") or ""),
                    inspired_refs=list(sd.get("inspired_refs") or ()),
                )
        islands.ensure_direction_quota(s)
        return None

    def _make_baseline_eval_task(self, ctx: ContextProtocol) -> Task:
        s = ctx.state
        m_name, m_dir, m_scale = st.resolved_metric_info(s)
        out_dir = ctx.paths.work_dir / "evals" / "M000"
        out_json = out_dir / "eval_result.json"
        spec_path = out_dir / "eval_spec.json"
        _write_json(
            spec_path,
            {
                "cand_id": "M000",
                "worktree": ".",
                "out_dir": str(out_dir),
                "eval_cmd": s["contract"]["eval_cmd"],
                "split_eval_cmds": s["contract"].get("split_eval_cmds") or {},
                "primary_metric": m_name,
                "primary_direction": m_dir,
                "metric_scale": m_scale,
            },
        )
        m0 = s["candidates"]["M000"]
        m0["stage"] = "evaluating"
        script = ctx.paths.method_dir / "scripts" / "run_eval.py"
        resources = s["cfg"]["eval_resources"] or None
        return Task(
            kind="script",
            name="eval_baseline",
            title="客观测量参考神经网络基线 M000 (Train/Valid/Test)",
            argv=["$GROVE_PYTHON", str(script), "--spec", str(spec_path), "--out", str(out_json)],
            workdir={"from": "HEAD"},
            resources=resources,
            timeout=s["cfg"]["eval_timeout"],
            meta={"cand": "M000"},
        )

    def _handle_eval_baseline(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        m0 = s["candidates"]["M000"]
        m0["eval_task"] = ev.task.id
        out = thaw_json_value(ev.output_json) or {}
        if isinstance(ev, TaskDone) and out.get("ok") and scoring.is_num(out.get("raw_metric")):
            m_name, _, m_scale = st.resolved_metric_info(s)
            _hydrate_eval_splits(m0, out, m_scale)
            b_val = float(m0["raw_metric"])
            m0["aux_metrics"] = {
                str(k): float(v) for k, v in (out.get("aux_metrics") or {}).items() if scoring.is_num(v)
            }
            m0["eval_seconds"] = float(out["eval_seconds"]) if scoring.is_num(out.get("eval_seconds")) else ev.duration
            m0["stage"] = "done"
            _refresh_all_baseline_deltas(s)
            base_metrics: dict[str, float | Mapping[str, Any]] = {m_name: b_val}
            if scoring.is_num(m0.get("nmse_db")):
                base_metrics["nmse_db"] = {"value": float(m0["nmse_db"]), "unit": "dB"}
            for sp in st.SPLIT_NAMES:
                sp_v = st.cand_split_raw(m0, sp)
                if sp_v is not None:
                    base_metrics[f"{sp}_{m_name}"] = sp_v
                sp_db = st.cand_split_db(m0, sp, m_scale)
                if sp_db is not None:
                    base_metrics[f"{sp}_nmse_db"] = {"value": sp_db, "unit": "dB"}
            set_baseline(ctx, "参考神经网络基线 M000", base_metrics, task_id=ev.task.id)
            t_db = st.cand_split_db(m0, "test", m_scale)
            t_txt = f", Test={charter.fmt_db(t_db)}" if t_db is not None else ""
            v_str = charter.fmt_db(m0.get("nmse_db"))
            ctx.headline(f"基线神经网络 M000: Valid={v_str}{t_txt}")
            return None

        if scoring.is_num(m0.get("raw_metric")):
            m0["stage"] = "done"
            return None
        err = out.get("error") or str(getattr(ev, "error", "baseline evaluation failed"))
        m0["stage"] = "failed"
        m0["error_hint"] = str(err)[:500]
        return [Attention(f"参考基线 M000 离线评测失败，请检查 eval_cmd：{err}")]

    def _handle_explore(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        cid = str((ev.task.meta or {}).get("cand") or "")
        cand = ctx.state["candidates"].get(cid)
        if not cand:
            return None
        cand["code_task"] = ev.task.id
        if isinstance(ev, TaskFailed):
            cand["stage"] = "failed"
            cand["error_hint"] = str(ev.error)[:500]
            return None
        cand["proposal_path"] = str(ev.task.dir / "proposal.json")
        cand["stage"] = "need_gate"
        return None

    def _build_gate_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        s = ctx.state
        cid = str(cand["id"])
        mode = str(cand.get("mode") or "genesis")
        cands = s["candidates"]

        ref_shingles: list[list[str]] = []
        if mode in ("genesis", "paradigm_leap"):
            for oid in s["cand_order"]:
                oc = cands.get(oid) or {}
                if oid not in ("M000", cid) and oc.get("ast_shingles"):
                    ref_shingles.append(list(oc["ast_shingles"]))
        else:
            p_c = cands.get(str(cand.get("parent") or "")) or {}
            if p_c.get("ast_shingles"):
                ref_shingles.append(list(p_c["ast_shingles"]))

        taboo_shingles = [
            list((cands.get(str(tb.get("cand_id") or "")) or {}).get("ast_shingles") or ())
            for tb in (s.get("taboo_approaches") or ())
            if (cands.get(str(tb.get("cand_id") or "")) or {}).get("ast_shingles")
        ]
        spec_path = ctx.paths.work_dir / "gates" / f"{cid}_spec.json"
        out_path = ctx.paths.work_dir / "gates" / f"{cid}_result.json"
        contract = s.get("contract") or {}
        _write_json(
            spec_path,
            {
                "cand_id": cid,
                "mode": mode,
                "editable_paths": contract.get("editable_paths") or s["cfg"]["editable_paths"],
                "fixed_paths": contract.get("fixed_paths") or s["cfg"]["fixed_paths"],
                "hidden_test_paths": contract.get("hidden_test_paths") or s["cfg"]["hidden_test_paths"],
                "max_whitebox_params": s["cfg"]["max_whitebox_params"],
                "min_leap_novelty": s["cfg"]["min_leap_novelty"],
                "reference_shingles": ref_shingles[-16:],
                "taboo_shingles": taboo_shingles[-10:],
            },
        )
        cand["stage"] = "gating"
        script = ctx.paths.method_dir / "scripts" / "cand_gate.py"
        return Task(
            kind="script",
            name="cand_gate",
            title=f"纯白盒纯度与结构跳出度门禁 · {cid}",
            argv=[
                "$GROVE_PYTHON",
                str(script),
                "--worktree",
                ".",
                "--proposal",
                str(cand.get("proposal_path") or ""),
                "--spec",
                str(spec_path),
                "--out",
                str(out_path),
            ],
            cwd=f"task:{cand['code_task']}",
            timeout="3m",
            meta={"cand": cid},
        )

    def _handle_cand_gate(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        cid = str((ev.task.meta or {}).get("cand") or "")
        cand = s["candidates"].get(cid)
        if not cand:
            return None
        cand["gate_task"] = ev.task.id
        out = thaw_json_value(ev.output_json) or {}
        if isinstance(ev, TaskFailed) or not out.get("ok"):
            errs = "\n".join(str(e) for e in (out.get("errors") or ())) or str(getattr(ev, "error", "gate failed"))
            cand["error_hint"] = errs[:800]
            if int(cand.get("repairs") or 0) < int(s["cfg"]["max_repair"]):
                cand["repairs"] = int(cand.get("repairs") or 0) + 1
                cand["stage"] = "coding"
                return [self._make_repair_explore_task(ctx, cand, errs)]
            cand["stage"] = "rejected"
            return None

        cand["is_pure_whitebox"] = bool(out.get("is_pure_whitebox", True))
        cand["n_white_params"] = int(out.get("n_white_params") or 0)
        cand["ast_nodes"] = int(out.get("ast_nodes") or 0)
        cand["ast_novelty"] = float(out["ast_novelty"]) if scoring.is_num(out.get("ast_novelty")) else 0.5
        cand["ast_shingles"] = [str(x) for x in (out.get("ast_shingles") or ())[:220]]
        prof = out.get("operator_profile") if isinstance(out.get("operator_profile"), Mapping) else {}
        cand["operator_profile"] = {
            ax: (float(prof[ax]) if scoring.is_num(prof.get(ax)) else 0.0) for ax in st.OPERATOR_AXES
        }
        cand["change_tag"] = st.clean_tag(out.get("change_tag") or cand.get("change_tag"), fallback=cid)
        cand["title"] = cand["change_tag"]
        cand["paradigm_family"] = str(out.get("paradigm_family") or cand.get("paradigm_family") or "whitebox")[:36]
        cand["equation_summary"] = str(out.get("equation_summary") or "")[:400]
        cand["physical_constants"] = list(out.get("physical_constants") or ())[:32]
        cand["checklist"] = dict(out.get("checklist") or {})
        cand["checklist_passed"] = int(out.get("checklist_passed") or 5)
        cand["warnings"] = [str(w) for w in (out.get("warnings") or ())[:12]]
        cand["error_hint"] = ""
        cand["stage"] = "ready_eval"
        return None

    def _make_repair_explore_task(self, ctx: ContextProtocol, cand: Mapping[str, Any], err_txt: str) -> Task:
        cid = str(cand["id"])
        p_task = str(cand["code_task"])
        return Task(
            kind="agent",
            name="explore",
            role="explorer",
            title=f"纯白盒门禁返修 · {cid} (第{cand['repairs']}次)",
            brief=briefs.explorer_brief(ctx, cand, gate_error=err_txt),
            deliverables=[
                "proposal.json",
                {"path": "derivation.md", "kind": "markdown", "label": "白盒数学推导"},
            ],
            workdir={"from": f"task:{p_task}", "parents": [p_task]},
            meta={"cand": cid, "direction": cand.get("direction_id"), "mode": cand.get("mode")},
        )

    def _build_eval_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        s = ctx.state
        cid = str(cand["id"])
        m_name, m_dir, m_scale = st.resolved_metric_info(s)
        out_dir = ctx.paths.work_dir / "evals" / cid
        out_json = out_dir / "eval_result.json"
        spec_path = out_dir / "eval_spec.json"
        _write_json(
            spec_path,
            {
                "cand_id": cid,
                "worktree": ".",
                "out_dir": str(out_dir),
                "eval_cmd": s["contract"]["eval_cmd"],
                "split_eval_cmds": s["contract"].get("split_eval_cmds") or {},
                "primary_metric": m_name,
                "primary_direction": m_dir,
                "metric_scale": m_scale,
            },
        )
        cand["stage"] = "evaluating"
        script = ctx.paths.method_dir / "scripts" / "run_eval.py"
        resources = s["cfg"]["eval_resources"] or None
        return Task(
            kind="script",
            name="evaluate",
            title=f"客观三集评测 (Train/Valid/Test) · {cid} ({cand.get('change_tag')})",
            argv=["$GROVE_PYTHON", str(script), "--spec", str(spec_path), "--out", str(out_json)],
            cwd=f"task:{cand['code_task']}",
            resources=resources,
            timeout=s["cfg"]["eval_timeout"],
            meta={"cand": cid},
        )

    def _handle_evaluate(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        cid = str((ev.task.meta or {}).get("cand") or "")
        cand = s["candidates"].get(cid)
        if not cand:
            return None
        cand["eval_task"] = ev.task.id
        out = thaw_json_value(ev.output_json) or {}
        if isinstance(ev, TaskFailed) or not out.get("ok") or not scoring.is_num(out.get("raw_metric")):
            err = out.get("error") or out.get("stdout_tail") or str(getattr(ev, "error", "evaluation failed"))
            cand["error_hint"] = str(err)[:800]
            if int(cand.get("repairs") or 0) < int(s["cfg"]["max_repair"]):
                cand["repairs"] = int(cand.get("repairs") or 0) + 1
                cand["stage"] = "coding"
                return [self._make_repair_explore_task(ctx, cand, f"Evaluation runtime error:\n{err}")]
            cand["stage"] = "failed"
            return None

        self._record_successful_eval(ctx, cand, out, ev.duration)
        return None

    def _record_successful_eval(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        out: Mapping[str, Any],
        duration: float,
    ) -> None:
        s = ctx.state
        prev_global_best = st.best_whitebox_cand(s, by_split="valid")
        m_name, m_dir, m_scale = st.resolved_metric_info(s)
        _hydrate_eval_splits(cand, out, m_scale)
        raw_v = float(cand["raw_metric"])
        s["seq"]["eval"] = int(s["seq"]["eval"]) + 1
        cand["eval_seq"] = int(s["seq"]["eval"])
        cand["aux_metrics"] = {str(k): float(v) for k, v in (out.get("aux_metrics") or {}).items() if scoring.is_num(v)}
        cand["eval_seconds"] = float(out["eval_seconds"]) if scoring.is_num(out.get("eval_seconds")) else duration
        cand["stage"] = "done"

        m0 = st.baseline_cand(s) or {}
        _refresh_cand_vs_m000(cand, m0, m_dir=m_dir, m_scale=m_scale)

        p_c = s["candidates"].get(str(cand.get("parent") or "")) or {}
        if scoring.is_num(p_c.get("raw_metric")):
            cand["parent_delta_db"] = scoring.gain_db(raw_v, float(p_c["raw_metric"]), direction=m_dir, scale=m_scale)

        self._update_stagnation_and_elites(s, cand, prev_global_best, m_dir=m_dir, m_scale=m_scale)
        _append_bulletin(ctx, cand)
        collect_records(
            ctx,
            CollectRecord(
                key=str(cand["id"]),
                source_task_id=str(cand["code_task"]),
                eval_task_ids=[str(cand["eval_task"])],
                parent_key=str(cand["parent"]) if cand.get("parent") and cand.get("parent") != "M000" else None,
                tags=[str(cand.get("direction_id")), str(cand.get("mode")), str(cand.get("paradigm_family"))],
                fields={
                    m_name: raw_v,
                    "train_metric": cand.get("train_metric"),
                    "valid_metric": cand.get("valid_metric"),
                    "test_metric": cand.get("test_metric"),
                    "nmse_db": cand.get("nmse_db"),
                    "gain_db_vs_m000": cand.get("gain_db_vs_m000"),
                    "test_gain_db_vs_m000": cand.get("test_gain_db_vs_m000"),
                    "gen_gap_db": cand.get("gen_gap_db"),
                    "n_white_params": cand.get("n_white_params"),
                    "ast_novelty": cand.get("ast_novelty"),
                },
            ),
        )
        best = st.best_whitebox_cand(s, by_split="valid")
        if best and best["id"] == cand["id"]:
            t_db = st.cand_split_db(cand, "test", m_scale)
            t_gain = cand.get("test_gain_db_vs_m000")
            t_txt = f", Test={charter.fmt_db(t_db)}" if t_db is not None else ""
            g_val = t_gain if scoring.is_num(t_gain) else cand.get("gain_db_vs_m000")
            g_txt = f" (超越 M000 {float(g_val):+.2f} dB)" if scoring.is_num(g_val) else ""
            ctx.headline(
                f"新纯白盒冠军 {cand['id']} [{cand.get('change_tag')}]: "
                f"Valid={charter.fmt_db(cand.get('nmse_db'))}{t_txt}{g_txt}"
            )
        self._check_goal_convergence(s)

    def _update_stagnation_and_elites(
        self,
        s: dict[str, Any],
        cand: dict[str, Any],
        prev_global_best: Mapping[str, Any] | None,
        *,
        m_dir: str,
        m_scale: str,
    ) -> None:
        raw_v = float(cand["raw_metric"])
        min_step = float(s["cfg"]["min_significant_gain_db"])
        did = str(cand.get("direction_id") or "")
        d_obj = s["directions"].get(did)

        global_jump = prev_global_best is None or scoring.is_better(
            raw_v, prev_global_best.get("raw_metric"), direction=m_dir
        )
        s["global_stagnant_evals"] = 0 if global_jump else int(s.get("global_stagnant_evals") or 0) + 1

        if d_obj is not None:
            prev_dir_best = d_obj.get("best_metric")
            step_db = (
                scoring.gain_db(raw_v, float(prev_dir_best), direction=m_dir, scale=m_scale)
                if scoring.is_num(prev_dir_best)
                else None
            )
            if prev_dir_best is None or scoring.is_better(raw_v, prev_dir_best, direction=m_dir):
                d_obj["best_cand_id"] = str(cand["id"])
                d_obj["best_metric"] = raw_v
                d_obj["best_db"] = cand.get("nmse_db")
                d_obj["best_gain_db"] = cand.get("gain_db_vs_m000")
                d_obj["best_test_metric"] = st.cand_split_raw(cand, "test")
                d_obj["best_test_db"] = st.cand_split_db(cand, "test", m_scale)
                d_obj["best_test_gain_db"] = cand.get("test_gain_db_vs_m000")
            if prev_dir_best is None or (step_db is not None and step_db >= min_step):
                d_obj["stagnant_streak"] = 0
                cand["is_breakthrough"] = True
            else:
                d_obj["stagnant_streak"] = int(d_obj.get("stagnant_streak") or 0) + 1
                if cand.get("mode") == "deepen" and cand.get("parent") in s["candidates"]:
                    p_node = s["candidates"][str(cand["parent"])]
                    p_step = cand.get("parent_delta_db")
                    if p_step is None or float(p_step) < min_step:
                        p_node["basin_exhausted"] = True

            if int(d_obj.get("stagnant_streak") or 0) >= int(s["cfg"]["stagnation_patience"]):
                s["taboo_approaches"].append(
                    {
                        "direction_id": did,
                        "cand_id": d_obj.get("best_cand_id") or cand["id"],
                        "family": cand.get("paradigm_family"),
                        "ceiling_metric": d_obj.get("best_metric"),
                        "ceiling_db": d_obj.get("best_db"),
                        "reason": f"连续 {d_obj['stagnant_streak']} 轮在方向 {did} 未能取得 >= {min_step} dB 突破",
                    }
                )
        st.update_map_elites(s, cand)

    def _check_goal_convergence(self, s: dict[str, Any]) -> None:
        tgt = float(s["cfg"]["target_metric"] or 0.0)
        if tgt == 0.0:
            return
        best = st.best_whitebox_cand(s, by_split="valid")
        if not best:
            return
        _, m_dir, _ = st.resolved_metric_info(s)
        hit_target = (float(best["raw_metric"]) <= tgt) if m_dir == "min" else (float(best["raw_metric"]) >= tgt)
        if not hit_target:
            return
        if s["cfg"]["require_beat_baseline"]:
            m0 = st.baseline_cand(s) or {}
            if scoring.is_num(m0.get("raw_metric")) and not scoring.is_better(
                best["raw_metric"], m0["raw_metric"], direction=m_dir
            ):
                return
        s["closing"] = True

    def _handle_critic(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        s["last_critic_eval_seq"] = int(s["seq"]["eval"])
        if isinstance(ev, TaskFailed):
            return None
        rev_md = ev.task.dir / "strategic_review.md"
        if rev_md.is_file():
            (ctx.paths.work_dir / "commons" / "strategic_review.md").write_text(
                rev_md.read_text(encoding="utf-8", errors="ignore"),
                encoding="utf-8",
            )
        dec = ev.json("review_decision.json", default={})
        if not isinstance(dec, Mapping):
            dec = {}

        retired_ids: list[str] = []
        for item in dec.get("retire_directions") or ():
            if not isinstance(item, Mapping):
                continue
            did = str(item.get("direction_id") or "").strip()
            d_obj = s["directions"].get(did)
            if d_obj and d_obj.get("status") == "active":
                d_obj["status"] = "retired"
                d_obj["retire_reason"] = str(item.get("reason") or "已达该框架局部最优上限")[:180]
                retired_ids.append(did)
                s["taboo_approaches"].append(
                    {
                        "direction_id": did,
                        "cand_id": d_obj.get("best_cand_id"),
                        "family": d_obj.get("family"),
                        "ceiling_metric": d_obj.get("best_metric"),
                        "ceiling_db": d_obj.get("best_db"),
                        "reason": d_obj["retire_reason"],
                    }
                )

        spawned_ids: list[str] = []
        for nd in dec.get("new_directions") or ():
            if isinstance(nd, Mapping) and nd.get("title"):
                created = st.register_direction(
                    s,
                    title=str(nd["title"]),
                    short=str(nd.get("short") or nd["title"]),
                    family=str(nd.get("family") or "excavated_whitebox"),
                    epistemology=str(nd.get("epistemology") or ""),
                    hypothesis=str(nd.get("hypothesis") or ""),
                    inspired_refs=list(nd.get("inspired_refs") or ()),
                )
                spawned_ids.append(str(created["id"]))

        spawned_ids.extend(str(extra["id"]) for extra in islands.ensure_direction_quota(s))

        s["seq"]["critic"] = int(s["seq"]["critic"]) + 1
        s["critic_runs"].append(
            {
                "id": f"R{s['seq']['critic']:02d}",
                "task_id": ev.task.id,
                "eval_seq": int(s["seq"]["eval"]),
                "retired": retired_ids,
                "spawned": spawned_ids,
                "diagnosis": str(dec.get("bottleneck_diagnosis") or "")[:240],
            }
        )
        return None

    def _handle_digest(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        digest_path = ctx.paths.work_dir / "reports" / "final_digest.json"
        return [
            Task(
                kind="agent",
                name="reporter",
                role="reporter",
                title="生成最终 Test 验收纯白盒可解释算法总报告",
                brief=briefs.reporter_brief(ctx, digest_path, is_final=True),
                deliverables=[
                    {"path": "milestone.md", "kind": "markdown", "label": "纯白盒三集验收总报告 (Test为准)"},
                    "digest.json",
                ],
            )
        ]

    def _handle_reporter(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        best = st.authoritative_champion_cand(s)
        m_name, _, m_scale = st.resolved_metric_info(s)
        if best:
            t_raw = st.cand_split_raw(best, "test")
            t_db = st.cand_split_db(best, "test", m_scale)
            v_db = charter.fmt_db(best.get("nmse_db"))
            tr_db = charter.fmt_db(st.cand_split_db(best, "train", m_scale))
            if t_raw is not None:
                t_gain = best.get("test_gain_db_vs_m000")
                g_str = f"，Test 超越神经网络 {float(t_gain):+.2f} dB" if scoring.is_num(t_gain) else ""
                verdict_part = (
                    f"最终 Test {m_name}={charter.fmt_num(t_raw)} ({charter.fmt_db(t_db)}){g_str} "
                    f"[Valid={v_db}, Train={tr_db}]"
                )
            else:
                g_val = best.get("gain_db_vs_m000")
                g_str = f"，超越神经网络 {float(g_val):+.2f} dB" if scoring.is_num(g_val) else ""
                verdict_part = f"Valid {m_name}={charter.fmt_num(best['raw_metric'])} ({v_db}){g_str}"
            summary = (
                f"XAI 纯白盒发现完成（最终以 Test 为准）：冠军方案 {best['id']} ({best.get('change_tag')}) "
                f"{verdict_part}，仅含 {best.get('n_white_params', 0)} 个显式物理常数。"
            )
            return [Finish("completed", summary=summary, task_id=str(best["code_task"]))]
        return [Finish("completed", summary="XAI 搜索结束（无通过门禁的纯白盒候选）。")]

    def _pump(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        if s.get("phase") != "search":
            return []

        actions: list[Action] = []
        # 0. Launch objective M000 baseline evaluation if not yet evaluated or running
        m0 = s["candidates"]["M000"]
        b_active = ctx.tasks.list(name="eval_baseline", status=("ready", "running"))
        if not b_active and not scoring.is_num(m0.get("raw_metric")) and m0.get("stage") != "failed":
            actions.append(self._make_baseline_eval_task(ctx))

        # 1. Immediately schedule gate checks for completed explorer tasks
        for cid in s["cand_order"]:
            cand = s["candidates"].get(cid)
            if cand and cand.get("stage") == "need_gate":
                actions.append(self._build_gate_task(ctx, cand))

        # 2. Immediately schedule parallel evaluations up to eval_slots (0 = unlimited!)
        actions.extend(self._schedule_evaluations(ctx))

        # 3. Check budget / closing state
        max_c = int(s["cfg"]["max_candidates"])
        proposed_n = int(s["seq"]["cand"])
        budget_exhausted = max_c > 0 and proposed_n >= max_c
        if s.get("closing") or budget_exhausted:
            return actions + self._pump_closing(ctx, actions_scheduled=bool(actions))

        # 4. Trigger Critic reflection & new-direction excavation when needed
        critic_busy = bool(ctx.tasks.list(name="critic", status=("ready", "running")))
        need_c, c_reason = islands.needs_critic_intervention(s)
        if need_c and not critic_busy:
            actions.append(
                Task(
                    kind="agent",
                    name="critic",
                    role="critic",
                    title="全局瓶颈审视、淘汰局部最优与新白盒方向挖掘",
                    brief=briefs.critic_brief(ctx, c_reason),
                    deliverables=[
                        "review_decision.json",
                        {"path": "strategic_review.md", "kind": "markdown", "label": "瓶颈审视与新方向蓝图"},
                    ],
                )
            )

        # 5. Fill all parallel explorer slots across active directions
        actions.extend(self._schedule_explorers(ctx))
        return actions

    def _schedule_evaluations(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        cap = int(s["cfg"]["eval_slots"])
        running_n = len(ctx.tasks.list(name="evaluate", status=("ready", "running")))
        out: list[Action] = []
        for cid in s["cand_order"]:
            if cap > 0 and (running_n + len(out)) >= cap:
                break
            cand = s["candidates"].get(cid)
            if cand and cand.get("stage") == "ready_eval":
                out.append(self._build_eval_task(ctx, cand))
        return out

    def _schedule_explorers(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        max_conc = int(s["cfg"]["max_concurrent_explorers"])
        max_cands = int(s["cfg"]["max_candidates"])
        active_exp = len(ctx.tasks.list(name="explore", status=("ready", "running")))
        out: list[Action] = []
        while active_exp + len(out) < max_conc:
            if max_cands > 0 and int(s["seq"]["cand"]) >= max_cands:
                break
            plan = islands.plan_next_exploration(s, ctx.rng)
            if plan is None:
                break
            out.append(self._mint_explorer_task(ctx, plan))
        return out

    def _mint_explorer_task(self, ctx: ContextProtocol, plan: Mapping[str, Any]) -> Task:
        s = ctx.state
        s["seq"]["cand"] = int(s["seq"]["cand"]) + 1
        cid = f"C{s['seq']['cand']:03d}"
        did = str(plan["direction_id"])
        mode = str(plan["mode"])
        git_p = str(plan["git_parent"])
        log_p = str(plan["logical_parent"])

        if mode == "deepen" and log_p in s["candidates"]:
            p_node = s["candidates"][log_p]
            p_node["deepen_children"] = int(p_node.get("deepen_children") or 0) + 1
        if mode == "paradigm_leap" and did in s["directions"]:
            d_obj = s["directions"][did]
            d_obj["leap_count"] = int(d_obj.get("leap_count") or 0) + 1

        cand: dict[str, Any] = {
            "id": cid,
            "seq": int(s["seq"]["cand"]),
            "eval_seq": None,
            "direction_id": did,
            "mode": mode,
            "parent": log_p,
            "git_parent": git_p,
            "inspired_by": list(plan.get("inspired_by") or ()),
            "avoid_ids": list(plan.get("avoid_ids") or ()),
            "rationale": str(plan.get("rationale") or ""),
            "stage": "coding",
            "title": f"{st.MODE_LABELS.get(mode, mode)} · {did}",
            "change_tag": f"{did} {mode}",
            "paradigm_family": str((s["directions"].get(did) or {}).get("family") or "whitebox"),
            "equation_summary": "",
            "physical_constants": [],
            "is_pure_whitebox": True,
            "n_white_params": 0,
            "ast_nodes": 0,
            "ast_novelty": None,
            "ast_shingles": [],
            "operator_profile": dict.fromkeys(st.OPERATOR_AXES, 0.0),
            "splits": st.empty_splits(),
            "train_metric": None,
            "valid_metric": None,
            "test_metric": None,
            "raw_metric": None,
            "nmse_db": None,
            "gain_db_vs_m000": None,
            "test_gain_db_vs_m000": None,
            "gen_gap_db": None,
            "parent_delta_db": None,
            "aux_metrics": {},
            "eval_seconds": None,
            "deepen_children": 0,
            "basin_exhausted": False,
            "is_breakthrough": False,
            "code_task": None,
            "gate_task": None,
            "eval_task": None,
            "repairs": 0,
            "error_hint": "",
        }
        s["candidates"][cid] = cand
        s["cand_order"].append(cid)

        if git_p != "M000" and git_p in s["candidates"] and s["candidates"][git_p].get("code_task"):
            p_task = str(s["candidates"][git_p]["code_task"])
            wdir: dict[str, Any] = {"from": f"task:{p_task}", "parents": [p_task]}
        else:
            wdir = {"from": "HEAD"}

        d_short = str((s["directions"].get(did) or {}).get("short") or did)
        return Task(
            kind="agent",
            name="explore",
            role="explorer",
            title=f"{cid} · [{d_short}] {st.MODE_LABELS.get(mode, mode)}",
            brief=briefs.explorer_brief(ctx, cand),
            deliverables=[
                "proposal.json",
                {"path": "derivation.md", "kind": "markdown", "label": "白盒数学推导"},
            ],
            workdir=wdir,
            meta={"cand": cid, "direction": did, "mode": mode},
        )

    def _pump_closing(self, ctx: ContextProtocol, *, actions_scheduled: bool) -> list[Action]:
        s = ctx.state
        s["closing"] = True
        if actions_scheduled:
            return []
        inflight_names = ("explore", "cand_gate", "evaluate", "eval_baseline", "critic", "milestone_digest", "reporter")
        for tname in inflight_names:
            if ctx.tasks.list(name=tname, status=("ready", "running")):
                return []
        state_snap = ctx.paths.work_dir / "reports" / "state_snapshot.json"
        digest_out = ctx.paths.work_dir / "reports" / "final_digest.json"
        _write_json(state_snap, dict(s))
        script = ctx.paths.method_dir / "scripts" / "milestone_digest.py"
        return [
            Task(
                kind="script",
                name="milestone_digest",
                title="汇总纯白盒最优方程与对比统计账本",
                argv=["$GROVE_PYTHON", str(script), "--state-json", str(state_snap), "--out", str(digest_out)],
                timeout="2m",
            )
        ]
