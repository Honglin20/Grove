"""Event-driven parallel execution engine for XAI (Pure White-Box Discovery & Anti-Stagnation Method)."""

from __future__ import annotations

import json
import re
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
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def _init_workspace(ctx: ContextProtocol) -> None:
    commons = ctx.paths.work_dir / "commons"
    for sub in ("commons", "evals", "harness", "reports", "trials"):
        (ctx.paths.work_dir / sub).mkdir(parents=True, exist_ok=True)
    ops_file = commons / "whitebox_ops.py"
    if not ops_file.is_file():
        ops_file.write_text(
            '"""Optional shared white-box operators. Verify assumptions before reuse."""\n\n'
            "from __future__ import annotations\n",
            encoding="utf-8",
        )
    for doc_name, header in (
        ("problem_anatomy.md", "# Scout 接口核对与 Train 抽样记录\n\n*(Stage-0 `scout` 勘察生成中…)*\n"),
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
        "stage": "pending",
        "title": "参考神经网络基线 M000",
        "change_tag": "参考神经网络基线",
        "paradigm_family": "neural_reference_baseline",
        "equation_summary": "Pretrained black-box neural network reference",
        "physical_constants": [],
        "is_pure_whitebox": False,
        "is_stepping_stone": False,
        "remaining_blackbox": "",
        "n_white_params": 0,
        "n_neural_params": None,
        "mechanisms": [],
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
        "verifier_task": None,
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


def _decide_branch(s: dict[str, Any], cand: dict[str, Any]) -> None:
    """Do not close a branch before the candidate has an actual score."""
    delta = cand.get("parent_delta_db")
    if delta is None and not cand["allow_deepen"]:
        cand["waiting_for_baseline"] = True
        return
    min_step = float(s["cfg"]["min_significant_gain_db"])
    p_c = s["candidates"].get(str(cand.get("parent") or "")) or {}
    _, m_dir, m_scale = st.resolved_metric_info(s)
    sig_raw = (
        m_scale == "generic"
        and scoring.is_num(cand.get("raw_metric"))
        and scoring.is_num(p_c.get("raw_metric"))
        and scoring.is_significant_gain(
            cand["raw_metric"], p_c["raw_metric"], direction=m_dir, scale=m_scale, min_gain_db=min_step
        )
    )
    surprise = (scoring.is_num(delta) and delta >= min_step) or sig_raw
    if cand["allow_deepen"] or surprise:
        cand["allow_deepen"] = True
        return
    cand["basin_exhausted"] = True
    s["directions"][cand["direction_id"]]["force_leap_ids"].append(cand["id"])
    s["pending_branch_reviews"].append(cand["id"])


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
            if cand.get("parent") == "M000" and scoring.is_num(cand.get("raw_metric")):
                cand["parent_delta_db"] = cand["gain_db_vs_m000"]
                if cand.pop("waiting_for_baseline", False):
                    _decide_branch(state, cand)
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
    if cand.get("is_stepping_stone"):
        badge = "STEPPING-STONE"
    elif cand.get("is_breakthrough"):
        badge = "BREAKTHROUGH"
    else:
        badge = "EVAL"
    splits = cand.get("splits") or {}
    tr_s = charter.fmt_db((splits.get("train") or {}).get("db"))
    va_s = charter.fmt_db(cand.get("nmse_db"))
    te_s = charter.fmt_db((splits.get("test") or {}).get("db"))
    g_val = cand.get("test_gain_db_vs_m000")
    if not scoring.is_num(g_val):
        g_val = cand.get("gain_db_vs_m000")
    g_s = f"{float(g_val):+.2f} dB" if scoring.is_num(g_val) else "n/a"
    cl_n = cand["checklist_passed"]
    rem_txt = f", remaining_bb=`{cand['remaining_blackbox'][:60]}`" if cand.get("is_stepping_stone") else ""
    line = (
        f"- **[{badge}] `{cand['id']}`** (`{cand.get('direction_id')}` · `{cand.get('mode')}` · "
        f"`{cand.get('change_tag')}`): Train=`{tr_s}`, Valid=`{va_s}`, Test=`{te_s}`, "
        f"Δ_vs_M000=`{g_s}`, checklist=`{cl_n}/5`, constants=`{cand.get('n_white_params', 0)}`, "
        f"micro_tweak=`{cand['is_micro_tweak']}`, deepen=`{cand['allow_deepen']}`{rem_txt}, "
        f"eq=`{cand.get('equation_summary', '')[:105]}`\n"
    )
    with b_path.open("a", encoding="utf-8") as fp:
        fp.write(line)


def _scope_paths(raw: Any, project: Path) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError("Expected a list of project paths")
    paths = []
    for entry in raw:
        if not isinstance(entry, str) or not entry.strip():
            raise ValueError(f"Invalid project path {entry!r}")
        path = Path(entry.strip().replace("\\", "/"))
        if ".." in path.parts:
            raise ValueError(f"Path traversal in {entry}")
        rel = (project / path).resolve().relative_to(project.resolve())
        if not rel.parts or rel.parts[0].lower() in (".git", ".grove"):
            raise ValueError(f"Invalid project scope {entry}")
        paths.append(rel.as_posix())
    return list(dict.fromkeys(paths))


def _requests_test(argv: list[str]) -> bool:
    names = {"test", "--test", "--test-only", "--all", "--split=test", "--split=all"}
    return any(arg.lower() in names for arg in argv) or "--split all" in " ".join(argv).lower()


def _command_key(argv: list[str], cwd: Path) -> tuple[str, ...]:
    """Compare common Python entrypoint spellings without changing the registered command."""
    args = list(argv)
    if args[0] in ("$GROVE_PYTHON", "{grove_python}") or re.fullmatch(
        r"python(?:[0-9.]+)?(?:\.exe)?", Path(args[0]).name.lower()
    ):
        args[0] = "python"
        while args[1:2] in (["-u"], ["-B"]):
            args.pop(1)
        if len(args) > 1 and not args[1].startswith("-"):
            args[1] = str((cwd / args[1]).resolve())
    return tuple(piece for arg in args for piece in (arg.split("=", 1) if arg.startswith("--split=") else [arg]))


def _entrypoint(args: tuple[str, ...]) -> tuple[str, ...]:
    if args[0] in ("python", "bash", "sh", "node"):
        return args[:3] if args[1:2] in (("-m",), ("-c",)) else args[:2]
    return args[:1]


def _trial_contract(raw: dict[str, Any], cmd: list[str], splits: dict[str, Any]) -> dict[str, Any]:
    # The full command may also run Test. Never use it for an inner trial.
    trial = raw.get("trial_cmd") or splits.get("valid")
    if not trial and any("{split}" in arg for arg in cmd):
        trial = cmd
    if not isinstance(trial, list) or not trial or not all(isinstance(t, str) and t.strip() for t in trial):
        raise ValueError("Provide a separate trial_cmd for Valid or a fixed Train holdout, without Test")
    split = raw.get("trial_split", "valid")
    if split not in ("valid", "train_holdout") or (split == "train_holdout" and not raw.get("trial_cmd")):
        raise ValueError("Use valid or provide a dedicated train_holdout trial_cmd")
    if trial == cmd and trial != splits.get("valid") and not any("{split}" in t for t in cmd):
        raise ValueError("The combined three-split evaluator cannot serve as trial_cmd")
    if trial == splits.get("test") and not any("{split}" in t for t in trial):
        raise ValueError("trial_cmd cannot use the Test command")
    train = raw.get("train_cmd") or splits.get("train")
    if not train and any("{split}" in arg for arg in cmd) and split == "valid":
        train = cmd
    if train and (not isinstance(train, list) or not all(isinstance(a, str) and a.strip() for a in train)):
        raise ValueError("train_cmd must be a Train-only argv")
    allowed = {"trial_cmd": trial, "trial_split": split, "train_cmd": train or []}
    # Compare rendered argv as well as templates. In particular, a hardcoded --split test
    # must not masquerade as a separate validation entry for a {split} evaluator.
    formal_test = splits.get("test") or cmd
    test_args = [a.replace("{split}", "test") for a in formal_test]
    for name, args in ((split, trial), ("train", train or [])):
        rendered = [a.replace("{split}", name) for a in args]
        if rendered and (rendered == test_args or _requests_test(rendered)):
            raise ValueError(f"{name} cannot invoke the Test or combined command")
    if train and [a.replace("{split}", "train") for a in train] == [a.replace("{split}", split) for a in trial]:
        raise ValueError("Use distinct Train and validation commands")
    return allowed


def _scout_contract(raw: Any, cfg: Mapping[str, Any], project: Path) -> dict[str, Any]:
    if not isinstance(raw, dict) or not isinstance(raw.get("split_eval_cmds", {}), dict):
        raise ValueError("Expected contract.json object with optional split_eval_cmds mapping")
    splits = {("valid" if k == "val" else k): v for k, v in raw.get("split_eval_cmds", {}).items()}
    cmd = raw.get("eval_cmd") or cfg["eval_cmd"] or splits.get("valid")
    for argv in (cmd, *splits.values()):
        if not isinstance(argv, list) or not argv or not all(isinstance(t, str) and t.strip() for t in argv):
            raise ValueError("Expected a nonempty eval_cmd or split_eval_cmds with argv strings")
    if (
        splits
        and set(splits) != set(st.SPLIT_NAMES)
        and not (set(splits) <= set(st.SPLIT_NAMES) and any("{split}" in t for t in cmd))
    ):
        raise ValueError("split_eval_cmds must cover train, valid, test")
    contract = dict(raw, eval_cmd=cmd, split_eval_cmds=splits)
    contract.update(_trial_contract(raw, cmd, splits))
    for key in ("primary_metric", "primary_direction", "metric_scale"):
        val = contract.get(key, cfg[key])
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Invalid {key}")
        contract[key] = val.strip()
    if contract["primary_direction"] not in ("min", "max") or contract["metric_scale"] not in (
        "auto",
        "linear_nmse",
        "db",
        "generic",
    ):
        raise ValueError("Invalid primary_direction or metric_scale")
    for key in ("editable_paths", "fixed_paths", "hidden_test_paths"):
        paths = _scope_paths(raw.get(key, []), project)
        if key == "editable_paths":
            contract[key] = _scope_paths(cfg[key], project) or paths
        else:
            contract[key] = list(dict.fromkeys(_scope_paths(cfg[key], project) + paths))
    if not contract["editable_paths"]:
        raise ValueError("Identify editable algorithm paths for the trial snapshot")
    for editable in map(Path, contract["editable_paths"]):
        for fixed in map(Path, contract["fixed_paths"] + contract["hidden_test_paths"]):
            if editable.is_relative_to(fixed) or fixed.is_relative_to(editable):
                raise ValueError(f"Editable path {editable} overlaps protected path {fixed}")
    n = contract.get("baseline_neural_params")
    if n is not None and (type(n) is not int or n < 0):
        raise ValueError("baseline_neural_params must be a nonnegative integer")
    contract["mechanisms"] = st.labels(raw.get("mechanisms", []))
    _check_seeds(raw.get("seed_directions"), cfg)
    return contract


def _check_seeds(seeds: Any, cfg: Mapping[str, Any]) -> None:
    if not isinstance(seeds, list) or len(seeds) != cfg["num_directions"] or not all(map(_valid_direction, seeds)):
        raise ValueError(f"Provide {cfg['num_directions']} seed_directions with titles and hypotheses")
    hypotheses = [h for d in seeds for h in (d["hypothesis"], *d.get("subhypotheses", []))]
    required = min(cfg["max_concurrent_explorers"], cfg["max_candidates"] or cfg["max_concurrent_explorers"])
    if len({islands.hypothesis_key(h) for h in hypotheses}) != len(hypotheses) or len(hypotheses) < required:
        raise ValueError(f"Provide at least {required} distinct hypotheses across directions and subhypotheses")


def _valid_direction(d: Any) -> bool:
    return (
        isinstance(d, dict)
        and all(isinstance(d.get(k), str) and d[k].strip() for k in ("title", "hypothesis"))
        and isinstance(d.get("inspired_refs", []), list)
        and isinstance(d.get("subhypotheses", []), list)
        and all(isinstance(h, str) and h.strip() for h in d.get("subhypotheses", []))
    )


def _add_direction(state: dict[str, Any], spec: Mapping[str, Any]) -> str:
    direction = st.register_direction(
        state,
        title=spec["title"],
        short=spec.get("short") or spec["title"],
        family=spec.get("family") or "whitebox_paradigm",
        epistemology=spec.get("epistemology") or "",
        hypothesis=spec["hypothesis"],
        inspired_refs=spec.get("inspired_refs", []),
    )
    islands.enqueue(
        state,
        [
            {"direction_id": direction["id"], "hypothesis": h}
            for h in (spec["hypothesis"], *spec.get("subhypotheses", []))
        ],
        source="critic" if state["seq"]["cand"] else "scout",
    )
    return direction["id"]


def _publish(ctx: ContextProtocol) -> None:
    """Expose all nodes, including failed and pending work, without a second source of truth."""
    s = ctx.state
    _write_json(
        ctx.paths.work_dir / "commons" / "ledger.json",
        {
            "metric": dict(zip(("name", "direction", "scale"), st.resolved_metric_info(s), strict=True)),
            "nodes": s["candidates"],
            "mechanisms": s.get("mechanisms", []),
            "mechanism_aliases": s.get("mechanism_aliases", {}),
            "directions": s["directions"],
            "max_candidates": s["cfg"]["max_candidates"],
            "issued": s["seq"]["cand"],
            "closing": s["closing"],
            "finish_requested": s["finish_requested"],
            "pending": s["recommendations"],
            "critic_runs": s["critic_runs"],
        },
    )
    panels.publish_all(ctx)


def _final_digest(state: Mapping[str, Any]) -> dict[str, Any]:
    """Share the same selection and measurements as the dashboard and Finish."""
    metric, direction, scale = st.resolved_metric_info(state)
    baseline = st.baseline_cand(state) or {}
    done = st.evaluated_whitebox_cands(state)
    valid = st.best_whitebox_cand(state, by_split="valid")
    champion = st.authoritative_champion_cand(state)
    test_score = st.cand_split_raw(champion or {}, "test")
    base_score = st.cand_split_raw(baseline, "test")
    beats = base_score is not None and scoring.is_better(test_score, base_score, direction=direction)
    front = scoring.pareto_front_ids(done, x_key="n_white_params", y_key="test_metric", y_dir=direction)
    return {
        "metric_info": {"primary_metric": metric, "primary_direction": direction, "resolved_scale": scale},
        "authoritative_split": "test",
        "champion_id": champion["id"] if champion else None,
        "target_metric": state["cfg"]["target_metric"] or None,
        "target_met": st.target_met(state),
        "require_beat_baseline": state["cfg"]["require_beat_baseline"],
        "beats_m000_on_test": beats,
        "baseline_m000": baseline,
        "classical_wb_baseline": state["wb_baseline"],
        "global_best_whitebox": valid,
        "best_on_test_whitebox": champion,
        "counts": {
            "total_proposed": state["seq"]["cand"],
            "evaluated_pure_whitebox": len(done),
            "stepping_stones": sum(
                bool(c.get("is_stepping_stone")) for c in state["candidates"].values() if c.get("stage") == "done"
            ),
            "micro_tweaks": sum(bool(c.get("is_micro_tweak")) for c in done),
            "micro_tweaks_allowed": sum(1 for c in done if c["is_micro_tweak"] and c["allow_deepen"]),
            "rejected": sum(c["stage"] == "rejected" for c in state["candidates"].values()),
            "disproved": sum(c["stage"] == "disproved" for c in state["candidates"].values()),
            "failed": sum(c["stage"] == "failed" for c in state["candidates"].values()),
        },
        "three_split_benchmark_verdict": {
            "valid_selected_champion_id": valid["id"] if valid else None,
            "best_on_test_id": champion["id"] if champion else None,
            "comparison_table": [baseline, *done],
        },
        "pareto_front": [c["id"] for c in done if c["id"] in front],
        "disproved": [c for c in state["candidates"].values() if c["stage"] == "disproved"],
        "directions_summary": islands.direction_leaderboard(state),
        "critic_runs": state["critic_runs"],
        "retired_local_optima": state["taboo_approaches"],
        "mechanisms": state.get("mechanisms", []),
        "mechanism_aliases": state.get("mechanism_aliases", {}),
        "map_elites_cells": state["map_elites"],
    }


def _explorer_order(ctx: ContextProtocol, cand: Mapping[str, Any], *, repair_error: str = "") -> str:
    """Publish optional leads separately for initial dispatch and repairs, including resumed runs."""
    work = ctx.paths.work_dir
    did = cand["direction_id"]
    direction = ctx.state["directions"][did]
    _write_json(
        briefs.question_path(work, cand["id"]),
        {"source": cand["assigned_by"], "hypothesis": cand["hypothesis"]},
    )
    refs = direction.get("inspired_refs")
    if refs and briefs.show_reading_list(ctx.state, direction, cand["mode"]):
        _write_json(briefs.reference_path(work, did), {"inspired_refs": refs})
    return briefs.explorer_brief(ctx, cand, repair_error=repair_error)


class Xai(Method):
    """Open exploration with verified white-box delivery and a user-defined accuracy goal."""

    protected_path_inputs = ("eval_dir",)

    def adapt_watch_argv(
        self, argv: list[str], *, task_name: str, meta: Mapping[str, Any], work_dir: Path, cwd: Path
    ) -> list[str]:
        """Recognize Scout's native commands and use the same measured path as explicit trials."""
        path = work_dir / "commons/trial_spec.json"
        if not path.is_file():
            return argv
        spec = json.loads(path.read_text(encoding="utf-8"))
        runner = Path(__file__).resolve().parent / "scripts/run_eval.py"
        actual = _command_key(argv, cwd)
        entry = _entrypoint(actual)
        if str(runner) in entry:
            if any(a.split("=")[0] == "--spec" for a in argv):
                raise ValueError("Formal Test evaluation is reserved for scheduled scripts")
            return argv
        registered = [spec.get("eval_cmd"), *spec.get("split_eval_cmds", {}).values()]
        for name, cmd in (("train", spec.get("train_cmd")), (spec["trial_split"], spec["trial_cmd"])):
            if not cmd:
                continue
            registered.append(cmd)
            rendered = [arg.replace("{split}", name).replace("{worktree}", str(cwd)) for arg in cmd]
            if actual == _command_key(rendered, cwd) and task_name == "explore":
                return [
                    "$GROVE_PYTHON",
                    str(runner),
                    "--trial",
                    meta["cand"],
                    "--split",
                    name,
                    "--change",
                    f"Native {name} evaluation",
                ]
        if any(entry == _entrypoint(_command_key(cmd, cwd)) for cmd in registered if cmd):
            raise ValueError("Use the registered Train or Valid command. Test requires formal evaluation.")
        return argv

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        if isinstance(event, Started):
            ctx.state.clear()
            ctx.state.update(st.new_state(ctx.inputs))
            _init_workspace(ctx)
            _register_m000_slot(ctx.state)
            actions = [self._make_scout_task(ctx)]
        elif isinstance(event, Note):
            txt = event.text.strip()
            if txt:
                ctx.state["notes"].append(txt)
            if "[finish]" in txt.lower():
                ctx.state["finish_requested"] = True
                ctx.state["closing"] = True
            actions = self._pump(ctx)
        elif isinstance(event, Resumed):
            actions = self._pump(ctx)
        elif isinstance(event, (TaskDone, TaskFailed)):
            urgent = self._dispatch_task_event(ctx, event)
            actions = urgent if urgent is not None else self._pump(ctx)
        else:
            return []
        _publish(ctx)
        return actions

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if ctx.state:
            _publish(ctx)

    def _dispatch_task_event(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        t_name = ev.task.name
        handlers = {
            "scout": self._handle_scout,
            "eval_baseline": self._handle_eval_baseline,
            "explore": self._handle_explore,
            "verifier": self._handle_verifier,
            "evaluate": self._handle_evaluate,
            "critic": self._handle_critic,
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
            title="Stage-0 评测契约、Train 抽样与独立问题设计",
            brief=briefs.scout_brief(ctx, error_hint=error_hint),
            deliverables=[
                "contract.json",
                {"path": "problem_anatomy.md", "kind": "markdown", "label": "接口、Train 抽样与待验证解释"},
            ],
        )

    def _handle_scout(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        try:
            if isinstance(ev, TaskFailed):
                raise ValueError(str(ev.error))
            contract = _scout_contract(ev.json("contract.json"), s["cfg"], ctx.paths.project_dir)
        except (ValueError, OSError, RuntimeError) as exc:
            if s["seq"]["scout_repairs"] < s["cfg"]["max_repair"]:
                s["seq"]["scout_repairs"] += 1
                return [self._make_scout_task(ctx, error_hint=str(exc))]
            return [Attention(f"Stage-0 勘察或评测契约校验失败：{exc}")]

        anat_src = ev.task.dir / "problem_anatomy.md"
        if anat_src.is_file():
            anatomy = anat_src.read_text(encoding="utf-8", errors="ignore")
            s["baseline_anatomy"] = anatomy[:6000]
            (ctx.paths.work_dir / "commons" / "problem_anatomy.md").write_text(
                anatomy,
                encoding="utf-8",
            )
        st.register_tags(s, contract["mechanisms"])
        _write_json(
            ctx.paths.work_dir / "commons" / "trial_spec.json",
            {
                **{
                    key: contract[key]
                    for key in (
                        "trial_cmd",
                        "trial_split",
                        "train_cmd",
                        "eval_cmd",
                        "split_eval_cmds",
                        "primary_metric",
                        "primary_direction",
                        "metric_scale",
                        "editable_paths",
                    )
                },
                "review_every": s["cfg"].get("trial_review_every", 6),
                "min_gain_db": s["cfg"]["min_significant_gain_db"],
            },
        )
        s["contract"] = contract
        s["phase"] = "search"
        m0 = s["candidates"]["M000"]
        if contract.get("baseline_neural_params") is not None:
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
        for seed in contract["seed_directions"]:
            _add_direction(s, seed)
        return None

    def _handle_eval_baseline(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        m0 = s["candidates"]["M000"]
        m0["eval_task"] = ev.task.id
        out = thaw_json_value(ev.output_json) or {}
        if isinstance(ev, TaskDone) and out.get("ok") and scoring.is_num(out.get("raw_metric")):
            m_name, m_dir, m_scale = st.resolved_metric_info(s)
            _hydrate_eval_splits(m0, out, m_scale)
            b_val = float(m0["raw_metric"])
            m0["aux_metrics"] = {
                str(k): float(v) for k, v in (out.get("aux_metrics") or {}).items() if scoring.is_num(v)
            }
            m0["eval_seconds"] = float(out["eval_seconds"]) if scoring.is_num(out.get("eval_seconds")) else ev.duration
            m0["stage"] = "done"
            _refresh_cand_vs_m000(m0, m0, m_dir=m_dir, m_scale=m_scale)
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
            self._check_goal_convergence(s)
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
        cand.pop("trial_summary", None)
        history = ev.json("trials.json", default={})
        if isinstance(history, Mapping) and history.get("task_id") == ev.task.id:
            keys = ("split", "metric", "best", "best_trial", "count", "train_count", "valid_count")
            cand["trial_summary"] = {k: history.get(k) for k in keys}
        if isinstance(ev, TaskFailed):
            cand["stage"] = "failed"
            cand["error_hint"] = str(ev.error)[:500]
            return None
        if ev.commit is None:
            cand.update(stage="failed", error_hint="Missing explorer Git snapshot")
            return None
        proposal = ev.json("proposal.json", default={})
        if isinstance(proposal, Mapping):
            cand["change_tag"] = st.clean_tag(proposal.get("change_tag"), fallback=cid)
            cand["title"] = cand["change_tag"]
            leads = proposal.get("leads", [])
            if isinstance(leads, list):
                cand["leads"] = [lead.strip() for lead in leads if isinstance(lead, str) and lead.strip()]
            cand["submission_summary"] = ev.summary
            try:
                cand["proposed_mechanisms"] = st.labels(proposal.get("mechanisms", []))
            except ValueError as exc:
                return self._repair(ctx, cand, str(exc), "rejected")
            cand["outcome"] = str(proposal.get("outcome", "submitted"))
            cand["selected_trial"] = proposal.get("selected_trial")
            cand["mechanism_rationale"] = str(proposal.get("mechanism_rationale", ""))

            cand["paradigm_family"] = str(proposal.get("paradigm_family") or cand["paradigm_family"])[:64]
        cand["proposal_path"] = str(ev.task.dir / "proposal.json")
        cand["derivation_path"] = str(ev.task.dir / "derivation.md")
        # A repair diff alone can hide a violation introduced by the first submission.
        cand.setdefault("base_commit", ev.commit.base_commit)
        cand["head_commit"] = ev.commit.head_commit
        cand["patch_path"] = str(ev.commit.patch_path or "")
        cand["verification_retries"] = 0
        if cand.get("outcome") == "disproved" and cand.get("mechanism_rationale", "").strip():
            cand["stage"] = "disproved"
            return None
        cand["stage"] = "verifying"
        # Refill the coding slot while the review is running, even under a finite candidate budget.
        return self._pump(ctx, review=self._verifier_task(ctx, cand))

    def _verifier_task(self, ctx: ContextProtocol, cand: Mapping[str, Any], error: str = "") -> Task:
        return Task(
            kind="agent",
            name="verifier",
            role="verifier",
            title=f"独立核验白盒机理、数据边界与微调 · {cand['id']}",
            brief=briefs.verifier_brief(ctx, cand, error),
            deliverables=["verification.json"],
            meta={"cand": cand["id"], "code_task": cand["code_task"]},
        )

    def _handle_verifier(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        cand = s["candidates"][ev.task.meta["cand"]]
        if cand["stage"] != "verifying" or ev.task.meta["code_task"] != cand["code_task"]:
            return None
        cand["verifier_task"] = ev.task.id
        try:
            if isinstance(ev, TaskFailed):
                raise ValueError(str(ev.error))
            result = st.verification_result(ev.json("verification.json"))
        except ValueError as exc:
            cand["error_hint"] = str(exc)
            if cand["verification_retries"] < s["cfg"]["max_repair"]:
                cand["verification_retries"] += 1
                return [self._verifier_task(ctx, cand, str(exc))]
            cand["stage"] = "failed"
            return None

        cand["verification_reason"] = result.pop("reason")
        if not result.pop("ok"):
            return self._repair(ctx, cand, cand["verification_reason"], "rejected")
        cand.update(result, stage="ready_eval", error_hint="")
        st.register_tags(s, result["mechanisms"])
        cand["verifier_allow_deepen"] = cand["allow_deepen"]
        return None

    def _repair(
        self, ctx: ContextProtocol, cand: dict[str, Any], error: str, failure_stage: str
    ) -> list[Action] | None:
        cand["error_hint"] = error[:800]
        cand["is_pure_whitebox"] = False
        cand["is_stepping_stone"] = False
        if cand["repairs"] >= ctx.state["cfg"]["max_repair"]:
            cand["stage"] = failure_stage
            return None
        cand["repairs"] += 1
        cand["stage"] = "repair_pending"
        return None

    def _make_repair_explore_task(self, ctx: ContextProtocol, cand: Mapping[str, Any], err_txt: str) -> Task:
        cid = str(cand["id"])
        p_task = str(cand["code_task"])
        return Task(
            kind="agent",
            name="explore",
            role="explorer",
            title=f"白盒候选返修 · {cid} (第{cand['repairs']}次)",
            brief=_explorer_order(ctx, cand, repair_error=err_txt),
            deliverables=[
                "proposal.json",
                {"path": "derivation.md", "kind": "markdown", "label": "白盒数学推导"},
            ],
            workdir={"from": f"task:{p_task}", "parents": [p_task]},
            meta={
                "cand": cid,
                "direction": cand["direction_id"],
                "mode": cand["mode"],
                "parent": cand["git_parent"],
                "hypothesis": cand["hypothesis"],
            },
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
            name="eval_baseline" if cid == "M000" else "evaluate",
            title=f"客观三集评测 (Train/Valid/Test) · {cid} ({cand.get('change_tag')})",
            argv=["$GROVE_PYTHON", str(script), "--spec", str(spec_path), "--out", str(out_json)],
            workdir={"from": "HEAD" if cid == "M000" else f"task:{cand['code_task']}"},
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
            return self._repair(ctx, cand, f"Evaluation runtime error:\n{err}", "failed")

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

        if cand.get("is_pure_whitebox"):
            self._update_stagnation_and_elites(s, cand, prev_global_best, m_dir=m_dir, m_scale=m_scale)
        _decide_branch(s, cand)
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
                    "is_pure_whitebox": bool(cand.get("is_pure_whitebox")),
                    "is_stepping_stone": bool(cand.get("is_stepping_stone")),
                    "is_micro_tweak": cand["is_micro_tweak"],
                    "allow_deepen": cand["allow_deepen"],
                    "checklist_passed": cand["checklist_passed"],
                },
            ),
        )
        if cand.get("is_stepping_stone"):
            ctx.headline(
                f"渐进白盒跳板 {cand['id']} [{cand.get('change_tag')}]: "
                f"Valid={charter.fmt_db(cand.get('nmse_db'))} (待剥离黑盒: {cand.get('remaining_blackbox', '')[:48]})"
            )
            return
        best = st.best_whitebox_cand(s, by_split="valid")
        if best and best["id"] == cand["id"]:
            t_db = st.cand_split_db(cand, "test", m_scale)
            t_gain = cand.get("test_gain_db_vs_m000")
            t_txt = f", Test={charter.fmt_db(t_db)}" if t_db is not None else ""
            g_val = t_gain if scoring.is_num(t_gain) else cand.get("gain_db_vs_m000")
            g_txt = f" (相对 M000 {float(g_val):+.2f} dB)" if scoring.is_num(g_val) else ""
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
            sig_jump = prev_dir_best is None or scoring.is_significant_gain(
                raw_v, prev_dir_best, direction=m_dir, scale=m_scale, min_gain_db=min_step
            )
            if prev_dir_best is None or scoring.is_better(raw_v, prev_dir_best, direction=m_dir):
                d_obj["best_cand_id"] = str(cand["id"])
                d_obj["best_metric"] = raw_v
                d_obj["best_db"] = cand.get("nmse_db")
                d_obj["best_gain_db"] = cand.get("gain_db_vs_m000")
                d_obj["best_test_metric"] = st.cand_split_raw(cand, "test")
                d_obj["best_test_db"] = st.cand_split_db(cand, "test", m_scale)
                d_obj["best_test_gain_db"] = cand.get("test_gain_db_vs_m000")
            if sig_jump:
                d_obj["stagnant_streak"] = 0
                cand["is_breakthrough"] = True
            else:
                d_obj["stagnant_streak"] = int(d_obj.get("stagnant_streak") or 0) + 1

            if int(d_obj.get("stagnant_streak") or 0) == int(s["cfg"]["stagnation_patience"]):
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
        if st.target_met(s):
            s["closing"] = True

    def _handle_critic(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        s["last_critic_eval_seq"] = ev.task.meta["eval_seq"]
        if isinstance(ev, TaskFailed):
            return None
        rev_md = ev.task.dir / "strategic_review.md"
        dec = ev.json("review_decision.json", default={})
        if not isinstance(dec, Mapping):
            dec = {}
        if not isinstance(dec.get("new_directions", []), list) or not isinstance(
            dec.get("retire_directions", []), list
        ):
            dec = {}

        try:
            st.register_tags(s, st.labels(dec.get("mechanisms", [])), dec.get("mechanism_aliases"))
        except ValueError as exc:
            return [Attention(f"Critic 机理分类无效：{exc}")]
        new_dirs = [nd for nd in dec.get("new_directions") or () if _valid_direction(nd)]
        available = len(islands.active_directions(s)) + len(new_dirs) - s["cfg"]["num_directions"]
        retired_ids: list[str] = []
        for item in dec.get("retire_directions") or ():
            if not isinstance(item, Mapping):
                continue
            did = str(item.get("direction_id") or "").strip()
            d_obj = s["directions"].get(did)
            if d_obj and d_obj.get("status") == "active" and len(retired_ids) < available:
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

        s["recommendations"] = [r for r in s["recommendations"] if r["direction_id"] not in retired_ids]
        spawned_ids = [_add_direction(s, nd) for nd in new_dirs]
        orders = dec.get("recommendations", [])
        added = islands.enqueue(s, orders if isinstance(orders, list) else [], source="critic")

        s["seq"]["critic"] = int(s["seq"]["critic"]) + 1
        raw_rid = str((ev.task.meta or {}).get("critic") or "").strip()
        rid = raw_rid if raw_rid.startswith("R") else f"R{s['seq']['critic']:02d}"
        reviews_dir = ctx.paths.work_dir / "commons" / "critic_reviews"
        reviews_dir.mkdir(parents=True, exist_ok=True)
        review_rel = ""
        if rev_md.is_file():
            md_text = rev_md.read_text(encoding="utf-8", errors="ignore")
            (ctx.paths.work_dir / "commons" / "strategic_review.md").write_text(md_text, encoding="utf-8")
            (reviews_dir / f"{rid}.md").write_text(md_text, encoding="utf-8")
            review_rel = f"commons/critic_reviews/{rid}.md"
        dec_src = ev.task.dir / "review_decision.json"
        if dec_src.is_file():
            (reviews_dir / f"{rid}_decision.json").write_bytes(dec_src.read_bytes())

        s["critic_runs"].append(
            {
                "id": rid,
                "task_id": ev.task.id,
                "eval_seq": int(s["seq"]["eval"]),
                "stopped_branches": list((ev.task.meta or {}).get("stopped_branches") or ()),
                "recommendations_added": added,
                "retired": retired_ids,
                "spawned": spawned_ids,
                "diagnosis": str(dec.get("bottleneck_diagnosis") or "")[:240],
                "review_file": review_rel,
            }
        )
        return None

    def _handle_reporter(self, ctx: ContextProtocol, ev: TaskDone | TaskFailed) -> list[Action] | None:
        s = ctx.state
        if isinstance(ev, TaskFailed):
            return [Attention(f"白盒报告生成失败：{ev.error}")]
        report = ev.task.dir / "milestone.md"
        if not report.is_file() or not report.read_text(encoding="utf-8").strip():
            return [Attention("reporter 未返回完整的 milestone.md。")]
        (ctx.paths.work_dir / "FINAL_WHITEBOX_ALGORITHM.md").write_bytes(report.read_bytes())
        best = st.authoritative_champion_cand(s)
        m_name, _, m_scale = st.resolved_metric_info(s)
        hit = st.target_met(s)
        status = {True: "已达标", False: "未达标", None: "未设数值目标"}[hit]
        if best:
            t_raw = st.cand_split_raw(best, "test")
            t_db = st.cand_split_db(best, "test", m_scale)
            v_db = charter.fmt_db(best.get("nmse_db"))
            tr_db = charter.fmt_db(st.cand_split_db(best, "train", m_scale))
            if t_raw is not None:
                t_gain = best.get("test_gain_db_vs_m000")
                g_str = f"，Test 相对神经网络增益 {float(t_gain):+.2f} dB" if scoring.is_num(t_gain) else ""
                verdict_part = (
                    f"最终 Test {m_name}={charter.fmt_num(t_raw)} ({charter.fmt_db(t_db)}){g_str} "
                    f"[Valid={v_db}, Train={tr_db}]"
                )
            else:
                g_val = best.get("gain_db_vs_m000")
                g_str = f"，超越神经网络 {float(g_val):+.2f} dB" if scoring.is_num(g_val) else ""
                verdict_part = f"Valid {m_name}={charter.fmt_num(best['raw_metric'])} ({v_db}){g_str}"
            summary = (
                f"XAI 搜索结束（{status}），最佳白盒方案 {best['id']} ({best.get('change_tag')}) "
                f"{verdict_part}（显式常数 {best.get('n_white_params', 0)} 个）。"
            )
            return [Finish("completed", summary=summary, task_id=str(best["code_task"]))]
        return [Finish("completed", summary=f"XAI 搜索结束（{status}），无通过核验且完成评测的白盒候选。")]

    def _pump(self, ctx: ContextProtocol, *, review: Task | None = None) -> list[Action]:
        s = ctx.state
        if s.get("phase") != "search":
            return []

        actions: list[Action] = [review] if review else []
        m0 = s["candidates"]["M000"]
        b_active = ctx.tasks.list(name="eval_baseline", status=("ready", "running"))
        if not b_active and not scoring.is_num(m0.get("raw_metric")) and m0.get("stage") != "failed":
            actions.append(self._build_eval_task(ctx, m0))

        actions.extend(self._schedule_evaluations(ctx))
        actions.extend(self._schedule_explorers(ctx))
        limit = s["cfg"]["max_candidates"]
        closing = s["closing"] or (limit and s["seq"]["cand"] >= limit)
        need_c, c_reason = islands.needs_critic_intervention(s)
        if not closing and not need_c:
            need_c, c_reason = islands.needs_assignment_refill(s)
        if not closing and need_c and not ctx.tasks.list(name="critic", status=("ready", "running")):
            s["last_planning_cand"] = s["seq"]["cand"]
            flagged = s["pending_branch_reviews"]
            s["pending_branch_reviews"] = []
            next_rid = f"R{int(s['seq']['critic']) + 1:02d}"
            actions.append(
                Task(
                    kind="agent",
                    name="critic",
                    role="critic",
                    title=f"{next_rid} · 全局瓶颈审视、淘汰局部最优与新方向挖掘",
                    brief=briefs.critic_brief(ctx, c_reason),
                    meta={"critic": next_rid, "stopped_branches": flagged, "eval_seq": s["seq"]["eval"]},
                    deliverables=[
                        "review_decision.json",
                        {"path": "strategic_review.md", "kind": "markdown", "label": "瓶颈审视与新方向蓝图"},
                    ],
                )
            )

        if closing:
            return actions + self._pump_closing(ctx, actions_scheduled=bool(actions))
        if not actions and not ctx.tasks.list(status=("ready", "running")):
            if not s["seq"]["eval"]:
                if any(c["stage"] == "disproved" for c in s["candidates"].values()):
                    return self._pump_closing(ctx, actions_scheduled=False)
                return [Attention("首批候选均未取得有效成绩。请检查审核和评测失败记录，修正后重试。")]
            s.pop("last_planning_cand", None)
            return [Attention("critic 未提供可派发的独立假设，请检查 review_decision.json 后恢复以重新规划。")]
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
        candidates = s["candidates"].values()
        free = max_conc - sum(c["stage"] == "coding" for c in candidates)
        out: list[Action] = []
        for cand in candidates:
            if cand["stage"] == "repair_pending" and len(out) < free:
                cand["stage"] = "coding"
                out.append(self._make_repair_explore_task(ctx, cand, cand["error_hint"]))
        while len(out) < free and not s["closing"]:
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

        order = plan["order"]
        s["recommendations"].remove(order)
        if mode == "deepen" and log_p in s["candidates"]:
            p_node = s["candidates"][log_p]
            p_node["deepen_children"] = int(p_node.get("deepen_children") or 0) + 1
        if mode == "paradigm_leap" and did in s["directions"]:
            d_obj = s["directions"][did]
            d_obj["leap_count"] = int(d_obj.get("leap_count") or 0) + 1
            d_obj["force_leap_ids"].clear()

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
            "hypothesis": order["hypothesis"],
            "assigned_by": order["source"],
            "leads": [],
            "stage": "coding",
            "title": f"{st.MODE_LABELS.get(mode, mode)} · {did}",
            "change_tag": f"{did} {mode}",
            "paradigm_family": str((s["directions"].get(did) or {}).get("family") or "whitebox"),
            "equation_summary": "",
            "physical_constants": [],
            "is_pure_whitebox": False,
            "is_stepping_stone": False,
            "remaining_blackbox": "",
            "is_micro_tweak": None,
            "allow_deepen": None,
            "n_white_params": 0,
            "mechanisms": [],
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
            "verifier_task": None,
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

        return Task(
            kind="agent",
            name="explore",
            role="explorer",
            title=f"{cid} · [{did}] 独立探索",
            brief=_explorer_order(ctx, cand),
            deliverables=[
                "proposal.json",
                {"path": "derivation.md", "kind": "markdown", "label": "白盒数学推导"},
            ],
            workdir=wdir,
            meta={"cand": cid, "direction": did, "mode": mode, "parent": git_p, "hypothesis": order["hypothesis"]},
        )

    def _pump_closing(self, ctx: ContextProtocol, *, actions_scheduled: bool) -> list[Action]:
        s = ctx.state
        s["closing"] = True
        if actions_scheduled:
            return []
        for name in ("explore", "verifier", "evaluate", "eval_baseline", "critic", "reporter"):
            if ctx.tasks.list(name=name, status=("ready", "running")):
                return []
        digest_path = ctx.paths.work_dir / "reports" / "final_digest.json"
        _write_json(digest_path, _final_digest(s))
        return [
            Task(
                kind="agent",
                name="reporter",
                role="reporter",
                title="生成最终 Test 验收纯白盒算法总报告",
                brief=briefs.reporter_brief(ctx, digest_path, is_final=True),
                deliverables=[
                    {"path": "milestone.md", "kind": "markdown", "label": "纯白盒三集验收总报告 (Test为准)"},
                    "digest.json",
                ],
            )
        ]
