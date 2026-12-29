"""Comprehensive unit, anti-stagnation, advisory-checklist, 3-split panel, and E2E tests for XAI (methods/xai)."""

from __future__ import annotations

import ast
import importlib.util
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from grove.host.registry import get_host_adapter
from grove.host.templates import split_agent_frontmatter
from grove.plot.validator import PanelValidator
from grove.runtime.loader import load_method
from grove.runtime.orders import parse_order_header
from grove.runtime.run import RuntimeEngine
from grove.spec import HostName
from grove.web.canvas import place_panels
from grove.web.export import WebExporter

REPO_ROOT = Path(__file__).resolve().parents[2]
XAI_DIR = REPO_ROOT / "methods" / "xai"
EXAMPLE_DIR = REPO_ROOT / "examples" / "xai-synthetic"


def _load_xai_sub(name: str) -> Any:
    loaded = load_method(REPO_ROOT, "xai")
    pkg = loaded.method_cls.__module__.rsplit(".", 1)[0]
    full = f"{pkg}.{name}"
    if full in sys.modules:
        return sys.modules[full]
    spec = importlib.util.spec_from_file_location(full, XAI_DIR / f"{name}.py")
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

# 2) Illegal black-box neural attempt (should be blocked by cand_gate.py and repaired!)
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
    assert loaded.inputs_schema["references_policy"]["default"] == "gated"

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

    # Verify all 5 references files carry anti-anchoring banner
    ref_files = sorted((XAI_DIR / "references").glob("*.md"))
    assert len(ref_files) == 5
    for rf in ref_files:
        txt = rf.read_text(encoding="utf-8")
        assert "ANTI-ANCHORING" in txt, rf.name

    # Verify all 4 agent role markdown files compile cleanly across Claude, Codex, and OpenCode
    assert len(loaded.agent_files) == 4
    for host in (HostName.CLAUDE, HostName.CODEX, HostName.OPENCODE):
        adapter = get_host_adapter(host)
        for role_name, src in loaded.agent_files.items() if isinstance(loaded.agent_files, dict) else [(p.stem, p) for p in loaded.agent_files]:
            parsed = split_agent_frontmatter(src.read_text(encoding="utf-8"), fallback_name=role_name)
            assert parsed.raw_frontmatter.get("inherit_claude_tools") is True
            assert "WebSearch" in parsed.neutral_tools
            compiled = adapter.compile_agent_markdown("xai", parsed)
            assert parsed.role_name in compiled


def test_xai_advisory_checklist_gate_blocks_blackbox_but_never_crashes_on_soft_heuristics(tmp_path: Path) -> None:
    gate_script = XAI_DIR / "scripts" / "cand_gate.py"
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "evaluate.py").write_text("print('nmse=0.1')\n", encoding="utf-8")

    # 1. Pure white-box WITH missing optional proposal fields AND helper file AND low novelty -> ok=True + warnings!
    (wt / "model.py").write_text(LOCAL_OPT_1D_CODE, encoding="utf-8")
    (wt / "helper_math.py").write_text("def shrink(x): return 0.9 * x\n", encoding="utf-8")
    prop = tmp_path / "proposal_minimal.json"
    prop.write_text(json.dumps({"change_tag": "基于 C001: 1D核插值"}), encoding="utf-8")
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {
                "cand_id": "C002",
                "mode": "paradigm_leap",
                "editable_paths": ["model.py"],
                "fixed_paths": ["evaluate.py"],
                "min_leap_novelty": 0.95,
            }
        ),
        encoding="utf-8",
    )
    out1 = tmp_path / "gate1.json"
    subprocess.run(
        [
            sys.executable,
            str(gate_script),
            "--worktree",
            str(wt),
            "--proposal",
            str(prop),
            "--spec",
            str(spec),
            "--out",
            str(out1),
        ],
        check=True,
    )
    res1 = json.loads(out1.read_text(encoding="utf-8"))
    assert res1["ok"] is True, res1
    assert res1["is_pure_whitebox"] is True
    assert res1["change_tag"] == "1D核插值"  # Fluff prefix stripped!
    assert "checklist" in res1 and res1["checklist"]["pure_whitebox"] is True
    assert isinstance(res1["warnings"], list) and len(res1["warnings"]) >= 1

    # 2. Black-box nn.Linear -> HARD BLOCKED (ok=False)!
    (wt / "model.py").write_text(ILLEGAL_NN_CODE, encoding="utf-8")
    out2 = tmp_path / "gate2.json"
    subprocess.run(
        [
            sys.executable,
            str(gate_script),
            "--worktree",
            str(wt),
            "--proposal",
            str(prop),
            "--spec",
            str(spec),
            "--out",
            str(out2),
        ],
        check=True,
    )
    res2 = json.loads(out2.read_text(encoding="utf-8"))
    assert res2["ok"] is False
    assert res2["is_pure_whitebox"] is False
    assert any("Linear" in e for e in res2["errors"])


