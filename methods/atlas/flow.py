"""Pure synchronous event-driven state machine for Atlas (Stages A–E, single/dual objective)."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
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

from . import collect, lineage, meta, notes, panels, plateau, scoring, selection
from .state import (
    attempt_budget,
    candidate_budget,
    effective_lineages,
    effective_max_inflight,
    effective_rounds,
    effective_seeds,
    effective_thresholds,
    new_state,
    next_task_seq,
    record_degradation,
)

_SCRIPTS_DIR_NAME = "scripts"


def _script_path(ctx: ContextProtocol, name: str) -> str:
    return str(Path(ctx.paths.method_dir) / _SCRIPTS_DIR_NAME / name)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _read_first_line(path: Path) -> str:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            clean = line.strip().lstrip("#").strip()
            if clean:
                return clean[:60]
    except (OSError, UnicodeDecodeError):
        pass
    return ""


def _artifacts_dir(ctx: ContextProtocol) -> Path:
    d = Path(ctx.paths.run_dir) / "atlas"
    d.mkdir(parents=True, exist_ok=True)
    return d


class AtlasMethod(Method):
    """Atlas: Architecture × Data-View cross-exploration method (Spec v3.2)."""

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        if isinstance(event, Started):
            return self._on_started(ctx)
        if isinstance(event, Note):
            ctx.log(f"atlas note received: {event.text[:120]}")
            return []
        if isinstance(event, Resumed):
            return self._resume(ctx)
        if isinstance(event, TaskDone):
            actions = self._on_task_done(ctx, event)
            panels.publish_all(ctx)
            return actions
        if isinstance(event, TaskFailed):
            actions = self._on_task_failed(ctx, event)
            panels.publish_all(ctx)
            return actions
        return []

    def _on_started(self, ctx: ContextProtocol) -> list[Action]:
        ctx.state.clear()
        ctx.state.update(new_state(ctx.inputs))
        mode_zh = "双目标(精度+时延)" if ctx.state["dual_objective"] else "单目标(纯主指标)"
        ctx.headline(f"Atlas 启动：{mode_zh}，进入阶段 A 工程适配")
        panels.publish_all(ctx)
        return [self._make_survey_task(ctx)]

    def _resume(self, ctx: ContextProtocol) -> list[Action]:
        phase = ctx.state.get("phase")
        if phase == "A":
            ctx.state["survey_attempts"] = 0
            return [self._make_contract_check_task(ctx)]
        if phase == "D":
            return self._schedule_search_slots(ctx)
        return []

    # ------------------------------------------------------------------
    # Task builders
    # ------------------------------------------------------------------

    def _make_survey_task(self, ctx: ContextProtocol, feedback: str | None = None) -> Task:
        seq = next_task_seq(ctx.state)
        brief = (
            "任务：在项目根目录编写 `atlas_harness/adapter.py` 与交付 `contract.json`"
            f"（主指标 `{ctx.inputs.get('primary_metric')}`，方向 `{ctx.inputs.get('primary_direction')}`）。\n"
            "要求：实现 `pool_size` / `group_ids` / `make_loader` / `build_model` / `loss_fn` / `evaluate` / "
            "`optim_config` / `example_input` / `train_steps`；确保原始测试集与训练池零交集。"
        )
        if feedback:
            brief += f"\n\n上次 contract_check 失败：\n```text\n{feedback[:800]}\n```"
        return Task(
            kind="agent",
            name=f"survey-{seq}",
            role="surveyor",
            title="阶段 A：工程适配与契约声明",
            brief=brief,
            deliverables=[
                {"path": "contract.json", "kind": "json"},
            ],
            meta={"stage": "A", "step": "survey"},
        )

    def _make_contract_check_task(self, ctx: ContextProtocol) -> Task:
        seq = next_task_seq(ctx.state)
        out_path = _artifacts_dir(ctx) / "contract_report.json"
        th = effective_thresholds(ctx.inputs)
        enable_lat = "1" if ctx.state.get("dual_objective") else "0"
        return Task(
            kind="script",
            name=f"contract_check-{seq}",
            title="阶段 A：适配层 A1–A10 校验",
            argv=[
                sys.executable,
                _script_path(ctx, "contract_check.py"),
                "--project-dir",
                str(ctx.paths.project_dir),
                "--out",
                str(out_path),
                "--primary-metric",
                str(ctx.inputs.get("primary_metric") or "val_loss"),
                "--enable-latency",
                enable_lat,
                "--latency-cmd",
                json.dumps(list(ctx.inputs.get("latency_cmd") or ())),
                "--parity-max",
                str(th["parity_rel_diff_max"]),
                "--repro-max",
                str(th["repro_rel_diff_max"]),
            ],
            meta={"stage": "A", "step": "contract_check", "out_path": str(out_path)},
        )

    def _make_data_survey_task(self, ctx: ContextProtocol, feedback: str | None = None) -> Task:
        seq = next_task_seq(ctx.state)
        brief = (
            "任务：勘察训练池数据，提出 4–12 条领域无关的候选切分轴，交付 `axes.json` 与 `compute_axes.py`。\n"
            "要求：覆盖 meta/input_stat/difficulty/cluster 中至少 3 类；严禁使用样本序号或原始测试集。"
        )
        if feedback:
            brief += f"\n\n上次视图构建不足/报错：\n```text\n{feedback[:800]}\n```"
        return Task(
            kind="agent",
            name=f"data_survey-{seq}",
            role="data_analyst",
            title="阶段 B：数据勘察与候选轴定义",
            brief=brief,
            deliverables=[
                {"path": "axes.json", "kind": "json"},
                {"path": "compute_axes.py", "kind": "code"},
            ],
            meta={"stage": "B", "step": "data_survey"},
        )

    def _make_axes_compute_task(self, ctx: ContextProtocol, axes_json: Path, compute_py: Path) -> Task:
        seq = next_task_seq(ctx.state)
        out_path = _artifacts_dir(ctx) / "axes_table.json"
        return Task(
            kind="script",
            name=f"axes_compute-{seq}",
            title="阶段 B：计算候选轴属性表",
            argv=[
                sys.executable,
                _script_path(ctx, "axes_compute.py"),
                "--project-dir",
                str(ctx.paths.project_dir),
                "--axes-json",
                str(axes_json),
                "--compute-py",
                str(compute_py),
                "--out",
                str(out_path),
            ],
            meta={"stage": "B", "step": "axes_compute", "out_path": str(out_path)},
        )

    def _make_views_build_task(self, ctx: ContextProtocol, *, fallback: str = "none", axes_table: str = "") -> Task:
        seq = next_task_seq(ctx.state)
        out_dir = _artifacts_dir(ctx)
        return Task(
            kind="script",
            name=f"views_build-{seq}",
            title=f"阶段 B：构造数据视图 ({fallback})",
            argv=[
                sys.executable,
                _script_path(ctx, "views_build.py"),
                "--project-dir",
                str(ctx.paths.project_dir),
                "--axes-table",
                axes_table,
                "--out-dir",
                str(out_dir),
                "--primary-metric",
                str(ctx.inputs.get("primary_metric") or "val_loss"),
                "--primary-direction",
                str(ctx.inputs.get("primary_direction") or "min"),
                "--view-min-train",
                str(int(ctx.inputs.get("view_min_train", 0))),
                "--views-cap",
                str(int(ctx.inputs.get("views_cap", 0))),
                "--probe-candidates",
                str(int(ctx.inputs.get("probe_candidates", 12))),
                "--fallback",
                fallback,
            ],
            meta={"stage": "B", "step": "views_build", "fallback": fallback, "out_dir": str(out_dir)},
        )

    def _make_calib_task(self, ctx: ContextProtocol) -> Task:
        seq = next_task_seq(ctx.state)
        out_dir = _artifacts_dir(ctx)
        manifest_path = out_dir / "views" / "manifest.json"
        th = effective_thresholds(ctx.inputs)
        return Task(
            kind="script",
            name=f"calib-{seq}",
            title="阶段 C：保真度标定与冗余剪枝",
            argv=[
                sys.executable,
                _script_path(ctx, "calib.py"),
                "--project-dir",
                str(ctx.paths.project_dir),
                "--manifest",
                str(manifest_path),
                "--out-dir",
                str(out_dir),
                "--primary-metric",
                str(ctx.inputs.get("primary_metric") or "val_loss"),
                "--primary-direction",
                str(ctx.inputs.get("primary_direction") or "min"),
                "--max-steps",
                str(int(ctx.inputs.get("max_steps", 0))),
                "--gpu-hours-budget",
                str(float(ctx.inputs.get("gpu_hours_budget", 0.0))),
                "--lineages",
                str(effective_lineages(ctx.state, ctx.inputs)),
                "--rounds",
                str(effective_rounds(ctx.state, ctx.inputs)),
                "--seeds",
                str(effective_seeds(ctx.state, ctx.inputs)),
                "--tau-min",
                str(th["lowfi_tau_min"]),
                "--prune-tau-offset",
                str(th["prune_tau_offset"]),
            ],
            meta={"stage": "C", "step": "calib", "out_dir": str(out_dir)},
        )

    def _make_plan_lineages_task(self, ctx: ContextProtocol, feedback: str | None = None) -> Task:
        seq = next_task_seq(ctx.state)
        m = effective_lineages(ctx.state, ctx.inputs)
        dual = bool(ctx.state.get("dual_objective"))
        allowed = (
            "accuracy|latency|radical（三类各至少 1 条）"
            if dual
            else "accuracy|radical（纯主指标正交结构方向，禁止 latency）"
        )
        brief = (
            f"任务：基于视图证据与探针标定结果，提出 {m} 条正交结构研究方向，交付 `directions.json`。\n"
            f"方向类型要求：{allowed}。\n"
            "每条需包含 `id`、`type`、`hypothesis`、`evidence`、`change_categories`。"
        )
        if feedback:
            brief += f"\n\n上次立项校验失败：\n```text\n{feedback[:800]}\n```"
        return Task(
            kind="agent",
            name=f"plan_lineages-{seq}",
            role="planner",
            title="阶段 D：立项 M 条正交方向",
            brief=brief,
            deliverables=[{"path": "directions.json", "kind": "json"}],
            meta={"stage": "D", "step": "plan_lineages"},
        )

    def _make_propose_task(self, ctx: ContextProtocol, cand: dict[str, Any], lane_obj: Mapping[str, Any]) -> Task:
        seq = next_task_seq(ctx.state)
        brief = selection.propose_brief(ctx.state, ctx.inputs, cand, lane_obj, error=cand.get("last_error"))
        return Task(
            kind="agent",
            name=f"propose-{cand['id']}-{seq}",
            role="architect",
            title=f"候选 {cand['id']}：结构改动实现",
            brief=brief,
            deliverables=[
                {"path": "plan.md", "kind": "doc"},
                {"path": "hypothesis.json", "kind": "json"},
            ],
            meta={"stage": "D", "step": "propose", "cand": cand["id"]},
        )

    def _make_cand_check_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        seq = next_task_seq(ctx.state)
        out_dir = _artifacts_dir(ctx)
        out_path = out_dir / "cands" / cand["id"] / "check.json"
        lock_path = out_dir / "harness.lock.json"
        manifest_path = out_dir / "views" / "manifest.json"
        fidelity_path = out_dir / "fidelity.json"
        seen = list((ctx.state.get("graph_hashes") or {}).keys())
        return Task(
            kind="script",
            name=f"cand_check-{cand['id']}-{seq}",
            title=f"候选 {cand['id']}：合规与时延门校验",
            argv=[
                sys.executable,
                _script_path(ctx, "cand_check.py"),
                "--project-dir",
                str(ctx.paths.project_dir),
                "--lock",
                str(lock_path),
                "--manifest",
                str(manifest_path),
                "--fidelity",
                str(fidelity_path),
                "--modified-files",
                json.dumps(list(cand.get("modified_files") or ())),
                "--allowed-paths",
                json.dumps(list(ctx.inputs.get("model_paths") or ["model.py"])),
                "--seen-hashes",
                json.dumps(seen),
                "--enable-latency",
                "1" if ctx.state.get("dual_objective") else "0",
                "--latency-cmd",
                json.dumps(list(ctx.inputs.get("latency_cmd") or ())),
                "--base-latency",
                str(float(ctx.state.get("baseline_latency") or 0.0)),
                "--parent-latency",
                str(float(cand.get("parent_latency") or 0.0)),
                "--direction-type",
                str(cand.get("direction_type") or "accuracy"),
                "--latency-cap-ratio",
                str(float(ctx.inputs.get("latency_cap_ratio", 3.0))),
                "--latency-step-ratio",
                str(float(ctx.inputs.get("latency_step_ratio", 0.9))),
                "--out",
                str(out_path),
            ],
            meta={"stage": "D", "step": "cand_check", "cand": cand["id"], "out_path": str(out_path)},
        )

    def _make_eval_task(
        self, ctx: ContextProtocol, cand: dict[str, Any], view_id: str, seed: int, phase_tag: str
    ) -> Task:
        seq = next_task_seq(ctx.state)
        b_steps = int(ctx.state.get("budget_steps", 20))
        key = f"eval:{cand['id']}@{view_id}@s{seed}@b{b_steps}"
        art_dir = _artifacts_dir(ctx)
        eval_dir = art_dir / "evals" / f"{cand['id']}_{view_id}_s{seed}_b{b_steps}"
        manifest_path = art_dir / "views" / "manifest.json"
        lock_path = art_dir / "harness.lock.json"
        fidelity_path = art_dir / "fidelity.json"
        return Task(
            kind="script",
            name=f"{phase_tag}-{cand['id']}-{view_id}-s{seed}-{seq}",
            title=f"候选 {cand['id']} 评估 ({view_id}, s{seed})",
            argv=[
                sys.executable,
                _script_path(ctx, "run_view.py"),
                "--project-dir",
                str(ctx.paths.project_dir),
                "--manifest",
                str(manifest_path),
                "--lock",
                str(lock_path),
                "--fidelity",
                str(fidelity_path),
                "--key",
                key,
                "--view-id",
                view_id,
                "--seed",
                str(seed),
                "--steps",
                str(b_steps),
                "--primary-metric",
                str(ctx.inputs.get("primary_metric") or "val_loss"),
                "--out-dir",
                str(eval_dir),
            ],
            meta={
                "stage": "D",
                "step": phase_tag,
                "cand": cand["id"],
                "view_id": view_id,
                "seed": seed,
                "eval_key": key,
                "out_dir": str(eval_dir),
            },
        )

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def _on_task_done(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        step = str(event.task.meta.get("step") or "")
        handlers = {
            "survey": self._done_survey,
            "contract_check": self._done_contract_check,
            "data_survey": self._done_data_survey,
            "axes_compute": self._done_axes_compute,
            "views_build": self._done_views_build,
            "calib": self._done_calib,
            "plan_lineages": self._done_plan_lineages,
            "propose": self._done_propose,
            "cand_check": self._done_cand_check,
            "xeval_screen": self._done_eval,
            "xeval_full": self._done_eval,
            "notes": self._done_notes,
            "meta": self._done_meta,
            "select": self._done_select,
            "full_train": self._done_full_train,
            "final_report": self._done_final_report,
        }
        fn = handlers.get(step)
        return fn(ctx, event) if fn is not None else []

    def _on_task_failed(self, ctx: ContextProtocol, event: TaskFailed) -> list[Action]:
        step = str(event.task.meta.get("step") or "")
        meta_info = event.task.meta
        err_txt = str(event.error)

        def _fail_notes() -> list[Action]:
            notes.skip(ctx.state)
            return self._schedule_search_slots(ctx)

        def _fail_meta() -> list[Action]:
            meta.skip(ctx.state, stalled_lane=ctx.state.get("stalled_lane"))
            return self._schedule_search_slots(ctx)

        def _fail_propose() -> list[Action]:
            cand = lineage.get(ctx.state, str(meta_info.get("cand") or ""))
            return self._retry_or_fail_cand(ctx, cand, err_txt)

        def _fail_full() -> list[Action]:
            ctx.state.setdefault("final_results", {})[str(meta_info.get("cand") or "")] = {
                "primary": None,
                "error": err_txt,
            }
            return self._maybe_finish_full_train(ctx)

        handlers = {
            "contract_check": lambda: self._handle_contract_check_fail(ctx, meta_info.get("out_path"), err_txt),
            "survey": lambda: self._handle_contract_check_fail(ctx, None, err_txt),
            "data_survey": lambda: self._retry_or_fallback_views(ctx, err_txt),
            "axes_compute": lambda: self._retry_or_fallback_views(ctx, err_txt),
            "views_build": lambda: self._retry_or_fallback_views(ctx, err_txt),
            "plan_lineages": lambda: self._retry_or_fallback_plan(ctx, err_txt),
            "cand_check": lambda: self._handle_cand_check_result(ctx, meta_info),
            "xeval_screen": lambda: self._fail_eval(ctx, meta_info, err_txt),
            "xeval_full": lambda: self._fail_eval(ctx, meta_info, err_txt),
            "notes": _fail_notes,
            "meta": _fail_meta,
            "propose": _fail_propose,
            "full_train": _fail_full,
        }
        fn = handlers.get(step)
        return fn() if fn is not None else []

    # ------------------------------------------------------------------
    # Stage A
    # ------------------------------------------------------------------

    def _done_survey(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        ctx.state["survey_task_id"] = event.task.id
        contract = event.json("contract.json", default={}) or {}
        if isinstance(contract, Mapping):
            ctx.state["contract"] = dict(contract)
        return [self._make_contract_check_task(ctx)]

    def _done_contract_check(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        report = _read_json(Path(str(event.task.meta["out_path"]))) or {}
        ctx.state["contract_report"] = report
        if not report.get("passed"):
            return self._handle_contract_check_fail(ctx, event.task.meta.get("out_path"), "contract_check 未全部通过")
        ctx.state["prep_done"]["survey"] = True
        if report.get("baseline_latency") is not None:
            ctx.state["baseline_latency"] = float(report["baseline_latency"])
        panels.publish_prep_survey_node(ctx, report)
        ctx.state["phase"] = "B"
        ctx.headline("阶段 A 通过，进入阶段 B 数据视图构建")
        return [self._make_data_survey_task(ctx)]

    def _handle_contract_check_fail(self, ctx: ContextProtocol, out_path: Any, msg: str) -> list[Action]:
        attempts = int(ctx.state.get("survey_attempts", 0)) + 1
        ctx.state["survey_attempts"] = attempts
        report = _read_json(Path(str(out_path))) if out_path else {}
        if isinstance(report, Mapping) and report:
            ctx.state["contract_report"] = dict(report)
            fails = [c for c in report.get("checks", []) if not c.get("passed")]
            detail = "; ".join(f"{c.get('id')}:{c.get('detail')}" for c in fails) or msg
        else:
            detail = msg
        max_r = max(1, int(ctx.inputs.get("max_repair", 3)))
        if attempts >= max_r:
            # Unique Attention pause point in Atlas
            return [Attention(message=f"阶段 A 适配层校验连续 {attempts} 次失败，已挂起。摘要：{detail}")]
        return [self._make_survey_task(ctx, feedback=detail)]

    # ------------------------------------------------------------------
    # Stage B
    # ------------------------------------------------------------------

    def _done_data_survey(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        ctx.state["views_task_id"] = event.task.id
        axes_json = event.task.dir / "axes.json"
        compute_py = event.task.dir / "compute_axes.py"
        if not axes_json.is_file() or not compute_py.is_file():
            return self._retry_or_fallback_views(ctx, "缺少 axes.json 或 compute_axes.py")
        payload = _read_json(axes_json)
        if not isinstance(payload, Mapping) or not payload.get("axes"):
            return self._retry_or_fallback_views(ctx, "axes.json 缺少有效的 axes 数组")
        ctx.state["axes"] = list(payload["axes"])
        return [self._make_axes_compute_task(ctx, axes_json, compute_py)]

    def _done_axes_compute(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        table_path = str(event.task.meta["out_path"])
        ctx.state["axes_table_path"] = table_path
        return [self._make_views_build_task(ctx, fallback="none", axes_table=table_path)]

    def _done_views_build(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        out_dir = Path(str(event.task.meta["out_dir"]))
        fallback = str(event.task.meta.get("fallback") or "none")
        manifest = _read_json(out_dir / "views" / "manifest.json") or {}
        evidence = _read_json(out_dir / "split_evidence.json") or {}
        ctx.state["view_manifest"] = manifest
        ctx.state["split_evidence"] = evidence
        order = list(manifest.get("order") or ("R0",))
        qualified_non_r0 = int(evidence.get("qualified_non_r0", 0))

        if fallback == "none" and qualified_non_r0 < 2:
            return self._retry_or_fallback_views(ctx, f"硬判定合格视图仅 {qualified_non_r0} 个 (<2)")
        if fallback == "residual" and len(order) < 2:
            record_degradation(ctx.state, "B", "single_view_mode", "兜底切分后仍不足 2 个视图，降级为单视图模式")
            return [self._make_views_build_task(ctx, fallback="single")]

        ctx.state["views"] = order
        ctx.state["single_view_mode"] = len(order) <= 1 or fallback == "single"
        if evidence.get("auc_trusted") is False:
            msg = f"R0 自检 AUC={evidence.get('r0_auc')} 超过阈值，预排序改用轴轮转"
            record_degradation(ctx.state, "B", "auc_untrusted", msg)
        ctx.state["prep_done"]["views"] = True
        panels.publish_prep_views_node(ctx, evidence)
        ctx.state["phase"] = "C"
        ctx.headline(f"阶段 B 完成（{len(order)} 个预选视图），进入阶段 C 标定")
        return [self._make_calib_task(ctx)]

    def _retry_or_fallback_views(self, ctx: ContextProtocol, reason: str) -> list[Action]:
        attempts = int(ctx.state.get("views_attempts", 0)) + 1
        ctx.state["views_attempts"] = attempts
        max_r = max(1, int(ctx.inputs.get("max_repair", 3)))
        if attempts < max_r:
            return [self._make_data_survey_task(ctx, feedback=reason)]
        msg = f"视图不足重试 {attempts} 次，启用残差误差兜底切分：{reason}"
        record_degradation(ctx.state, "B", "fallback_residual", msg)
        return [self._make_views_build_task(ctx, fallback="residual")]

    # ------------------------------------------------------------------
    # Stage C
    # ------------------------------------------------------------------

    def _done_calib(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        out_dir = Path(str(event.task.meta["out_dir"]))
        calib = _read_json(out_dir / "calib_report.json") or {}
        ctx.state["calib"] = calib
        ctx.state["budget_steps"] = int(calib.get("budget_steps", ctx.state.get("budget_steps", 20)))
        ctx.state["baseline_metrics"] = dict(calib.get("baseline_by_view") or {})
        ctx.state["sigma_by_view"] = dict(calib.get("sigma_by_view") or {})
        ctx.state["protocol_fingerprint"] = calib.get("protocol_fingerprint")
        ctx.state["harness_lock"] = dict(calib.get("lock") or {})
        ctx.state["fidelity"] = _read_json(out_dir / "fidelity.json") or {}
        kept = list(calib.get("kept_views") or ctx.state.get("views") or ("R0",))
        ctx.state["views"] = kept
        if len(kept) <= 1:
            ctx.state["single_view_mode"] = True
            record_degradation(ctx.state, "C", "single_view_after_prune", "冗余剪枝后仅剩 R0，按单视图模式继续")
        if calib.get("prune_skip_reason"):
            record_degradation(ctx.state, "C", "prune_skipped", str(calib["prune_skip_reason"]))
        if calib.get("lowfi_unreliable"):
            ctx.state["lowfi_unreliable"] = True
            msg = "低保真与长训练排序一致性低于阈值，提高阶段 E 锚点比例至 35%"
            record_degradation(ctx.state, "C", "lowfi_unreliable", msg)
        cost_plan = calib.get("cost_plan") or {}
        if cost_plan.get("reductions"):
            ctx.state["effective_seeds"] = int(cost_plan.get("effective_seeds", ctx.state["effective_seeds"]))
            ctx.state["effective_lineages"] = int(cost_plan.get("effective_lineages", ctx.state["effective_lineages"]))
            ctx.state["effective_rounds"] = int(cost_plan.get("effective_rounds", ctx.state["effective_rounds"]))
            msg = f"预算超限自动缩减: {cost_plan['reductions']}"
            record_degradation(ctx.state, "C", "budget_reduced", msg, cost_plan)
        ctx.state["prep_done"]["calib"] = True
        ctx.state["phase"] = "D"
        ctx.headline(f"阶段 C 锁定指纹 {ctx.state['protocol_fingerprint']}，进入阶段 D 多谱系搜索")
        return [self._make_plan_lineages_task(ctx)]

    # ------------------------------------------------------------------
    # Stage D
    # ------------------------------------------------------------------

    def _done_plan_lineages(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        payload = event.json("directions.json")
        m = effective_lineages(ctx.state, ctx.inputs)
        dual = bool(ctx.state.get("dual_objective"))
        ev_text = json.dumps(
            {
                "split": ctx.state.get("split_evidence"),
                "calib": ctx.state.get("calib"),
                "baseline_latency": ctx.state.get("baseline_latency"),
                "axes": ctx.state.get("axes"),
                "views": ctx.state.get("views"),
            },
            ensure_ascii=False,
        )
        dirs, errs = scoring.validate_directions(payload, m, dual_objective=dual, evidence_text=ev_text)
        if errs or len(dirs) != m:
            return self._retry_or_fallback_plan(ctx, "; ".join(errs) or "directions.json 校验未通过")
        self._init_lanes(ctx, dirs)
        return self._schedule_search_slots(ctx)

    def _retry_or_fallback_plan(self, ctx: ContextProtocol, reason: str) -> list[Action]:
        attempts = int(ctx.state.get("plan_attempts", 0)) + 1
        ctx.state["plan_attempts"] = attempts
        max_r = max(1, int(ctx.inputs.get("max_repair", 3)))
        if attempts < max_r:
            return [self._make_plan_lineages_task(ctx, feedback=reason)]
        m = effective_lineages(ctx.state, ctx.inputs)
        dual = bool(ctx.state.get("dual_objective"))
        dirs = scoring.fallback_directions(m, dual_objective=dual)
        msg = f"planner 连续 {attempts} 次不合格，启用兜底方向集：{reason}"
        record_degradation(ctx.state, "D", "fallback_directions", msg)
        self._init_lanes(ctx, dirs)
        return self._schedule_search_slots(ctx)

    def _init_lanes(self, ctx: ContextProtocol, dirs: list[dict[str, Any]]) -> None:
        ctx.state["directions"] = dirs
        for d in dirs:
            lineage.add_lane(ctx.state, d)

    def _schedule_search_slots(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        budget = candidate_budget(s, ctx.inputs)
        max_att = attempt_budget(s, ctx.inputs)
        gpu_cap = float(ctx.inputs.get("gpu_hours_budget", 0.0))
        budget_hit = gpu_cap > 0 and float(s.get("gpu_hours_used", 0.0)) >= gpu_cap
        if budget_hit and not any(d.get("code") == "budget_exhausted" for d in s.get("degradations", ())):
            msg = f"算力预算已耗尽 ({s['gpu_hours_used']:.4f}h ≥ {gpu_cap}h)，提前进入阶段 E"
            record_degradation(s, "D", "budget_exhausted", msg)

        stop_minting = (
            int(s.get("evaluated_count", 0)) >= budget or int(s.get("attempt_count", 0)) >= max_att or budget_hit
        )
        inflight = lineage.in_flight(s)
        if stop_minting:
            if not inflight and not s["notes"].get("requested") and not s["meta"].get("requested"):
                return self._start_stage_e(ctx)
            return []

        actions: list[Action] = []
        if notes.should_trigger(s, notes_every=int(ctx.inputs.get("notes_every", 6))):
            s["notes"]["requested"] = True
            actions.append(
                Task(
                    kind="agent",
                    name=f"notes-{next_task_seq(s)}",
                    role="notes_writer",
                    title="阶段 D：经验蒸馏 Notes",
                    brief=notes.build_brief(s),
                    deliverables=[{"path": "notes.json", "kind": "json"}],
                    meta={"stage": "D", "step": "notes"},
                )
            )

        act_lanes = lineage.active_lanes(s)
        act_ids = [str(ln["id"]) for ln in act_lanes]
        if act_ids and plateau.should_request(s, act_ids):
            lane_stalls = (s.get("watch") or {}).get("lane_stalls") or {}
            stalled = plateau.stalled_lane(s, act_ids) or max(
                act_ids, key=lambda lid: int(lane_stalls.get(lid, 0))
            )
            s["meta"]["requested"] = True
            s["stalled_lane"] = stalled
            actions.append(
                Task(
                    kind="agent",
                    name=f"meta-{next_task_seq(s)}",
                    role="meta_writer",
                    title="阶段 D：停滞元指导",
                    brief=meta.build_brief(s, stalled),
                    deliverables=[{"path": "meta.json", "kind": "json"}],
                    meta={"stage": "D", "step": "meta"},
                )
            )

        max_fly = effective_max_inflight(s, ctx.inputs)
        while (
            len(lineage.in_flight(s)) < max_fly
            and int(s.get("attempt_count", 0)) < max_att
            and int(s.get("evaluated_count", 0)) + len(lineage.in_flight(s)) < budget
        ):
            idle = [ln for ln in lineage.active_lanes(s) if lineage.lane_inflight_count(s, str(ln["id"])) == 0]
            if not idle:
                break
            lane_obj = idle[0]
            lid = str(lane_obj["id"])
            parent_id = selection.select_parent(
                s, lid, ctx.rng, budget=budget, dual_objective=bool(s.get("dual_objective"))
            )
            refs = selection.select_references(s, lid, parent_id, ctx.rng)
            cand = lineage.open_cand(
                s,
                lane=lid,
                parent=parent_id,
                refs=refs,
                root=parent_id is None,
                direction_type=str(lane_obj.get("type") or "accuracy"),
                change_categories=list(lane_obj.get("change_categories") or ()),
                max_attempts=max(1, int(ctx.inputs.get("max_repair", 3))),
            )
            s["attempt_count"] = int(s.get("attempt_count", 0)) + 1
            actions.append(self._make_propose_task(ctx, cand, lane_obj))
        return actions

    def _done_propose(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        cid = str(event.task.meta["cand"])
        cand = lineage.get(ctx.state, cid)
        cand["propose_task_id"] = event.task.id
        cand["cand_dir"] = str(event.task.dir)
        title = _read_first_line(event.task.dir / "plan.md")
        if title:
            cand["plan_title"] = title
        hyp = event.json("hypothesis.json", default={}) or {}
        if isinstance(hyp, Mapping):
            cand["hypothesis"] = dict(hyp)
            if hyp.get("change_categories"):
                cand["change_categories"] = [str(x) for x in hyp["change_categories"]]
            if hyp.get("modified_files"):
                cand["modified_files"] = [str(x) for x in hyp["modified_files"]]
            if not cand["plan_title"] and hyp.get("hypothesis"):
                cand["plan_title"] = str(hyp["hypothesis"])[:48]
        cand["stage"] = "check"
        return [self._make_cand_check_task(ctx, cand)]

    def _done_cand_check(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        return self._handle_cand_check_result(ctx, event.task.meta)

    def _handle_cand_check_result(self, ctx: ContextProtocol, meta_info: Mapping[str, Any]) -> list[Action]:
        cid = str(meta_info["cand"])
        cand = lineage.get(ctx.state, cid)
        check = _read_json(Path(str(meta_info["out_path"]))) or {"status": "failed", "reason": "check.json 缺失"}
        status = str(check.get("status") or "failed")
        reason = str(check.get("reason") or "")
        if status == "violation":
            record_degradation(ctx.state, "D", "candidate_violation", f"{cid} 越权修改判 violation：{reason}")
            lineage.record_terminal_no_eval(ctx.state, cand, outcome="violation", reason=reason)
            collect.record_arch(ctx, cand)
            return self._schedule_search_slots(ctx)
        if status == "duplicate":
            record_degradation(ctx.state, "D", "candidate_duplicate", f"{cid} 结构哈希重复：{reason}")
            lineage.record_terminal_no_eval(ctx.state, cand, outcome="duplicate", reason=reason)
            collect.record_arch(ctx, cand)
            return self._schedule_search_slots(ctx)
        if status != "ok":
            return self._retry_or_fail_cand(ctx, cand, reason)

        gh = check.get("graph_hash")
        if gh:
            existing_owner = (ctx.state.get("graph_hashes") or {}).get(str(gh))
            if existing_owner and existing_owner != cid:
                dup_msg = f"并发候选与 {existing_owner} 结构图哈希重复: {gh}"
                record_degradation(ctx.state, "D", "candidate_duplicate", f"{cid} 结构哈希重复：{dup_msg}")
                lineage.record_terminal_no_eval(ctx.state, cand, outcome="duplicate", reason=dup_msg)
                collect.record_arch(ctx, cand)
                return self._schedule_search_slots(ctx)
            ctx.state.setdefault("graph_hashes", {})[str(gh)] = cid
            cand["graph_hash"] = str(gh)
        cand["params"] = check.get("params")
        cand["latency"] = check.get("latency")
        cand["latency_source"] = check.get("latency_source") or "none"
        cand["latency_feasible"] = bool(check.get("latency_feasible", True))
        cand["onnx_checked"] = bool(check.get("onnx_checked", False))
        cand["onnx_ok"] = check.get("onnx_ok")

        # Dispatch initial screening: R0 + 1 rotated view across effective seeds
        views = list(ctx.state.get("views") or ("R0",))
        screen_views = [views[0]]
        if len(views) > 1:
            cursor = int(ctx.state.get("next_view_cursor", 0))
            extra = views[1 + (cursor % (len(views) - 1))]
            screen_views.append(extra)
            ctx.state["next_view_cursor"] = cursor + 1
        cand["screen_views"] = screen_views
        cand["remaining_views"] = [v for v in views if v not in screen_views]
        cand["stage"] = "screen"
        seeds = list(range(effective_seeds(ctx.state, ctx.inputs)))
        actions: list[Action] = []
        for vid in screen_views:
            for sd in seeds:
                cand["eval_total_count"] += 1
                actions.append(self._make_eval_task(ctx, cand, vid, sd, "xeval_screen"))
        return actions

    def _retry_or_fail_cand(self, ctx: ContextProtocol, cand: dict[str, Any], reason: str) -> list[Action]:
        cand["repair_count"] = int(cand.get("repair_count", 0)) + 1
        cand["last_error"] = reason
        if cand["repair_count"] < int(cand.get("max_attempts", 3)):
            lane_obj = lineage.get_lane(ctx.state, str(cand["lane"])) or {
                "id": cand["lane"],
                "type": cand["direction_type"],
            }
            return [self._make_propose_task(ctx, cand, lane_obj)]
        record_degradation(ctx.state, "D", "candidate_failed", f"{cand['id']} 修复用尽：{reason}")
        lineage.record_terminal_no_eval(ctx.state, cand, outcome="failed", reason=reason)
        collect.record_arch(ctx, cand)
        return self._schedule_search_slots(ctx)

    def _done_eval(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        m = event.task.meta
        cid = str(m["cand"])
        vid = str(m["view_id"])
        seed = int(m["seed"])
        eval_key = str(m["eval_key"])
        cand = lineage.get(ctx.state, cid)
        out_dir = Path(str(m["out_dir"]))
        metrics_doc = _read_json(out_dir / "metrics.json") or {}
        curve_doc = _read_json(out_dir / "curve.json") or {}
        metrics = dict(metrics_doc.get("metrics") or {})
        dur = float(metrics_doc.get("duration_s", event.duration))
        ctx.state["gpu_hours_used"] = float(ctx.state.get("gpu_hours_used", 0.0)) + dur / 3600.0
        ctx.state.setdefault("eval_cache", {})[eval_key] = metrics

        cand.setdefault("view_results", {}).setdefault(vid, {})[str(seed)] = metrics
        if seed == 0 and curve_doc.get("points"):
            cand.setdefault("view_curves", {})[vid] = curve_doc["points"]
        if eval_key not in cand["eval_done_keys"]:
            cand["eval_done_keys"].append(eval_key)
        collect.record_eval(
            ctx,
            cand_id=cid,
            view_id=vid,
            seed=seed,
            budget_steps=int(ctx.state.get("budget_steps", 20)),
            metrics=metrics,
            task_id=event.task.id,
            duration_s=dur,
        )
        return self._advance_cand_eval(ctx, cand, str(m["step"]))

    def _fail_eval(self, ctx: ContextProtocol, m: Mapping[str, Any], err_txt: str) -> list[Action]:
        cid = str(m["cand"])
        cand = lineage.get(ctx.state, cid)
        eval_key = str(m["eval_key"])
        cand["eval_fail_count"] = int(cand.get("eval_fail_count", 0)) + 1
        if eval_key not in cand["eval_done_keys"]:
            cand["eval_done_keys"].append(eval_key)
        msg = f"评估作业 {eval_key} 失败（不重试，槽位释放）：{err_txt}"
        record_degradation(ctx.state, "D", "eval_job_failed", msg)
        return self._advance_cand_eval(ctx, cand, str(m["step"]))

    def _compute_cand_scores(
        self, ctx: ContextProtocol, cand: Mapping[str, Any]
    ) -> tuple[dict[str, float], float | None, float | None, float]:
        pm = str(ctx.inputs.get("primary_metric") or "val_loss")
        pdir = str(ctx.inputs.get("primary_direction") or "min")
        base_map = ctx.state.get("baseline_metrics") or {}
        sig_map = ctx.state.get("sigma_by_view") or {}
        view_z: dict[str, float] = {}
        for vid, seed_dict in (cand.get("view_results") or {}).items():
            vals = [float(md[pm]) for md in seed_dict.values() if isinstance(md.get(pm), (int, float))]
            if vals and vid in base_map and vid in sig_map:
                mean_v = sum(vals) / len(vals)
                view_z[vid] = round(scoring.z_score(mean_v, float(base_map[vid]), float(sig_map[vid]), pdir), 6)
        agg_a, worst_z = scoring.aggregate_accuracy(view_z)
        d_score = scoring.direction_score(
            str(cand.get("direction_type") or "accuracy"),
            agg_a,
            cand.get("latency"),
            ctx.state.get("baseline_latency"),
            accuracy_tolerance=float(ctx.inputs.get("accuracy_tolerance", 1.0)),
            dual_objective=bool(ctx.state.get("dual_objective")),
        )
        return view_z, agg_a, worst_z, d_score

    def _advance_cand_eval(self, ctx: ContextProtocol, cand: dict[str, Any], phase_tag: str) -> list[Action]:
        if len(cand["eval_done_keys"]) < int(cand["eval_total_count"]):
            return []
        if phase_tag == "xeval_screen":
            _, screen_a, _, _ = self._compute_cand_scores(ctx, cand)
            th = effective_thresholds(ctx.inputs)
            passed = scoring.passes_screen_gate(
                str(cand.get("direction_type") or "accuracy"),
                screen_a,
                accuracy_tolerance=float(ctx.inputs.get("accuracy_tolerance", 1.0)),
                screen_a_min=th["screen_a_min"],
                dual_objective=bool(ctx.state.get("dual_objective")),
            )
            rem = list(cand.get("remaining_views") or ())
            keep_full = passed or (ctx.rng.random() < float(ctx.inputs.get("full_matrix_ratio", 0.3)))
            if rem and keep_full:
                cand["stage"] = "full_eval"
                seeds = list(range(effective_seeds(ctx.state, ctx.inputs)))
                actions: list[Action] = []
                for vid in rem:
                    for sd in seeds:
                        cand["eval_total_count"] += 1
                        actions.append(self._make_eval_task(ctx, cand, vid, sd, "xeval_full"))
                return actions
            return self._finalize_candidate(ctx, cand, partial=bool(rem))
        return self._finalize_candidate(ctx, cand, partial=False)

    def _finalize_candidate(self, ctx: ContextProtocol, cand: dict[str, Any], *, partial: bool) -> list[Action]:
        view_z, agg_a, worst_z, d_score = self._compute_cand_scores(ctx, cand)
        cand["view_z"] = view_z
        cand["fail_ratio_blocked"] = int(cand["eval_fail_count"]) > (max(1, int(cand["eval_total_count"])) / 3.0)
        cand["last_summary"] = f"A={agg_a:.3f}σ ({len(view_z)} 视图)" if agg_a is not None else "无有效视图指标"
        lineage.record_scored(
            ctx.state,
            cand,
            agg_a=agg_a,
            worst_z=worst_z,
            dir_score=d_score,
            outcome="ok" if agg_a is not None else "failed",
            partial=partial,
            accuracy_tolerance=float(ctx.inputs.get("accuracy_tolerance", 1.0)),
            dual_objective=bool(ctx.state.get("dual_objective")),
        )
        ctx.state["evaluated_count"] = int(ctx.state.get("evaluated_count", 0)) + 1
        ctx.state["meta_trigger_cand"] = cand["id"]
        if agg_a is not None:
            plateau.observe(ctx.state, d_score if d_score != float("-inf") else agg_a, lane=str(cand["lane"]))
        collect.record_arch(ctx, cand)
        panels.publish_candidate_node(ctx, cand)
        return self._schedule_search_slots(ctx)

    def _done_notes(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        notes.commit(ctx.state, event.json("notes.json"))
        return self._schedule_search_slots(ctx)

    def _done_meta(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        meta.commit(
            ctx.state,
            event.json("meta.json"),
            stalled_lane=ctx.state.get("stalled_lane"),
            trigger_cand=ctx.state.get("meta_trigger_cand"),
        )
        return self._schedule_search_slots(ctx)

    # ------------------------------------------------------------------
    # Stage E
    # ------------------------------------------------------------------

    def _start_stage_e(self, ctx: ContextProtocol) -> list[Action]:
        ctx.state["phase"] = "E"
        ctx.headline("进入阶段 E：筛选 Y 个结构并完整训练")
        out_dir = _artifacts_dir(ctx)
        in_path = out_dir / "select_input.json"
        out_path = out_dir / "final_selection.json"
        cands = list((ctx.state.get("lineage") or {}).get("cands", {}).values())
        payload = {
            "cands": cands,
            "final_top": int(ctx.inputs.get("final_top", 2)),
            "dual_objective": bool(ctx.state.get("dual_objective")),
            "final_priority": str(ctx.inputs.get("final_priority") or "balanced"),
            "accuracy_tolerance": float(ctx.inputs.get("accuracy_tolerance", 1.0)),
            "selection_ratios": dict(ctx.inputs.get("selection_ratios") or {}),
            "lowfi_unreliable": bool(ctx.state.get("lowfi_unreliable", False)),
        }
        in_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return [
            Task(
                kind="script",
                name=f"select_final-{next_task_seq(ctx.state)}",
                title="阶段 E：代码筛选 Y 个候选",
                argv=[
                    sys.executable,
                    _script_path(ctx, "select_final.py"),
                    "--input",
                    str(in_path),
                    "--out",
                    str(out_path),
                ],
                meta={"stage": "E", "step": "select", "out_path": str(out_path)},
            )
        ]

    def _done_select(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        doc = _read_json(Path(str(event.task.meta["out_path"]))) or {}
        selection_list = list(doc.get("selection") or ())
        ctx.state["final_selection"] = selection_list
        ctx.state["final_done"]["select"] = True
        full_cmd = [str(x) for x in (ctx.inputs.get("full_train_cmd") or ()) if str(x).strip()]
        if not selection_list or not full_cmd:
            pm = str(ctx.inputs.get("primary_metric") or "val_loss")
            for item in selection_list:
                cid = str(item["id"])
                cand = lineage.get(ctx.state, cid)
                r0_vals = [
                    float(md[pm])
                    for md in ((cand.get("view_results") or {}).get("R0") or {}).values()
                    if isinstance(md.get(pm), (int, float))
                ]
                mean_r0 = (sum(r0_vals) / len(r0_vals)) if r0_vals else None
                ctx.state.setdefault("final_results", {})[cid] = {"primary": mean_r0, "latency": cand.get("latency")}
                collect.record_full(ctx, cand_id=cid, metrics={pm: mean_r0} if mean_r0 is not None else {})
            ctx.state["final_done"]["full_train"] = True
            return [self._make_final_report_task(ctx)]

        actions: list[Action] = []
        for item in selection_list:
            cid = str(item["id"])
            out_dir = _artifacts_dir(ctx) / "full" / cid
            out_dir.mkdir(parents=True, exist_ok=True)
            argv = [arg.replace("{out_dir}", str(out_dir)).replace("{cand_id}", cid) for arg in full_cmd]
            actions.append(
                Task(
                    kind="script",
                    name=f"full_train-{cid}-{next_task_seq(ctx.state)}",
                    title=f"阶段 E：完整训练 {cid}",
                    argv=argv,
                    meta={"stage": "E", "step": "full_train", "cand": cid, "out_dir": str(out_dir)},
                )
            )
        return actions

    def _done_full_train(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        cid = str(event.task.meta["cand"])
        out_dir = Path(str(event.task.meta["out_dir"]))
        pm = str(ctx.inputs.get("primary_metric") or "val_loss")
        res = (
            _read_json(out_dir / "output.json")
            or _read_json(out_dir / "metrics.json")
            or dict(event.output_json or {})
        )
        metrics = dict(res.get("metrics") or res) if isinstance(res, Mapping) else {}
        prim = metrics.get(pm)
        ctx.state.setdefault("final_results", {})[cid] = {
            "primary": float(prim) if isinstance(prim, (int, float)) else None,
            "latency": metrics.get("latency"),
        }
        collect.record_full(ctx, cand_id=cid, metrics=metrics, duration_s=event.duration, task_id=event.task.id)
        return self._maybe_finish_full_train(ctx)

    def _maybe_finish_full_train(self, ctx: ContextProtocol) -> list[Action]:
        sel_ids = {str(x["id"]) for x in (ctx.state.get("final_selection") or ())}
        done_ids = set((ctx.state.get("final_results") or {}).keys())
        if sel_ids.issubset(done_ids):
            ctx.state["final_done"]["full_train"] = True
            return [self._make_final_report_task(ctx)]
        return []

    def _make_final_report_task(self, ctx: ContextProtocol) -> Task:
        out_dir = _artifacts_dir(ctx)
        in_path = out_dir / "report_input.json"
        out_json = out_dir / "final_report.json"
        out_md = out_dir / "atlas_report.md"
        payload = {
            "dual_objective": bool(ctx.state.get("dual_objective")),
            "single_view_mode": bool(ctx.state.get("single_view_mode")),
            "primary_direction": str(ctx.inputs.get("primary_direction") or "min"),
            "protocol_fingerprint": ctx.state.get("protocol_fingerprint"),
            "views": list(ctx.state.get("views") or ()),
            "evaluated_count": int(ctx.state.get("evaluated_count", 0)),
            "attempt_count": int(ctx.state.get("attempt_count", 0)),
            "final_selection": list(ctx.state.get("final_selection") or ()),
            "final_results": dict(ctx.state.get("final_results") or {}),
            "degradations": list(ctx.state.get("degradations") or ()),
        }
        in_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return Task(
            kind="script",
            name=f"final_report-{next_task_seq(ctx.state)}",
            title="阶段 E：生成最终报告",
            argv=[
                sys.executable,
                _script_path(ctx, "final_report.py"),
                "--input",
                str(in_path),
                "--out-json",
                str(out_json),
                "--out-md",
                str(out_md),
            ],
            meta={"stage": "E", "step": "final_report", "out_json": str(out_json)},
        )

    def _done_final_report(self, ctx: ContextProtocol, event: TaskDone) -> list[Action]:
        rep = _read_json(Path(str(event.task.meta["out_json"]))) or {}
        ctx.state["final_report"] = rep
        ctx.state["final_done"]["report"] = True
        rec = (rep.get("recommended") or {}).get("id") or "无"
        deg_n = len(ctx.state.get("degradations", ()))
        summary = f"Atlas A–E 完成：已评 {ctx.state.get('evaluated_count', 0)} 个候选，推荐 {rec}，降级 {deg_n} 条。"
        ctx.headline(summary)
        return [Finish(reason="completed", summary=summary, task_id=event.task.id)]
