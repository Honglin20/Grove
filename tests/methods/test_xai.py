"""Comprehensive unit, anti-stagnation, advisory-checklist, 3-split panel, and E2E tests for XAI (methods/xai)."""

from __future__ import annotations

import ast
import importlib.util
import json
import random
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from grove.api import TaskDone, TaskView
from grove.host.registry import get_host_adapter
from grove.host.templates import split_agent_frontmatter
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.runtime.orders import parse_order_header
from grove.runtime.run import RuntimeEngine
from grove.spec import HostName
from grove.web.canvas import place_panels
from grove.web.export import WebExporter
from grove.web.node_panels import load_node_panels
from grove.web.payload import build_run_payload
from grove.web.tradeoff import build_tradeoff, build_tradeoff_views
from grove.web.trend import measured_of

REPO_ROOT = Path(__file__).resolve().parents[2]
XAI_DIR = REPO_ROOT / "methods" / "xai"
EXAMPLE_DIR = REPO_ROOT / "examples" / "xai-synthetic"


def _load_xai_sub(name: str) -> Any:
    loaded = load_method(REPO_ROOT, "xai")
    pkg = loaded.method_cls.__module__.rsplit(".", 1)[0]
    full = f"{pkg}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, XAI_DIR / f"{name.replace('.', '/')}.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    mod.__package__ = pkg
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


def _git_commit_all(repo: Path, msg: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)


# Pure white-box estimators for xai-synthetic progression:
# 1) Local-optimum 1D linear interpolator (~ -8 dB Test)
LOCAL_OPT_1D_CODE = '''"""Simple 1D separable pilot interpolator (local optimum trap)."""

from __future__ import annotations

import numpy as np


def estimate_channel(y_obs: np.ndarray, pilot_mask: np.ndarray, x_pilot: np.ndarray, noise_var: float) -> np.ndarray:
    ls = np.where(pilot_mask > 0.5, y_obs / (x_pilot + 1e-12), 0.0)
    f_idx = np.arange(y_obs.shape[0], dtype=np.float64)
    t_idx = np.arange(y_obs.shape[1], dtype=np.float64)
    kf = np.exp(-0.18 * np.abs(f_idx[:, None] - f_idx[None, :]))
    kt = np.exp(-0.22 * np.abs(t_idx[:, None] - t_idx[None, :]))
    return (kf @ (ls * pilot_mask) @ kt) / ((kf @ pilot_mask @ kt) + max(noise_var, 1e-4))
'''

# 2) Illegal black-box neural attempt (should be rejected by the independent verifier and repaired!)
ILLEGAL_NN_CODE = '''"""Illegal black-box neural network candidate."""

import torch.nn as nn


class FakeNet(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.fc = nn.Linear(32, 32)
'''

# 3) Winning 2D Bandlimited Subspace LMMSE + 4-Round Soft-Virtual-Pilot Closed-Loop Pure White-Box Algorithm!
WINNING_WHITEBOX_CODE = '''"""Pure White-Box 2D Bandlimited Subspace LMMSE + Closed-Loop Virtual-Pilot Estimator."""

from __future__ import annotations

import numpy as np

QPSK = np.array([1 + 1j, 1 - 1j, -1 + 1j, -1 - 1j], dtype=np.complex128) / np.sqrt(2.0)


def _bandlimited_2d_basis(
    n_f: int, n_t: int, max_tau: float = 5.6, max_dop: float = 0.36
) -> tuple[np.ndarray, np.ndarray]:
    """Construct exact 2D bandlimited delay-Doppler covariance prior via continuous sinc integration."""
    df = np.arange(n_f, dtype=np.float64)[:, None] - np.arange(n_f, dtype=np.float64)[None, :]
    dt = np.arange(n_t, dtype=np.float64)[:, None] - np.arange(n_t, dtype=np.float64)[None, :]
    # Bandlimited asymmetric delay [0, max_tau] and symmetric Doppler [-max_dop, +max_dop]
    r_f = np.where(
        np.abs(df) < 1e-9,
        1.0 + 0j,
        (1.0 - np.exp(-2j * np.pi * max_tau * df / float(n_f))) / (2j * np.pi * max_tau * df / float(n_f)),
    )
    r_t = np.sinc(2.0 * max_dop * dt / float(n_t)).astype(np.complex128)
    return r_f, r_t


_RF, _RT = _bandlimited_2d_basis(32, 8)
_R_FULL = np.kron(_RF, _RT)  # (256, 256) exact joint 2D prior covariance


def _weighted_2d_mmse(z_obs: np.ndarray, prec_weights: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Exact 2D joint LMMSE with per-element reliability precision weights and posterior error variance."""
    n_f, n_t = z_obs.shape
    w_vec = prec_weights.reshape(-1)
    z_vec = z_obs.reshape(-1)
    # Woodbury / posterior precision form: C_post = R - R W^{1/2} (I + W^{1/2} R W^{1/2})^{-1} W^{1/2} R
    sqrt_w = np.sqrt(np.maximum(w_vec, 0.0))
    rw = _R_FULL * sqrt_w[None, :]
    gram = (sqrt_w[:, None] * rw) + np.eye(n_f * n_t, dtype=np.complex128)
    inv_term = np.linalg.solve(gram, sqrt_w * z_vec)
    h_vec = rw @ inv_term
    # Diagonal posterior channel estimation error variance sigma_h^2
    k_mat = np.linalg.solve(gram, (sqrt_w[:, None] * _R_FULL.conj().T))
    post_var = np.maximum(1e-6, np.real(np.diag(_R_FULL) - np.sum(rw * k_mat.T, axis=1)))
    return h_vec.reshape(n_f, n_t), post_var.reshape(n_f, n_t)


def estimate_channel(y_obs: np.ndarray, pilot_mask: np.ndarray, x_pilot: np.ndarray, noise_var: float) -> np.ndarray:
    """4-iteration closed-loop soft-virtual-pilot + robust Huber-gated 2D joint MMSE white-box estimator."""
    sigma2 = max(float(noise_var), 1e-5)
    z_p = np.where(pilot_mask > 0.5, y_obs / (x_pilot + 1e-15), 0.0)
    w_p = np.where(pilot_mask > 0.5, 1.0 / sigma2, 0.0)
    h_hat, sig_h2 = _weighted_2d_mmse(z_p, w_p)

    # Closed-loop data-aided refinement using exact QPSK MMSE posterior soft virtual pilots & outlier downweighting
    for it in range(4):
        eff_var = sigma2 + sig_h2
        # Soft symbol posterior over QPSK constellation: P(s | y, h_hat) propto exp(-|y - h_hat * s|^2 / eff_var)
        diff2 = np.abs(y_obs[:, :, None] - h_hat[:, :, None] * QPSK[None, None, :]) ** 2
        logits = -diff2 / np.maximum(eff_var[:, :, None], 1e-6)
        logits -= np.max(logits, axis=2, keepdims=True)
        probs = np.exp(logits)
        probs /= np.sum(probs, axis=2, keepdims=True)

        x_soft = np.sum(probs * QPSK[None, None, :], axis=2)
        v_x = np.maximum(0.0, 1.0 - np.abs(x_soft) ** 2)

        # Robust Student-t / Huber outlier precision gating against impulsive noise
        resid2 = np.abs(y_obs - h_hat * x_soft) ** 2
        robust_w = 4.0 / (3.0 + resid2 / np.maximum(eff_var, 1e-6))

        abs_x2 = np.abs(x_soft) ** 2
        z_virt = np.where(pilot_mask > 0.5, y_obs / (x_pilot + 1e-15), (y_obs * np.conj(x_soft)) / (abs_x2 + 1e-6))
        var_virt = (sigma2 + (np.abs(h_hat) ** 2 + sig_h2) * v_x) / np.maximum(abs_x2, 0.15)
        damp = 0.45 + 0.15 * it
        w_all = np.where(pilot_mask > 0.5, robust_w / sigma2, damp * robust_w * (abs_x2 > 0.25) / var_virt)
        h_hat, sig_h2 = _weighted_2d_mmse(z_virt, w_all)

    return h_hat
'''