def test_xai_end_to_end_runtime_surpasses_neural_baseline_on_test_with_3split_panels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    proj = tmp_path / "xai_wireless_proj"
    shutil.copytree(EXAMPLE_DIR, proj)

    cfg = yaml.safe_load((proj / "grove.yml").read_text(encoding="utf-8"))
    cfg["inputs"]["num_directions"] = 2
    cfg["inputs"]["max_concurrent_explorers"] = 2
    cfg["inputs"]["max_candidates"] = 4
    cfg["inputs"]["stagnation_patience"] = 2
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
    seen_first_principles_no_refs = False
    seen_open_lit_with_refs = False
    seen_test_visible_in_brief = False

    deadline = time.monotonic() + 90.0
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
                    "- 参考网络 `M000` 在高信噪比 Test 集存在固定偏置饱和平台。\n",
                    encoding="utf-8",
                )
                (tdir / "contract.json").write_text(
                    json.dumps(
                        {
                            "eval_cmd": ["$GROVE_PYTHON", "evaluate.py", "--out", "{out_json}"],
                            "primary_metric": "nmse",
                            "primary_direction": "min",
                            "metric_scale": "linear_nmse",
                            "editable_paths": ["model.py"],
                            "fixed_paths": ["evaluate.py"],
                            "baseline_neural_params": 1056,
                            "problem_summary": "2D fractional-delay OFDM grid with Train/Valid/OOD-Test",
                            "seed_directions": [
                                {
                                    "title": "第一性原理局部核平滑",
                                    "short": "局部核平滑",
                                    "family": "local_kernel_interp",
                                    "epistemology": "first_principles",
                                    "hypothesis": "1D separable exponential kernel smoothing from train correlations.",
                                },
                                {
                                    "title": "2D限带子空间与软虚拟导频闭环",
                                    "short": "子空间闭环",
                                    "family": "bandlimited_closed_loop_mmse",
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
                if "Epistemology Track: `first_principles`" in order_md and "### Mode: `paradigm_leap`" not in order_md:
                    assert "Diagnostic Methodology Lenses (`references/`" not in order_md
                    seen_first_principles_no_refs = True
                if "Epistemology Track: `open_literature`" in order_md or "### Mode: `paradigm_leap`" in order_md:
                    assert "references" in order_md
                    seen_open_lit_with_refs = True
                if "Test=" in order_md:
                    seen_test_visible_in_brief = True

                # Test black-box gate catch + self-healing repair once!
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

                is_winning_dir = "D02" in order_md or "D03" in order_md or "paradigm_leap" in order_md
                code_to_write = WINNING_WHITEBOX_CODE if is_winning_dir else LOCAL_OPT_1D_CODE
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

            elif role == "critic":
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
    assert seen_first_principles_no_refs is True
    assert seen_open_lit_with_refs is True
    assert seen_test_visible_in_brief is True

    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    st_mod = _load_xai_sub("state")
    m0 = state["candidates"]["M000"]
    champ = st_mod.authoritative_champion_cand(state)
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
    assert {
        "xai-stats",
        "xai-graph",
        "xai-nmse-progress",
        "xai-split-generalization",
        "xai-pareto-novelty",
        "xai-attribution",
        "xai-operator-heatmap",
        "xai-directions-table",
        "xai-candidates-table",
    } <= panel_ids

    validator = PanelValidator()
    for p in panels_list:
        assert validator.validate_panel(p) == [], p["id"]

    placed = place_panels(panels_list, 920, 452)
    assert placed.process is not None and placed.process["id"] == "xai-graph"

    WebExporter().export_run_archive(run_dir)
    html = (run_dir / "run-page.html").read_text(encoding="utf-8")
    assert "xai-nmse-progress" in html
    assert "Test" in html and "Valid" in html and "Train" in html