def test_xai_manifest_purity_references_and_host_compilation() -> None:
    loaded = load_method(REPO_ROOT, "xai")
    assert loaded.name == "xai"
    assert loaded.spec == "3.2"
    assert "references_policy" in loaded.inputs_schema
    assert loaded.inputs_schema["references_policy"]["default"] == "always"
    assert loaded.inputs_schema["max_whitebox_params"]["default"] == 0
    assert loaded.inputs_schema["require_beat_baseline"]["default"] is False

    # Method root Python files must strictly import only Python stdlib, grove.api, and relative modules
    allowed_roots = set(sys.stdlib_module_names) | {"__future__", "grove"}
    violations: list[str] = []
    for py_path in sorted(XAI_DIR.glob("*.py")):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".", 1)[0]
                    if top not in allowed_roots or (top == "grove" and alias.name != "grove.api"):
                        violations.append(f"{py_path.name}:{node.lineno} forbidden import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".", 1)[0]
                if top not in allowed_roots or (top == "grove" and node.module != "grove.api"):
                    violations.append(f"{py_path.name}:{node.lineno} forbidden from-import {node.module}")
    assert not violations, "\n".join(violations)

    # Verify all 6 references files carry anti-anchoring banner
    ref_files = sorted((XAI_DIR / "references").glob("*.md"))
    assert len(ref_files) == 6
    for rf in ref_files:
        txt = rf.read_text(encoding="utf-8")
        assert "ANTI-ANCHORING" in txt, rf.name

    assert {p.name for p in (XAI_DIR / "scripts").glob("*.py")} == {"run_eval.py"}
    assert len(loaded.agent_files) == 5
    for host in (HostName.CLAUDE, HostName.CODEX, HostName.OPENCODE):
        adapter = get_host_adapter(host)
        roles = loaded.agent_files
        for role_name, src in roles.items() if isinstance(roles, dict) else [(p.stem, p) for p in roles]:
            parsed = split_agent_frontmatter(src.read_text(encoding="utf-8"), fallback_name=role_name)
            assert parsed.raw_frontmatter.get("inherit_claude_tools") is True
            if role_name != "verifier":
                assert "WebSearch" in parsed.neutral_tools
            compiled = adapter.compile_agent_markdown("xai", parsed)
            assert parsed.role_name in compiled


def _review(*, micro: bool = False, equation: str = "h = Ry") -> dict[str, Any]:
    st = _load_xai_sub("state")
    return {
        "ok": True,
        "reason": "same operator, updated noise floor" if micro else "analytic estimator verified",
        "is_micro_tweak": micro,
        "allow_deepen": not micro,
        "equation_summary": equation,
        "mechanisms": ["adaptive projection", "new mechanism"],
        "physical_constants": [{"name": "sigma", "value": 0.1, "meaning": "noise"}],
        "checklist": {k: not micro or k not in ("not_micro_tweak", "escaped_plateau") for k in st.CHECKLIST},
    }


def test_verification_format_does_not_default_to_success() -> None:
    st = _load_xai_sub("state")
    accepted = st.verification_result(_review(micro=True))
    assert accepted["checklist_passed"] == 3 and accepted["n_white_params"] == 1
    for invalid in (
        _review() | {"is_stepping_stone": True},
        _review() | {"remaining_blackbox": "teacher"},
        None,
        {},
        {"ok": "false"},
        {"ok": False},
        _review() | {"is_micro_tweak": True},
        _review() | {"mechanisms": [2]},
        _review() | {"physical_constants": [42]},
    ):
        with pytest.raises(ValueError):
            st.verification_result(invalid)
    for field in ("pure_whitebox", "train_only_calibrated"):
        review = _review()
        review["checklist"][field] = False
        with pytest.raises(ValueError):
            st.verification_result(review)


def test_scout_contract_preserves_boundaries_and_split_argv(tmp_path: Path) -> None:
    flow = _load_xai_sub("flow")
    cfg = flow.st.normalize_cfg({"num_directions": 2, "max_concurrent_explorers": 2, "fixed_paths": ["evaluate.py"]})
    raw = {
        "split_eval_cmds": {key: ["score", key] for key in ("train", "val", "test")},
        "seed_directions": [{"title": key, "hypothesis": key} for key in ("A", "B")],
        "fixed_paths": ["loader.py"],
        "editable_paths": ["model.py"],
    }
    normalized = flow._scout_contract(raw, cfg, tmp_path)
    assert normalized["split_eval_cmds"]["valid"] == ["score", "val"]
    assert normalized["fixed_paths"] == ["evaluate.py", "loader.py"]
    for bad in (
        {"editable_paths": ["evaluate.py"]},
        {"editable_paths": ["../other"]},
        {"editable_paths": [".grove/data"]},
        {"primary_direction": "wrong"},
        {"eval_cmd": "shell"},
        {"split_eval_cmds": {"train": ["score"]}},
        {"seed_directions": []},
    ):
        with pytest.raises(ValueError):
            flow._scout_contract(raw | bad, cfg, tmp_path)


@pytest.mark.parametrize("explicit", [False, True])
def test_eval_child_thread_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, explicit: bool) -> None:
    for key, value in (("OPENBLAS_NUM_THREADS", "3"), ("OMP_NUM_THREADS", "2")):
        if explicit:
            monkeypatch.setenv(key, value)
        else:
            monkeypatch.delenv(key, raising=False)
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import json, os, sys\n"
        "a,b = (int(os.environ[k]) for k in ('OPENBLAS_NUM_THREADS', 'OMP_NUM_THREADS'))\n"
        "print(json.dumps({'nmse': {'train': a, 'valid': b, 'test': 7}[sys.argv[1]]}))\n",
        encoding="utf-8",
    )
    spec = tmp_path / "spec.json"
    out = tmp_path / "out.json"
    spec.write_text(
        json.dumps(
            {
                "worktree": str(tmp_path),
                "out_dir": str(tmp_path / "metrics"),
                "eval_cmd": ["$GROVE_PYTHON", "probe.py", "{split}"],
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(
        [sys.executable, str(XAI_DIR / "scripts/run_eval.py"), "--spec", str(spec), "--out", str(out)],
        check=True,
        timeout=20,
    )
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["ok"], report
    assert (report["train_metric"], report["valid_metric"], report["test_metric"]) == (
        (3, 2, 7) if explicit else (1, 1, 7)
    )


def _portfolio(tmp_path: Path, directions: int = 4) -> tuple[Any, Any]:
    flow = _load_xai_sub("flow")
    state = flow.st.new_state({"num_directions": directions})
    flow._register_m000_slot(state)
    state["phase"] = "search"
    for i in range(directions):
        flow._add_direction(
            state,
            {
                "title": f"Direction {i}",
                "hypothesis": f"Primary {i}",
                "subhypotheses": [f"Alternative {i}", f"Reserve {i}"],
            },
        )
    ctx = SimpleNamespace(
        state=state,
        rng=random.Random(1),
        paths=SimpleNamespace(work_dir=tmp_path, project_dir=tmp_path, method_dir=XAI_DIR),
    )
    return flow, ctx


def _mark_done(cand: dict[str, Any], *, valid: float = 0.1, test: float = 0.2) -> None:
    cand.update(
        stage="done",
        code_task=f"task-{cand['id']}",
        is_pure_whitebox=True,
        allow_deepen=True,
        raw_metric=valid,
        valid_metric=valid,
        train_metric=0.05,
        test_metric=test,
        equation_summary=f"formula {cand['id']}",
    )


@pytest.mark.parametrize(
    ("policy", "epistemology", "visible"),
    [
        ("gated", "first_principles", False),
        ("gated", "open_literature", True),
        ("always", "first_principles", True),
        ("off", "open_literature", False),
    ],
)
def test_scout_research_is_optional_and_scoped_to_the_direction(tmp_path, policy, epistemology, visible):
    flow, ctx = _portfolio(tmp_path, directions=2)
    method = flow.Xai()
    state = ctx.state
    state["cfg"].update(references_policy=policy, max_concurrent_explorers=2)
    state["contract"] = {
        "editable_paths": ["predict.py"],
        "fixed_paths": ["score.py"],
        "hidden_test_paths": ["sealed/"],
        "trial_split": "train_holdout",
        "trial_notes": "Exclude rows 100-130",
    }
    state["mechanisms"] = ["UNVERIFIED_MECHANISM"]
    state["baseline_anatomy"] = "UNVERIFIED_REPORT"
    state["taboo_approaches"] = [{"reason": "UNVERIFIED_CEILING"}]
    for did, direction in state["directions"].items():
        direction.update(
            title="UNVERIFIED_DIAGNOSIS",
            short="UNVERIFIED",
            family="UNVERIFIED_FAMILY",
            epistemology=epistemology,
            inspired_refs=[f"UNVERIFIED_RECIPE_{did}"],
        )
    # No shared report or helpers are required to dispatch. A repair retains its original question.
    tasks = method._schedule_explorers(ctx)
    assert len(tasks) == 2
    cand = state["candidates"][tasks[0].meta["cand"]]
    cand.update(stage="verifying", code_task="snapshot")
    tasks.append(method._make_repair_explore_task(ctx, cand, "Fix dtype"))
    tasks.extend(method._schedule_explorers(ctx))
    assert len(tasks) == 4
    assert tasks[2].workdir["from"] == "task:snapshot"
    for task in tasks:
        did = task.meta["direction"]
        order = task.brief
        assert "UNVERIFIED" not in task.title + order
        question = tmp_path / "commons" / "questions" / f"{task.meta['cand']}.json"
        hint = json.loads(question.read_text(encoding="utf-8"))
        assert hint["hypothesis"] == state["candidates"][task.meta["cand"]]["hypothesis"]
        assert str(question) in order and hint["hypothesis"] not in order
        assert all(key in order for key in ("predict.py", "score.py", "sealed/", "Exclude rows 100-130"))
        assert "You may skip all shared research" in order and "problem_anatomy.md" in order
        assert "ignore this question, change direction" in order and "Choose any technical path or references" in order
        route = tmp_path / "commons" / "refs" / f"{did}.json"
        assert (str(route) in order) is visible
        if visible:
            assert json.loads(route.read_text(encoding="utf-8")) == {"inspired_refs": [f"UNVERIFIED_RECIPE_{did}"]}
        else:
            assert not route.exists()
            assert "Optional references:" not in order


def test_xai_role_instructions_support_independent_counterevidence(tmp_path):
    flow, ctx = _portfolio(tmp_path)
    roles = XAI_DIR / "agents"
    scout = (roles / "scout.md").read_text(encoding="utf-8")
    explorer = (roles / "explorer.md").read_text(encoding="utf-8")
    assert "All shared research is optional" in explorer
    assert "counterexample" in explorer and "disproved" in explorer
    assert "independent control" in (roles / "critic.md").read_text(encoding="utf-8")
    assert "Skipping optional research" in (roles / "verifier.md").read_text(encoding="utf-8")
    assert "if your leading interpretation is false" in scout
    sample = json.loads(scout.split("```json")[1].split("```")[0])
    cfg = dict(ctx.state["cfg"], num_directions=2, max_concurrent_explorers=3)
    contract = flow._scout_contract(sample, cfg, tmp_path)
    assert contract["mechanisms"] == []
    assert all(d["hypothesis"].endswith("?") for d in contract["seed_directions"])
    assert "Check disproved nodes" in flow.briefs.critic_brief(ctx, "conflicting evidence")


def test_six_parallel_orders_are_unique_and_refill_while_verifying(tmp_path: Path) -> None:
    flow, ctx = _portfolio(tmp_path)
    method = flow.Xai()
    state = ctx.state
    assert state["cfg"]["max_deepen_streak"] == 100
    first = method._schedule_explorers(ctx)
    assert len(first) == 6
    assert len({t.meta["direction"] for t in first[:4]}) == 4
    assert len({t.meta["hypothesis"] for t in first}) == 6
    assert all(t.workdir["from"] == "HEAD" and t.meta["mode"] == "genesis" for t in first)
    assert all(t.meta["hypothesis"] not in t.brief and "plateaued at pending" not in t.brief for t in first)
    assert method._schedule_explorers(ctx) == []
    assert flow.islands.enqueue(state, [{"direction_id": "D01", "hypothesis": " PRIMARY   0 "}], source="critic") == 0
    state["candidates"]["C001"]["stage"] = "verifying"
    refill = method._schedule_explorers(ctx)
    assert len(refill) == 1 and refill[0].meta["hypothesis"] not in {t.meta["hypothesis"] for t in first}
    assert sum(c["stage"] == "coding" for c in state["candidates"].values()) == 6


def test_no_unrequested_fusion_even_if_foreign_mechanisms_are_complementary(tmp_path: Path) -> None:
    flow, ctx = _portfolio(tmp_path, directions=6)
    method = flow.Xai()
    for task in method._schedule_explorers(ctx):
        candidate = ctx.state["candidates"][task.meta["cand"]]
        _mark_done(candidate)
        candidate["mechanisms"] = [candidate["id"]]
    second = method._schedule_explorers(ctx)
    assert len(second) == 6 and all(task.meta["mode"] == "deepen" for task in second)


def test_critic_named_fusion_reserves_distinct_parents_and_stagnation_overrides(tmp_path: Path) -> None:
    flow, ctx = _portfolio(tmp_path, directions=6)
    method = flow.Xai()
    state = ctx.state
    first = method._schedule_explorers(ctx)
    for task in first:
        _mark_done(state["candidates"][task.meta["cand"]])
    recs = [
        {
            "direction_id": f"D{i:02d}",
            "parent_id": f"C{i:03d}",
            "hypothesis": f"Controlled test {i}",
            "inspired_by": ["C002"] if i == 1 else [],
        }
        for i in range(1, 7)
    ]
    (tmp_path / "review_decision.json").write_text(json.dumps({"recommendations": recs}), encoding="utf-8")
    review = TaskDone(
        TaskView(
            id="r",
            name="critic",
            kind="agent",
            status="done",
            dir=tmp_path,
            meta={"eval_seq": 6, "stopped_branches": []},
        )
    )
    method._handle_critic(ctx, review)
    second = method._schedule_explorers(ctx)
    assert len(second) == 6 and len({t.workdir["from"] for t in second}) == 6
    assert {t.workdir["from"] for t in second} == {f"task:task-C{i:03d}" for i in range(1, 7)}
    assert all(t.meta["hypothesis"].startswith("Controlled test") for t in second)
    assert second[0].meta["mode"] == "synthesis"
    assert state["candidates"]["C007"]["inspired_by"] == ["C002"]
    assert not flow.islands._eligible_deepen_parents(state, "D01")
    for task in second:
        _mark_done(state["candidates"][task.meta["cand"]])
    state["directions"]["D01"]["stagnant_streak"] = state["cfg"]["stagnation_patience"]
    assert flow.islands.enqueue(state, [recs[0] | {"hypothesis": "tempting but stale"}], source="critic") == 1
    reset = method._schedule_explorers(ctx)[0]
    assert reset.meta["mode"] == "paradigm_leap" and reset.workdir["from"] == "HEAD"
    assert reset.meta["hypothesis"] != "tempting but stale"


@pytest.mark.parametrize("allow", [True, False])
def test_micro_tweak_potential_is_independent_of_the_checklist(tmp_path: Path, allow: bool) -> None:
    flow, ctx = _portfolio(tmp_path, directions=2)
    state = ctx.state
    state["cfg"]["max_concurrent_explorers"] = 2
    method = flow.Xai()
    method._schedule_explorers(ctx)
    root = state["candidates"]["C001"]
    _mark_done(root)
    state["candidates"]["C002"]["stage"] = "evaluating"
    state["cfg"]["max_concurrent_explorers"] = 1
    task = method._schedule_explorers(ctx)[0]
    assert task.meta["parent"] == "C001"
    cand = state["candidates"]["C003"]
    cand.update(stage="verifying", code_task="work", verification_retries=0)
    verdict = _review(micro=True) | {"allow_deepen": allow}
    (tmp_path / "verification.json").write_text(json.dumps(verdict), encoding="utf-8")
    ev = TaskDone(
        TaskView(
            id="v",
            name="verifier",
            kind="agent",
            status="done",
            dir=tmp_path,
            meta={"cand": "C003", "code_task": "work"},
        )
    )
    method._handle_verifier(ctx, ev)
    assert cand["stage"] == "ready_eval" and cand["is_micro_tweak"]
    assert not cand["basin_exhausted"] and not root["basin_exhausted"]
    assert not flow.islands.needs_critic_intervention(state)[0]
    state["seq"]["eval"] = state["last_critic_eval_seq"] = 1
    cand.update(stage="done", raw_metric=0.09, parent_delta_db=0.04)
    flow._decide_branch(state, cand)
    assert cand["basin_exhausted"] is not allow and not root["basin_exhausted"]
    assert flow.islands.needs_critic_intervention(state)[0] is not allow
    next_order = method._schedule_explorers(ctx)[0]
    if allow:
        assert next_order.workdir["from"] == "task:work"
        history = flow.briefs._review_history(state, state["candidates"]["C004"])
        assert "M000 -> C001 -> C003 -> C004" in history
        assert "Consecutive prior micro-tweaks on this path: 1" in history and "0.04 dB" in history
    else:
        assert next_order.workdir["from"] == "HEAD" and next_order.meta["mode"] == "paradigm_leap"
        assert {"C001", "C003"} <= set(state["candidates"]["C004"]["avoid_ids"])


def test_report_distinguishes_valid_and_test_winners(tmp_path: Path) -> None:
    flow, ctx = _portfolio(tmp_path)
    flow.Xai()._schedule_explorers(ctx)
    _mark_done(ctx.state["candidates"]["C001"], valid=0.01, test=0.1)
    _mark_done(ctx.state["candidates"]["C002"], valid=0.1, test=0.01)
    digest = flow._final_digest(ctx.state)
    assert digest["global_best_whitebox"]["id"] == "C001"
    assert digest["champion_id"] == digest["best_on_test_whitebox"]["id"] == "C002"


def _exercise_live_trials(engine, run_id, tid, run_dir, wdir, code):
    model = wdir / "model.py"
    argv = ["$GROVE_PYTHON", str(XAI_DIR / "scripts/run_eval.py")]
    for n, source in enumerate([code, LOCAL_OPT_1D_CODE, LOCAL_OPT_1D_CODE + "\n# repeat\n", code + "\n# again\n"], 1):
        model.write_text(source, encoding="utf-8")
        job = engine.watch_subprocess(
            run_id,
            tid,
            argv=[*argv, "--trial", "C002", "--change", f"controlled test {n}", "--reason", "check edge bias"],
            timeout=25,
        )
        assert job["terminal"], job
        trials = run_dir / "work/trials/C002.json"
        assert trials.exists(), job
        report = json.loads(trials.read_text(encoding="utf-8"))
        assert report["best_trial"] == 1 and report["count"] == n, (job, report)
        assert report["rows"][-1]["review"] == (n >= 2)
        payload = build_run_payload(run_dir)
        node = next(item for item in payload["nodes"] if item["id"] == "C002")
        assert node["trials"]["count"] == n and node["state"] == "running"
        assert node["trials"]["best"] == report["rows"][0]["score"]
        panels = load_node_panels(run_dir, "C002")
        assert not panels["issues"], panels["issues"]
        assert [p["id"] for p in panels["panels"][:2]] == ["trial-curve", "trial-history"]
        assert f"controlled test {n}" in panels["panels"][1]["html"]
        ledger = json.loads((run_dir / "work/commons/ledger.json").read_text(encoding="utf-8"))
        assert ledger["nodes"]["C002"]["stage"] == "coding" and not ledger["critic_runs"]
    assert report["rows"][1]["gain"] < 0 and report["rows"][2]["review"]
    native = ["$GROVE_PYTHON", "evaluate.py"]
    for split in ("train", "valid", "train"):
        job = engine.watch_subprocess(run_id, tid, argv=[*native, f"--split={split}"], timeout=35)
        assert job["terminal"], job
    for blocked in ([*native, "--split", "test"], native, [*argv, "--spec", "fake.json"]):
        with pytest.raises(ValueError, match="Test"):
            engine.watch_subprocess(run_id, tid, argv=blocked, timeout=5)
    report = json.loads(trials.read_text(encoding="utf-8"))
    assert (report["train_count"], report["valid_count"], report["count"]) == (2, 5, 7), report
    assert all(row.get("score") is not None for row in report["rows"])
    assert "best" not in report["rows"][-1] and report["best_trial"] == 1
    panels = load_node_panels(run_dir, "C002")
    assert not panels["issues"] and "Train 实测" in panels["panels"][0]["html"]
    job = engine.watch_subprocess(run_id, tid, argv=[*argv, "--restore-best", "C002"], timeout=20)
    assert job["terminal"] and model.read_text(encoding="utf-8") == code, job


def test_xai_end_to_end_runtime_surpasses_neural_baseline_on_test_with_3split_panels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "xai_wireless_proj"
    shutil.copytree(EXAMPLE_DIR, proj)

    cfg = yaml.safe_load((proj / "grove.yml").read_text(encoding="utf-8"))
    cfg["inputs"]["num_directions"] = 2
    cfg["inputs"]["max_concurrent_explorers"] = 2
    cfg["inputs"]["trial_review_every"] = 2
    cfg["inputs"]["max_candidates"] = 5
    cfg["inputs"]["stagnation_patience"] = 2
    # Beating the neural baseline alone must not satisfy a stricter user objective.
    cfg["inputs"]["target_metric"] = 0.0001
    cfg["inputs"]["max_deepen_streak"] = 1
    cfg["inputs"]["critic_every"] = 2
    (proj / "grove.yml").write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "xai@grove.local"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "XAI Test"], cwd=proj, check=True, capture_output=True)
    _git_commit_all(proj, "initial wireless synthetic baseline with train/valid/test splits")

    eval_bytes_before = (proj / "evaluate.py").read_bytes()

    engine = RuntimeEngine(proj)
    started = engine.start_or_resume()
    run_id = started["run_id"]
    run_dir = proj / ".grove" / "runs" / run_id

    injected_blackbox_once = False
    seen_first_principles_with_refs = False
    seen_open_lit_with_refs = False
    seen_test_visible_in_brief = False
    rejected = False
    retry_verification = True
    reviewed = set()

    deadline = time.monotonic() + 240.0
    while time.monotonic() < deadline:
        nxt = engine.next_step(run_id)
        if nxt.get("finished") or nxt.get("status") == "finished":
            break
        assert "attention" not in str(nxt.get("status", "")).lower(), (nxt, engine.get_status(run_id))
        if not nxt.get("dispatch"):
            engine.wait_for_change(run_id, seconds=0.4)
            continue

        for disp in nxt["dispatch"]:
            tid = disp["task_id"]
            order_path = proj / disp["order_path"]
            order_md = order_path.read_text(encoding="utf-8")
            header = parse_order_header(order_md)
            assert header is not None
            dispatch_n = int(header["dispatch"])
            role = str(header["role"])
            tdir = order_path.parent
            cand_wt = proj / ".grove" / "wt" / run_id / tid
            wdir = cand_wt if cand_wt.is_dir() else proj

            if role == "scout":
                (tdir / "problem_anatomy.md").write_text(
                    "# 2D OFDM 时频网格信道恢复机理剖析\n\n"
                    "- 导频呈 `[::4, ::2]` 稀疏采样，多径时延限带且存在非高斯脉冲干扰；\n"
                    "- SCOUT_UNVERIFIED_BIAS 仅来自一个 Train 批次，尚待独立验证。\n",
                    encoding="utf-8",
                )
                (tdir / "contract.json").write_text(
                    json.dumps(
                        {
                            "eval_cmd": ["$GROVE_PYTHON", "evaluate.py", "--split", "{split}"],
                            "mechanisms": ["local interpolation"],
                            "primary_metric": "nmse",
                            "primary_direction": "min",
                            "metric_scale": "linear_nmse",
                            "editable_paths": ["model.py"],
                            "fixed_paths": ["evaluate.py"],
                            "baseline_neural_params": 1056,
                            "baseline_metric": 0.00000001,  # Never substitute a scout estimate for real M000 scores.
                            "problem_summary": "2D fractional-delay OFDM grid with Train/Valid/OOD-Test",
                            "seed_directions": [
                                {
                                    "title": "第一性原理局部核平滑",
                                    "short": "局部核平滑",
                                    "family": "local_kernel_interp",
                                    "subhypotheses": ["Boundary correction using mirrored pilots"],
                                    "epistemology": "first_principles",
                                    "hypothesis": "SCOUT_UNVERIFIED_CLAIM: only use separable kernel smoothing.",
                                },
                                {
                                    "title": "2D限带子空间与软虚拟导频闭环",
                                    "short": "子空间闭环",
                                    "family": "bandlimited_closed_loop_mmse",
                                    "inspired_refs": ["SCOUT_UNVERIFIED_RECIPE"],
                                    "subhypotheses": ["Robust mixture precision control"],
                                    "epistemology": "open_literature",
                                    "hypothesis": (
                                        "Joint 2D bandlimited prior LMMSE + 4-round QPSK soft virtual pilots."
                                    ),
                                },
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary="Scout contract ready")["ok"]

            elif role == "explorer":
                assert "Optional starting question" in order_md and "Starting Git snapshot" in order_md
                assert "You may skip all shared research" in order_md
                assert "SCOUT_UNVERIFIED" not in order_md
                if "Assignment: `C001`" in order_md:
                    question = run_dir / "work" / "commons" / "questions" / "C001.json"
                    assert str(question) in order_md and "SCOUT_UNVERIFIED_CLAIM" in question.read_text(
                        encoding="utf-8"
                    )
                assert "Read `<work_dir>/commons/problem_anatomy.md`" not in order_md
                assert "Optional references:" in order_md
                assert "Choose any technical path or references" in order_md
                if "Direction `D01`" in order_md:
                    seen_first_principles_with_refs = True
                if "Direction `D02`" in order_md:
                    route = run_dir / "work" / "commons" / "refs" / "D02.json"
                    assert str(route) in order_md and "SCOUT_UNVERIFIED_RECIPE" in route.read_text(encoding="utf-8")
                    seen_open_lit_with_refs = True
                assert "Test=" not in order_md and "ΔTest_vs_M000" not in order_md
                assert "--split" in order_md and "train" in order_md

                # Submit an illegal implementation once to exercise repair and a fresh review.
                if not injected_blackbox_once:
                    injected_blackbox_once = True
                    (wdir / "model.py").write_text(ILLEGAL_NN_CODE, encoding="utf-8")
                    (tdir / "derivation.md").write_text("# Illegal NN test\n", encoding="utf-8")
                    (tdir / "proposal.json").write_text(
                        json.dumps(
                            {
                                "change_tag": "违规神经网络测试",
                                "paradigm_family": "bad_nn",
                                "equation_summary": "nn.Linear",
                            }
                        ),
                        encoding="utf-8",
                    )
                    res = engine.complete_task(run_id, tid, dispatch_n, status="ok", summary="Submitted illegal NN")
                    assert res["ok"]
                    continue

                if "Fix Issue on This Worktree Snapshot" in order_md:
                    assert "hidden network" in order_md
                    assert (wdir / "model.py").read_text(encoding="utf-8") == ILLEGAL_NN_CODE
                is_winning_dir = "Direction `D01`" not in order_md or "### Mode: `paradigm_leap`" in order_md
                code_to_write = WINNING_WHITEBOX_CODE if is_winning_dir else LOCAL_OPT_1D_CODE
                if "Assignment: `C002`" in order_md:
                    _exercise_live_trials(engine, run_id, tid, run_dir, wdir, code_to_write)
                tag = "2D限带子空间+4轮软导频闭环" if is_winning_dir else "1D可分离核平滑"
                eq = (
                    "H^(t) = R W^{1/2}(I + W^{1/2} R W^{1/2})^{-1} W^{1/2} z_virt^(t), 4-iter QPSK soft virtual pilots"
                    if is_winning_dir
                    else "H = (K_f (Y_p/X_p) K_t) / (K_f M_p K_t + sigma^2)"
                )
                (wdir / "model.py").write_text(code_to_write, encoding="utf-8")
                (tdir / "derivation.md").write_text(f"# 白盒数学推导：{tag}\n\n`{eq}`\n", encoding="utf-8")
                (tdir / "proposal.json").write_text(
                    json.dumps(
                        {
                            "change_tag": tag,
                            "leads": ["Residual energy at frame edges"],
                            "parent_id": "C999",  # Explorer cannot change the assigned lineage.
                            "paradigm_family": "joint_2d_closed_loop" if is_winning_dir else "separable_1d",
                            "equation_summary": eq,
                            "mechanism_rationale": "Exact 2D bandlimited prior + closed-loop QPSK virtual pilots",
                            "physical_constants": [
                                {"name": "max_tau", "value": 5.6, "meaning": "Delay support taps"},
                                {"name": "max_dop", "value": 0.36, "meaning": "Normalized Doppler passband"},
                            ],
                            "checklist": {
                                "pure_whitebox": True,
                                "not_micro_tweak": True,
                                "residual_targeted": True,
                                "escaped_plateau": True,
                                "train_only_calibrated": True,
                            },
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary=f"Delivered {tag}")["ok"]

            elif role == "verifier":
                assert "git diff " in order_md and "derivation.md" in order_md and "evaluate.py" in order_md
                assert "Parent, sibling and related formulas" in order_md
                match = re.search(r"Proposal: `([^`]+)`", order_md)
                assert match
                proposal_path = Path(match.group(1))
                proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
                diff_cmd = re.search(r"`(git diff [a-f0-9]+ [a-f0-9]+ --)`", order_md)
                assert diff_cmd
                patch = subprocess.check_output(diff_cmd.group(1).split(), cwd=proj)
                cid = re.search(r"Independent review of `(C\d+)`", order_md)[1]
                if proposal["paradigm_family"] == "bad_nn":
                    assert b"nn.Linear" in patch and not rejected
                    rejected = True
                    result = {"ok": False, "reason": "hidden network in model.py"}
                elif retry_verification:
                    retry_verification = False
                    result = {"ok": True}  # Must retry verifier, never explorer or evaluation.
                else:
                    assert b"nn.Linear" not in patch
                    assert cid not in reviewed
                    reviewed.add(cid)
                    result = _review(micro=cid == "C003", equation=proposal["equation_summary"])
                (tdir / "verification.json").write_text(json.dumps(result), encoding="utf-8")
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary="Checked equations")["ok"]

            elif role == "critic":
                assert "ledger.json" in order_md
                ledger = json.loads((run_dir / "work/commons/ledger.json").read_text(encoding="utf-8"))
                assert any(n["stage"] == "done" and n["id"] != "M000" for n in ledger["nodes"].values())
                if "Test=" in order_md:
                    seen_test_visible_in_brief = True
                (tdir / "strategic_review.md").write_text(
                    "# 瓶颈审视与新方向挖掘\n\n- 淘汰 1D 可分离局部核方向 D01，转向多秩联合子空间与闭环残差重估。\n",
                    encoding="utf-8",
                )
                (tdir / "review_decision.json").write_text(
                    json.dumps(
                        {
                            "bottleneck_diagnosis": "1D separable kernel saturates on OOD high-SNR Test split.",
                            "retire_directions": [{"direction_id": "D01", "reason": "1D separability ceiling hit"}],
                            "new_directions": [
                                {
                                    "title": "鲁棒重加权2D联合子空间闭环",
                                    "short": "鲁棒联合闭环",
                                    "family": "robust_2d_subspace_loop",
                                    "epistemology": "first_principles",
                                    "hypothesis": "Combine Huber outlier precision gating with 2D joint MMSE.",
                                }
                            ],
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                assert engine.complete_task(
                    run_id, tid, dispatch_n, status="ok", summary="Critic retired D01 & minted D03"
                )["ok"]

            elif role == "reporter":
                digest = json.loads((run_dir / "work" / "reports" / "final_digest.json").read_text(encoding="utf-8"))
                assert digest["champion_id"] == digest["best_on_test_whitebox"]["id"]
                assert digest["target_metric"] == 0.0001 and digest["target_met"] is False
                assert digest["beats_m000_on_test"] is True
                assert digest["counts"]["evaluated_pure_whitebox"] == 5
                assert digest["counts"]["micro_tweaks"] == 1
                assert digest["beats_m000_on_test"]
                assert len(digest["three_split_benchmark_verdict"]["comparison_table"]) == 6
                (tdir / "digest.json").write_text(json.dumps(digest, ensure_ascii=False, indent=2), encoding="utf-8")
                (tdir / "milestone.md").write_text(
                    "# 最终纯白盒超越神经网络验收报告（以 Test 为准）\n\n纯白盒算法在 Test 集超越基线 > +10 dB。\n",
                    encoding="utf-8",
                )
                assert engine.complete_task(run_id, tid, dispatch_n, status="ok", summary="Final report delivered")[
                    "ok"
                ]

    status = engine.get_status(run_id)
    assert status["status"] == "finished", status
    assert (proj / "evaluate.py").read_bytes() == eval_bytes_before, "Protected evaluate.py must never be modified!"
    assert seen_first_principles_with_refs is True
    assert seen_open_lit_with_refs is True
    assert seen_test_visible_in_brief is True

    with engine._open_store(run_id) as store:
        row = store.get_run(run_id)
        assert row is not None
        state = json.loads(row.state_json)
    st_mod = _load_xai_sub("state")
    m0 = state["candidates"]["M000"]
    champ = st_mod.authoritative_champion_cand(state)
    ledger = json.loads((run_dir / "work/commons/ledger.json").read_text(encoding="utf-8"))
    assert ledger["nodes"] == state["candidates"]
    assert (run_dir / "work/FINAL_WHITEBOX_ALGORITHM.md").read_text(encoding="utf-8").startswith("# 最终纯白盒")
    assert all(c["parent"] != "C999" for c in ledger["nodes"].values())
    assert ledger["nodes"]["C002"]["leads"] == ["Residual energy at frame edges"]
    assert rejected and len(reviewed) == 5
    assert state["candidates"]["C001"]["repairs"] == 1
    micro = state["candidates"]["C003"]
    assert micro["stage"] == "done" and micro["is_micro_tweak"] and not micro["verifier_allow_deepen"]
    assert micro["basin_exhausted"] != micro["allow_deepen"]
    assert micro["checklist_passed"] == 3 and micro["n_white_params"] == 1
    assert micro["mechanisms"] == _review()["mechanisms"]
    assert state["candidates"]["C002"]["trial_summary"]["count"] == 7
    assert m0["stage"] == "done" and all(m0["splits"][sp]["raw"] is not None for sp in st_mod.SPLIT_NAMES)
    assert champ is not None and champ["is_pure_whitebox"] is True
    assert champ["test_metric"] < m0["test_metric"] * 0.15  # > +8 dB improvement on authoritative Test split!
    assert champ["test_gain_db_vs_m000"] > 8.0
    assert state["directions"]["D01"]["status"] == "retired"
    assert "D03" in state["directions"]

    # Validate every published panel and HTML static dashboard export!
    views_payload = json.loads((run_dir / "views.json").read_text(encoding="utf-8"))
    assert views_payload["issues"] == [], views_payload["issues"]
    panels_list = views_payload["panels"]
    panel_ids = {p["id"] for p in panels_list}
    assert "xai-pareto-novelty" not in panel_ids
    assert {
        "xai-stats",
        "xai-graph",
        "xai-strategic-review",
        "xai-nmse-progress",
        "xai-split-generalization",
        "xai-attribution",
        "xai-split-heatmap",
        "xai-directions-table",
        "xai-candidates-table",
    } <= panel_ids

    by_id = {p["id"]: p for p in panels_list}
    assert by_id["xai-nmse-progress"]["span"] == 2
    assert by_id["xai-attribution"]["span"] == 2
    assert (run_dir / "work/commons/critic_reviews/R01.md").is_file()
    assert (run_dir / "work/commons/critic_reviews/R01_decision.json").is_file()
    strat_views = by_id["xai-strategic-review"].get("views") or []
    assert len(strat_views) == 3
    assert "历轮审视档案" in strat_views[2]["label"]
    assert "R01" in strat_views[2]["data"]["text"]

    run_payload = build_run_payload(run_dir)
    assert run_payload["overview_split"] is None  # Best-progress chart occupies its own full row on Overview!
    # the base's trade-off, drawn from what the nodes report: Test accuracy against latency and params, in tabs
    meta_ids = [m["id"] for m in run_payload["chart_meta"]]
    assert "base-tradeoff" in meta_ids
    tradeoff_html = run_payload["chart_panels"][meta_ids.index("base-tradeoff")]
    assert "推理耗时" in tradeoff_html and "参数量" in tradeoff_html

    _, issues = PanelValidator().validate_panels(panels_list)
    assert not issues, issues

    placed = place_panels(panels_list, 920, 452)
    assert placed.process is not None and placed.process["id"] == "xai-graph"
    assert placed.process["type"] == "lineage"
    assert placed.process["data"]["cluster_lanes"] is True
    tree_node_ids = {n["id"] for n in placed.process["data"]["nodes"]}
    assert "M000" in tree_node_ids and "scout" not in tree_node_ids
    milestone_ids = [m["id"] for m in placed.process["data"]["milestones"]]
    assert "scout" in milestone_ids and "R01" in milestone_ids
    r01_ms = next(m for m in placed.process["data"]["milestones"] if m["id"] == "R01")
    assert r01_ms["ref"] == {"name": "critic", "meta": {"critic": "R01"}}
    assert any(t["name"] == "critic" and (t.get("meta") or {}).get("critic") == "R01" for t in run_payload["all_tasks"])

    from grove.web.canvas import canvas_of_run

    proc_canvas, _ = canvas_of_run(placed, [], width=920, status="finished", status_sentence="已完成")
    assert proc_canvas["kind"] == "lineage"
    assert proc_canvas["all_lanes_label"] == "全部方向"
    assert len(proc_canvas.get("lane_views") or []) >= 2
    for lv in proc_canvas["lane_views"]:
        assert 'data-node-id="M000"' in lv["svg_html"]
    assert any(m["id"] == "scout" for m in proc_canvas.get("milestones") or [])

    WebExporter().export_run_archive(run_dir)
    html = (run_dir / "run-page.html").read_text(encoding="utf-8")
    assert "trial-curve" in html and "controlled test 4" in html and "Train 实测" in html
    assert "xai-nmse-progress" in html
    assert "xai-pareto-novelty" not in html
    assert "Test" in html and "Valid" in html and "Train" in html


def test_multi_round_critic_archives_every_round_and_goal_oriented_scoring(tmp_path: Path) -> None:
    flow, ctx = _portfolio(tmp_path, directions=2)
    flow._init_workspace(ctx)
    method = flow.Xai()
    state = ctx.state

    # Purely result-oriented scoring: zero penalty on explicit constant count
    s0 = flow.scoring.mdl_score(0.01, base_val=0.1, direction="min", scale="linear_nmse", n_white_params=0)
    s80 = flow.scoring.mdl_score(0.01, base_val=0.1, direction="min", scale="linear_nmse", n_white_params=80)
    assert s0 == pytest.approx(s80)

    # Simulate 3 consecutive Critic review rounds and verify every round's markdown & decision are preserved and shown
    for idx in (1, 2, 3):
        rid = f"R{idx:02d}"
        tdir = tmp_path / f"critic_task_{idx}"
        tdir.mkdir(parents=True, exist_ok=True)
        (tdir / "strategic_review.md").write_text(
            f"# {rid} 审视报告\n\n第 {idx} 轮核心结论：逆向权重与符号蒸馏分析第 {idx} 阶段。\n",
            encoding="utf-8",
        )
        (tdir / "review_decision.json").write_text(
            json.dumps({"bottleneck_diagnosis": f"Round-{idx} bottleneck detail"}),
            encoding="utf-8",
        )
        state["seq"]["eval"] = idx * 3
        ev = TaskDone(
            TaskView(
                id=f"t-critic-{idx}",
                name="critic",
                kind="agent",
                status="done",
                dir=tdir,
                meta={"critic": rid, "eval_seq": idx * 3, "stopped_branches": []},
            )
        )
        method._handle_critic(ctx, ev)

    assert len(state["critic_runs"]) == 3
    for idx in (1, 2, 3):
        rid = f"R{idx:02d}"
        saved_md = (tmp_path / "commons" / "critic_reviews" / f"{rid}.md").read_text(encoding="utf-8")
        assert f"第 {idx} 轮核心结论" in saved_md
        assert (tmp_path / "commons" / "critic_reviews" / f"{rid}_decision.json").is_file()

    panel = flow.panels._strategic_review_panel(ctx)
    _, issues = PanelValidator().validate_panels([panel])
    assert not issues, issues
    views = panel["views"]
    assert len(views) == 3
    assert views[0]["label"] == "Critic 最新审视 (R03)"
    assert "第 3 轮核心结论" in views[0]["data"]["text"]
    assert views[1]["label"] == "实时禁忌表与防停滞状态"
    assert views[2]["label"] == "历轮审视档案 (3 轮)"
    for idx in (1, 2, 3):
        assert f"第 {idx} 轮核心结论" in views[2]["data"]["text"]
        assert f"Round-{idx} bottleneck detail" in views[2]["data"]["text"]


@pytest.mark.parametrize("stock", [8, 12, 16, 24])
def test_critic_needs_first_formal_score_and_never_waits_for_all_eight(tmp_path, stock):
    flow, ctx = _portfolio(tmp_path, directions=8)
    state = ctx.state
    state["cfg"].update(max_concurrent_explorers=8, max_candidates=48)
    state["recommendations"] = (
        state["recommendations"][::3] + state["recommendations"][1::3] + state["recommendations"][2::3]
    )[:stock]
    busy = {"", "eval_baseline", "explore"}
    ctx.tasks = SimpleNamespace(list=lambda name="", **kwargs: [1] if name in busy else [])
    method = flow.Xai()
    first = method._pump(ctx)
    assert [t.name for t in first] == ["explore"] * 8
    candidate = state["candidates"]["C001"]
    candidate.update(stage="verifying", code_task="task1")
    assert [t.name for t in method._pump(ctx)] == (["explore"] if stock > 8 else [])
    candidate.update(stage="evaluating", allow_deepen=False)
    assert not any(t.name == "critic" for t in method._pump(ctx))
    _mark_done(candidate)
    state["seq"]["eval"] = 1
    (critic,) = method._pump(ctx)
    assert critic.name == "critic" and critic.meta["eval_seq"] == 1
    assert sum(c["stage"] == "coding" for c in state["candidates"].values()) >= 7
    busy.add("critic")
    assert not method._pump(ctx)
    state["closing"] = True
    busy.remove("critic")
    assert not any(t.name == "critic" for t in method._pump(ctx))


def test_open_mechanisms_merge_without_rewriting_prior_verdicts(tmp_path):
    flow, ctx = _portfolio(tmp_path)
    s = ctx.state
    flow.st.register_tags(s, ["initial"])
    flow.Xai()._schedule_explorers(ctx)
    for cid, label in [("C001", "projection"), ("C002", "proj")]:
        c = s["candidates"][cid]
        _mark_done(c)
        c["mechanisms"] = [label]
        flow.st.register_tags(s, [label])
        flow.st.update_map_elites(s, c)
    assert len(s["map_elites"]) == 2
    flow.st.register_tags(s, ["other"], {"proj": "projection", "projection": "basis"})
    assert set(s["mechanisms"]) == {"initial", "basis", "other"}
    assert len(s["map_elites"]) == 1 and s["candidates"]["C002"]["mechanisms"] == ["proj"]
    assert flow.st.canonical_tags(s, ["projection", "proj", "other"]) == ["basis", "other"]
    with pytest.raises(ValueError, match="Cyclic"):
        flow.st.register_tags(s, [], {"basis": "proj"})
    for cid in ("M000", "C003"):
        assert not any(p["type"] == "bars" for p in flow.panels.build_node_panels(s, cid))


def test_formal_surprise_prevents_premature_lockout(tmp_path):
    flow, ctx = _portfolio(tmp_path)
    flow.Xai()._schedule_explorers(ctx)
    cand = ctx.state["candidates"]["C001"]
    cand.update(allow_deepen=False, parent_delta_db=0.75)
    flow._decide_branch(ctx.state, cand)
    assert cand["allow_deepen"] and not cand["basin_exhausted"]
    assert not ctx.state["pending_branch_reviews"]


def test_trial_command_must_not_fall_back_to_combined_or_test():
    f = _load_xai_sub("flow")
    with pytest.raises(ValueError, match="separate"):
        f._trial_contract({}, ["all"], {})
    with pytest.raises(ValueError, match="Test"):
        f._trial_contract({"trial_cmd": ["test"]}, ["all"], {"test": ["test"]})
    assert f._trial_contract({}, ["eval", "{split}"], {})["trial_cmd"] == ["eval", "{split}"]
    trial = {"trial_split": "train_holdout", "trial_cmd": ["holdout"]}
    assert f._trial_contract(trial, ["all"], {}) == {**trial, "train_cmd": []}
    unified = ["$GROVE_PYTHON", "evaluate.py", "--split", "{split}"]
    assert f._trial_contract({}, unified, {})["train_cmd"] == unified
    for role in ("train_cmd", "trial_cmd"):
        with pytest.raises(ValueError, match="Test"):
            f._trial_contract({role: [*unified[:-1], "test"]}, unified, {})


def test_critic_can_exceed_advisory_limit_but_not_borrow_an_occupied_parent(tmp_path):
    flow, ctx = _portfolio(tmp_path)
    state = ctx.state
    method = flow.Xai()
    method._schedule_explorers(ctx)
    parent = state["candidates"]["C001"]
    _mark_done(parent)
    parent["deepen_children"] = state["cfg"]["max_deepen_streak"]
    direction = state["directions"][parent["direction_id"]]
    direction["stagnant_streak"] = state["cfg"]["stagnation_patience"]
    order = {
        "direction_id": direction["id"],
        "parent_id": parent["id"],
        "hypothesis": "new mechanism",
        "continue_reason": "repeatable edge gains",
    }
    assert flow.islands.enqueue(state, [order], source="critic") == 1
    choice = flow.islands._direction_plan(state, direction, ctx.rng)
    assert choice["git_parent"] == "C001" and "repeatable edge gains" in choice["rationale"]
    method._mint_explorer_task(ctx, choice)
    assert flow.islands.enqueue(state, [dict(order, hypothesis="another edge")], source="critic") == 1
    assert flow.islands._direction_plan(state, direction, ctx.rng)["git_parent"] == "M000"


@pytest.mark.parametrize(
    ("direction", "valid", "test", "expected"),
    [
        ("min", 0.1, 0.7, False),
        ("min", 0.9, 0.5, True),
        ("max", 0.9, 0.4, False),
        ("max", 0.1, 0.5, True),
        ("max", 0.1, 0.6, True),
        ("min", 0.1, None, False),
        ("min", 0.6, 0.0, True),
    ],
)
def test_only_verified_test_target_closes_search(tmp_path, direction, valid, test, expected):
    flow, ctx = _portfolio(tmp_path)
    method = flow.Xai()
    s = ctx.state
    s["cfg"].update(target_metric=0.5, primary_direction=direction, metric_scale="generic")
    assert s["cfg"]["max_whitebox_params"] == 0 and not s["cfg"]["require_beat_baseline"]
    task = method._schedule_explorers(ctx)[0]
    assert f"{'<=' if direction == 'min' else '>='} 0.5" in task.brief
    cand = s["candidates"][task.meta["cand"]]
    _mark_done(cand, valid=valid, test=test)
    cand.update(is_pure_whitebox=False, is_stepping_stone=True, remaining_blackbox="experimental teacher")
    method._check_goal_convergence(s)
    assert not s["closing"] and flow._final_digest(s)["target_met"] is False
    cand.update(is_pure_whitebox=True, is_stepping_stone=False)
    method._check_goal_convergence(s)
    assert s["closing"] is expected
    digest = flow._final_digest(s)
    assert digest["target_met"] is expected and digest["target_metric"] == 0.5
    critic = flow.briefs.critic_brief(ctx, "Review the measured result")
    assert f"User target met on Test by a verified pure white-box candidate: {expected}" in critic
    assert "STILL CHASING" not in critic and "higher goal beyond" not in critic
    comparison = flow.panels._stats_panel(s)["data"]["items"][0]["compare"]
    assert ("已达标" if expected else "尚未达标") in comparison


def test_explicit_baseline_condition_compares_test_and_unset_target_never_claims_success(tmp_path):
    flow, ctx = _portfolio(tmp_path)
    s = ctx.state
    method = flow.Xai()
    method._schedule_explorers(ctx)
    _mark_done(s["candidates"]["C001"], valid=0.01, test=0.2)
    _mark_done(s["candidates"]["C002"], valid=0.10, test=0.1)
    assert flow._final_digest(s)["target_met"] is None
    s["cfg"].update(target_metric=0.15, require_beat_baseline=True)
    assert flow.st.target_met(s) is False
    s["candidates"]["M000"].update(raw_metric=0.5, test_metric=0.1)
    assert flow.st.target_met(s) is False
    s["candidates"]["M000"].update(test_metric=0.11)
    assert flow.st.target_met(s) is True
    digest = flow._final_digest(s)
    assert digest["champion_id"] == "C002" and digest["global_best_whitebox"]["id"] == "C001"


def test_slow_baseline_cannot_close_a_winning_root(tmp_path):
    flow, ctx = _portfolio(tmp_path)
    flow.Xai()._schedule_explorers(ctx)
    cand = ctx.state["candidates"]["C001"]
    _mark_done(cand)
    cand.update(allow_deepen=False)
    flow._decide_branch(ctx.state, cand)
    assert not cand["basin_exhausted"] and not ctx.state["pending_branch_reviews"]
    ctx.state["candidates"]["M000"].update(raw_metric=1.0, stage="done")
    flow._refresh_all_baseline_deltas(ctx.state)
    assert cand["allow_deepen"] and cand["parent_delta_db"] > 0.15


def test_negative_evidence_can_finish_without_inventing_a_winner(tmp_path):
    flow, ctx = _portfolio(tmp_path)
    method = flow.Xai()
    method._schedule_explorers(ctx)
    ctx.state["recommendations"] = []
    ctx.state["candidates"]["M000"].update(raw_metric=1.0, stage="done")
    for cid, cand in ctx.state["candidates"].items():
        if cid != "M000":
            cand.update(stage="disproved", mechanism_rationale="Residual unchanged across all slices")
    ctx.tasks = SimpleNamespace(list=lambda **kwargs: [])
    (report,) = method._pump(ctx)
    assert report.name == "reporter"
    digest = json.loads((tmp_path / "reports/final_digest.json").read_text(encoding="utf-8"))
    assert digest["champion_id"] is None and digest["counts"]["disproved"] == 6


def test_trial_measurement_is_isolated_and_never_accepts_test_scores(tmp_path):
    harness = _load_xai_sub("scripts.run_eval")
    spec = {
        "primary_metric": "nmse",
        "trial_split": "train_holdout",
        "trial_cmd": [
            "$GROVE_PYTHON",
            "-c",
            "import os; assert os.environ['XAI_EVAL_SPLIT']=='train_holdout'; print('nmse=0.03')",
        ],
    }
    assert harness._measure_trial(spec, tmp_path) == pytest.approx(0.03)
    for leaked in ({"test_nmse": 0.07}, {"splits": {"test": {"nmse": 0.07}}}, {"test/nmse": 0.07}):
        payload = json.dumps({"nmse": 0.02, **leaked})
        spec["trial_cmd"][-1] = f"print({payload!r})"
        with pytest.raises(ValueError, match="Test"):
            harness._measure_trial(spec, tmp_path)


def test_trial_repeated_reviews_never_stop_an_improving_max_metric():
    harness = _load_xai_sub("scripts.run_eval")
    history = {"rows": [], "best_trial": None, "best": None, "direction": "max"}
    spec = {"review_every": 2, "min_gain_db": 0.15, "primary_metric": "gain", "metric_scale": "generic"}
    for i, val in enumerate([1, 2, 2, 1, 4, 5, 6], 1):
        row = {"trial": i}
        harness._record_score(history, row, val, spec)
        history["rows"].append(row)
    assert history["best_trial"] == 7 and history["best"] == 6
    assert [r["trial"] for r in history["rows"] if r["review"]] == [2, 4, 6]


def test_native_hook_records_only_its_own_worktree_and_never_opens_test(tmp_path, monkeypatch):
    harness = _load_xai_sub("scripts.run_eval")
    assert harness.native_evaluation("train", lambda: 2.0) == 2.0
    root = tmp_path / ".grove"
    run = root / "runs/r-1"
    work = run / "work"
    task = run / "tasks/t-0003"
    wt = root / "wt/r-1/t-0003"
    (work / "commons").mkdir(parents=True)
    task.mkdir(parents=True)
    wt.mkdir(parents=True)
    (task / "order.md").write_text("## Your Candidate Assignment: `C007`", encoding="utf-8")
    spec = {
        "trial_split": "valid",
        "editable_paths": ["model.py"],
        "primary_metric": "loss",
        "primary_direction": "min",
        "metric_scale": "generic",
        "review_every": 2,
        "min_gain_db": 0.1,
    }
    (work / "commons/trial_spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (work / "commons/ledger.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(wt)
    subprocess.run(["git", "init"], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "xai@grove.local"], check=True)
    subprocess.run(["git", "config", "user.name", "XAI Test"], check=True)
    (wt / "model.py").write_text("value = 3", encoding="utf-8")
    entry = wt / "score.py"
    entry.write_text(
        f"import sys\nsys.path.insert(0, {str(XAI_DIR / 'scripts')!r})\n"
        "from run_eval import native_evaluation\n"
        "def score():\n"
        "    with open('opened', 'a') as f: f.write(sys.argv[1] + '\\n')\n"
        "    return float(sys.argv[2])\n"
        "print(native_evaluation(sys.argv[1], score))\n",
        encoding="utf-8",
    )
    _git_commit_all(wt, "test evaluation entrypoint")
    denied = subprocess.run([sys.executable, "score.py", "test", "0"], check=False, capture_output=True, text=True)
    assert denied.returncode and "cannot evaluate Test" in denied.stderr and not Path("opened").exists()
    for split, value in (("train", 0.001), ("valid", 3), ("train", 0.002), ("valid", 1)):
        result = subprocess.run([sys.executable, "score.py", split, str(value)], check=True, capture_output=True)
        assert float(result.stdout) == value
    with pytest.raises(ValueError, match="Non-finite"):
        harness.native_evaluation("train", lambda: float("nan"))
    monkeypatch.setenv("GROVE_TASK_DIR", str(task))
    monkeypatch.setenv("XAI_EVAL_SPLIT", "valid")
    assert harness.native_evaluation("valid", lambda: 2) == 2
    history = json.loads((work / "trials/C007.json").read_text(encoding="utf-8"))
    assert history["count"] == 5 and history["train_count"] == 3 and history["valid_count"] == 2
    assert history["best"] == 1 and history["best_trial"] == 4
    assert [row.get("review") for row in history["rows"][:4]] == [False, False, False, True]
    assert history["rows"][-1]["error"]


def test_scout_registered_commands_are_scoped_to_the_entrypoint(tmp_path):
    flow = _load_xai_sub("flow")
    entry = ["$GROVE_PYTHON", "score.py", "--split", "{split}"]
    spec = flow._trial_contract({}, entry, {})
    (tmp_path / "commons").mkdir()
    (tmp_path / "commons/trial_spec.json").write_text(json.dumps(spec), encoding="utf-8")

    def route(argv):
        return flow.Xai().adapt_watch_argv(
            argv, task_name="explore", meta={"cand": "C009"}, work_dir=tmp_path, cwd=tmp_path
        )

    other = ["python", "diagnose.py", "--split", "train"]
    assert route(other) == other
    for split in ("train", "valid"):
        routed = route(["python", "./score.py", "--split", split])
        assert routed[2:6] == ["--trial", "C009", "--split", split]
    for opts in (["--split=test"], ["--split", "test"], [], ["--invalid"]):
        with pytest.raises(ValueError, match="Test"):
            route(["python", str(tmp_path / "score.py"), *opts])


def test_structured_operators_stepping_stones_ensembling_and_targeted_refs(tmp_path: Path) -> None:
    flow, ctx = _portfolio(tmp_path, directions=2)
    flow._init_workspace(ctx)
    method = flow.Xai()
    state = ctx.state
    state["contract"] = {
        "eval_cmd": ["$GROVE_PYTHON", "evaluate.py", "--split", "{split}"],
        "split_eval_cmds": {},
        "trial_cmd": ["$GROVE_PYTHON", "evaluate.py", "--split", "valid"],
        "trial_split": "valid",
        "train_cmd": ["$GROVE_PYTHON", "evaluate.py", "--split", "train"],
        "primary_metric": "nmse",
        "primary_direction": "min",
        "metric_scale": "linear_nmse",
        "editable_paths": ["model.py"],
        "fixed_paths": ["evaluate.py"],
        "hidden_test_paths": [],
    }
    state["candidates"]["M000"].update(stage="done", raw_metric=0.05, valid_metric=0.05, test_metric=0.05)

    # Give Scout a directory, without inserting the same recipe into every discussion.
    s_brief = flow.briefs.scout_brief(ctx)
    assert "Optional references:" in s_brief and "05_reverse_engineering_distillation_and_boosting.md" not in s_brief
    assert "omit findings and prescribed solutions" in s_brief

    # 2. Structured white-box operators (shape+count and knot values) validate & render cleanly
    struct_verdict = {
        "ok": True,
        "reason": "Verified Train KLT subspace basis and 4-knot Padé/spline shrinkage",
        "is_micro_tweak": False,
        "allow_deepen": True,
        "equation_summary": "h = Psi_KLT g_spline(Psi_KLT^H y)",
        "mechanisms": ["KLT subspace", "Spline shrinkage"],
        "physical_constants": [
            {"name": "psi_klt", "shape": [32, 8], "count": 2, "meaning": "Top-8 Train delay KLT basis + shrinkage"},
            {"name": "gamma_knots", "values": [0.1, 0.5, 1.5, 4.0], "meaning": "4-knot SNR shrinkage curve"},
            {"name": "eta_boost", "value": 0.65, "meaning": "Out-of-fold residual boost step"},
        ],
        "checklist": dict.fromkeys(flow.st.CHECKLIST, True),
    }
    parsed = flow.st.verification_result(struct_verdict)
    assert parsed["is_pure_whitebox"] is True and parsed["is_stepping_stone"] is False
    assert parsed["n_white_params"] == 2 + 4 + 1

    # 3. Progressive grey-to-white stepping stone: evaluated & deepen-able, NEVER crowned pure white-box champion!
    first_wave = method._schedule_explorers(ctx)
    c1 = state["candidates"][first_wave[0].meta["cand"]]
    c1.update(stage="verifying", code_task="task-c1", head_commit="abc111", verification_retries=0)
    bad_step = dict(struct_verdict, is_stepping_stone=True, remaining_blackbox="")
    bad_step["checklist"] = {**struct_verdict["checklist"], "pure_whitebox": False}
    with pytest.raises(ValueError, match="stepping stones"):
        flow.st.verification_result(bad_step)

    good_step = dict(bad_step, remaining_blackbox="Stage-2 post-filter Conv block")
    (tmp_path / "verification.json").write_text(json.dumps(good_step), encoding="utf-8")
    method._handle_verifier(
        ctx,
        TaskDone(
            TaskView(
                id="v1",
                name="verifier",
                kind="agent",
                status="done",
                dir=tmp_path,
                meta={"cand": c1["id"], "code_task": "task-c1"},
            )
        ),
    )
    assert c1["stage"] == "ready_eval"
    assert c1["is_pure_whitebox"] is False and c1["is_stepping_stone"] is True
    # Simulate an ultra-low raw metric on the stepping stone: it still MUST NOT become pure white-box champion!
    c1.update(
        stage="done",
        eval_seq=1,
        raw_metric=0.0001,
        valid_metric=0.0001,
        test_metric=0.0001,
        train_metric=0.0001,
    )
    assert flow.st.best_whitebox_cand(state) is None
    assert flow.st.authoritative_champion_cand(state) is None
    node_cards = flow.panels.build_node_panels(state, c1["id"])
    _, issues = PanelValidator().validate_panels(node_cards)
    assert not issues, issues
    assert any("渐进跳板" in json.dumps(card, ensure_ascii=False) for card in node_cards)

    # Mark remaining wave-1 candidates done as pure white-box elites in D01 and D02
    c2 = state["candidates"][first_wave[1].meta["cand"]]
    c2.update(head_commit="def222", derivation_path="/tmp/c2_deriv.md")
    _mark_done(c2, valid=0.02, test=0.022)
    for extra in first_wave[2:]:
        ce = state["candidates"][extra.meta["cand"]]
        ce.update(head_commit=f"commit-{ce['id']}", derivation_path=f"/tmp/{ce['id']}.md")
        _mark_done(ce, valid=0.03, test=0.032)

    # 4. Critic mints a targeted-lens Ensemble/Boosting direction D03 rooted on cross-direction elite c2 + partner!
    d3_id = flow._add_direction(
        state,
        {
            "title": "多白盒精度加权集成与残差级联",
            "short": "多白盒级联",
            "family": "whitebox_ensemble_boosting",
            "hypothesis": "Initial clean-slate ensemble baseline",
            "inspired_refs": ["05_reverse_engineering_distillation_and_boosting.md"],
        },
    )
    assert state["directions"][d3_id]["epistemology"] == "open_literature"
    # Clear pre-queued scout recommendations so we test Critic's targeted dispatch directly:
    # (a) child deepen on stepping-stone c1 in D01; (b) cross-direction synthesis/ensemble on c2 in D03!
    state["recommendations"].clear()
    added = flow.islands.enqueue(
        state,
        [
            {
                "direction_id": c1["direction_id"],
                "parent_id": c1["id"],
                "hypothesis": "Replace remaining Stage-2 post-filter Conv block with closed-form Padé Wiener filter",
                "reason": "Complete 100% white-boxing from stepping stone",
            },
            {
                "direction_id": d3_id,
                "parent_id": c2["id"],
                "inspired_by": [first_wave[2].meta["cand"]],
                "hypothesis": "Out-of-fold SNR-gated ensemble of C002 and C003 plus Y_train boundary residual booster",
                "reason": "Surpass M000 via complementary white-box fusion + residual stage",
            },
        ],
        source="critic",
    )
    assert added == 2
    dispatched = method._schedule_explorers(ctx)
    by_dir = {t.meta["direction"]: t for t in dispatched}
    assert by_dir[c1["direction_id"]].workdir["from"] == "task:task-c1"
    assert "Stage-2 post-filter Conv block" in by_dir[c1["direction_id"]].brief

    syn_task = by_dir[d3_id]
    assert syn_task.meta["mode"] == "synthesis"
    assert syn_task.workdir["from"] == f"task:{c2['code_task']}"
    # Only the link is visible until this Explorer opts into the direction's recommendations.
    route = tmp_path / "commons" / "refs" / f"{d3_id}.json"
    assert str(route) in syn_task.brief
    assert "05_reverse_engineering_distillation_and_boosting.md" not in syn_task.brief
    assert json.loads(route.read_text(encoding="utf-8"))["inspired_refs"] == [
        "05_reverse_engineering_distillation_and_boosting.md"
    ]
    assert f"commit-{first_wave[2].meta['cand']}" in syn_task.brief
    assert "Other combinations are equally welcome" in syn_task.brief

    # 5. Generic bounded metric significance check (e.g. Accuracy 0.90 -> 0.92 is significant!)
    assert flow.scoring.is_significant_gain(0.92, 0.90, direction="max", scale="generic", min_gain_db=0.15) is True
    assert flow.scoring.is_significant_gain(0.9001, 0.90, direction="max", scale="generic", min_gain_db=0.15) is False


def test_xai_overview_panels_surface_final_report_and_work_download_links(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "r-xai-dl"
    work_dir = run_dir / "work"
    work_dir.mkdir(parents=True)
    flow, ctx = _portfolio(work_dir, directions=2)
    ctx.paths.run_dir = run_dir
    flow._init_workspace(ctx)

    (work_dir / "commons" / "problem_anatomy.md").write_text("# 问题解剖\n信道矩阵分解。\n", encoding="utf-8")
    (work_dir / "commons" / "strategic_review.md").write_text("# 战略审视\n收敛至低秩修正。\n", encoding="utf-8")
    (work_dir / "commons" / "whitebox_ops.py").write_text("def op(x): return x\n", encoding="utf-8")
    (work_dir / "reports").mkdir(parents=True, exist_ok=True)
    (work_dir / "FINAL_WHITEBOX_ALGORITHM.md").write_text(
        "# 最终纯白盒闭式算法报告\n\n验收超越基线 1.8 dB。\n",
        encoding="utf-8",
    )
    (work_dir / "reports" / "final_digest.json").write_text('{"champion_id": "C001"}', encoding="utf-8")

    panels = flow.panels.build_panels(ctx)
    _, issues = PanelValidator().validate_panels(panels)
    assert not issues, issues
    by_id = {p["id"]: p for p in panels}
    assert "xai-final-report" in by_id
    final_txt = by_id["xai-final-report"]["data"]["text"]
    assert "验收超越基线 1.8 dB" in final_txt
    assert "/api/file?run_id=r-xai-dl&source=work&path=FINAL_WHITEBOX_ALGORITHM.md&raw=1" in final_txt
    assert "/api/file?run_id=r-xai-dl&source=work&path=commons%2Fwhitebox_ops.py&raw=1" in final_txt
    assert (
        "/api/file?run_id=r-xai-dl&source=work&path=commons%2Fproblem_anatomy.md&raw=1"
        in by_id["xai-problem-anatomy"]["views"][0]["data"]["text"]
    )
    assert (
        "/api/file?run_id=r-xai-dl&source=work&path=commons%2Fstrategic_review.md&raw=1"
        in by_id["xai-strategic-review"]["views"][0]["data"]["text"]
    )


def _evaluated_candidate(
    flow,
    state,
    cid: str,
    *,
    valid: float,
    test: float | None,
    train: float = 0.05,
    pure: bool = True,
    n_wp: int | None = None,
    aux: dict[str, float] | None = None,
    seq: int = 1,
) -> dict[str, Any]:
    """A done candidate built on M000's slot: three-split readings, white-box flags and ``aux_metrics``."""
    cand = dict(state["candidates"]["M000"])
    splits = {"train": train, "valid": valid, "test": test}
    cand.update(
        id=cid,
        seq=seq,
        eval_seq=seq,
        direction_id="D01",
        mode="genesis",
        parent="M000",
        stage="done",
        title=f"candidate {cid}",
        change_tag=f"tag {cid}",
        paradigm_family="spectral_basis",
        is_pure_whitebox=pure,
        is_stepping_stone=not pure,
        remaining_blackbox="" if pure else "residual network",
        n_white_params=n_wp,
        aux_metrics=dict(aux or {}),
        train_metric=train,
        valid_metric=valid,
        test_metric=test,
        raw_metric=valid,
        equation_summary=f"formula {cid}",
    )
    cand["splits"] = {
        sp: {"raw": v, "db": flow.scoring.to_db(v, "linear_nmse") if v is not None else None, "gain_db_vs_m000": None}
        for sp, v in splits.items()
    }
    state["candidates"][cid] = cand
    state["cand_order"].append(cid)
    return cand


def _tree_nodes(flow, state) -> list[dict[str, Any]]:
    return flow.panels._graph_panel(state)["data"]["nodes"]


def test_nodes_report_test_accuracy_latency_and_params_and_only_pure_white_box_stands_on_the_charts(
    tmp_path,
) -> None:
    flow, ctx = _portfolio(tmp_path, directions=2)
    state = ctx.state
    state["cfg"]["target_metric"] = 0.005
    m0 = state["candidates"]["M000"]
    m0.update(stage="done", raw_metric=0.0100, valid_metric=0.0100, train_metric=0.0090, test_metric=0.0110)
    m0["splits"] = {
        sp: {"raw": v, "db": None, "gain_db_vs_m000": None}
        for sp, v in (("train", 0.009), ("valid", 0.01), ("test", 0.011))
    }
    _evaluated_candidate(
        flow,
        state,
        "C001",
        valid=0.0080,
        test=0.0090,
        n_wp=12,
        aux={"test_latency_ms": 1.5, "valid_latency_ms": 1.4},
        seq=1,
    )
    # a project that reports microseconds: the base's unit conversion serves it in ms
    _evaluated_candidate(flow, state, "C002", valid=0.0095, test=0.0098, n_wp=0, aux={"test_latency_us": 2500.0}, seq=2)
    # a stepping stone has latency and constants of its own, yet reports accuracy only
    _evaluated_candidate(
        flow, state, "C003", valid=0.0070, test=0.0072, pure=False, n_wp=5, aux={"test_latency_ms": 0.4}, seq=3
    )
    # an evaluation that printed no latency: the candidate still reports accuracy and params
    _evaluated_candidate(flow, state, "C004", valid=0.0060, test=0.0085, n_wp=3, aux={}, seq=4)

    nodes = {n["id"]: {m["id"]: m for m in n["metrics"]} for n in _tree_nodes(flow, state)}

    assert list(nodes["M000"]) == ["test_nmse"]
    assert "baseline" not in nodes["M000"]["test_nmse"] and "target" not in nodes["M000"]["test_nmse"]
    assert nodes["M000"]["test_nmse"]["value"] == 0.011

    assert list(nodes["C001"]) == ["test_nmse", "latency_ms", "params"]
    acc = nodes["C001"]["test_nmse"]
    assert acc["value"] == 0.009 and acc["baseline"] == 0.011 and acc["target"] == 0.005
    assert acc["direction"] == "min" and acc["label"] == "Test nmse"
    lat = nodes["C001"]["latency_ms"]
    assert lat["value"] == 1.5 and lat["unit"] == "ms" and lat["direction"] == "min" and lat["label"] == "推理耗时 ms"
    assert nodes["C001"]["params"]["value"] == 12.0 and nodes["C001"]["params"]["decimals"] == 0

    assert nodes["C002"]["latency_ms"]["value"] == pytest.approx(2.5)
    assert nodes["C002"]["params"]["value"] == 0.0
    assert list(nodes["C003"]) == ["test_nmse"]
    assert nodes["C003"]["test_nmse"]["baseline"] == 0.011
    assert list(nodes["C004"]) == ["test_nmse", "params"]

    # the run's best names the metric the nodes carry, so the base puts Test accuracy on the y axis
    best_item = next(i for i in flow.panels._stats_panel(state)["data"]["items"] if i["id"] == "best_wb")
    assert best_item["metric"] == "test_nmse"

    # what the base draws from these nodes, unmodified: two switchable views, pure white-box points only
    tree_nodes = _tree_nodes(flow, state)
    measured = measured_of(tree_nodes)
    views = build_tradeoff_views(tree_nodes, primary="test_nmse", measured=measured)
    assert [v["label"] for v in views] == ["Test nmse × 推理耗时 ms", "Test nmse × 参数量"]
    assert sorted(p["id"] for p in views[0]["data"]["points"]) == ["C001", "C002"]
    assert sorted(p["id"] for p in views[1]["data"]["points"]) == ["C001", "C002", "C004"]
    assert views[0]["data"]["y"]["metric"] == "test_nmse" and views[0]["data"]["y"]["direction"] == "min"
    assert views[0]["data"]["x"]["unit"] == "ms"
    # the one drawing behind the tabs is the first pair, Test accuracy against latency: C004 has no latency
    tradeoff = build_tradeoff(tree_nodes, primary="test_nmse", measured=measured)
    assert tradeoff["x"]["metric"] == "latency" and tradeoff["x"]["unit"] == "ms"  # the base strips the unit suffix
    assert tradeoff["y"]["metric"] == "test_nmse"
    assert {p["id"] for p in tradeoff["points"]} == {"C001", "C002"}


def test_a_latency_key_of_the_projects_own_choosing_and_a_node_without_test(tmp_path) -> None:
    flow, ctx = _portfolio(tmp_path, directions=2)
    state = ctx.state
    m0 = state["candidates"]["M000"]
    m0.update(stage="done", raw_metric=0.02, valid_metric=0.02)
    m0["splits"]["valid"] = {"raw": 0.02, "db": None, "gain_db_vs_m000": None}
    cand = _evaluated_candidate(flow, state, "C001", valid=0.01, test=None, n_wp=2, aux={"valid_infer_ms": 0.8})

    # no Test reading: the node reports Valid accuracy (no target: the target is a Test condition) ...
    kwargs = {"m_name": "nmse", "m_dir": "min", "target": 0.015}
    metrics = {m["id"]: m for m in flow.panels._cand_node_metrics(cand, m0, **kwargs)}
    assert list(metrics) == ["nmse", "params"]
    assert metrics["nmse"]["baseline"] == 0.02 and "target" not in metrics["nmse"]
    assert metrics["nmse"]["label"] == "Valid nmse"

    # ... and the run's latency_metric names where a project's own key is read
    metrics = {m["id"]: m for m in flow.panels._cand_node_metrics(cand, m0, latency_key="infer_ms", **kwargs)}
    assert list(metrics) == ["nmse", "latency_ms", "params"]
    assert metrics["latency_ms"]["value"] == 0.8 and metrics["latency_ms"]["unit"] == "ms"

    assert flow.st.normalize_cfg({})["latency_metric"] == "latency_ms"
    assert flow.st.normalize_cfg({"latency_metric": " infer_ms "})["latency_metric"] == "infer_ms"
