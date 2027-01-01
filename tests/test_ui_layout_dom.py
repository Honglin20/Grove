"""Comprehensive CP3 Web UI DOM Geometry, Multi-Method E2E, and Ground-Truth Audit Suite.

Executes Playwright and the installed Chrome across Light & Dark themes and ``1280x800`` &
``1600x1000`` viewports against **both** the live read-only ``GroveWebServer`` and standalone
offline ``WebExporter`` ``run-page.html`` archives for:

The browser is taken from ``GROVE_TEST_CHROME``, else from the usual install locations; the module
is skipped when Playwright or Chrome is missing, so ``pytest`` runs on a machine without either.
- All 4 built-in preset methods (``evotrias``, ``greedy``, ``mcts``, ``nas_agent``) plus an 8-node
  ``steps`` flow fixture driven through real ``RuntimeEngine`` transactions;
- An active (``running``) exhaustive 13-panel showcase run covering every member of
  ``grove.spec.PANEL_TYPES`` plus unknown-type JSON fallback and non-fatal dropped-panel warning;
- A bare public-layer run without custom panels or budget verifying ``"不限"`` budget display and
  the fallback ``task_strip`` Process canvas.

Enforces ``docs/architecture/master-plan.md`` §6.1–§6.3, ``docs/web/pages.md``,
``docs/web/chart-style.md``, and ``docs/web/panel-contract.md``:
1. Mandatory negative self-test proving the 3-class DOM geometry verifier catches HTML text
   overlap (``overlap > 0``), SVG label/marker collision (``svg > 0``), and untitled horizontal
   text clipping (``trunc > 0``).
2. Zero-defect product threshold (``overlap == 0``, ``svg == 0``, ``trunc == 0``) across every
   page, tab, theme, viewport, a node's page, a task's page, the reading views, the goal view, Unified &
   Side-by-Side Code Diff mode, and offline ``run-page.html`` archive.
3. First-2-screens Overview budget (``<= 1600px`` at ``1280x800``), topbar non-overflow, multi-project
   routing isolation even when two projects share a ``run_id``, typography/token verification, and
   ground-truth numerical recomputation directly against ``grove.db`` and ``views.json``.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import weakref
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright", reason="the Web UI audit needs Playwright (pip install playwright)")

from playwright.sync_api import Browser, Page, Route, sync_playwright

from grove.host.transcripts import forget_transcripts, project_key
from grove.runtime.run import RuntimeEngine
from grove.spec import PANEL_TYPES
from grove.web.documents import goal_short
from grove.web.export import WebExporter
from grove.web.files import open_db_readonly
from grove.web.joblog import forget_job_outputs
from grove.web.payload import build_run_payload
from grove.web.server import create_server

REPO_ROOT = Path(__file__).resolve().parents[1]

# The current interpreter as it can be written into a double-quoted YAML scalar: a Windows path
# holds backslashes, which YAML reads as escape sequences there.
PY_YAML = sys.executable.replace("\\", "/")


def find_chrome() -> Path | None:
    """The Chrome executable to drive: ``GROVE_TEST_CHROME``, else the usual install locations."""
    from_env = os.environ.get("GROVE_TEST_CHROME", "").strip()
    if from_env:
        return Path(from_env).expanduser()
    candidates = [
        Path("/usr/bin/google-chrome"),
        Path("/usr/bin/google-chrome-stable"),
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ]
    for env_var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env_var, "").strip()
        if base:
            candidates.append(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


CHROME_EXECUTABLE = find_chrome()

# Captured at import (collection) time, before the private-home fixture of conftest points
# USERPROFILE/HOME at a per-test sandbox.
_REAL_HOME = {name: os.environ.get(name, "") for name in ("USERPROFILE", "HOME")}


def browser_env() -> dict[str, str]:
    """Environment for the browser process alone.

    Chrome refuses to start for remote debugging while USERPROFILE/HOME do not name the real home
    ("DevTools remote debugging requires a non-default data directory"). The test process keeps its
    sandbox; only the browser is started with the real values.
    """
    return {**os.environ, **{name: value for name, value in _REAL_HOME.items() if value}}

# 3-class deterministic DOM bounding-box verifier ported from docs/web/examples/chartkit/check_v4.py
# Extended to inspect #app, all visible SVG <text> nodes (including steps/task_strip stitle & smeta),
# small point markers (<= 14px) with 1px halo plus lineage primary node rings, and untitled overflow-x clipping.
CHECK_DOM_GEOMETRY_JS = r"""
(() => {
  const root = document.querySelector("#app") || document.body;
  const out = {overlap: [], svg: [], trunc: [], keys: []};
  const box = (el) => el.getBoundingClientRect();
  const clippedBox = (el) => {
    const r0 = box(el);
    let left = r0.left, top = r0.top, right = r0.right, bottom = r0.bottom;
    let cur = el.parentElement;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      const cs = getComputedStyle(cur);
      if (["auto", "scroll", "hidden", "clip"].includes(cs.overflowX) ||
          ["auto", "scroll", "hidden", "clip"].includes(cs.overflowY)) {
        const cr = box(cur);
        left = Math.max(left, cr.left);
        top = Math.max(top, cr.top);
        right = Math.min(right, cr.right);
        bottom = Math.min(bottom, cr.bottom);
      }
      cur = cur.parentElement;
    }
    return {left, top, right, bottom, width: Math.max(0, right - left), height: Math.max(0, bottom - top)};
  };
  const visible = (el) => {
    if (el.closest("[hidden]")) return false;
    // The content of a closed fold is laid out but not painted
    const closed = el.closest("details:not([open])");
    if (closed) {
      const sum = el.closest("summary");
      if (!(sum && sum.parentElement === closed)) return false;
    }
    let cur = el;
    while (cur && cur !== document.documentElement) {
      const cs = getComputedStyle(cur);
      if (cs.display === "none" || cs.visibility === "hidden" || cs.opacity === "0") return false;
      cur = cur.parentElement;
    }
    return true;
  };
  const cross = (a, b) => {
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return w > 1.5 && h > 1.5 ? Math.round(w * h) : 0;
  };
  const hasText = (el) => [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());

  // 1. HTML leaf text bounding-box overlap check (clipped to visible scroll viewports)
  const leaves = [...root.querySelectorAll("*")].filter((el) => {
    if (el.closest("svg") || !visible(el) || !hasText(el)) return false;
    const cb = clippedBox(el);
    return cb.width > 0 && cb.height > 0 && ![...el.querySelectorAll("*")].some(hasText);
  });
  const items = leaves.map((el) => ({el, r: clippedBox(el), t: el.textContent.trim().slice(0, 32)}));
  const sel = (el) => {
    const cls = (el.className || "").toString().split(" ").filter(Boolean).slice(0, 2).join(".");
    return el.tagName.toLowerCase() + (cls ? "." + cls : "");
  };
  const inDialog = (el) => Boolean(el.closest('[role="dialog"]'));
  for (let i = 0; i < items.length; i++) {
    for (let j = i + 1; j < items.length; j++) {
      const a = items[i], b = items[j];
      if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
      if (inDialog(a.el) !== inDialog(b.el)) continue;
      const area = cross(a.r, b.r);
      if (area) out.overlap.push([a.t, b.t, area, sel(a.el), sel(b.el)]);
    }
  }

  // 2. SVG label-on-label & label-on-marker (1px halo) collision check
  // Covers all small rect markers (<= 14px), all data circles with SVG r <= 12.5 (including slope r=8,
  // deviation r=7, tradeoff r=6, stems r=5.2, scatter r=4.6..8.5), and lineage data-main-ring="1" circles.
  for (const svg of root.querySelectorAll("svg")) {
    if (!visible(svg)) continue;
    const marks = [...svg.querySelectorAll("circle, rect")].filter((el) => {
      if (!visible(el)) return false;
      const r = box(el);
      if (r.width <= 0 || r.height <= 0) return false;
      const tag = el.tagName.toLowerCase();
      if (tag === "circle") {
        const svgR = Number(el.getAttribute("r") || 0);
        return svgR > 0 && (svgR <= 12.5 || el.getAttribute("data-main-ring") === "1");
      }
      return r.width <= 14 && r.height <= 14 && Number(el.getAttribute("width") || 999) <= 14;
    }).map((el) => ({el, r: box(el)}));

    const labels = [...svg.querySelectorAll("text")].filter((el) => {
      if (!visible(el)) return false;
      const r = box(el);
      return r.width > 0 && r.height > 0 && (el.textContent || "").trim().length > 0;
    }).map((el) => ({el, r: box(el), t: el.textContent.trim()}));

    for (let i = 0; i < labels.length; i++) {
      for (let j = i + 1; j < labels.length; j++) {
        const area = cross(labels[i].r, labels[j].r);
        if (area) out.svg.push([labels[i].t, labels[j].t, "label", area]);
      }
      for (const m of marks) {
        if (m.el.closest("text")) continue;
        const grown = {
          left: m.r.left - 1,
          right: m.r.right + 1,
          top: m.r.top - 1,
          bottom: m.r.bottom + 1,
        };
        const area = cross(labels[i].r, grown);
        if (area) out.svg.push([labels[i].t, m.el.tagName.toLowerCase(), "marker", area]);
      }
    }
  }

  // 3. Untitled horizontal overflow clipping check (scrollWidth > clientWidth + 1 without title tooltip)
  for (const el of root.querySelectorAll("*")) {
    if (el.closest("svg") || !visible(el)) continue;
    const cs = getComputedStyle(el);
    if (el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1 && ["hidden", "clip"].includes(cs.overflowX)) {
      if (!el.getAttribute("title")) {
        const ident = el.tagName.toLowerCase() + "." + (el.className || "").toString().split(" ")[0];
        out.trunc.push([ident, el.textContent.trim().slice(0, 40), el.scrollWidth, el.clientWidth]);
      }
    }
  }

  // 4. A key matches an element on screen with the one in the new markup that carries it (morphdom); two
  //    elements with one key make the page keep an element it should have removed
  const keyed = new Map();
  for (const el of root.querySelectorAll("[data-key]")) {
    const key = el.getAttribute("data-key");
    if (keyed.has(key)) out.keys.push([key, keyed.get(key), el.tagName.toLowerCase()]);
    else keyed.set(key, el.tagName.toLowerCase());
  }
  return out;
})()
"""


@dataclass(frozen=True)
class AuditedRun:
    key: str
    project_dir: Path
    project_id: str
    run_id: str
    run_dir: Path
    archive_html: Path


@dataclass(frozen=True)
class AuditEnvironment:
    grove_home: Path
    base_url: str
    runs: Mapping[str, AuditedRun]


def _drive_to_finish(
    engine: RuntimeEngine,
    proj: Path,
    run_id: str,
    handler: Any,
    *,
    max_ticks: int = 160,
    max_seconds: float = 300.0,
) -> dict[str, Any]:
    """Play every agent task of ``run_id`` with ``handler`` until the run is terminal.

    A step that hands out nothing to play is spent on background scripts, so the loop then waits
    for the engine's signal. ``spawn_waiter`` cannot be the condition for that: it is true only for
    the caller that takes the run's waiter lease, and the lease outlives a wait by a minute, so a
    wait that ends before the scripts do is followed by steps without ``spawn_waiter`` and still
    nothing to play. Polling those steps used to use up ``max_ticks`` while a script was still
    running (a script is a real process; ten seconds from launch to result has been measured on
    Windows).
    """
    run_dir = proj / ".grove" / "runs" / run_id
    started = time.monotonic()
    for _ in range(max_ticks):
        step = engine.next_step(run_id)
        if step["status"] in ("finished", "stopped", "failed", "attention"):
            return step
        dispatches = step.get("dispatch") or []
        for disp in dispatches:
            handler(engine, run_id, run_dir, disp)
        if not dispatches:
            if time.monotonic() - started >= max_seconds:
                raise AssertionError(f"Run {run_id} in {proj} did not reach terminal status within {max_seconds:g} s")
            engine.wait_for_change(run_id, seconds=4.0)
    raise AssertionError(f"Run {run_id} in {proj} did not reach terminal status within {max_ticks} ticks")


def _build_evotrias_run(work_root: Path) -> tuple[Path, str]:
    proj = work_root / "evotrias-poly-fit"
    proj.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ui-critic@grove.local"], cwd=proj, check=True)
    subprocess.run(["git", "config", "user.name", "Grove UI Critic"], cwd=proj, check=True)

    (proj / "pkg").mkdir()
    (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "pkg" / "solver.py").write_text(
        '"""Baseline polynomial approximation module."""\n\n'
        "COEFF_A = 1.0\n"
        "COEFF_B = 0.0\n"
        "BIAS = -5.0\n\n"
        "def predict(x: float) -> float:\n"
        "    return COEFF_A * x + COEFF_B * (x ** 2) + BIAS\n",
        encoding="utf-8",
    )
    (proj / "eval_poly.py").write_text(
        "import argparse, json, math, sys\n"
        "from pkg.solver import predict\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('--out', required=True)\n"
        "args = p.parse_args()\n"
        "for i in range(1, 52):\n"
        "    print(f'[eval] step={i:02d} probing Chebyshev node x={i/52:.3f}', flush=True)\n"
        "targets = [(x, 2.5 * x - 0.8 * (x ** 2) + 1.2) for x in (-2.0, -1.0, 0.0, 1.0, 2.0)]\n"
        "vals = [predict(x) for x, _ in targets]\n"
        "if any(not math.isfinite(v) for v in vals):\n"
        "    json.dump({'fitness': None, 'error': 'non-finite prediction'}, open(args.out, 'w'))\n"
        "    sys.exit(1)\n"
        "mse = sum((predict(x) - y) ** 2 for x, y in targets) / len(targets)\n"
        "fitness = round(1.0 / (1.0 + mse), 6)\n"
        "json.dump({'fitness': fitness, 'metrics': {'mse': round(mse, 5)}}, open(args.out, 'w'))\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=proj, check=True)
    subprocess.run(["git", "commit", "-m", "initial baseline solver"], cwd=proj, check=True, capture_output=True)

    (proj / "grove.yml").write_text(
        "method: evotrias\n"
        "run:\n"
        "  max_parallel: 2\n"
        "  seed: 42\n"
        "  budget:\n"
        "    walltime: 30m\n"
        "    tasks: 24\n"
        "  workspace:\n"
        "    protected_paths: ['eval_poly.py']\n"
        "inputs:\n"
        "  goal: 在保持数值稳定的前提下最小化 Chebyshev 节点多项式逼近均方误差\n"
        f'  evaluator: ["{PY_YAML}", "eval_poly.py", "--out", "$OUTPUT_JSON"]\n'
        "  artifact: pkg/solver.py\n"
        "  use_worktree: true\n"
        "  max_total_tasks: 5\n"
        "  lineage_root_number: 2\n"
        "  max_concurrent_tasks: 2\n"
        "  notes_enabled: true\n"
        "  meta_evolve_enabled: true\n",
        encoding="utf-8",
    )

    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    engine.add_note(run_id, "基于 c0001 引入二次项系数 -0.8 与常数偏置校准")

    variants = [
        (1.8, -0.3, 0.5, "初步引入负二次项并修正负偏置"),
        (2.1, float("nan"), 0.8, "尝试激进二阶项（触发非有限数值失败）"),
        (2.2, -0.6, 1.0, "修复 NaN 并恢复稳定二阶系数"),
        (2.45, -0.78, 1.18, "人工插话引导：精细对齐二次项与偏置"),
        (2.35, -0.70, 1.05, "跨谱系探索局部扰动"),
        (2.49, -0.795, 1.195, "精确收敛至目标二次系数邻域"),
        (2.48, -0.79, 1.19, "稳健性微调验证"),
    ]
    v_idx = [0]

    def handler(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
        tid = disp["task_id"]
        role = disp["role"]
        tdir = rdir / "tasks" / tid
        if role == "explorer":
            (tdir / "directions.json").write_text(
                json.dumps({"directions": ["一阶线性斜率与偏置联合校准", "二阶曲率补偿与正则化稳定"]}),
                encoding="utf-8",
            )
            eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="生成 2 条正交探索方向")
        elif role == "executor":
            wt_dir = proj / ".grove" / "wt" / rid / tid
            a, b, bias, desc = variants[min(v_idx[0], len(variants) - 1)]
            v_idx[0] += 1
            b_expr = "float('nan')" if math.isnan(b) else f"{b:.4f}"
            (wt_dir / "pkg" / "solver.py").write_text(
                '"""Evolved polynomial approximation module."""\n\n'
                f"COEFF_A = {a:.4f}\n"
                f"COEFF_B = {b_expr}\n"
                f"BIAS = {bias:.4f}\n\n"
                "def predict(x: float) -> float:\n"
                "    linear = COEFF_A * x + BIAS\n"
                "    quad = COEFF_B * (x * x)\n"
                "    return linear + quad\n",
                encoding="utf-8",
            )
            eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary=desc)
        elif role == "notes_writer":
            (tdir / "notes.json").write_text(
                json.dumps(
                    {
                        "notes": [
                            {
                                "title": "负二次曲率项显著消除边界残差",
                                "lesson": "当 COEFF_B 接近 -0.80 且 BIAS 接近 +1.20 时边界误差显著下降。",
                                "actionable_guidance": "保持 COEFF_A 在 [2.4, 2.55] 并微调二阶项。",
                                "evidence_summary": "修复 NaN 后拟合得分提升至 0.999+。",
                                "confidence": 0.95,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="提炼演化经验笔记")
        elif role == "meta_writer":
            (tdir / "meta.json").write_text(
                json.dumps(
                    {
                        "guidances": [
                            {
                                "title": "二阶邻域精细收缩",
                                "strategy_type": "local_refinement",
                                "diagnosis": "主干系数已进入全局最优盆地。",
                                "actionable_plan": "以 0.01 步长精细搜索。",
                                "max_uses": 2,
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="提交元指导策略")

    final = _drive_to_finish(engine, proj, run_id, handler)
    assert final["status"] == "finished"
    return proj, run_id


def _build_greedy_run(work_root: Path) -> tuple[Path, str]:
    proj = work_root / "greedy-hillclimb"
    proj.mkdir(parents=True)
    ng_dir = REPO_ROOT / "examples" / "number-guessing"
    shutil.copy2(ng_dir / "evaluator.py", proj / "evaluator.py")
    shutil.copy2(ng_dir / "initial_program.py", proj / "initial_program.py")
    (proj / "grove.yml").write_text(
        "method: greedy\n"
        "run:\n"
        "  max_parallel: 2\n"
        "  seed: 11\n"
        "inputs:\n"
        "  goal: 基于单锚点贪心爬山快速逼近隐藏目标整数\n"
        f'  evaluator: ["{PY_YAML}", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"]\n'
        "  artifact: guess.py\n"
        "  initial_program: initial_program.py\n"
        "  max_total_tasks: 4\n"
        "  max_concurrent_tasks: 2\n"
        "  max_debug_attempts: 1\n",
        encoding="utf-8",
    )
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    guesses = ["36000", "48000", "41900", "42410"]
    idx = [0]

    def handler(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
        tdir = rdir / "tasks" / disp["task_id"]
        g = guesses[min(idx[0], len(guesses) - 1)]
        idx[0] += 1
        (tdir / "guess.py").write_text(f"def guess() -> int:\n    return {g}\n", encoding="utf-8")
        eng.complete_task(rid, disp["task_id"], disp["dispatch"], status="ok", summary=f"贪心变异采样 {g}")

    final = _drive_to_finish(engine, proj, run_id, handler)
    assert final["status"] == "finished"
    return proj, run_id


def _build_mcts_run(work_root: Path) -> tuple[Path, str]:
    proj = work_root / "mcts-uct-search"
    proj.mkdir(parents=True)
    ng_dir = REPO_ROOT / "examples" / "number-guessing"
    shutil.copy2(ng_dir / "evaluator.py", proj / "evaluator.py")
    shutil.copy2(ng_dir / "initial_program.py", proj / "initial_program.py")
    (proj / "grove.yml").write_text(
        "method: mcts\n"
        "run:\n"
        "  max_parallel: 2\n"
        "  seed: 19\n"
        "inputs:\n"
        "  goal: 利用 UCT 上置信界与虚拟损失并行展开搜索树定位最优解\n"
        f'  evaluator: ["{PY_YAML}", "evaluator.py", "--artifact", "$ARTIFACT", "--out", "$OUTPUT_JSON"]\n'
        "  artifact: guess.py\n"
        "  initial_program: initial_program.py\n"
        "  max_total_tasks: 5\n"
        "  max_concurrent_tasks: 2\n"
        "  max_children_per_node: 2\n"
        "  max_debug_attempts: 1\n",
        encoding="utf-8",
    )
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    guesses = [25000, 41000, 39000, 42300, 42420]
    idx = [0]

    def handler(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
        tdir = rdir / "tasks" / disp["task_id"]
        g = guesses[min(idx[0], len(guesses) - 1)]
        idx[0] += 1
        (tdir / "guess.py").write_text(f"def guess() -> int:\n    return {g}\n", encoding="utf-8")
        eng.complete_task(rid, disp["task_id"], disp["dispatch"], status="ok", summary=f"UCT 扩展节点猜测 {g}")

    final = _drive_to_finish(engine, proj, run_id, handler)
    assert final["status"] == "finished"
    return proj, run_id


def _build_nas_agent_run(work_root: Path) -> tuple[Path, str]:
    proj = work_root / "tinynet-pareto-nas"
    shutil.copytree(REPO_ROOT / "examples" / "nas-agent", proj)
    subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "ui-critic@grove.local"], cwd=proj, check=True)
    subprocess.run(["git", "config", "user.name", "Grove UI Critic"], cwd=proj, check=True)
    subprocess.run(["git", "add", "."], cwd=proj, check=True)
    subprocess.run(["git", "commit", "-m", "init tinynet"], cwd=proj, check=True, capture_output=True)

    (proj / "grove.yml").write_text(
        f"""method: nas_agent
run:
  max_parallel: 2
  seed: 23
  resources:
    gpu:
      tokens: ["0", "1"]
      env:
        CUDA_VISIBLE_DEVICES: "{{tokens}}"
  workspace:
    mounts: ["data"]
    protected_paths: ["scripts/probe.py", "scripts/train.py"]
    env:
      PYTHONPATH: "{{{{ task.workdir }}}}/src:{{{{ task.workdir }}}}"
inputs:
  goal: 在参数量上限 950 约束下探索 TinyNet 精度与参数量的二维帕累托前沿
  probe_cmd: ["{PY_YAML}", "scripts/probe.py", "--out", "$OUTPUT_JSON"]
  train_cmd: ["{PY_YAML}", "scripts/train.py", "--epochs", "10", "--out", "$OUTPUT_JSON"]
  max_architectures: 4
  max_concurrent: 2
  max_coder_retries: 1
  max_params: 950
  max_latency_ms: 150.0
  proxy_threshold: 0.10
  train_resources:
    gpu: 1
  primary_metric: accuracy
  primary_direction: max
  secondary_metric: params
  secondary_direction: min
""",
        encoding="utf-8",
    )

    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    arch_specs = [
        ("SlimBottleneck12", 12, 6),
        ("GatedResidual16", 16, 8),
        ("WideMLP24", 24, 12),
        ("CompactMicro10", 10, 5),
    ]
    a_idx = [0]
    injected_nan = [False]

    def handler(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
        tid = disp["task_id"]
        role = disp["role"]
        raw_op = Path(disp["order_path"])
        order_path = raw_op if raw_op.is_absolute() else (proj / raw_op)
        order_txt = order_path.read_text(encoding="utf-8")
        tdir = order_path.parent

        if role == "architect":
            spec = arch_specs[min(a_idx[0], len(arch_specs) - 1)]
            a_idx[0] += 1
            (tdir / "proposal.json").write_text(
                json.dumps(
                    {
                        "arch_name": spec[0],
                        "base_arch_id": "a0001" if a_idx[0] > 2 else None,
                        "structural_changes": f"hidden={spec[1]}, bottleneck={spec[2]}",
                        "hypothesis": "门控瓶颈结构改善低参数分类边界",
                        "expected_tradeoff": "更低参数量与更高精度",
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary=f"提出架构 {spec[0]}")
        elif role == "coder":
            wt_dir = proj / ".grove" / "wt" / rid / tid
            model_py = wt_dir / "src" / "tinynet" / "model.py"
            is_debug = "mode=debug" in order_txt
            if not is_debug and not injected_nan[0] and "GatedResidual16" in order_txt:
                injected_nan[0] = True
                model_py.write_text(
                    "from tinynet.blocks import Linear, Module\n"
                    "class TinyNet(Module):\n"
                    "    def __init__(self, in_dim=8, num_classes=4):\n"
                    "        self.head = Linear(in_dim, num_classes, seed=1)\n"
                    "    def forward(self, x):\n"
                    "        return [[float('nan')] * 4 for _ in x]\n"
                    "    def backward(self, g): return g\n"
                    "    def parameters(self): return self.head.parameters()\n"
                    "def build_model(in_dim=8, num_classes=4): return TinyNet(in_dim, num_classes)\n",
                    encoding="utf-8",
                )
                (tdir / "impl.json").write_text('{"summary":"unstable draft"}', encoding="utf-8")
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="初步实现（触发 NaN 探针守卫）")
            else:
                h_dim, b_dim = 16, 8
                for name, hd, bd in arch_specs:
                    if name in order_txt:
                        h_dim, b_dim = hd, bd
                        break
                model_py.write_text(
                    "from tinynet.blocks import GatedBottleneckBlock, LayerNorm, Linear, Module, Sequential\n\n"
                    "class TinyNet(Module):\n"
                    "    def __init__(self, in_dim: int = 8, num_classes: int = 4) -> None:\n"
                    "        self.net = Sequential([\n"
                    f"            Linear(in_dim, {h_dim}, seed=5),\n"
                    f"            LayerNorm({h_dim}),\n"
                    f"            GatedBottleneckBlock({h_dim}, bottleneck_dim={b_dim}, seed=11),\n"
                    f"            Linear({h_dim}, num_classes, seed=17),\n"
                    "        ])\n\n"
                    "    def forward(self, x): return self.net.forward(x)\n"
                    "    def backward(self, g): return self.net.backward(g)\n"
                    "    def parameters(self): return self.net.parameters()\n\n"
                    "def build_model(in_dim: int = 8, num_classes: int = 4) -> TinyNet:\n"
                    "    return TinyNet(in_dim, num_classes)\n",
                    encoding="utf-8",
                )
                (tdir / "impl.json").write_text(json.dumps({"summary": f"h={h_dim}, b={b_dim}"}), encoding="utf-8")
                eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary=f"实现门控瓶颈网络 h={h_dim}")
        elif role == "reflector":
            (tdir / "reflection.json").write_text(
                json.dumps({"outcome": "pareto_advance", "lesson": "紧凑瓶颈模块提升参数效率"}),
                encoding="utf-8",
            )
            eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary="归因结构收益")

    final = _drive_to_finish(engine, proj, run_id, handler)
    assert final["status"] == "finished"
    return proj, run_id


def _build_steps_flow_run(work_root: Path) -> tuple[Path, str]:
    proj = work_root / "steps-flow-demo"
    m_dir = proj / "methods" / "steps_flow"
    (m_dir / "agents").mkdir(parents=True)
    (m_dir / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: Step worker\ntools: [read, write]\n---\nExecute step.\n",
        encoding="utf-8",
    )
    (m_dir / "method.yml").write_text(
        "name: steps_flow\n"
        'spec: "3.2"\n'
        "description: Eight-node sequential steps fixture\n"
        "entry: flow.py:StepsFlow\n"
        "notes: reject\n",
        encoding="utf-8",
    )
    (m_dir / "flow.py").write_text(
        "from grove.api import Finish, Method, Started, Task, TaskDone\n\n"
        "STEPS = [\n"
        "    ('sf_scan', '环境勘察', [{'to': 'sf_check', 'kind': 'exit'},"
        " {'to': 'sf_repair', 'kind': 'on_error'}]),\n"
        "    ('sf_check', '契约核验', [{'to': 'sf_base', 'kind': 'exit'},"
        " {'to': 'sf_repair', 'kind': 'on_error'}]),\n"
        "    ('sf_base', '基线测量', [{'to': 'sf_propose', 'kind': 'exit'},"
        " {'to': 'sf_repair', 'kind': 'on_error'}]),\n"
        "    ('sf_propose', '方案生成', [{'to': 'sf_probe', 'kind': 'exit'},"
        " {'to': 'sf_repair', 'kind': 'on_error'}]),\n"
        "    ('sf_probe', '快速探针', [{'to': 'sf_gate', 'kind': 'exit'},"
        " {'to': 'sf_repair', 'kind': 'on_error'}]),\n"
        "    ('sf_gate', '门控裁决', [{'to': 'sf_propose', 'kind': 'loop', 'label': '继续'},"
        " {'to': 'sf_report', 'kind': 'exit'}]),\n"
        "    ('sf_repair', '异常自愈', [{'to': 'sf_propose', 'kind': 'loop', 'label': '重跑'},"
        " {'to': 'sf_report', 'kind': 'exit'}]),\n"
        "    ('sf_report', '结项归档', []),\n"
        "]\n\n"
        "class StepsFlow(Method):\n"
        "    def _pub(self, ctx, done_ids):\n"
        "        ctx.publish([\n"
        "            {\n"
        "                'id': 'sf-stats',\n"
        "                'type': 'stats',\n"
        "                'data': {'items': [\n"
        "                    {'id': 'round', 'label': '当前轮次', 'value': '1/2', 'pin': True},\n"
        "                    {'id': 'jobs', 'label': '后台作业', 'value': '3/3', 'pin': True},\n"
        "                ]},\n"
        "            },\n"
        "            {\n"
        "                'id': 'sf-flow',\n"
        "                'type': 'steps',\n"
        "                'title': '八步闭环流程',\n"
        "                'data': {\n"
        "                    'steps': [\n"
        "                        {\n"
        "                            'id': sid,\n"
        "                            'label': label,\n"
        "                            'status': 'done' if sid in done_ids else 'pending',\n"
        "                            'next': nxt,\n"
        "                            'ref': {'name': sid},\n"
        "                        }\n"
        "                        for sid, label, nxt in STEPS\n"
        "                    ]\n"
        "                },\n"
        "            },\n"
        "        ])\n\n"
        "    def on_event(self, ctx, event):\n"
        "        seq = ['sf_scan', 'sf_check', 'sf_base', 'sf_propose', 'sf_repair',"
        " 'sf_propose', 'sf_probe', 'sf_gate', 'sf_report']\n"
        "        idx = int(ctx.state.get('idx', 0))\n"
        "        done = list(ctx.state.get('done', []))\n"
        "        if isinstance(event, Started):\n"
        "            self._pub(ctx, done)\n"
        "            ctx.state['idx'] = 1\n"
        "            return [Task(kind='agent', name=seq[0], role='worker', brief='step 0',"
        " deliverables=['output.json'])]\n"
        "        if isinstance(event, TaskDone):\n"
        "            if event.task.name not in done:\n"
        "                done.append(event.task.name)\n"
        "            ctx.state['done'] = done\n"
        "            self._pub(ctx, done)\n"
        "            if idx >= len(seq):\n"
        "                return [Finish('completed', summary='八步闭环完成')]\n"
        "            nxt_name = seq[idx]\n"
        "            ctx.state['idx'] = idx + 1\n"
        "            return [Task(kind='agent', name=nxt_name, role='worker', brief=f'step {idx}',"
        " deliverables=['output.json'])]\n"
        "        return []\n",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text("method: steps_flow\nrun:\n  max_parallel: 1\ninputs: {}\n", encoding="utf-8")
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]

    def handler(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
        tid = disp["task_id"]
        tdir = rdir / "tasks" / tid
        (tdir / "output.json").write_text(json.dumps({"ok": True, "task": tid}), encoding="utf-8")
        eng.complete_task(rid, tid, disp["dispatch"], status="ok", summary=f"完成 {tid}")

    final = _drive_to_finish(engine, proj, run_id, handler)
    assert final["status"] == "finished"
    return proj, run_id


def _build_showcase_13_run(work_root: Path) -> tuple[Path, str]:
    """Active (`running`) run publishing all 13 PANEL_TYPES + unknown JSON fallback + 1 malformed dropped panel."""
    proj = work_root / "full-13-panel-showcase"
    m_dir = proj / "methods" / "showcase_13"
    (m_dir / "agents").mkdir(parents=True)
    (m_dir / "agents" / "worker.md").write_text(
        "---\nname: worker\ndescription: Showcase worker\ntools: [read, write, edit, bash, glob, grep]\n"
        "---\nRun task.\n",
        encoding="utf-8",
    )
    (m_dir / "method.yml").write_text(
        "name: showcase_13\n"
        'spec: "3.1"\n'
        "description: Exhaustive 13-panel active showcase\n"
        "entry: flow.py:Showcase13\n"
        "notes: accept\n"
        "inputs:\n"
        "  goal:\n"
        "    type: string\n"
        "    default: 覆盖全部 13 种封闭面板类型、断轴、帕累托前沿、对照实验与非致命异常降级横幅的综合基准运行\n",
        encoding="utf-8",
    )
    (m_dir / "flow.py").write_text(
        """from __future__ import annotations
from grove.api import Method, Started, Task, TaskDone

class Showcase13(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            return [
                Task(name="calibrate", kind="agent", role="worker", brief="Calibrate baseline", """
        """deliverables=["cal.json", "cal.png"], meta={"cand": "c01"}),"""
        """
                Task(name="bad_probe", kind="script", argv=["python3", "-c", "import sys; """
        """print('singular matrix', flush=True); sys.exit(2)"], meta={"cand": "c02"}),"""
        """
            ]
        if isinstance(event, TaskDone) and event.task.name == "calibrate":
            ctx.state["cal_tid"] = event.task.task_id
        cal_tid = str(ctx.state.get("cal_tid") or "t-0001")
        panels = [
            {
                "id": "sc-stats",
                "type": "stats",
                "span": 2,
                "data": {
                    "items": [
                        {"id": "best_gap", "value": "0.0271", "caption": "当前最优 tour_gap", "compare": """
        '''"较基线 43.65 下降 −99.9%", "pin": True},'''
        """
                        {"id": "cand_prog", "value": "14", "unit": "/20", "caption": "已完成候选", """
        '''"compare": "2 个在途", "pin": True},'''
        """
                        {"id": "front_cnt", "value": "4", "caption": "非支配前沿解", "compare": "满足时延约束 ≤ 22ms"},
                        {"id": "accept_rate", "value": "64.3%", "caption": "有效改进率", "compare": "最近窗口 +12.4%"},
                    ]
                },
            },
            {
                "id": "sc-progress-broken",
                "type": "progress",
                "title": "历史最优收敛曲线（含断轴与阶段标记）",
                "overline": "SHOWCASE · PROGRESS",
                "span": 2,
                "caption": "纵轴在 1.2 处断开：下方压缩区保留基线 43.65，空心圆为单次尝试，底部 × 为失败评估。",
                "data": {
                    "x": {"label": "评估序号", "kind": "index"},
                    "y": {"label": "tour_gap", "direction": "min", "tail": [1.2, 50.0], "tail_ticks": [43.65]},
                    "series": [
                        {"id": "best", "name": "历史最优", "role": "primary", "draw": "step", "points": """
        """[[0, 43.65], [1, 0.82], [3, 0.34], [6, 0.12], [9, 0.051], [12, 0.0271]]},"""
        """
                        {"id": "mean", "name": "窗口均值", "draw": "line", "points": [[1, 0.95], [3, 0.56], """
        """[6, 0.29], [9, 0.14], [12, 0.075]]},"""
        """
                        {"id": "unmapped", "name": "未知角色回退灰线", "role": "non_existent_role", "draw": """
        '''"line", "points": [[1, 1.05], [6, 0.48], [12, 0.19]]},'''
        """
                    ],
                    "attempts": [[0, 43.65], [1, 0.82], [2, None], [3, 0.34], [4, 0.61], [5, None], [6, """
        """0.12], [7, 0.22], [8, 0.15], [9, 0.051], [10, 0.088], [11, 0.064], [12, 0.0271]],"""
        """
                    "refs": [{"value": 43.65, "label": "初始基线"}, {"value": 0.10, "label": "达标阈值", """
        '''"role": "good"}],'''
        """
                    "bands": [{"from": 0.5, "to": 4.5, "label": "根探索阶段", "role": "lilac"}, {"from": """
        """4.5, "to": 12.5, "label": "定向演化阶段"}],"""
        """
                    "marks": [{"x": 6, "y": 0.12, "label": "P1", "role": "good"}, {"x": 9, "y": 0.051, """
        '''"label": "G1", "role": "amber"}],'''
        """
                    "stalls": [{"from": 6, "to": 8.6, "at": 0.12, "label": "局部平台期"}],
                },
            },
            {
                "id": "sc-scatter",
                "type": "scatter",
                "title": "精度与推理时延权衡前沿",
                "overline": "SHOWCASE · SCATTER",
                "span": 1,
                "caption": "实心青点为二维非支配前沿，红色虚线与浅红区为硬时延上限 22ms，基线在图外。",
                "data": {
                    "x": {"label": "推理时延 ms", "direction": "min"},
                    "y": {"label": "验证得分", "direction": "max"},
                    "points": [
                        {"id": "c01", "x": 8.4, "y": 0.872, "front": True},
                        {"id": "c04", "x": 12.6, "y": 0.924, "front": True},
                        {"id": "c09", "x": 18.2, "y": 0.958, "front": True},
                        {"id": "c11", "x": 19.5, "y": 0.941, "front": True},
                        {"id": "c05", "x": 15.8, "y": 0.895, "front": False},
                        {"id": "c07", "x": 24.6, "y": 0.949, "front": False},
                    ],
                    "baseline": {"x": 64.2, "y": 0.615, "label": "base"},
                    "constraint": {"at_most": True, "value": 22.0, "label": "时延上限 22ms"},
                },
            },
            {
                "id": "sc-bars",
                "type": "bars",
                "title": "候选吞吐量排行（带参照刻度）",
                "overline": "SHOWCASE · BARS",
                "span": 1,
                "caption": "第一名采用三色渐变条，细竖线为上一轮参照值。",
                "data": {
                    "direction": "max",
                    "x": {"label": "吞吐量 req/s"},
                    "rows": [
                        {"label": "c12 (最优)", "value": 842.0, "ref": 710.0, "delta": {"text": "+18.6%", """
        '''"role": "good"}},'''
        """
                        {"label": "c09", "value": 786.0, "ref": 710.0},
                        {"label": "c06", "value": 724.0, "ref": 710.0},
                        {"label": "c03", "value": 648.0, "ref": 710.0, "delta": {"text": "−8.7%", "role": "bad"}},
                    ],
                },
            },
            {
                "id": "sc-stems",
                "type": "stems",
                "title": "父子代相对改进幅度（Stems）",
                "overline": "SHOWCASE · STEMS",
                "span": 2,
                "caption": "每根竖线连接父代得分与子代得分；绿色为改进，红色为退步，紫色虚线为历史最优包络。",
                "data": {
                    "x": {"label": "候选次序"},
                    "y": {"label": "tour_gap", "direction": "min"},
                    "zones": [{"to": 2, "label": "初始根方向"}],
                    "rows": [
                        {"x": "c01", "from": None, "to": 0.82, "kind": "root", "role": "primary"},
                        {"x": "c02", "from": None, "to": 0.96, "kind": "root", "role": "amber"},
                        {"x": "c03", "from": 0.82, "to": 0.34, "kind": "good", "label": "P1", "band": [0.76, 0.88]},
                        {"x": "c04", "from": 0.34, "to": 0.51, "kind": "bad"},
                        {"x": "c06", "from": 0.34, "to": 0.12, "kind": "good", "label": "P2"},
                        {"x": "c09", "from": 0.12, "to": 0.051, "kind": "good"},
                        {"x": "c12", "from": 0.051, "to": 0.0271, "kind": "good", "label": "★"},
                    ],
                },
            },
            {
                "id": "sc-lineage",
                "type": "lineage",
                "title": "多谱系候选树现状",
                "data": {
                    "lanes": [{"id": "l1", "label": "谱系 A"}, {"id": "l2", "label": "谱系 B"}],
                    "best": "c12",
                    "focus": "c12",
                    "nodes": [
                        {"id": "c01", "label": "c01", "gen": 0, "lane": "l1", "parent": None, """
        '''"quality": 0.35, "state": "done", "ref": {"meta": {"cand": "c01"}}},'''
        """
                        {"id": "c02", "label": "c02", "gen": 0, "lane": "l2", "parent": None, """
        '''"quality": 0.0, "state": "failed", "ref": {"meta": {"cand": "c02"}}},'''
        """
                        {"id": "c06", "label": "c06", "gen": 1, "lane": "l1", "parent": "c01", """
        '''"quality": 0.78, "state": "done", "ref": {"meta": {"cand": "c01"}}},'''
        """
                        {"id": "c12", "label": "c12", "gen": 2, "lane": "l1", "parent": "c06", """
        '''"quality": 1.0, "state": "done", "badges": ["user"], "insp": ["c02"], "ref": {"meta": {"cand": "c01"}}},'''
        """
                        {"id": "c13", "label": "c13", "gen": 3, "lane": "l1", "parent": "c12", """
        '''"quality": None, "state": "running", "ref": {"meta": {"cand": "c13"}}},'''
        """
                    ],
                },
            },
            {
                "id": "sc-steps",
                "type": "steps",
                "title": "辅助步骤拓扑",
                "data": {
                    "steps": [
                        {"id": "calibrate", "title": "基线标定", "status": "done", "next": "explore"},
                        {"id": "explore", "title": "并行搜索", "status": "running", "next": [{"to": """
        '''"calibrate", "kind": "loop"}, {"to": "verify", "kind": "exit"}]},'''
        """
                        {"id": "verify", "title": "终态校验", "status": "pending", "next": []},
                    ]
                },
            },
            {
                "id": "sc-graph",
                "type": "graph",
                "place": "charts",
                "title": "组合图拓扑（Graph）",
                "overline": "SHOWCASE · GRAPH",
                "span": 2,
                "data": {
                    "groups": [
                        {"id": "g1", "label": "标定阶段", "kind": "phase", "layout": "flow"},
                        {"id": "g2", "label": "候选演化", "kind": "lane", "layout": "generations"},
                    ],
                    "nodes": [
                        {"id": "c01", "group": "g1", "kind": "candidate", "name": "基线方案", "state": "done",
                         "metrics": [{"id": "score", "value": 0.72, "direction": "max"}]},
                        {"id": "c06", "group": "g2", "kind": "candidate", "name": "改进方案", "state": "done",
                         "metrics": [{"id": "score", "value": 0.85, "direction": "max"}]},
                        {"id": "c12", "group": "g2", "kind": "candidate", "name": "最优方案", "state": "done",
                         "metrics": [{"id": "score", "value": 0.94, "direction": "max"}]},
                    ],
                    "edges": [
                        {"from": "c01", "to": "c06", "kind": "parent"},
                        {"from": "c06", "to": "c12", "kind": "parent"},
                    ],
                    "best": "c12",
                },
            },
            {
                "id": "sc-heatmap",
                "type": "heatmap",
                "title": "分轮指标热力图（Heatmap）",
                "overline": "SHOWCASE · HEATMAP",
                "span": 1,
                "data": {
                    "rows": ["组 A", "组 B"],
                    "columns": ["轮 1", "轮 2", "轮 3"],
                    "values": [[0.72, 0.81, 0.88], [0.69, 0.79, 0.93]],
                    "direction": "max",
                    "row_nodes": ["c01", "c12"],
                },
            },
            {
                "id": "sc-distribution",
                "type": "distribution",
                "title": "谱系得分分布（Distribution）",
                "overline": "SHOWCASE · DISTRIBUTION",
                "span": 1,
                "data": {
                    "mode": "box",
                    "y": {"label": "得分", "direction": "max"},
                    "groups": [
                        {"label": "谱系 A", "values": [0.71, 0.78, 0.84, 0.91]},
                        {"label": "谱系 B", "values": [0.65, 0.73, 0.79, 0.86]},
                    ],
                },
            },
            {
                "id": "sc-image",
                "type": "image",
                "place": "charts",
                "title": "标定快照（Image）",
                "overline": "SHOWCASE · IMAGE",
                "span": 1,
                "data": {"src": {"task": cal_tid, "path": "cal.png"}, "alt": "标定图", "caption": "基线标定快照"},
            },
            {
                "id": "sc-gallery",
                "type": "gallery",
                "place": "charts",
                "title": "快照图集（Gallery）",
                "overline": "SHOWCASE · GALLERY",
                "span": 1,
                "data": {
                    "columns": 2,
                    "items": [
                        {"src": {"task": cal_tid, "path": "cal.png"}, "caption": "视图 1"},
                        {"src": {"task": cal_tid, "path": "cal.png"}, "caption": "视图 2"},
                    ],
                },
            },
            {
                "id": "sc-table",
                "type": "table",
                "title": "候选排行榜（前 10 默认展示 + 展开全部 + 负号规范）",
                "overline": "SHOWCASE · TABLE",
                "span": 2,
                "data": {
                    "columns": ["候选", "谱系", "tour_gap", "较父代变化", "耗时 (s)", "备注"],
                    "highlight": 2,
                    "delta": 3,
                    "direction_col": 2,
                    "direction": "min",
                    "sections": [{"at": 0, "label": "有效收敛候选"}, {"at": 10, "label": "早期探索记录"}],
                    "rows": [
                        [f"c{12 - i:02d}", "谱系 A" if i % 2 == 0 else "谱系 B", round(0.0271 + i * 0.031, """
        '''4), f"-{42.5 - i * 3.1:.1f}%" if i < 9 else "+6.4%", round(12.4 + i * 1.7, 1), None if i % 3 == 0 else '''
        '''"达标"]'''
        """
                        for i in range(12)
                    ],
                },
            },
            {
                "id": "sc-markdown",
                "type": "markdown",
                "title": "方法运行说明",
                "overline": "SHOWCASE · MARKDOWN",
                "data": {
                    "text": "## 演化态势摘要\\n- **主导特征**：二阶曲率修正项在 `c12` 上将残差压缩至 `0.0271`。\\n- """
        '''**约束检查**：所有前沿候选均满足 `latency <= 22ms`。\\n\\n```python\\ndef score(latency):\\n'''
        '''    return 0.0271 if latency <= 22 else 0.0\\n```"'''
        """
                },
            },
            {
                "id": "sc-grouped",
                "type": "grouped",
                "title": "分组对照实验（Grouped）",
                "overline": "SHOWCASE · GROUPED",
                "tools": [{"kind": "segment", "param": "split", "options": ["Protected", "Exposed"], "on": 0}],
                "data": {
                    "y": {"label": "得分", "range": [0.6, 0.85]},
                    "series": [{"label": "Original", "role": "neutral"}, {"label": "OOD", "role": "primary"}],
                    "groups": [
                        {"label": "Baseline", "values": [0.664, 0.639], "caption": {"text": "−0.025", "role": "bad"}},
                        {"label": "Proposed", "values": [0.785, 0.792], "role": "primary", "caption": """
        """{"text": "+0.007", "role": "good"}},"""
        """
                    ],
                },
            },
            {
                "id": "sc-tradeoff",
                "type": "tradeoff",
                "title": "并发度双轴权衡（Tradeoff）",
                "overline": "SHOWCASE · TRADEOFF",
                "data": {
                    "x": ["c=1", "c=2", "c=4", "c=8"],
                    "bars": {"label": "墙钟耗时 (s)", "values": [510, 320, 145, 92], "labels": ["", "−37%", """
        '''"−72%", "−82%"]},'''
        """
                    "line": {"label": "最终误差", "values": [0.031, 0.029, 0.027, 0.035]},
                    "select": 2,
                    "knee": 2,
                    "knee_label": "最优性价比拐点",
                },
            },
            {
                "id": "sc-deviation",
                "type": "deviation",
                "title": "消融实验偏差（Deviation）",
                "overline": "SHOWCASE · DEVIATION",
                "data": {
                    "direction": "max",
                    "rows": [
                        {"label": "Full System", "value": 0.7329, "ref": True},
                        {"label": "w/o Notes", "value": 0.7190, "ci": 0.006},
                        {"label": "w/o Guidance", "value": 0.7085, "ci": 0.008},
                        {"label": "+ Worktree Guard", "value": 0.7510, "ci": 0.005},
                    ],
                },
            },
            {
                "id": "sc-slope",
                "type": "slope",
                "title": "分布内外迁移偏移（Slope）",
                "overline": "SHOWCASE · SLOPE",
                "data": {
                    "x": {"label": "In-Distribution Score", "range": [0.62, 0.82]},
                    "y": {"label": "Out-of-Distribution Score", "range": [0.62, 0.82]},
                    "rows": [
                        {"label": "Baseline A", "from": [0.66, 0.64], "to": [0.74, 0.69], "role": "coral"},
                        {"label": "Variant B", "from": [0.73, 0.74], "to": [0.80, 0.79], "role": "primary"},
                    ],
                },
            },
            {
                "id": "sc-unknown",
                "type": "future_tensor_topology",
                "title": "未知扩展面板兼容回退",
                "overline": "SHOWCASE · JSON FALLBACK",
                "data": {"schema_version": "4.0-exp", "layers": [8, 16, 4]},
            },
            {
                "id": "malformed-progress-no-dir",
                "type": "progress",
                "title": "损坏的进度图",
                "data": {"x": {"label": "step"}, "y": {"label": "score"}, "series": [{"id": "s", """
        '''"points": [[0, 1.0]]}]},'''
        """
            },
        ]
        ctx.publish(panels)
        if isinstance(event, TaskDone) and event.task.name == "calibrate":
            return [
                Task(name="explore", kind="agent", role="worker", brief="Active worker 1", """
        """deliverables=["out1.json"], meta={"cand": "c13"}),"""
        """
                Task(name="explore_queued", kind="agent", role="worker", brief="Queued worker 2", """
        """deliverables=["out2.json"], meta={"cand": "c14"}),"""
        """
            ]
        return []
""",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        "method: ./methods/showcase_13\n"
        "run:\n"
        "  max_parallel: 1\n"
        "  seed: 7\n"
        "  budget:\n"
        "    walltime: 1h\n"
        "    active_time: 45m\n"
        "    tasks: 20\n"
        "inputs:\n"
        "  goal: 覆盖全部 18 种面板类型、断轴、帕累托前沿、对照实验、媒体与非致命异常降级横幅的综合基准运行\n",
        encoding="utf-8",
    )

    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]
    rdir = proj / ".grove" / "runs" / run_id
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
        b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
    )

    s1 = engine.next_step(run_id)
    for d in s1["dispatch"]:
        tdir = rdir / "tasks" / d["task_id"]
        (tdir / "cal.json").write_text('{"ok":true}', encoding="utf-8")
        (tdir / "cal.png").write_bytes(tiny_png)
        engine.complete_task(run_id, d["task_id"], d["dispatch"], status="ok", summary="基线标定完成")
    engine.wait_for_change(run_id, seconds=4.0)
    s2 = engine.next_step(run_id)
    assert s2["status"] == "running"
    engine.add_note(run_id, "优先验证低时延 <= 15ms 的量化分支")
    WebExporter().export_run_archive(rdir)
    return proj, run_id


def _build_fallback_strip_run(work_root: Path) -> tuple[Path, str]:
    """Bare run without custom panels or budget -> verifies '不限' budget & fallback task_strip Process view."""
    proj = work_root / "minimal-task-strip"
    m_dir = proj / "methods" / "bare_flow"
    (m_dir / "agents").mkdir(parents=True)
    (m_dir / "agents" / "runner.md").write_text(
        "---\nname: runner\ndescription: Bare runner\ntools: [read, write]\n---\nRun task.\n",
        encoding="utf-8",
    )
    (m_dir / "method.yml").write_text(
        "name: bare_flow\n"
        'spec: "3.1"\n'
        "description: Bare method without custom panels\n"
        "entry: flow.py:BareFlow\n"
        "notes: reject\n"
        "inputs:\n"
        "  goal:\n"
        "    type: string\n"
        "    default: 验证无自定义面板推送时的公共层默认任务分组带与无预算护栏展示\n",
        encoding="utf-8",
    )
    (m_dir / "flow.py").write_text(
        """from __future__ import annotations
from grove.api import Finish, Method, Started, Task, TaskDone

class BareFlow(Method):
    def on_event(self, ctx, event):
        if isinstance(event, Started):
            return [Task(name="prepare_data", kind="agent", role="runner", brief="Prepare", deliverables=["prep.json"])]
        if isinstance(event, TaskDone) and event.task.name == "prepare_data":
            return [Task(name="verify_schema", kind="agent", role="runner", brief="Verify", deliverables=["ver.json"])]
        if isinstance(event, TaskDone) and event.task.name == "verify_schema":
            return [Finish("completed", summary="公共层基础流程验证完成")]
        return []
""",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        "method: ./methods/bare_flow\n"
        "run:\n"
        "  max_parallel: 1\n",
        encoding="utf-8",
    )
    engine = RuntimeEngine(proj)
    run_id = engine.start_or_resume()["run_id"]

    def handler(eng: RuntimeEngine, rid: str, rdir: Path, disp: Mapping[str, Any]) -> None:
        tdir = rdir / "tasks" / disp["task_id"]
        for fn in ("prep.json", "ver.json"):
            (tdir / fn).write_text('{"ok":true}', encoding="utf-8")
        eng.complete_task(rid, disp["task_id"], disp["dispatch"], status="ok", summary=f"{disp['role']} done")

    final = _drive_to_finish(engine, proj, run_id, handler)
    assert final["status"] == "finished"
    return proj, run_id


@pytest.fixture(scope="module")
def playwright_browser() -> Iterator[Browser]:
    if CHROME_EXECUTABLE is None:
        pytest.skip("Chrome not found: install it or point GROVE_TEST_CHROME at the executable")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=str(CHROME_EXECUTABLE), args=["--no-sandbox"], env=browser_env())
        try:
            yield browser
        finally:
            browser.close()


def _give_an_agent_task_its_conversation(root: Path, built: tuple[Path, str]) -> None:
    """File the conversation of one evotrias agent task the way Claude Code writes it, so the live server
    finds it through ``CLAUDE_CONFIG_DIR`` (which the fixture points into the sandbox before it starts).

    The dispatches carry no agent id, so the server matches the transcript by the work order named in the
    subagent's first message — the same path a real session takes when the hook never bound.
    """
    from test_host_transcripts import _conversation, _write_lines

    proj, run_id = built
    conn = open_db_readonly(proj / ".grove" / "runs" / run_id / "grove.db")
    try:
        rows = conn.execute(
            "SELECT task_id FROM tasks WHERE run_id = ? AND kind = 'agent' AND meta_json LIKE '%c0002%'"
            " ORDER BY created_at DESC LIMIT 1",
            (run_id,),
        ).fetchall()
    finally:
        conn.close()
    assert rows, "expected an agent task of candidate c0002 in the evotrias run"
    task_id = str(dict(rows[0])["task_id"])
    _write_lines(
        root / "claude_home" / "projects" / project_key(proj) / "s-ui-audit" / "subagents" / "agent-evo1.jsonl",
        _conversation(task_id, run_id=run_id),
    )
    # What was looked for is remembered for a task that is over (``host/transcripts.py``): the conversation
    # planted here came after the task ended, as in a new reading of the server
    forget_transcripts()
    # The engine exported the archive the moment the run finished, when no conversation existed yet:
    # make it again so the offline page carries this conversation too
    WebExporter().export_run_archive(proj / ".grove" / "runs" / run_id)


@pytest.fixture(scope="module")
def audit_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[AuditEnvironment]:
    root = tmp_path_factory.mktemp("grove_cp3_ui_audit")
    gh = root / "grove_home"
    work = root / "work"
    gh.mkdir(parents=True)
    work.mkdir(parents=True)

    prev_gh = os.environ.get("GROVE_HOME")
    os.environ["GROVE_HOME"] = str(gh)
    # Where the server looks for hosts' session transcripts: a sandbox, not the real home
    prev_cfg_dirs = {name: os.environ.get(name) for name in ("CLAUDE_CONFIG_DIR", "CAC_CONFIG_DIR")}
    os.environ["CLAUDE_CONFIG_DIR"] = str(root / "claude_home")
    os.environ.pop("CAC_CONFIG_DIR", None)
    srv = None
    try:
        builders = {
            "evotrias": _build_evotrias_run,
            "greedy": _build_greedy_run,
            "mcts": _build_mcts_run,
            "nas_agent": _build_nas_agent_run,
            "steps_flow": _build_steps_flow_run,
            "showcase_13": _build_showcase_13_run,
            "fallback_strip": _build_fallback_strip_run,
        }
        raw_runs: dict[str, tuple[Path, str]] = {k: fn(work) for k, fn in builders.items()}
        _give_an_agent_task_its_conversation(root, raw_runs["evotrias"])

        srv = create_server(grove_home=gh, host="127.0.0.1", port=0)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()

        projects, listed_runs = srv.registry.list_runs()
        proj_id_by_dir = {str(Path(p["project_dir"]).resolve()): p["project_id"] for p in projects}
        assert len(listed_runs) == 7

        audited: dict[str, AuditedRun] = {}
        exporter = WebExporter()
        for key, (pdir, rid) in raw_runs.items():
            rdir = pdir / ".grove" / "runs" / rid
            archive_path = rdir / "run-page.html"
            if not archive_path.is_file():
                exporter.export_run_archive(rdir)
            audited[key] = AuditedRun(
                key=key,
                project_dir=pdir.resolve(),
                project_id=proj_id_by_dir[str(pdir.resolve())],
                run_id=rid,
                run_dir=rdir.resolve(),
                archive_html=archive_path.resolve(),
            )

        yield AuditEnvironment(grove_home=gh, base_url=srv.url, runs=audited)
    finally:
        if srv is not None:
            srv.shutdown()
            srv.server_close()
        web_meta = gh / "web.json"
        if web_meta.is_file():
            try:
                pid = int(json.loads(web_meta.read_text(encoding="utf-8")).get("pid") or 0)
                if pid > 0 and pid != os.getpid():
                    os.kill(pid, 15)
            except Exception:
                pass
        if prev_gh is None:
            os.environ.pop("GROVE_HOME", None)
        else:
            os.environ["GROVE_HOME"] = prev_gh
        for name, prev in prev_cfg_dirs.items():
            if prev is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = prev


# The pages whose documents record what they throw (``_open_ready``)
_NOTED_PAGES: weakref.WeakSet[Page] = weakref.WeakSet()


def _tail(request: Any) -> str:
    """The end of what a request asked for, as a failure names it."""
    return str(request.url).split("/", 3)[-1][-90:]


def _open_ready(page: Page, url: str, theme: str) -> dict[str, Any]:
    """Navigate cleanly (forcing a full hash reload through about:blank when needed), set theme, wait for fonts, and
    verify the DOM.

    The page is drawn at once and filled in when its data has come (the root carries ``data-loading`` until
    then): what is looked at is the page with its data."""
    page.goto("about:blank")
    # What a page that does not become ready was waiting for is gone with the timeout; keep what was still asked
    # and what the page threw
    pending: dict[str, float] = {}
    slowest: list[tuple[float, str]] = []
    errors: list[str] = []
    if page not in _NOTED_PAGES:
        _NOTED_PAGES.add(page)
        # What the page throws, kept in the page from its first script on: an error while a page is being
        # loaded leaves no trace by the time the wait for it has run out
        page.add_init_script(
            "window.__groveNotes = []; for (const [kind, read] of [['error', (e) => e.message || e], "
            "['unhandledrejection', (e) => 'rejection: ' + ((e.reason && e.reason.stack) || e.reason)]]) "
            "addEventListener(kind, (e) => window.__groveNotes.push(String(read(e)).slice(0, 600)));"
        )

    def note(request: Any) -> None:
        pending[_tail(request)] = time.perf_counter()

    def answered(request: Any) -> None:
        started = pending.pop(_tail(request), None)
        if started is not None:
            slowest.append((round((time.perf_counter() - started) * 1000), _tail(request)))

    def failed(error: Any) -> None:
        errors.append(str(error)[:200])

    def said(message: Any) -> None:
        if message.type == "error":
            where = f" {message.location.get('url', '')[-50:]}" if message.location else ""
            errors.append(f"console: {message.text[:160]}{where}")

    page.on("request", note)
    page.on("requestfinished", answered)
    page.on("requestfailed", answered)
    page.on("pageerror", failed)
    page.on("console", said)
    try:
        page.goto(url)
        page.wait_for_function(
            "() => document.readyState === 'complete' && document.fonts.status === 'loaded' && "
            "document.querySelector('#app') && document.querySelector('#app').children.length > 0 && "
            "!document.documentElement.hasAttribute('data-loading')"
        )
    except Exception:
        state = page.evaluate(
            "() => ({ready: document.readyState, fonts: document.fonts.status, loading: "
            "document.documentElement.hasAttribute('data-loading'), hash: location.hash.slice(1, 60), "
            "children: document.querySelector('#app') ? document.querySelector('#app').children.length : -1, "
            "notes: (window.__groveNotes || []).slice(0, 6)})"
        )
        waited = sorted(slowest, reverse=True)[:4]
        raise AssertionError(
            f"the page did not become ready: {state}; unanswered: {sorted(pending)}; "
            f"slowest (ms): {waited}; errors: {errors}"
        ) from None
    finally:
        page.remove_listener("request", note)
        page.remove_listener("requestfinished", answered)
        page.remove_listener("requestfailed", answered)
        page.remove_listener("pageerror", failed)
        page.remove_listener("console", said)
    page.evaluate(f"document.documentElement.setAttribute('data-theme', '{theme}')")
    page.wait_for_timeout(120)
    return page.evaluate(CHECK_DOM_GEOMETRY_JS)


def _assert_zero_dom_defects(result: Mapping[str, Any], context_label: str) -> None:
    assert result["overlap"] == [], f"[{context_label}] HTML text overlap detected: {result['overlap']}"
    assert result["svg"] == [], f"[{context_label}] SVG label/marker collision detected: {result['svg']}"
    assert result["trunc"] == [], f"[{context_label}] Untitled text truncation detected: {result['trunc']}"
    assert result.get("keys", []) == [], f"[{context_label}] Two elements with one key: {result.get('keys')}"


def _figure_as_shown(text: str) -> str:
    """What the page writes for a figure the server sent as text: six significant digits at most, as JSON writes
    them (1.0 is 1). What is not a figure is shown as it came."""
    try:
        return format(float(text), ".6g")
    except ValueError:
        return text


def test_negative_dom_verifier_self_test(playwright_browser: Browser, tmp_path: Path) -> None:
    """Mandatory negative self-test (master-plan.md §6.2.1): prove checker flags all 4 defect classes."""
    defective_html = tmp_path / "defective_selftest.html"
    defective_html.write_text(
        """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"></head><body>
  <div id="app" style="position:relative;padding:20px;font-family:monospace">
    <div style="position:absolute;left:24px;top:24px">Overlapping Header Alpha</div>
    <div style="position:absolute;left:28px;top:26px">Overlapping Header Beta</div>
    <div class="untitled-clip" style="width:64px;overflow-x:hidden;white-space:nowrap">
      This clipped text intentionally lacks a title tooltip attribute
    </div>
    <svg width="220" height="110">
      <circle cx="70" cy="55" r="5" fill="#d8414f"/>
      <text x="70" y="58" class="lab" text-anchor="middle">CollidingLabel</text>
    </svg>
    <div data-key="row:run:r-1">First element with a key</div>
    <div data-key="row:run:r-1">Second element with the same key</div>
  </div>
</body></html>""",
        encoding="utf-8",
    )
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        page.goto(defective_html.as_uri())
        page.wait_for_function("() => document.readyState === 'complete' && document.fonts.status === 'loaded'")
        res = page.evaluate(CHECK_DOM_GEOMETRY_JS)
        assert len(res["overlap"]) > 0, f"Expected overlap > 0 on synthetic overlap, got {res}"
        assert len(res["svg"]) > 0, f"Expected svg > 0 on synthetic marker collision, got {res}"
        assert len(res["trunc"]) > 0, f"Expected trunc > 0 on synthetic untitled clipping, got {res}"
        assert len(res["keys"]) > 0, f"Expected keys > 0 on synthetic duplicate key, got {res}"
    finally:
        page.close()


def test_negative_dom_verifier_self_test_closed_folds(playwright_browser: Browser, tmp_path: Path) -> None:
    """The content of a closed fold is laid out but not painted, so it must not be measured; its summary
    must be. Three synthetic pages: (i) a closed fold whose hidden content would overlap the following
    paragraph is clean, (ii) the fold opened turns the same overlap into a reported defect, (iii) the
    summary of a closed fold that overlaps a neighbour is still reported."""
    # (i) and (ii) share the markup, differing only in the fold's open state
    page_body = (
        """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"></head><body>
  <div id="app" style="position:relative;padding:20px;font-family:monospace">
    <details {OPEN}>
      <summary>Closed fold heading line</summary>
      <div style="position:absolute;left:24px;top:64px;width:320px">Hidden content laid out but never painted</div>
    </details>
    <div style="position:absolute;left:28px;top:68px;width:320px">Paragraph right under the fold content</div>
  </div>
</body></html>"""
    )
    closed_html = tmp_path / "fold_closed_selftest.html"
    closed_html.write_text(page_body.replace("{OPEN}", ""), encoding="utf-8")
    open_html = tmp_path / "fold_open_selftest.html"
    open_html.write_text(page_body.replace("{OPEN}", "open"), encoding="utf-8")
    summary_html = tmp_path / "fold_summary_selftest.html"
    summary_html.write_text(
        """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"></head><body>
  <div id="app" style="position:relative;padding:20px;font-family:monospace">
    <div style="position:absolute;left:30px;top:240px;width:300px">Neighbour line of the summary</div>
    <details>
      <summary style="position:absolute;left:24px;top:236px;width:320px">Summary overlapping a """
        """neighbour while closed</summary>"""
        """
      <div>Hidden body of the same fold</div>
    </details>
  </div>
</body></html>""",
        encoding="utf-8",
    )

    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        # (i) The hidden content of the closed fold would overlap the paragraph; nothing is painted → clean
        page.goto(closed_html.as_uri())
        page.wait_for_function("() => document.readyState === 'complete' && document.fonts.status === 'loaded'")
        res = page.evaluate(CHECK_DOM_GEOMETRY_JS)
        assert res == {"overlap": [], "svg": [], "trunc": [], "keys": []}, f"closed fold must be clean, got {res}"

        # (ii) The same markup with the fold open: the content really overlaps the paragraph → reported
        page.goto(open_html.as_uri())
        page.wait_for_function("() => document.readyState === 'complete' && document.fonts.status === 'loaded'")
        res = page.evaluate(CHECK_DOM_GEOMETRY_JS)
        assert len(res["overlap"]) >= 1, f"Expected the open fold's overlap to be reported, got {res}"
        assert any(
            (pair[0].startswith("Hidden content") and pair[1].startswith("Paragraph right"))
            or (pair[0].startswith("Paragraph right") and pair[1].startswith("Hidden content"))
            for pair in res["overlap"]
        ), f"Expected the fold content x paragraph pair, got {res['overlap']}"

        # (iii) The summary of a closed fold stays visible: an overlap of its text is still reported
        page.goto(summary_html.as_uri())
        page.wait_for_function("() => document.readyState === 'complete' && document.fonts.status === 'loaded'")
        res = page.evaluate(CHECK_DOM_GEOMETRY_JS)
        assert len(res["overlap"]) >= 1, f"Expected the closed fold's summary overlap to be reported, got {res}"
        assert any(
            (pair[0].startswith("Summary overlapping") and pair[1].startswith("Neighbour line"))
            or (pair[0].startswith("Neighbour line") and pair[1].startswith("Summary overlapping"))
            for pair in res["overlap"]
        ), f"Expected the summary x neighbour pair, got {res['overlap']}"
    finally:
        page.close()


def test_all_13_panel_types_covered_and_comparative_svgs_rendered(
    playwright_browser: Browser,
    audit_env: AuditEnvironment,
) -> None:
    """Verify all 13 closed PANEL_TYPES render native charts/cards (no raw JSON stub for valid comparative panels)."""
    sc = audit_env.runs["showcase_13"]
    views = json.loads((sc.run_dir / "views.json").read_text(encoding="utf-8"))
    published_types = {p["type"] for p in views["panels"]}
    assert set(PANEL_TYPES).issubset(published_types), f"Missing PANEL_TYPES: {set(PANEL_TYPES) - published_types}"
    assert len(views["issues"]) == 1
    assert views["issues"][0]["panel_id"] == "malformed-progress-no-dir"

    for theme in ("light", "dark"):
        for vw, vh in ((1280, 800), (1600, 1000)):
            page = playwright_browser.new_page(viewport={"width": vw, "height": vh})
            try:
                res = _open_ready(
                    page,
                    f"{audit_env.base_url}/#/run/{sc.run_id}/charts?project={sc.project_id}",
                    theme,
                )
                _assert_zero_dom_defects(res, f"showcase_13:charts:top:{theme}:{vw}x{vh}")

                # Dropped-panel non-fatal warning banner MUST appear at top of Charts tab
                warn_text = page.locator(".warn-banner").inner_text()
                assert "malformed-progress-no-dir" in warn_text

                # Scatter out-of-range baseline callout MUST render inside SVG without collision
                scatter_card = page.locator('.gcard[data-panel-id="sc-scatter"]')
                assert "在图外" in (scatter_card.locator("svg").text_content() or "")

                # All 4 comparative experiment panel types MUST render collision-free <svg> plots
                for comp_id in ("sc-grouped", "sc-tradeoff", "sc-deviation", "sc-slope"):
                    card = page.locator(f'.gcard[data-panel-id="{comp_id}"]')
                    assert card.count() == 1, f"Missing comparative card {comp_id}"
                    assert card.locator("svg").count() == 1, f"Expected native <svg> inside {comp_id}"
                    assert card.locator("pre.json").count() == 0
                    card.scroll_into_view_if_needed()
                    page.wait_for_timeout(60)
                    _assert_zero_dom_defects(
                        page.evaluate(CHECK_DOM_GEOMETRY_JS),
                        f"showcase_13:{comp_id}:{theme}:{vw}x{vh}",
                    )

                # Concrete comparative SVG anatomy checks (chart-style.md §2 & panel-contract.md §4)
                grouped_card = page.locator('.gcard[data-panel-id="sc-grouped"]')
                assert grouped_card.locator("svg rect.bar").count() == 4
                assert grouped_card.locator("svg path.brk").count() >= 1
                assert "纵轴不从 0 起，柱长不能按比例读" in grouped_card.inner_text()

                tradeoff_card = page.locator('.gcard[data-panel-id="sc-tradeoff"]')
                assert tradeoff_card.locator("svg rect.bar").count() == 4
                assert tradeoff_card.locator("svg path.ln").count() >= 1
                assert "最优性价比拐点" in (tradeoff_card.locator("svg").text_content() or "")

                dev_card = page.locator('.gcard[data-panel-id="sc-deviation"]')
                assert dev_card.locator("svg circle").count() == 4
                dev_svg_txt = dev_card.locator("svg").text_content() or ""
                assert "\u22121.9%" in dev_svg_txt
                assert "+2.5%" in dev_svg_txt

                slope_card = page.locator('.gcard[data-panel-id="sc-slope"]')
                assert slope_card.locator("svg > circle").count() == 4
                assert slope_card.locator("svg g.hits circle").count() == 4
                assert slope_card.locator("svg path.head").count() == 2
                assert "y = x" in (slope_card.locator("svg").text_content() or "")

                # Unknown panel type MUST still gracefully render JSON fallback
                unknown_card = page.locator('.gcard[data-panel-id="sc-unknown"]')
                assert unknown_card.locator("pre.json").count() == 1

                # New v1 panel types: graph, heatmap, distribution, image, gallery
                for pid in ("sc-graph", "sc-heatmap", "sc-distribution"):
                    pcard = page.locator(f'.gcard[data-panel-id="{pid}"]')
                    assert pcard.count() == 1, f"Missing panel card {pid}"
                    assert pcard.locator("svg").count() == 1, f"Expected native <svg> inside {pid}"
                    pcard.scroll_into_view_if_needed()
                    page.wait_for_timeout(60)
                    _assert_zero_dom_defects(
                        page.evaluate(CHECK_DOM_GEOMETRY_JS),
                        f"showcase_13:{pid}:{theme}:{vw}x{vh}",
                    )
                for pid, expected_imgs in (("sc-image", 1), ("sc-gallery", 2)):
                    mcard = page.locator(f'.gcard[data-panel-id="{pid}"]')
                    assert mcard.count() == 1, f"Missing media card {pid}"
                    assert mcard.locator("img[data-media-task]").count() == expected_imgs
            finally:
                page.close()


def test_code_in_a_markdown_panel_is_coloured_and_stays_coloured(
    playwright_browser: Browser, audit_env: AuditEnvironment
) -> None:
    """The server sends a Markdown panel's code as plain text. The page colours it with highlight.js, as it does
    in the reading view, and a redraw keeps the coloured block as it is."""
    sc = audit_env.runs["showcase_13"]
    ctx = playwright_browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    try:
        _open_ready(page, f"{audit_env.base_url}/#/run/{sc.run_id}/overview?project={sc.project_id}", "light")
        code = page.locator('.gcard[data-panel-id="sc-markdown"] pre code')
        assert code.text_content() == "def score(latency):\n    return 0.0271 if latency <= 22 else 0.0\n"
        assert code.locator(".hljs-keyword").count() >= 1
        # A property set from the test survives only while this exact element is on the page
        code.evaluate("el => { el.__groveProbe = 'kept'; }")
        page.evaluate("() => window.Grove.redraw()")
        page.wait_for_timeout(80)
        assert code.evaluate("el => el.__groveProbe") == "kept"
        assert code.locator(".hljs-keyword").count() >= 1
    finally:
        ctx.close()


# ---- WP6: a node's page, a task's page, and 返回


def _hash(page: Page) -> str:
    return str(page.evaluate("() => location.hash"))


def _boxes(page: Page, selectors: list[str]) -> dict[str, Any]:
    """The box of the first element each selector names, in pixels of the viewport (``None`` for one not there)."""
    return page.evaluate(
        """(selectors) => Object.fromEntries(selectors.map((sel) => {
          const el = document.querySelector(sel);
          if (!el) return [sel, null];
          const r = el.getBoundingClientRect();
          return [sel, {left: r.left, top: r.top, right: r.right, bottom: r.bottom, w: r.width, h: r.height}];
        }))""",
        selectors,
    )


def _wait_drawn(page: Page, selector: str) -> None:
    """Wait until the page shows ``selector`` and nothing more is being read for its address."""
    page.wait_for_selector(selector)
    page.wait_for_function("() => !document.documentElement.hasAttribute('data-loading')")
    page.wait_for_timeout(150)


def _leave_page(page: Page) -> None:
    """Press a page's 返回."""
    page.locator(".pagebar [data-back]").first.click()


def _code_step(page: Page) -> Any:
    """The step of a node's page that is its code task."""
    step = page.locator('[data-key^="step:"]').filter(has_text="修复")
    return step.first if step.count() else page.locator('[data-key^="step:"]').filter(has_text="executor").first


def _assert_back_at_top_left(page: Page, button: str) -> None:
    """WP6 A6.4 for a page or a view: 返回 is within 24 px of the content area's left edge, within 16 px under
    the run's top bar, and at least 24 px each way."""
    boxes = _boxes(page, ["header.top", "main.main", button])
    back, main, top = boxes[button], boxes["main.main"], boxes["header.top"]
    assert back and main and top, boxes
    assert back["left"] - main["left"] <= 24 and back["top"] - top["bottom"] <= 16, boxes
    assert back["w"] >= 24 and back["h"] >= 24, back


def _assert_view_bar(page: Page, overlay: str, title: str, view: str) -> None:
    """WP6 A6.6 for a reading view: 返回 at the top left where a page's is, no 收起, the crumb ``title › view``."""
    top = page.locator(f"{overlay} .ov-top")
    assert top.locator("[data-back]").count() == 1
    assert "收起" not in page.locator(overlay).inner_text()
    assert top.locator(".ov-name").inner_text().strip() == title
    assert top.locator(".ov-title").inner_text().strip() == view
    _assert_back_at_top_left(page, f"{overlay} .btn-back")


def _open_node_via_drawer(page: Page, trigger: Any, node_id: str) -> None:
    """Click a node-linked trigger, assert #node-drawer opens, then click through to /node/<node_id>."""
    trigger.click()
    page.wait_for_selector("#node-drawer.is-open")
    page.locator(f'#node-drawer [data-open-node="{node_id}"]').first.click()
    _wait_drawn(page, '[data-key="page:node"]')


@pytest.mark.parametrize("viewport", [(1280, 800), (1600, 900)])
def test_a_node_opens_a_page_of_its_own_and_back_returns_to_where_the_person_was(
    playwright_browser: Browser, audit_env: AuditEnvironment, viewport: tuple[int, int]
) -> None:
    """WP6 A6.2-A6.5 and A6.11 with two-level drawer cadence and Option A tables/records split."""
    vw, vh = viewport
    evo = audit_env.runs["evotrias"]
    base = audit_env.base_url
    run_at = f"{base}/#/run/{evo.run_id}"
    query = f"?project={evo.project_id}"
    process = f"#/run/{evo.run_id}/process{query}"
    node_at = f"#/run/{evo.run_id}/node/c0002{query}"
    ctx = playwright_browser.new_context(viewport={"width": vw, "height": vh})
    page = ctx.new_page()
    page.set_default_timeout(60_000)
    try:
        # 1. Option A: tasks live on records tab; clicking a task returns to records at saved scroll
        _open_ready(page, f"{run_at}/records{query}", "light")
        page.locator("main.main").evaluate("el => { el.scrollTop = 200; }")
        page.wait_for_timeout(120)
        left_at = page.locator("main.main").evaluate("el => el.scrollTop")
        assert left_at > 0, "the records tab has nothing to scroll at this viewport"
        records_at = _hash(page)
        page.locator("tr[data-open-task]").first.evaluate(
            "el => el.dispatchEvent(new MouseEvent('click', {bubbles: true}))"
        )
        _wait_drawn(page, '[data-key="page:task"]')
        task_at = _hash(page)
        assert task_at.startswith(f"#/run/{evo.run_id}/task/") and task_at.endswith(query), task_at
        _leave_page(page)
        _wait_drawn(page, "nav.tabs")
        assert _hash(page) == records_at, _hash(page)
        page.wait_for_timeout(300)
        assert page.locator("main.main").evaluate("el => el.scrollTop") == left_at

        # Tables tab holds candidate tables: clicking a row opens #node-drawer in place without losing tabs
        _open_ready(page, f"{run_at}/tables{query}", "light")
        t_row = page.locator("tr[data-inspect-node]").first
        if t_row.count():
            t_row.click()
            page.wait_for_selector("#node-drawer.is-open")
            assert "inspect=" in _hash(page)
            assert page.locator("nav.tabs").count() == 1
            page.keyboard.press("Escape")
            page.wait_for_timeout(120)
            assert page.locator("#node-drawer.is-open").count() == 0

        # 2. A node of the lineage: first click opens #node-drawer, CTA opens /node/c0002
        payload = _run_payload(page, base, evo)
        node = next(n for n in payload["nodes"] if n["id"] == "c0002")
        _open_ready(page, f"{run_at}/process{query}", "light")
        _open_node_via_drawer(page, page.locator('.lineage-node[data-node-id="c0002"]'), "c0002")
        _wait_drawn(page, '[data-key="node-steps"] [data-key^="step:"]')
        assert _hash(page) == node_at, _hash(page)
        assert page.locator("#inspector, nav.tabs").count() == 0
        assert page.locator(".pagebar [data-back]").count() == 1
        assert page.locator(".page-title").inner_text().strip() == (node["title"] or node["label"] or node["id"])
        assert page.locator(".pagebar-side .chip").first.inner_text().strip() == "完成"
        result = page.locator('[data-key="node-result"]')
        heads = [head.strip() for head in result.locator("th").all_inner_texts()]
        assert heads == ["指标", "本方案", "基线", "较基线", "目标", "判定"], heads
        assert result.locator("tbody tr").count() == len(node["metrics"])
        assert page.locator('[data-key^="step:"]').count() == len(node["task_ids"])
        # A6.3: title, status and result in the first screen; A6.4: 返回 at the top left
        boxes = _boxes(page, [".page-title", ".pagebar-side", '[data-key="node-result"]'])
        for name, box in boxes.items():
            assert box and box["top"] >= 0 and box["bottom"] <= vh and box["left"] >= 0 and box["right"] <= vw, (
                name,
                box,
            )
        _assert_back_at_top_left(page, ".pagebar .btn-back")

        # 3. Esc closes drawer on process; 返回, Esc and Back leave /node/c0002 back to process
        _open_ready(page, f"{run_at}/process{query}", "light")
        page.locator('.lineage-node[data-node-id="c0002"]').click()
        page.wait_for_selector("#node-drawer.is-open")
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)
        assert page.locator("#node-drawer.is-open").count() == 0
        assert _hash(page) == process, _hash(page)

        for leave in (
            partial(_leave_page, page),
            lambda: page.keyboard.press("Escape"),
            page.go_back,
        ):
            _open_ready(page, f"{run_at}/process{query}", "light")
            _open_node_via_drawer(page, page.locator('.lineage-node[data-node-id="c0002"]'), "c0002")
            leave()
            _wait_drawn(page, ".cv-scale")
            assert _hash(page) == process, _hash(page)
            assert page.locator("nav.tabs .tab-link").count() == 5

        # Process scrolled, then Ctrl+click opens /node/c0002 directly, then 返回 restores scroll
        _open_ready(page, f"{run_at}/process{query}", "light")
        page.locator("main.main").evaluate("el => { el.scrollTop = 400; }")
        page.wait_for_timeout(120)
        scrolled = page.locator("main.main").evaluate("el => el.scrollTop")
        page.locator('.lineage-node[data-node-id="c0002"]').evaluate(
            "el => el.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, ctrlKey: true}))"
        )
        _wait_drawn(page, '[data-key="page:node"]')
        _leave_page(page)
        _wait_drawn(page, ".cv-scale")
        page.wait_for_timeout(400)
        assert page.locator("main.main").evaluate("el => el.scrollTop") == scrolled

        # 4. The addresses on their own, and through a reload: the pages stay, and 返回 goes to the process tab
        for address, shown in ((node_at, '[data-key="node-result"]'), (task_at, '[data-key="task-reading"]')):
            page.goto("about:blank")
            page.goto(f"{base}/{address}")
            _wait_drawn(page, shown)
            page.reload()
            _wait_drawn(page, shown)
            assert _hash(page) == address, _hash(page)
            assert page.locator(".pagebar [data-back]").count() == 1
        _leave_page(page)
        _wait_drawn(page, ".cv-scale")
        assert _hash(page) == process, _hash(page)
    finally:
        ctx.close()


# What a page asks the server for from the moment it is installed, each ask with the page as it is then; and the
# first frame in which the node's page can be seen, with its title, whether it is still loading and how many
# asks were made by then. Polling is stopped: its periodic reading of the run is not the node page's doing.
_NODE_PAGE_ASKS_JS = """
() => {
  const asks = [];
  const realFetch = window.fetch;
  window.fetch = function (input, init) {
    asks.push({
      url: typeof input === "string" ? input : input.url,
      node: !!document.querySelector('[data-key="page:node"]'),
      loading: document.documentElement.hasAttribute("data-loading"),
      frame: frames,
    });
    return realFetch.call(this, input, init);
  };
  let frames = 0;
  const first = { seen: false };
  const loop = () => {
    frames += 1;
    if (!first.seen && document.querySelector('[data-key="page:node"]')) {
      first.seen = true;
      first.frame = frames;
      first.loading = document.documentElement.hasAttribute("data-loading");
      first.title = ((document.querySelector(".page-title") || {}).textContent || "").trim();
      first.asks = asks.length;
      first.at = performance.now();
    }
    requestAnimationFrame(loop);
  };
  requestAnimationFrame(loop);
  window.Grove.poll.stop();
  window.__nodeOpens = { asks, first, clickedAt: null };
}
"""


def test_a_node_opens_its_page_from_what_the_page_has_and_waits_for_nothing_from_the_server(
    playwright_browser: Browser, audit_env: AuditEnvironment
) -> None:
    """WP7 A7.1. A click on a node draws its page from what the page already has: in the first frame in which
    the page can be seen its title is there, nothing is loading and nothing has been asked for, and no run
    data is asked for at all. What is asked for, once the page is on screen, is the one task whose curves the
    node's page shows in the background (WP6): a placeholder until they come, the page complete meanwhile."""
    evo = audit_env.runs["evotrias"]
    base = audit_env.base_url
    query = f"?project={evo.project_id}"
    ctx = playwright_browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.set_default_timeout(60_000)
    held: list[Route] = []
    try:
        _open_ready(page, f"{base}/#/run/{evo.run_id}/process{query}", "light")
        payload = _run_payload(page, base, evo)
        node = next(n for n in payload["nodes"] if n["id"] == "c0002")
        by_id = {task["task_id"]: task for task in payload["all_tasks"]}
        evaluated = [
            by_id[task_id]
            for task_id in node["task_ids"]
            if by_id[task_id]["kind"] == "script" and by_id[task_id]["status"] == "done" and by_id[task_id]["result"]
        ]
        assert evaluated, "the node has an evaluation whose curves its page reads in the background"
        def hold(route: Route) -> None:
            held.append(route)

        # Keep the curves' answer back until the page has been looked at
        page.route("**/api/task?*", hold)
        page.evaluate(_NODE_PAGE_ASKS_JS)
        page.evaluate(
            """() => {
              document
                .querySelector('.lineage-node[data-node-id="c0002"]')
                .dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true}));
            }"""
        )
        page.wait_for_selector("#node-drawer.is-open")
        assert page.evaluate("window.__nodeOpens.asks.length") == 0, "drawer opens with 0 fetches"
        page.keyboard.press("Escape")
        page.wait_for_timeout(80)
        page.evaluate(
            """() => {
              window.__nodeOpens.clickedAt = performance.now();
              document
                .querySelector('.lineage-node[data-node-id="c0002"]')
                .dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, ctrlKey: true}));
            }"""
        )
        page.wait_for_function("() => window.__nodeOpens.first.seen")
        first = page.evaluate("window.__nodeOpens.first")
        title = node["title"] or node["label"] or node["id"]
        assert first["title"] == title, first
        assert first["loading"] is False, "the node's page is not held as loading for anything"
        assert first["asks"] == 0, "nothing was asked for before the node's page could be seen"
        assert first["at"] - page.evaluate("window.__nodeOpens.clickedAt") < 1000.0, first

        # The page is complete while the curves' answer is still kept back
        page.wait_for_timeout(400)
        assert page.locator("html[data-loading]").count() == 0
        assert page.locator(".page-title").inner_text().strip() == title
        assert page.locator('[data-key="node-result"] tbody tr').count() == len(node["metrics"])
        assert page.locator('[data-key^="step:"]').count() == len(node["task_ids"])
        assert page.locator('[data-key="charts-waiting"]').count() == 1
        asks = page.evaluate("window.__nodeOpens.asks")
        assert not [ask for ask in asks if "/api/run" in ask["url"]], asks
        assert len(asks) == 1 and asks[0]["url"].startswith("/api/task?"), asks
        asked = dict(part.split("=", 1) for part in asks[0]["url"].split("?", 1)[1].split("&"))
        assert asked["task_id"] == evaluated[-1]["task_id"], asks
        assert asks[0]["node"] and not asks[0]["loading"], asks
        assert asks[0]["frame"] >= first["frame"], "the curves are asked for once the page is on screen"

        # The answer comes: the curves are drawn where the placeholder was (the section goes when the job
        # printed none), and nothing more is asked for
        assert len(held) == 1
        held[0].continue_()
        page.wait_for_selector('[data-key="charts-waiting"]', state="detached")
        page.wait_for_timeout(300)
        assert page.evaluate("window.__nodeOpens.asks.length") == 1, "the curves are asked for once"
    finally:
        page.unroute_all(behavior="ignoreErrors")
        ctx.close()


def test_the_reading_views_and_the_goal_view_open_over_their_pages_and_keep_their_addresses(
    playwright_browser: Browser, audit_env: AuditEnvironment
) -> None:
    """WP6 A6.6 and A6.11. The order, the conversation, the log and the diff open over a task's page; each is an
    address, kept through a reload, and 返回 or Esc takes the view off and leaves the task's page as it was.
    The goal view is an address too, and 返回 goes back to the overview it was opened from."""
    evo = audit_env.runs["evotrias"]
    base = audit_env.base_url
    run_at = f"{base}/#/run/{evo.run_id}"
    query = f"?project={evo.project_id}"
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        page.set_default_timeout(60_000)
        _open_ready(page, f"{run_at}/process{query}", "light")
        _open_node_via_drawer(page, page.locator('.lineage-node[data-node-id="c0002"]'), "c0002")
        _wait_drawn(page, '[data-key="node-steps"] [data-key^="step:"]')
        node_url = _hash(page)
        code_step = _code_step(page)
        entries = page.evaluate("() => history.length")
        for tab in ("order", "transcript", "diff"):
            code_step.locator(f'[data-step-tab="{tab}"]').click()
            page.wait_for_timeout(150)
            # The tab chosen lives in the address (``st``), so a reload or a new tab keeps it; it opens
            # nothing: the node's page is the one on screen and no entry joins the browser's history
            at = _hash(page)
            assert at.startswith(node_url) and f"%3A{tab}" in at, f"in-place tab {tab}: {at}"
        assert page.evaluate("() => history.length") == entries
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "node:inplace-tabs")
        page.reload()
        _wait_drawn(page, '[data-key="node-steps"] [data-key^="step:"]')
        page.wait_for_timeout(300)
        assert _code_step(page).locator('[data-step-tab="diff"]').get_attribute("aria-pressed") == "true"
        code_step.locator("[data-open-task]").click()
        _wait_drawn(page, '[data-key="page:task"] .doc-entry[data-read-open="transcript"]')
        task_at = _hash(page)
        task_title = page.locator(".page-title").inner_text().strip()
        for kind, view, said in (
            ("order", "order", "工单 · 第 1 次执行"),
            ("transcript", "transcript", "代理会话 · 第 1 次执行"),
        ):
            page.locator(f'[data-read-open="{kind}"]').first.click()
            page.wait_for_selector("#read-overlay:not([hidden]) .ov-title")
            page.wait_for_timeout(200)
            assert f"view={view}" in _hash(page), _hash(page)
            _assert_view_bar(page, "#read-overlay", task_title, said)
            _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"read:{view}")
            # A reload keeps the view: it is where the address says
            page.reload()
            page.wait_for_selector("#read-overlay:not([hidden]) .ov-title")
            page.wait_for_timeout(300)
            assert f"view={view}" in _hash(page), _hash(page)
            _assert_view_bar(page, "#read-overlay", task_title, said)
            # 返回 takes the view off a page opened by its address too, and leaves the task's page
            page.locator("#read-overlay [data-back]").click()
            page.wait_for_timeout(150)
            assert page.locator("#read-overlay").is_hidden()
            assert _hash(page) == task_at, _hash(page)
        # Esc does the same
        page.locator('[data-read-open="order"]').first.click()
        page.wait_for_selector("#read-overlay:not([hidden])")
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
        assert page.locator("#read-overlay").is_hidden()
        assert _hash(page) == task_at, _hash(page)

        # The code diff over the same page
        page.locator("[data-open-diff]").first.click()
        page.wait_for_selector("#diff-overlay:not([hidden]) .ov-title")
        page.wait_for_timeout(200)
        assert "view=diff" in _hash(page), _hash(page)
        _assert_view_bar(page, "#diff-overlay", task_title, "代码改动")
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "diff:over-task")
        page.locator("#diff-overlay [data-back]").click()
        page.wait_for_timeout(150)
        assert page.locator("#diff-overlay").is_hidden()
        assert _hash(page) == task_at, _hash(page)

        # The log of a script task: the view of the whole of it. (A page that was reloaded is one opened by
        # its address, and its 返回 goes to the process tab: the evaluation's page is opened from the node's.)
        page.goto("about:blank")
        page.goto(f"{base}/#/run/{evo.run_id}/node/c0002{query}")
        _wait_drawn(page, '[data-key="node-steps"] [data-key^="step:"]')
        page.locator('[data-key^="step:"]').filter(has_text="脚本").last.locator("[data-open-task]").click()
        page.wait_for_selector('[data-key="page:task"] [data-read-open="log"]')
        eval_title = page.locator(".page-title").inner_text().strip()
        log_at = _hash(page)
        page.locator('[data-read-open="log"]').click()
        page.wait_for_selector("#read-overlay:not([hidden]) .ov-title")
        page.wait_for_timeout(200)
        assert "view=log" in _hash(page), _hash(page)
        _assert_view_bar(page, "#read-overlay", eval_title, "日志")
        page.locator("#read-overlay [data-back]").click()
        page.wait_for_timeout(150)
        assert page.locator("#read-overlay").is_hidden()
        assert _hash(page) == log_at, _hash(page)

        # The goal view: opened from the top bar, kept through a reload, left by 返回 to the overview
        overview = f"#/run/{evo.run_id}/overview{query}"
        goal_at = f"#/run/{evo.run_id}/goal{query}"
        _open_ready(page, f"{run_at}/overview{query}", "light")
        page.locator("[data-open-goal]").click()
        _wait_drawn(page, '[data-key="page:goal"]')
        assert _hash(page) == goal_at, _hash(page)
        assert page.locator(".pagebar [data-back]").count() == 1
        assert "收起" not in page.locator("main.main").inner_text()
        _assert_back_at_top_left(page, ".pagebar .btn-back")
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "goal:evotrias")
        page.reload()
        _wait_drawn(page, '[data-key="page:goal"]')
        assert _hash(page) == goal_at, _hash(page)
        _leave_page(page)
        _wait_drawn(page, ".ov-card")
        assert _hash(page) == overview, _hash(page)
    finally:
        page.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("viewport", [(1280, 800), (1600, 1000)])
def test_full_matrix_live_server_views_and_interactions(
    playwright_browser: Browser,
    audit_env: AuditEnvironment,
    theme: str,
    viewport: tuple[int, int],
) -> None:
    """Sweep Light & Dark × 1280x800 & 1600x1000 across Home, all 5 tabs, 7 runs, a node's page, a task's page,
    the reading views, and Code Diff."""
    vw, vh = viewport
    ctx = playwright_browser.new_context(viewport={"width": vw, "height": vh}, color_scheme=theme)
    page = ctx.new_page()
    page.add_init_script(f"localStorage.setItem('grove-theme', '{theme}');")
    tag = f"{theme}:{vw}x{vh}"

    try:
        # 1. Multi-Project Home (`/`)
        res_home = _open_ready(page, f"{audit_env.base_url}/#/home", theme)
        _assert_zero_dom_defects(res_home, f"home:{tag}")

        # Active running run (`showcase_13`) MUST be sorted first on Home (`pages.md` §2.1)
        first_row_text = page.locator("table.bt tbody tr").first.inner_text()
        assert "full-13-panel-showcase" in first_row_text
        assert "运行中" in first_row_text

        # A filter leaves in the table only the runs it names. The sidebar lists the same runs: a row is matched
        # with the row on screen by its key, which no other element on the page may share
        running = int(page.locator("[data-home-filter='running'] .seg-n").inner_text())
        page.locator("[data-home-filter='running']").click()
        page.wait_for_function(
            f"() => document.querySelectorAll('table.bt tbody tr').length === {running} && "
            "!document.documentElement.hasAttribute('data-loading')",
            timeout=8000,
        )
        assert page.locator("table.bt tbody tr").count() == running, "the table kept rows the filter leaves out"
        assert "filter=running" in page.url, page.url
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"home:running:{tag}")
        page.locator("[data-home-filter='all']").click()
        page.wait_for_function(
            "() => document.querySelectorAll('[data-home-filter=\"all\"] .seg-n').length === 1 && "
            "document.querySelectorAll('table.bt tbody tr').length === "
            "Number(document.querySelector('[data-home-filter=\"all\"] .seg-n').textContent)",
            timeout=8000,
        )

        # Picking a run for the comparison: the tick is on the box and the pick is in the address, whether the
        # click is on the checkbox or on the box around it; the next click takes both away
        first_box = page.locator("table.bt .row-check").first
        first_tick = first_box.locator("input")
        for click in (
            first_tick.click,
            first_tick.click,
            lambda: page.mouse.click(first_box.bounding_box()["x"] + 2, first_box.bounding_box()["y"] + 2),
            lambda: page.mouse.click(first_box.bounding_box()["x"] + 2, first_box.bounding_box()["y"] + 2),
        ):
            before = first_tick.is_checked()
            wanted = "true" if not before else "false"
            click()
            page.wait_for_function(
                f"() => document.querySelector('table.bt .row-check input').checked === {wanted}", timeout=8000
            )
            assert ("pick=" in page.url) is (not before), page.url

        # 2. Every run across Overview, Process, Charts, Tables, Records
        for key, ar in audit_env.runs.items():
            for tab in ("overview", "process", "charts", "tables", "records"):
                url = f"{audit_env.base_url}/#/run/{ar.run_id}/{tab}?project={ar.project_id}"
                res = _open_ready(page, url, theme)
                _assert_zero_dom_defects(res, f"live:{key}:{tab}:{tag}")

                # Topbar MUST NEVER overflow horizontally off-screen
                top_overflow = page.evaluate(
                    "() => { const t = document.querySelector('header.top'); "
                    "return t ? t.scrollWidth - t.clientWidth : 0; }"
                )
                assert top_overflow <= 1, f"[{key}:{tab}:{tag}] Topbar overflowed horizontally by {top_overflow}px"

                # Exactly ONE active project item highlighted in left sidebar (even when run_ids collide!)
                active_nav_cnt = page.locator(".side .nav-item.on").count()
                assert active_nav_cnt == 1, f"[{key}:{tab}:{tag}] Expected 1 active sidebar item, got {active_nav_cnt}"

                # Exactly 5 run tabs, zero replay scrubbers/sliders anywhere
                assert page.locator("nav.tabs .tab-link").count() == 5
                assert page.locator(".rp-track, .rp-btns, svg .ghost").count() == 0

                if tab == "overview":
                    # Zero full event-stream table on Overview (`pages.md` §4)
                    assert page.locator("[data-event-filter]").count() == 0
                    if vw == 1280 and vh == 800:
                        total_bottom = page.evaluate(
                            "() => { const m = document.querySelector('main.main'); "
                            "return Math.round(m.getBoundingClientRect().top + m.scrollHeight); }"
                        )
                        assert total_bottom <= 1600, (
                            f"[{key}:overview:{tag}] Overview blocks exceeded 2 screens (1600px): {total_bottom}px"
                        )
                    if key == "fallback_strip":
                        # Unset budget shows "不限" and zero progress bars
                        assert "不限" in page.locator(".base-kpis").inner_text()
                        assert page.locator(".base-kpis .bbar-track").count() == 0

                if tab == "process":
                    assert "现在在哪" in page.locator(".cv-head").inner_text()
                    if key == "greedy":
                        # The start node is a label on the code the first round set out from, not a
                        # candidate: it carries no ref to inspect and shows the default hand
                        start_node = page.locator('.lineage-node[data-node-id="start"]')
                        assert start_node.count() == 1
                        assert start_node.first.get_attribute("data-ref") is None
                        assert "cursor:default" in (start_node.first.get_attribute("style") or "")
                    elif key == "mcts":
                        root_node = page.locator('.lineage-node[data-node-id="root"]')
                        assert root_node.count() == 1
                        assert root_node.first.get_attribute("data-ref") is None
                        assert "cursor:default" in (root_node.first.get_attribute("style") or "")
                    if key in ("evotrias", "greedy", "mcts", "nas_agent"):
                        # Verify `best` node in lineage has strictly largest main ring radius!
                        radii = page.evaluate(
                            """() => [...document.querySelectorAll('.lineage-node')].map((g) => ({
                              id: g.getAttribute('data-node-id'),
                              r: Number(g.querySelector('circle[data-main-ring="1"]')?.getAttribute('r') || 0),
                              txt: g.textContent || ''
                            }))"""
                        )
                        best_nodes = [n for n in radii if "★" in n["txt"]]
                        other_nodes = [n for n in radii if "★" not in n["txt"]]
                        if best_nodes and other_nodes:
                            assert best_nodes[0]["r"] > max(n["r"] for n in other_nodes)
                    elif key == "steps_flow":
                        assert page.locator(".step-node").count() == 8
                        # Merged right-gutter on_error bus rail must terminate in a single amber arrowhead
                        err_arrows = page.evaluate(
                            """() => [...document.querySelectorAll('.cv-body svg path[marker-end]')]
                              .filter((p) => (p.getAttribute('marker-end') || '').includes('ar-err-')).length"""
                        )
                        assert err_arrows == 1, f"Expected 1 merged on_error bus arrowhead, got {err_arrows}"
                    elif key == "fallback_strip":
                        assert page.locator(".task-band-node").count() == 2

        # 3. A node's page, a task's page, the reading views and the code diff on real Git worktree (`evotrias`)
        evo = audit_env.runs["evotrias"]
        node_at = f"#/run/{evo.run_id}/node/c0002?project={evo.project_id}"
        _open_ready(page, f"{audit_env.base_url}/#/run/{evo.run_id}/process?project={evo.project_id}", theme)
        # Click repaired candidate c0002 in lineage -> opens #node-drawer, then CTA opens /node/c0002
        page.locator('.lineage-node[data-node-id="c0002"]').click()
        page.wait_for_selector("#node-drawer.is-open")
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"drawer:evotrias:c0002:{tag}")
        page.locator('#node-drawer [data-open-node="c0002"]').first.click()
        _wait_drawn(page, '[data-key="node-steps"] [data-key^="step:"]')
        assert _hash(page) == node_at, _hash(page)
        assert page.locator("#inspector, nav.tabs").count() == 0
        node_text = page.locator('[data-key="page:node"]').inner_text()
        assert "本方案" in node_text and "基线" in node_text, "the node's page does not show its figures"
        # Geometry gate on the node's page (after the click, so a defect never hides the behavioural assertions)
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"node:evotrias:c0002:{tag}")

        # Its code task, the way a person opens it: the standalone button inside the step card
        _code_step(page).locator("[data-open-task]").click()
        _wait_drawn(page, '[data-key="page:task"] .doc-entry[data-read-open="transcript"]')
        task_at = _hash(page)
        assert task_at.startswith(f"#/run/{evo.run_id}/task/") and task_at.endswith("&node=c0002"), task_at
        task_text = page.locator('[data-key="page:task"]').inner_text()
        assert "pkg/solver.py" in task_text, "Expected the agent worktree's changed file on the task's page"
        # The order is an entry card: the page says what it is and hands it to the reading view, it does not
        # print the order inline
        order_card = page.locator('[data-key="page:task"] .doc-entry[data-read-open="order"]')
        transcript_card = page.locator('[data-key="page:task"] .doc-entry[data-read-open="transcript"]')
        assert order_card.count() >= 1, "Expected the work-order entry card on the task's page"
        assert "工单" in order_card.first.inner_text()
        # The agent conversation is on file for this candidate's code task: its card is there too
        assert transcript_card.count() >= 1, "Expected the agent conversation entry card on the task's page"
        assert "代理会话" in transcript_card.first.inner_text()
        assert page.locator("[data-toggle-agent-record], [data-load-full-log]").count() == 0
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"task:evotrias:c0002:{tag}")

        # Clicking the order card opens the reading view with the order set out as a document
        order_card.first.click()
        page.wait_for_selector("#read-overlay:not([hidden])")
        page.wait_for_selector("#read-pane .doc h1")
        assert "view=order" in _hash(page)
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"read:order:{tag}")
        page.keyboard.press("Escape")
        page.wait_for_timeout(120)
        assert page.locator("#read-overlay").is_hidden()
        assert _hash(page) == task_at, _hash(page)

        # The conversation card opens the transcript: one entry per message, an outline to jump with
        transcript_card.first.click()
        page.wait_for_selector("#read-overlay:not([hidden])")
        page.wait_for_selector("#read-pane .ag-list .ag-item")
        assert page.locator(".read-files .read-step").count() >= 1
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"read:transcript:{tag}")
        page.locator("#read-overlay [data-back]").click()
        page.wait_for_timeout(120)
        assert page.locator("#read-overlay").is_hidden()
        assert _hash(page) == task_at, _hash(page)

        # The evaluation's page: the last lines of its log are on it, the whole log in the reading view
        _leave_page(page)
        page.wait_for_selector('[data-key="node-steps"] [data-key^="step:"]')
        assert _hash(page) == node_at, _hash(page)
        page.locator('[data-key^="step:"]').filter(has_text="脚本").last.locator("[data-open-task]").click()
        page.wait_for_function(
            "() => (document.querySelector('[data-key=\"page:task\"]')?.innerText || '').includes('[eval] step=')"
        )
        page.locator('[data-read-open="log"]').click()
        page.wait_for_selector("#read-overlay:not([hidden])")
        page.wait_for_function(
            "() => document.querySelector('#read-pane') && "
            "document.querySelector('#read-pane').textContent.includes('[eval] step=01')"
        )
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"read:fulllog:{tag}")
        page.locator("#read-overlay [data-back]").click()
        page.wait_for_timeout(120)
        assert page.locator("#read-overlay").is_hidden()

        # Back to the node's page, then the code task's page: Unified & Side-by-Side Code Diff + Full File
        _leave_page(page)
        page.wait_for_selector('[data-key="node-steps"] [data-key^="step:"]')
        _code_step(page).locator("[data-open-task]").click()
        page.wait_for_selector("[data-open-diff]")
        page.locator("[data-open-diff]").first.click()
        page.wait_for_selector("#diff-overlay:not([hidden])")
        page.wait_for_function("() => (document.querySelector('#diff-overlay')?.innerText || '').includes('COEFF_A')")
        assert "view=diff" in _hash(page)
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"diff:unified:{tag}")
        assert "COEFF_A" in page.locator("#diff-overlay").inner_text()

        page.locator('[data-diff-mode="split"]').click()
        page.wait_for_selector("#diff-overlay .sbs-row")
        assert page.locator("#diff-overlay .sbs-row").count() > 0
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"diff:split:{tag}")

        # The whole file is asked for first and its address comes when it has been read; the text alone is no
        # sign, as the diff shows the line ``def predict`` in its context
        page.locator("[data-open-full-file]").first.click()
        page.wait_for_function("() => location.hash.includes('full=1')")
        page.wait_for_function(
            "() => (document.querySelector('#diff-overlay')?.innerText || '').includes('def predict')"
        )
        assert "def predict" in page.locator("#diff-overlay").inner_text()
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"diff:fullfile:{tag}")
        # 返回 takes the diff off and leaves the task's page
        page.locator("#diff-overlay [data-back]").click()
        page.wait_for_timeout(120)
        assert page.locator("#diff-overlay").is_hidden()
        assert _hash(page) == task_at, _hash(page)

        # 4. A step of a procedure opens the same kind of page (`steps_flow` `sf_propose`): the node's page shows
        # what its tasks delivered and downloads it under the node's name and the step's; the task's own page
        # leaves the delivered files to the node (2026-12-31)
        sf = audit_env.runs["steps_flow"]
        _open_ready(page, f"{audit_env.base_url}/#/run/{sf.run_id}/process?project={sf.project_id}", theme)
        _open_node_via_drawer(page, page.locator('.step-node[data-step-id="sf_propose"]'), "sf_propose")
        _wait_drawn(page, '[data-key="node-steps"]')
        assert _hash(page) == f"#/run/{sf.run_id}/node/sf_propose?project={sf.project_id}", _hash(page)
        artifacts = page.locator('[data-key="node-artifacts"]')
        delivered = artifacts.locator('a[download^="sf_propose_"][download$="_output.json"]')
        assert delivered.count() >= 1, artifacts.inner_text()[-300:]
        assert all("|output.json" in (link.get_attribute("data-file-dl") or "") for link in delivered.all())
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"node:steps_flow:sf_propose:{tag}")
        page.locator('[data-key^="step:"]').first.locator("[data-open-task]").click()
        _wait_drawn(page, '[data-key="task-reading"]')
        assert "output.json" not in page.locator('[data-key="page:task"]').inner_text()
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"task:steps_flow:sf_propose:{tag}")
        # 5. Tables status filter, >10-row "看全部" toggle, empty table row, unified float decimals & Records config
        _open_ready(page, f"{audit_env.base_url}/#/run/{evo.run_id}/tables?project={evo.project_id}", theme)
        assert "暂无记录" in page.locator('.gcard[data-panel-id="evo-guidance"]').inner_text()

        sc = audit_env.runs["showcase_13"]
        _open_ready(page, f"{audit_env.base_url}/#/run/{sc.run_id}/tables?project={sc.project_id}", theme)
        assert page.locator(".gt .v.first").count() >= 1
        assert page.locator(".gt .v.second").count() >= 1
        assert "\u2212" in page.locator(".gt").inner_text()  # True minus U+2212
        assert "None" not in page.locator(".gt").inner_text()
        page.locator("[data-toggle-rows]").first.click()
        page.wait_for_timeout(80)
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"tables:expanded:{tag}")
        # Unified float decimals in column 4 (24.3, 26.0, 27.7 -> trailing .0 preserved!)
        assert "26.0" in page.locator('.gcard[data-panel-id="sc-table"]').inner_text()
        assert page.locator('[data-task-filter="failed"]').count() == 0

        _open_ready(page, f"{audit_env.base_url}/#/run/{sc.run_id}/records?project={sc.project_id}", theme)
        page.locator('[data-task-filter="failed"]').click()
        page.wait_for_timeout(80)
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"records:filtered:{tag}")
        page.locator("details.cfg-card summary").click()
        page.wait_for_timeout(80)
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"records:cfg_open:{tag}")
    finally:
        ctx.close()


def test_a_finished_run_page_stays_put_through_the_auto_refresh_tick(
    playwright_browser: Browser,
    audit_env: AuditEnvironment,
) -> None:
    """A finished run has nothing new to show: the auto refresh (a tick every 4 s) must leave the page
    alone, so where the user scrolled and which fold they opened are still there seconds later."""
    ctx = playwright_browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    try:
        evo = audit_env.runs["evotrias"]
        _open_ready(page, f"{audit_env.base_url}/#/run/{evo.run_id}/records?project={evo.project_id}", "light")
        page.locator("details.cfg-card summary").click()
        page.wait_for_timeout(80)
        assert page.locator("details.cfg-card").first.evaluate("el => el.open") is True
        # A property set from the test survives only while this exact element is on the page: a redraw
        # replaces the element even when it restores scroll and folds, so the probe tells the two apart
        page.locator("main.main").evaluate("el => { el.scrollTop = 400; el.__groveStableProbe = 'kept'; }")
        page.wait_for_timeout(5600)  # more than one refresh tick apart
        state = page.locator("main.main").evaluate("el => ({ top: el.scrollTop, probe: el.__groveStableProbe || '' })")
        assert state["probe"] == "kept", "the finished run's page was redrawn although nothing changed"
        assert state["top"] == 400, "the page moved although nothing changed"
        assert page.locator("details.cfg-card").first.evaluate("el => el.open") is True
    finally:
        ctx.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("viewport", [(1280, 800), (1600, 1000)])
def test_exported_offline_run_page_archives_matrix(
    playwright_browser: Browser,
    audit_env: AuditEnvironment,
    theme: str,
    viewport: tuple[int, int],
) -> None:
    """Verify standalone offline file:// run-page.html archives across Light & Dark × 1280x800 & 1600x1000."""
    vw, vh = viewport
    ctx = playwright_browser.new_context(viewport={"width": vw, "height": vh}, color_scheme=theme)
    page = ctx.new_page()
    page.add_init_script(f"localStorage.setItem('grove-theme', '{theme}');")
    tag = f"archive:{theme}:{vw}x{vh}"

    try:
        for key in ("evotrias", "nas_agent", "steps_flow", "showcase_13"):
            ar = audit_env.runs[key]
            html_text = ar.archive_html.read_text(encoding="utf-8")
            assert html_text.count("data:font/woff2;base64,") == 3
            uri = ar.archive_html.as_uri()

            for tab in ("overview", "process", "charts", "tables", "records"):
                res = _open_ready(page, f"{uri}#/run/{ar.run_id}/{tab}", theme)
                _assert_zero_dom_defects(res, f"{tag}:{key}:{tab}")

            if key == "evotrias":
                # The node's page, the task's page, a reading view, the diff and the goal view, offline
                _open_ready(page, f"{uri}#/run/{ar.run_id}/process", theme)
                _open_node_via_drawer(page, page.locator('.lineage-node[data-node-id="c0002"]'), "c0002")
                _wait_drawn(page, '[data-key="node-steps"] [data-key^="step:"]')
                # An archive's own addresses name the page; the project the archive carries may follow
                assert _hash(page).split("?")[0] == f"#/run/{ar.run_id}/node/c0002", _hash(page)
                _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"{tag}:evotrias:node")
                _code_step(page).locator("[data-open-task]").click()
                _wait_drawn(page, '[data-key="page:task"] .doc-entry[data-read-open="transcript"]')
                # The archive carries the agent conversation too: its entry card sits next to the order's
                assert page.locator('[data-key="page:task"] .doc-entry[data-read-open="order"]').count() >= 1
                task_at = _hash(page)
                assert "/task/" in task_at and task_at.endswith("&node=c0002"), task_at
                _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"{tag}:evotrias:task")
                page.locator('[data-read-open="order"]').first.click()
                page.wait_for_selector("#read-overlay:not([hidden]) .ov-title")
                page.wait_for_timeout(120)
                assert "view=order" in _hash(page)
                _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"{tag}:evotrias:read_order")
                page.locator("#read-overlay [data-back]").click()
                page.wait_for_timeout(120)
                assert page.locator("#read-overlay").is_hidden()
                assert _hash(page) == task_at, _hash(page)
                page.locator("[data-open-diff]").first.click()
                page.wait_for_selector("#diff-overlay:not([hidden])")
                page.wait_for_function(
                    "() => (document.querySelector('#diff-overlay')?.innerText || '').includes('COEFF_A')"
                )
                _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"{tag}:evotrias:diff_unified")
                page.locator('[data-diff-mode="split"]').click()
                page.wait_for_timeout(100)
                _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"{tag}:evotrias:diff_split")
                # Back from the diff: the task's page is where it was
                page.locator("#diff-overlay [data-back]").click()
                page.wait_for_timeout(120)
                assert page.locator("#diff-overlay").is_hidden()
                assert _hash(page) == task_at, _hash(page)
                # The goal view shows what the archive carries of the documents the run was started from
                page.locator("[data-open-goal]").click()
                _wait_drawn(page, '[data-key="page:goal"]')
                assert _hash(page).split("?")[0] == f"#/run/{ar.run_id}/goal", _hash(page)
                assert page.locator("#read-pane").inner_text().strip()
                _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"{tag}:evotrias:goal")
                # 返回 from the goal view is the browser's Back: the task's page the person came from
                page.locator(".pagebar [data-back]").click()
                page.wait_for_timeout(120)
                assert _hash(page) == task_at, _hash(page)
    finally:
        ctx.close()


# ---- WP6: the top bar, the overview's two cards, every page as a picture, the goal view, a node at work


def _api_json(page: Page, url: str) -> dict[str, Any]:
    answer = page.request.get(url)
    assert answer.ok, f"{url} answered {answer.status}"
    return dict(answer.json())


def _fetch_json(url: str) -> dict[str, Any]:
    """What the server answers ``url``, read by this test and not by the page: the page's request may be
    answered "not modified" and carry nothing."""
    with urllib.request.urlopen(url, timeout=15) as answer:
        return dict(json.loads(answer.read().decode("utf-8")))


def _run_payload(page: Page, base: str, run: AuditedRun) -> dict[str, Any]:
    """What the server sends a page for a run, as the page asks for it (none of it goes through ``page.route``)."""
    return _api_json(page, f"{base}/api/run?run_id={run.run_id}&project={run.project_id}&w=1000&hw=492")


def _open_overview(page: Page, base: str, run: AuditedRun) -> None:
    # This machine is slow at times: a page gets a minute to become ready before a test calls it broken
    page.set_default_timeout(60_000)
    _open_ready(page, f"{base}/#/run/{run.run_id}/overview?project={run.project_id}", "light")


def _card_rows(page: Page, key: str) -> list[list[dict[str, Any]]]:
    """The rows of one of the overview's two cards: each of a row's two texts, and how tall it is in lines."""
    return page.evaluate(
        """(key) => [...document.querySelectorAll(`[data-key="${key}"] .ov-row`)].map((row) =>
          [...row.querySelectorAll('.ov-row-t, .ov-row-s')].map((el) => ({
            text: el.textContent,
            lines: el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight)
          })))""",
        key,
    )


def _card_boxes(page: Page) -> list[dict[str, Any]]:
    """The two cards: where each starts, how tall it is, and how tall the scrolling part inside is and what it holds."""
    return page.evaluate(
        """() => ['ov-results', 'ov-active'].map((key) => {
          const card = document.querySelector(`[data-key="${key}"]`);
          const scroll = card.querySelector('.card-scroll');
          const r = card.getBoundingClientRect();
          return {key, top: r.top, h: r.height, inner: scroll.clientHeight, content: scroll.scrollHeight};
        })"""
    )


def test_the_overviews_two_cards_say_what_each_node_did(
    playwright_browser: Browser, audit_env: AuditEnvironment
) -> None:
    """WP6 A6.9. 「已出结果」 has a row for each node with a result: its title, then what it measured with the
    verdict; 「进行中」 a row for each node at work: its title, then what it is doing and for how long. A row
    opens the node's page."""
    base = audit_env.base_url
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        for key in ("evotrias", "showcase_13"):
            run = audit_env.runs[key]
            payload = _run_payload(page, base, run)
            results = [n for n in payload["nodes"] if (n.get("metrics") or [])]
            active = [n for n in payload["nodes"] if n["state"] == "running" and not (n.get("metrics") or [])]
            assert results or active, key
            _open_overview(page, base, run)
            shown = {card: _card_rows(page, card) for card in ("ov-results", "ov-active")}
            assert len(shown["ov-results"]) == len(results), (key, len(shown["ov-results"]), len(results))
            assert len(shown["ov-active"]) == len(active), (key, len(shown["ov-active"]), len(active))
            result_ids = page.evaluate(
                """() => [...document.querySelectorAll('[data-key="ov-results"] .ov-row')].map(
                    (el) => el.getAttribute('data-inspect-node') || ''
                )"""
            )
            by_id = {n["id"]: n for n in results}
            for nid, row in zip(result_ids, shown["ov-results"], strict=True):
                assert nid in by_id, (nid, row)
                node = by_id[nid]
                assert row[0]["text"] == (node.get("title") or node.get("label") or node["id"]), row
                assert row[1]["text"] == (node["summary"] or "—"), row
                first = node["metrics"][0]
                assert first.get("label") or first["id"] in row[1]["text"], row
                assert not first.get("verdict") or first["verdict"] in row[1]["text"], row
            if page.locator('[data-ov-sort="latest"]').count():
                page.locator('[data-ov-sort="latest"]').click()
                page.wait_for_timeout(80)
                assert "ovsort=latest" in _hash(page)
            for node, row in zip(active, shown["ov-active"], strict=True):
                assert row[0]["text"] == (node.get("title") or node.get("label") or node["id"]), row
                said = (node.get("stage") or {}).get("label") or node.get("activity") or ""
                assert row[1]["text"].startswith(said) and "已用" in row[1]["text"], row
            # A row opens #node-drawer first, then its CTA opens the node's page
            card = "ov-results" if results else "ov-active"
            first_row = page.locator(f'[data-key="{card}"] .ov-row').first
            nid = first_row.get_attribute("data-inspect-node") or ""
            assert nid, "Overview node row must carry data-inspect-node"
            _open_node_via_drawer(page, first_row, nid)
            assert _hash(page) == f"#/run/{run.run_id}/node/{nid}?project={run.project_id}", _hash(page)
    finally:
        page.close()


@pytest.mark.parametrize("viewport", [(1100, 800), (1280, 800), (1600, 900)])
@pytest.mark.parametrize("key", ["evotrias", "showcase_13"])
def test_the_overviews_two_cards_are_as_tall_as_each_other(
    playwright_browser: Browser, audit_env: AuditEnvironment, key: str, viewport: tuple[int, int]
) -> None:
    """WP6 A6.14. 「已出结果」 and 「进行中」 start at one height and end at one height, the one with less in it
    stretching to the other's, at the width where the sidebar folds by itself, at the usual width and at a wide
    one; ``showcase_13`` is the run whose one card has a single row."""
    vw, vh = viewport
    run = audit_env.runs[key]
    ctx = playwright_browser.new_context(viewport={"width": vw, "height": vh})
    page = ctx.new_page()
    try:
        _open_overview(page, audit_env.base_url, run)
        boxes = _card_boxes(page)
        assert abs(boxes[0]["top"] - boxes[1]["top"]) <= 1 and abs(boxes[0]["h"] - boxes[1]["h"]) <= 1, (key, vw, boxes)
        assert boxes[0]["inner"] <= 441 and boxes[1]["inner"] <= 441, boxes
    finally:
        ctx.close()


def test_the_overview_does_not_grow_with_a_long_summary(
    playwright_browser: Browser, audit_env: AuditEnvironment
) -> None:
    """WP6 A6.15. Every node's summary 400 characters, and one card with twice the rows of the other: no text of
    a row is taller than two lines, the inside of a card is at most 440 px and scrolls, and the two cards are
    still as tall as each other. A run listed by task does not repeat what a task wrote of itself."""
    base = audit_env.base_url
    long_text = "这一步把第一层卷积的通道数减半，同时在残差支路上加了一个一乘一的卷积来对齐通道数，" * 12
    assert len(long_text) >= 400
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        evo = audit_env.runs["evotrias"]
        results = [n for n in _run_payload(page, base, evo)["nodes"] if (n.get("metrics") or [])]
        assert results, "the evotrias run was to have nodes with a result"

        def lengthen(route: Route) -> None:
            payload = _fetch_json(route.request.url)
            for node in payload["nodes"]:
                node["summary"] = long_text
            payload["nodes"] += [
                {
                    "id": f"running-{index}",
                    "label": f"在跑的方案 {index}",
                    "state": "running",
                    "activity": long_text,
                    "summary": long_text,
                    "task_ids": [],
                    "metrics": [],
                }
                for index in range(len(results) // 2)
            ]
            for task in payload.get("all_tasks", []):
                task["summary"] = "自己写的摘要" + long_text
            route.fulfill(status=200, json=payload)

        page.route("**/api/run?*", lengthen)
        _open_overview(page, base, evo)
        shown = {card: _card_rows(page, card) for card in ("ov-results", "ov-active")}
        assert len(shown["ov-results"]) == 2 * len(shown["ov-active"]) > 0, {card: len(v) for card, v in shown.items()}
        for card, rows in shown.items():
            for row in rows:
                for text in row:
                    assert text["lines"] <= 2.01, (card, text)
        boxes = _card_boxes(page)
        assert abs(boxes[0]["h"] - boxes[1]["h"]) <= 1 and abs(boxes[0]["top"] - boxes[1]["top"]) <= 1, boxes
        assert all(card["inner"] <= 441 for card in boxes), boxes
        assert boxes[0]["content"] > boxes[0]["inner"], "six rows of two lines do not make the card scroll"
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "overview:long-summaries")

        # A run without nodes lists its tasks by what they are for, never by their own summary
        page.unroute("**/api/run?*")
        raw = "任务自己写的摘要"

        def summaries(route: Route) -> None:
            payload = _fetch_json(route.request.url)
            for task in payload.get("recent_done_tasks", []) + payload.get("active_tasks", []):
                task["summary"] = raw + long_text
            route.fulfill(status=200, json=payload)

        page.route("**/api/run?*", summaries)
        _open_overview(page, base, audit_env.runs["fallback_strip"])
        assert raw not in page.locator("main.main").inner_text()
        assert page.locator('[data-key="ov-results"] .ov-row').count() >= 1
    finally:
        page.close()


# A goal as long as the one the owner of Grove starts runs with: 400-odd characters, its first sentence alone
# longer than two lines, so that the top bar has to cut it
LONG_GOAL = (
    "在不改变现有训练流程和数据管道的前提下把候选结构的搜索空间从固定的几组卷积层数扩展到深度宽度卷积核大小"
    "残差连接位置和下采样方式五个维度同时变化的组合空间并让每一轮提出的结构都能在同一份训练预算同一份验证集划分"
    "和同一个随机种子下与基线结构公平比较其中验证集准确率作为主指标必须在下降不超过零点二个百分点的前提下尽量"
    "提高而推理时延参数量和训练一轮所需的显存作为副指标分别给出帕累托前沿上的全部候选而不是只给出一个加权的总分。"
    "第二轮起把搜索范围收窄到第一轮帕累托前沿附近的结构，同时把每一步的随机种子固定下来，"
    "以便同样的结构改动重复两次得到同样的数字。"
    "每一步都要留下代码改动记录、评测日志和与基线的对照，对照里写清楚是哪一处结构变化带来了哪一项指标的变化。"
    "第三轮起只保留副指标不劣于基线的结构继续搜索，并把每一轮的最优结构单独存档，"
    "方便之后在真实硬件上复测时延和显存。"
    "第四轮只在副指标全部达标的结构里做最后的微调，并把微调前后的数字并排写进对照表。"
)


@pytest.mark.parametrize("width", [1100, 1280])
def test_the_top_bar_keeps_to_two_rows_however_long_the_goal(
    playwright_browser: Browser, audit_env: AuditEnvironment, width: int
) -> None:
    """WP6 A6.7. With a goal as long as the owner's: the top bar is at most 112 px tall, the goal two lines at
    the most (the whole of it on hover) and the 「目标与输入」 entry is there; with the sidebar as the width has
    it and with it the other way, at the width where it folds by itself and at the usual one."""
    assert len(LONG_GOAL) >= 400
    evo = audit_env.runs["evotrias"]

    def lengthen(route: Route) -> None:
        payload = _fetch_json(route.request.url)
        payload["goal"] = LONG_GOAL
        payload["goal_short"] = goal_short(LONG_GOAL)
        route.fulfill(status=200, json=payload)

    ctx = playwright_browser.new_context(viewport={"width": width, "height": 800})
    page = ctx.new_page()
    page.route("**/api/run?*", lengthen)
    try:
        _open_overview(page, audit_env.base_url, evo)
        measured = []
        for _ in range(2):
            page.wait_for_timeout(250)
            boxes = _boxes(page, ["header.top", ".goal-text"])
            measured.append((boxes["header.top"]["h"], boxes[".goal-text"]["h"]))
            assert page.locator("[data-open-goal]").count() == 1
            assert page.locator(".goal-text").get_attribute("title") == LONG_GOAL
            assert page.locator(".goal-text").inner_text().startswith("在不改变现有训练流程")
            page.locator("[data-toggle-side]").first.click()
        for top, goal in measured:
            assert top <= 112 and goal <= 2 * 1.45 * 14 + 1, (width, measured)
    finally:
        ctx.close()


WP6_PAGES = ("home", "overview", "process", "charts", "tables", "records", "node", "task", "goal")


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("viewport", [(1100, 800), (1280, 800), (1600, 900)])
def test_every_page_is_shot_at_three_widths_in_both_themes(
    playwright_browser: Browser,
    audit_env: AuditEnvironment,
    theme: str,
    viewport: tuple[int, int],
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    """WP6 A6.13. The home page, a run's five tabs, a node's page, a task's page and the goal view at 1100,
    1280 and 1600 px, light and dark: each is drawn with nothing overlapping or cut, and kept as a picture
    (under ``GROVE_UI_SHOTS`` when it is set, else under pytest's temporary directory). The three pages are
    looked at again in a window as tall as the whole of them."""
    vw, vh = viewport
    base = audit_env.base_url
    evo = audit_env.runs["evotrias"]
    query = f"?project={evo.project_id}"
    run_at = f"{base}/#/run/{evo.run_id}"
    shots = (
        Path(os.environ["GROVE_UI_SHOTS"])
        if os.environ.get("GROVE_UI_SHOTS")
        else tmp_path_factory.mktemp("grove_wp6_shots")
    )
    shots.mkdir(parents=True, exist_ok=True)
    ctx = playwright_browser.new_context(viewport={"width": vw, "height": vh}, color_scheme=theme)
    page = ctx.new_page()
    page.add_init_script(f"localStorage.setItem('grove-theme', '{theme}');")
    # The code task of candidate c0002: its page is one of the pages looked at
    payload = _run_payload(page, base, evo)
    code = next(
        t for t in payload["all_tasks"] if t["kind"] == "agent" and (t.get("meta") or {}).get("cand") == "c0002"
    )
    pages = {
        "home": f"{base}/#/home",
        "overview": f"{run_at}/overview{query}",
        "process": f"{run_at}/process{query}",
        "charts": f"{run_at}/charts{query}",
        "tables": f"{run_at}/tables{query}",
        "records": f"{run_at}/records{query}",
        "node": f"{run_at}/node/c0002{query}",
        "task": f"{run_at}/task/{code['task_id']}{query}&node=c0002",
        "goal": f"{run_at}/goal{query}&doc=config",
    }
    try:
        for name, url in pages.items():
            res = _open_ready(page, url, theme)
            _assert_zero_dom_defects(res, f"wp6:{name}:{theme}:{vw}x{vh}")
            assert page.locator("#inspector").count() == 0
            page.screenshot(path=str(shots / f"{name}-{theme}-{vw}x{vh}.png"))
            if name in ("node", "task", "goal"):
                page.set_viewport_size({"width": vw, "height": 3200})
                page.wait_for_timeout(250)
                _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), f"wp6:{name}:{theme}:{vw}-whole")
                page.screenshot(path=str(shots / f"{name}-{theme}-{vw}-whole.png"))
                page.set_viewport_size({"width": vw, "height": vh})
        print(f"\nWP6 pictures: {shots}")
    finally:
        ctx.close()


@pytest.fixture
def running_run(tmp_path: Path) -> Iterator[tuple[str, str, Path]]:
    """``(base url, project id, project dir)`` of a read-only server on a run that is going: its one node
    (``a0001``) is being trained by a task that started five seconds ago and has printed that it is in the
    second of two epochs. The project has a research note, a spec, an evaluator script and a configuration."""
    from test_node_facts import CONFIG, _lineage, _node

    from grove.runtime._contracts import RunRow, TaskRow
    from grove.runtime.store import SQLiteStore

    forget_job_outputs()
    home, project = tmp_path / "grove_home", tmp_path / "proj"
    run_dir = project / ".grove" / "runs" / "r-1"
    log = run_dir / "tasks" / "t-0001" / "job.log"
    log.parent.mkdir(parents=True)
    log.write_bytes(b"Epoch 1/2\nepoch 2/2 step 100/500 loss=0.3123\n")
    (project / "research.md").write_text("# 研究\n\n在 TinyNet 上找更小更准的结构。\n", encoding="utf-8")
    (project / "research_spec.json").write_text('{"directions": {"accuracy": "max"}}', encoding="utf-8")
    (project / "scripts").mkdir()
    (project / "scripts" / "probe.py").write_text("print('accuracy', 0.99)\n", encoding="utf-8")
    (project / "grove.yml").write_text("method: nas_agent\ninputs:\n  goal: 目标：时延减半。\n", encoding="utf-8")
    (home / "projects").mkdir(parents=True)
    (home / "projects" / "proj.json").write_text(
        json.dumps({"project_name": "proj", "project_dir": str(project), "updated_at": 1.0, "latest_run_id": "r-1"}),
        encoding="utf-8",
    )
    started = time.time() - 5
    with SQLiteStore(run_dir / "grove.db") as store:
        store.insert_run(
            RunRow(
                run_id="r-1",
                method_name="nas_agent",
                method_dir="methods/nas_agent",
                project_dir=str(project),
                status="running",
                seed=0,
                config_json=json.dumps(CONFIG),
                created_at=started - 1,
            )
        )
        store.insert_task(
            TaskRow(
                task_id="t-0001",
                run_id="r-1",
                name="train",
                title="训练方案 1",
                kind="script",
                status="running",
                log_path=str(log),
                meta_json=json.dumps({"cand": "a0001"}),
                created_at=started - 1,
                started_at=started,
            )
        )
    (run_dir / "views.json").write_text(
        json.dumps([_lineage(_node("a0001", name="通道减半", state="running"))]), encoding="utf-8"
    )
    srv = create_server(project_dir=project, host="127.0.0.1", port=0, grove_home=home)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        projects, _ = srv.registry.list_runs()
        yield f"http://127.0.0.1:{srv.port}", str(projects[0]["project_id"]), project
    finally:
        srv.shutdown()
        srv.server_close()


def test_the_goal_view_shows_each_document_as_it_is_on_file_and_keeps_its_address(
    playwright_browser: Browser, running_run: tuple[str, str, Path]
) -> None:
    """WP6 A6.8. The goal view lists the goal and every document the run was started from; each opens by its
    own address (``doc=``) and shows what is on file, rendered or coloured; a reload keeps the one chosen, and
    返回 works."""
    base, project_id, project = running_run
    goal_at = f"#/run/r-1/goal?project={project_id}"
    on_file = {
        "research": (project / "research.md").read_text(encoding="utf-8"),
        "spec": (project / "research_spec.json").read_text(encoding="utf-8"),
        "evaluator": (project / "scripts" / "probe.py").read_text(encoding="utf-8"),
        "config": (project / "grove.yml").read_text(encoding="utf-8"),
    }
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        _open_ready(page, f"{base}/#/run/r-1/overview?project={project_id}", "light")
        assert page.locator('header.top [data-open-doc="research"]').inner_text().strip() == "research.md"
        page.locator('header.top [data-open-doc="spec"]').click()
        _wait_drawn(page, '[data-key="page:goal"]')
        assert _hash(page) == f"{goal_at}&doc=spec", _hash(page)
        _open_ready(page, f"{base}/{goal_at}", "light")
        _wait_drawn(page, '[data-key="page:goal"]')
        listed = sorted(
            page.evaluate("() => [...document.querySelectorAll('[data-select-doc]')].map((el) => el.dataset.selectDoc)")
        )
        assert listed == ["config", "evaluator", "goal", "research", "spec"], listed
        assert "时延减半" in page.locator("#read-pane").inner_text()
        for doc_id, text in on_file.items():
            page.locator(f'[data-select-doc="{doc_id}"]').click()
            page.wait_for_function("(id) => location.hash.endsWith('doc=' + id)", arg=doc_id)
            page.wait_for_timeout(200)
            shown = page.locator("#read-pane").inner_text()
            for line in (part.strip() for part in text.splitlines() if part.strip()):
                assert line.lstrip("# ").strip() in shown, (doc_id, line)
            page.reload()
            _wait_drawn(page, '[data-key="page:goal"]')
            assert _hash(page) == f"{goal_at}&doc={doc_id}", _hash(page)
        _leave_page(page)
        _wait_drawn(page, ".ov-card")
        assert _hash(page) == f"#/run/r-1/overview?project={project_id}", _hash(page)
    finally:
        page.close()


def test_a_node_at_work_shows_what_it_is_doing_how_far_it_is_and_for_how_long(
    playwright_browser: Browser, running_run: tuple[str, str, Path]
) -> None:
    """WP6 A6.16. The page of a node whose task has started and printed ``epoch 2/2`` shows, where a result
    would be, what it is doing, a progress bar half way and how long it has been going, counting."""
    base, project_id, _ = running_run
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        _open_ready(page, f"{base}/#/run/r-1/node/a0001?project={project_id}", "light")
        _wait_drawn(page, '[data-key="node-result"] [data-elapsed]')
        card = page.locator('[data-key="node-result"]')
        assert "当前活动" in card.inner_text()
        doing = card.locator(".activity-text").inner_text()
        assert doing.startswith("训练方案 1") and "epoch 2/2" in doing, doing
        fill = card.locator(".pgbar-track i").evaluate(
            "el => el.getBoundingClientRect().width / el.parentElement.getBoundingClientRect().width"
        )
        assert fill == pytest.approx(0.5, abs=0.02), fill
        first = card.locator("[data-elapsed]").inner_text()
        page.wait_for_timeout(1500)
        assert card.locator("[data-elapsed]").inner_text() != first, "the time gone by does not count"
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "node:at-work")
    finally:
        page.close()


# ---- WP8: a run whose engine is gone


def _dead_pid() -> int:
    """A process number nothing runs under just now."""
    from grove.runtime.jobs import _is_alive_cross_platform

    for pid in (2147483000, 1999999999, 4194300, 999999):
        if not _is_alive_cross_platform(pid):
            return pid
    raise AssertionError("no process number found that nothing runs under")


def test_a_page_says_when_the_engine_is_gone_and_its_clock_stands(
    playwright_browser: Browser, running_run: tuple[str, str, Path]
) -> None:
    """WP8 A8.5 (and A8.4 on the page). A run that states no engine is shown as before: 运行中, its clock
    counting. The pages of a run that is not over and whose engine is gone say so instead: a banner across the
    top with when the run last changed, the status chip reads 运行已中断, and the run's clock stands where it
    last changed instead of counting."""
    from grove.runtime.engine_mark import ENGINE_FILE

    base, project_id, project = running_run
    run_dir = project / ".grove" / "runs" / "r-1"
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        _open_ready(page, f"{base}/#/run/r-1/overview?project={project_id}", "light")
        assert page.locator('[data-key="engine-gone"]').count() == 0, "a run that states nothing is not interrupted"
        assert page.locator(".top-status .chip-txt").inner_text().strip() == "运行中"
        assert page.locator("header.top [data-elapsed]").count() == 1, "its clock counts"

        # The engine is gone (a mark naming a process that is not there)
        (run_dir / ENGINE_FILE).write_text(
            json.dumps({"pid": _dead_pid(), "create_time": 1.0, "since": time.time() - 60}), encoding="utf-8"
        )
        page.reload()
        _wait_drawn(page, '[data-key="engine-gone"]')
        banner = page.locator('[data-key="engine-gone"]')
        said = banner.inner_text()
        assert "运行已中断" in said and "推进它的引擎进程已不在" in said and "最后活动" in said, said
        assert "grove start r-1" in said, said
        chip = page.locator(".top-status")
        assert chip.locator(".chip-txt").inner_text().strip() == "运行已中断"
        assert chip.get_attribute("data-tone") == "bad"
        assert "运行已中断：推进它的引擎进程已不在" in chip.get_attribute("title"), chip.get_attribute("title")
        # The clock stands where the run last changed: nothing of the run counts on, here or in the overview
        assert page.locator("header.top [data-elapsed], .base-kpis [data-elapsed]").count() == 0
        changed = float(page.evaluate("() => window.Grove.store.run.last_activity"))
        created = float(page.evaluate("() => window.Grove.store.run.created_at"))
        assert changed > created, "when the job last printed is after the run began"
        took = page.locator("header.top .top-time").first.inner_text()
        page.wait_for_timeout(1600)
        assert page.locator("header.top .top-time").first.inner_text() == took, "an interrupted run's clock counts on"
        assert "更新于" in page.locator("header.top .top-time").nth(1).inner_text()
        box = banner.bounding_box()
        assert box and box["y"] >= 0 and box["y"] + box["height"] <= 800, box
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "engine-gone:overview")

        # The node's page, under the same top bar
        page.goto(f"{base}/#/run/r-1/node/a0001?project={project_id}")
        _wait_drawn(page, '[data-key="engine-gone"]')
        assert page.locator(".top-status .chip-txt").inner_text().strip() == "运行已中断"
        assert page.locator("header.top [data-elapsed]").count() == 0
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "engine-gone:node")
    finally:
        page.close()


# ---- WP6 A6.17: a reading that is not in the units of the run's baseline


@pytest.fixture
def mixed_units_run(tmp_path: Path) -> Iterator[tuple[str, str, Path]]:
    """``(base url, project id, project dir)`` of a read-only server on a run that is over and whose baseline
    and one of its evaluations disagree a thousand times over: the baseline has the latency as 1351.3 ms, the
    evaluation of ``a0001`` reported 1354 us, the evaluation of ``a0002`` reported only its accuracy."""
    from test_node_facts import CONFIG, _lineage, _node

    from grove.runtime._contracts import RunRow, TaskRow
    from grove.runtime.store import SQLiteStore

    home, project = tmp_path / "grove_home", tmp_path / "proj"
    run_dir = project / ".grove" / "runs" / "r-1"
    run_dir.mkdir(parents=True)
    (project / "grove.yml").write_text("method: nas_agent\ninputs:\n  goal: 目标：时延减半。\n", encoding="utf-8")
    (home / "projects").mkdir(parents=True)
    (home / "projects" / "proj.json").write_text(
        json.dumps({"project_name": "proj", "project_dir": str(project), "updated_at": 1.0, "latest_run_id": "r-1"}),
        encoding="utf-8",
    )
    with SQLiteStore(run_dir / "grove.db") as store:
        store.insert_run(
            RunRow(
                run_id="r-1",
                method_name="nas_agent",
                method_dir="methods/nas_agent",
                project_dir=str(project),
                status="finished",
                seed=0,
                config_json=json.dumps(CONFIG),
                created_at=1.0,
            )
        )
        for task_id, cand, output in (
            ("t-0001", "a0001", {"accuracy": 0.9899, "latency_us": 1354.0}),
            ("t-0002", "a0002", {"accuracy": 0.9905}),
        ):
            store.insert_task(
                TaskRow(
                    task_id=task_id,
                    run_id="r-1",
                    name="probe",
                    kind="script",
                    status="done",
                    output_json=json.dumps(output),
                    meta_json=json.dumps({"cand": cand}),
                    created_at=10.0,
                    started_at=11.0,
                    finished_at=12.0,
                )
            )
    nodes = [_node("a0001", name="通道减半", state="done"), _node("a0002", name="换激活函数", state="done")]
    (run_dir / "views.json").write_text(json.dumps([_lineage(*nodes)]), encoding="utf-8")
    baseline = {
        "label": "基线：未改动的代码",
        "metrics": {
            "accuracy": {"value": 0.9914, "unit": None},
            "latency_ms": {"value": 1351.3, "unit": "ms"},
        },
        "task_id": "t-0000",
        "at": 1.0,
    }
    (run_dir / "baseline.json").write_text(json.dumps(baseline), encoding="utf-8")
    srv = create_server(project_dir=project, host="127.0.0.1", port=0, grove_home=home)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        projects, _ = srv.registry.list_runs()
        yield f"http://127.0.0.1:{srv.port}", str(projects[0]["project_id"]), project
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_reading_not_in_the_units_of_the_baseline_is_said_on_the_pages(
    playwright_browser: Browser, mixed_units_run: tuple[str, str, Path]
) -> None:
    """WP6 A6.17. Under the readings of a node whose evaluation is not in the unit of the run's baseline, its
    page says so in full, in the colour of what needs a person and at the size of the page's text; so does the
    page of the task that reported it. A node and a task with nothing to flag have no such line."""
    base, project_id, _ = mixed_units_run
    attention_colour = """() => {
        const probe = document.createElement("span");
        probe.style.color = "var(--attention)";
        document.body.appendChild(probe);
        const colour = getComputedStyle(probe).color;
        probe.remove();
        return colour;
    }"""
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        _open_ready(page, f"{base}/#/run/r-1/node/a0001?project={project_id}", "light")
        _wait_drawn(page, '[data-key="node-result"] [data-key="result-warning"]')
        assert page.locator('[data-key="result-warning"]').count() == 1
        said = page.locator('[data-key="result-warning"]')
        text = said.inner_text()
        assert text.startswith("疑似单位不一致") and "latency_us" in text, text
        assert said.evaluate("el => getComputedStyle(el).color") == page.evaluate(attention_colour)
        assert said.evaluate("el => getComputedStyle(el).fontSize") == "14px"
        table = page.locator('[data-key="node-result"] table').bounding_box()
        line = said.bounding_box()
        assert table and line and line["y"] >= table["y"] + table["height"], (table, line)
        assert said.locator("svg.ic").count() == 1
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "result-warning:node")

        # The task that reported it says the same under its readings
        page.goto(f"{base}/#/run/r-1/task/t-0001?project={project_id}")
        _wait_drawn(page, '[data-key="task-result"] [data-key="result-warning"]')
        assert "疑似单位不一致" in page.locator('[data-key="task-result"] [data-key="result-warning"]').inner_text()
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "result-warning:task")

        # A node and a task whose readings are in the baseline's unit have no such line
        page.goto(f"{base}/#/run/r-1/node/a0002?project={project_id}")
        _wait_drawn(page, '[data-key="node-result"] table')
        assert "疑似单位不一致" not in page.locator('[data-key="node-result"]').inner_text()
        assert page.locator('[data-key="result-warning"]').count() == 0
        page.goto(f"{base}/#/run/r-1/task/t-0002?project={project_id}")
        _wait_drawn(page, '[data-key="task-result"]')
        assert "疑似单位不一致" not in page.locator('[data-key="task-result"]').inner_text()
        assert page.locator('[data-key="result-warning"]').count() == 0
    finally:
        page.close()


# ---- WP8 A8.6: a run that is over has nothing at work


@pytest.fixture
def stopped_run(tmp_path: Path) -> Iterator[tuple[str, str, Path]]:
    """``(base url, project id, project dir)`` of a read-only server on a run that was stopped an hour ago. The
    method's last drawing has ``a0001`` done (it measured) and ``a0002`` still running, as a stopped run's
    drawing does: nothing has rewritten it since."""
    from test_node_facts import CONFIG, _lineage, _node

    from grove.runtime._contracts import RunRow, TaskRow
    from grove.runtime.store import SQLiteStore

    home, project = tmp_path / "grove_home", tmp_path / "proj"
    run_dir = project / ".grove" / "runs" / "r-1"
    run_dir.mkdir(parents=True)
    (project / "grove.yml").write_text("method: nas_agent\ninputs:\n  goal: 目标：时延减半。\n", encoding="utf-8")
    (home / "projects").mkdir(parents=True)
    (home / "projects" / "proj.json").write_text(
        json.dumps({"project_name": "proj", "project_dir": str(project), "updated_at": 1.0, "latest_run_id": "r-1"}),
        encoding="utf-8",
    )
    stopped = time.time() - 3600
    with SQLiteStore(run_dir / "grove.db") as store:
        store.insert_run(
            RunRow(
                run_id="r-1",
                method_name="nas_agent",
                method_dir="methods/nas_agent",
                project_dir=str(project),
                status="stopped",
                seed=0,
                config_json=json.dumps(CONFIG),
                created_at=stopped - 7200,
                updated_at=stopped,
                finished_at=stopped,
            )
        )
        store.insert_task(
            TaskRow(
                task_id="t-0001",
                run_id="r-1",
                name="probe",
                kind="script",
                status="done",
                output_json=json.dumps({"accuracy": 0.9899}),
                meta_json=json.dumps({"cand": "a0001"}),
                created_at=stopped - 1800,
                started_at=stopped - 1700,
                finished_at=stopped - 1690,
            )
        )
        store.insert_task(
            TaskRow(
                task_id="t-0002",
                run_id="r-1",
                name="architect",
                kind="agent",
                role="architect",
                status="cancelled",
                meta_json=json.dumps({"cand": "a0002"}),
                created_at=stopped - 700,
                started_at=stopped - 600,
                finished_at=stopped - 300,
            )
        )
    nodes = [_node("a0001", name="通道减半", state="done"), _node("a0002", name="早池化加深可分离", state="running")]
    (run_dir / "views.json").write_text(json.dumps([_lineage(*nodes)]), encoding="utf-8")
    srv = create_server(project_dir=project, host="127.0.0.1", port=0, grove_home=home)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        projects, _ = srv.registry.list_runs()
        yield f"http://127.0.0.1:{srv.port}", str(projects[0]["project_id"]), project
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_run_that_is_over_shows_nothing_at_work(
    playwright_browser: Browser, stopped_run: tuple[str, str, Path]
) -> None:
    """WP8 A8.6. A run that was stopped has nothing at work: the node its method last drew as running is
    未完成, its page does not say it is at work and its time stands where the run ended, the overview's second
    card says what was left unfinished instead of 进行中, and the canvas does not count it as going on."""
    base, project_id, _ = stopped_run
    page = playwright_browser.new_page(viewport={"width": 1280, "height": 800})
    try:
        _open_ready(page, f"{base}/#/run/r-1/overview?project={project_id}", "light")
        second = page.locator('[data-key="ov-active"]')
        assert second.locator(".card-title").inner_text().strip() == "未完成"
        assert second.locator(".ov-row-t").all_inner_texts() == ["早池化加深可分离"]
        assert "进行中" not in second.inner_text() and "没有做完" in second.inner_text()
        assert page.locator(".ov-two-col [data-elapsed]").count() == 0, "nothing of a stopped run counts on"
        assert page.locator('[data-key="ov-results"] .ov-row-t').all_inner_texts() == ["通道减半"]
        page.goto(f"{base}/#/run/r-1/process?project={project_id}")
        _wait_drawn(page, "[data-node-id]")
        now = page.locator(".cv-now-v").inner_text()
        assert "1 个未完成" in now and "进行中" not in now, now
        assert page.locator("[data-node-id='a0002']").get_attribute("data-node-state") == "unfinished"
        page.goto(f"{base}/#/run/r-1/node/a0002?project={project_id}")
        _wait_drawn(page, '[data-key="node-result"]')
        chip = page.locator(".pagebar-side .chip")
        assert chip.inner_text().strip() == "未完成", chip.inner_text()
        assert chip.get_attribute("data-tone") == "neutral"
        card = page.locator('[data-key="node-result"]')
        assert "未完成" in card.locator(".card-title").inner_text()
        assert "正在执行" not in card.inner_text() and "没有做完" in card.inner_text()
        assert card.locator("[data-elapsed]").count() == 0, "an unfinished node's time does not count on"
        took = card.locator(".kv-elapsed dd").inner_text()
        page.wait_for_timeout(1500)
        assert card.locator(".kv-elapsed dd").inner_text() == took
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "unfinished:node")
    finally:
        page.close()


def test_ground_truth_numerical_recomputation_and_style_tokens(
    playwright_browser: Browser,
    audit_env: AuditEnvironment,
) -> None:
    """Rubric §6.3.3–6.3.8: recompute raw task output.json -> grove.db/views.json -> live Chrome DOM."""
    expected_home_best: dict[str, str] = {}

    for key, ar in audit_env.runs.items():
        payload = build_run_payload(ar.run_dir, project_id=ar.project_id)
        conn = open_db_readonly(ar.run_dir / "grove.db")
        try:
            run_row = dict(conn.execute("SELECT * FROM runs WHERE run_id = ?", (ar.run_id,)).fetchone())
            task_rows = [
                dict(r) for r in conn.execute("SELECT * FROM tasks WHERE run_id = ?", (ar.run_id,)).fetchall()
            ]
            event_cnt = int(
                conn.execute("SELECT COUNT(*) AS c FROM events WHERE run_id = ?", (ar.run_id,)).fetchone()["c"]
            )
        finally:
            conn.close()

        assert payload["task_counts"]["total"] == len(task_rows)
        assert payload["task_counts"]["done"] == sum(1 for t in task_rows if t["status"] == "done")
        assert payload["task_counts"]["failed"] == sum(1 for t in task_rows if t["status"] == "failed")
        assert len(payload["events"]) == event_cnt
        assert payload["metrics"]["wall_seconds"] == pytest.approx(float(run_row["wall_seconds"]))
        assert payload["metrics"]["active_seconds"] == pytest.approx(float(run_row["active_seconds"]))
        assert payload["metrics"]["agent_seconds"] == pytest.approx(float(run_row["agent_seconds"]))

        # Recompute objective best scores straight from raw script task output.json deliverables on disk
        if key in ("evotrias", "greedy", "mcts"):
            raw_scores: list[float] = []
            for t in task_rows:
                if t["kind"] == "script" and t["status"] == "done":
                    out_p = ar.run_dir / "tasks" / t["task_id"] / "output.json"
                    if out_p.is_file():
                        val = json.loads(out_p.read_text(encoding="utf-8")).get("fitness")
                        if isinstance(val, (int, float)) and math.isfinite(val):
                            raw_scores.append(float(val))
            assert raw_scores, f"Expected finite evaluated fitness scores on disk for {key}"
            recomputed_best = max(raw_scores)
            assert float(payload["best_text"]) == pytest.approx(recomputed_best, rel=1e-5)

            views = json.loads((ar.run_dir / "views.json").read_text(encoding="utf-8"))
            prog_panel = next(p for p in views["panels"] if p["type"] == "progress")
            series_pts = prog_panel["data"]["series"][0]["points"]
            assert float(series_pts[-1][1]) == pytest.approx(recomputed_best, rel=1e-5)

        elif key == "nas_agent":
            train_accs: list[float] = []
            for t in task_rows:
                if t["name"] == "train" and t["status"] == "done":
                    out_p = ar.run_dir / "tasks" / t["task_id"] / "output.json"
                    if out_p.is_file():
                        obj = json.loads(out_p.read_text(encoding="utf-8"))
                        acc = obj.get("accuracy")
                        params = obj.get("params", 0)
                        if isinstance(acc, (int, float)) and params <= 950:
                            train_accs.append(float(acc))
            assert train_accs, "Expected finite trained accuracy scores on disk for nas_agent"
            assert float(payload["best_text"]) == pytest.approx(max(train_accs), abs=1e-4)

        elif key == "steps_flow":
            # steps_flow pins round ("1/2") and background jobs ("3/3"),
            # neither of which is a best score;
            # per pages.md §2.1 ("当前最佳：方法钉上来的；没钉时留空"), best_text MUST be empty, NOT "3/3"!
            assert payload["best_text"] == "", (
                f"Non-best job ratio leaked into Home best_text: {payload['best_text']!r}"
            )

        elif key == "fallback_strip":
            # Nothing of the method's own says how far this run is: said so, not replaced by a task count
            assert payload["best_text"] == ""
            assert payload["progress"] is None and payload["progress_text"] == "尚无进展"

        # The page writes a figure with no more digits than it needs (1.0 is 1), as it does for a pinned card
        expected_home_best[ar.project_dir.name] = _figure_as_shown(payload["best_text"])

    # Verify live Chrome DOM renders exact ground-truth Home "当前最佳" cells, Overview KPIs, fonts & glow
    page = playwright_browser.new_page(viewport={"width": 1600, "height": 1000})
    try:
        _open_ready(page, f"{audit_env.base_url}/#/home", "light")
        home_rows = page.evaluate(
            """() => [...document.querySelectorAll('table.bt tbody tr')].map((tr) => {
              const pname = tr.querySelector('.pname')?.textContent?.trim() || '';
                  return {pname, bestCell: tr.querySelector('td.best')?.textContent?.trim() || '',
                          // How far the run is, not the line under it that says what was used of a task budget
                          progressCell: tr.querySelector('td .prog > span')?.textContent?.trim() || ''};
            })"""
        )
        assert len(home_rows) == 7
        for row in home_rows:
            # The cell names the metric before its reading (「fitness 0.99986」); the figure is the one the page writes
            assert expected_home_best[row["pname"]] in row["bestCell"], (
                f"Home DOM best mismatch for {row['pname']}: got {row['bestCell']!r}, "
                f"expected the figure {expected_home_best[row['pname']]!r}"
            )
            # How far a run is is never said in task counts (§4.9)
            assert "任务" not in row["progressCell"], (row["pname"], row["progressCell"])

        evo = audit_env.runs["evotrias"]
        _open_ready(page, f"{audit_env.base_url}/#/run/{evo.run_id}/overview?project={evo.project_id}", "light")
        # What the method pinned stands in the overview's strip of key numbers beside the base's four
        assert expected_home_best[evo.project_dir.name] in page.locator(".base-kpis").inner_text()
        assert "20 / 21" in page.locator(".base-kpis").inner_text().replace("\n", " ")

        sc = audit_env.runs["showcase_13"]
        _open_ready(page, f"{audit_env.base_url}/#/run/{sc.run_id}/charts?project={sc.project_id}", "dark")
        style_facts = page.evaluate(
            """() => {
              const bodyFont = getComputedStyle(document.body).fontFamily;
              const h3 = document.querySelector('.gcard .gh h3');
              const tk = document.querySelector('.gcard svg text.tk');
              const heroCurve = document.querySelector('.gcard[data-panel-id="sc-progress-broken"] svg path.ln.glow');
              return {
                bodyFont,
                headingFont: h3 ? getComputedStyle(h3).fontFamily : '',
                tickFont: tk ? getComputedStyle(tk).fontFamily : '',
                strokeWidth: heroCurve ? getComputedStyle(heroCurve).strokeWidth : '',
                glowFilter: heroCurve ? getComputedStyle(heroCurve).filter : '',
              };
            }"""
        )
        assert "Inter" in style_facts["bodyFont"]
        assert "Space Grotesk" in style_facts["headingFont"]
        assert "JetBrains Mono" in style_facts["tickFont"]
        assert style_facts["strokeWidth"] == "3px"
        assert "drop-shadow" in style_facts["glowFilter"]
    finally:
        page.close()


# The home table with what makes it wide: a long project name and path, a long goal line and a sentence where the
# best would be. Returns how many rows there are and, of the first, the path and the tooltip its name carries
_HOME_LONG_CONTENT = """(sentence) => {
  const rows = [...document.querySelectorAll('table.home-table tbody tr')];
  const first = rows[0];
  const before = first
    ? {nameTitle: first.querySelector('.pname').title, pathText: (first.querySelector('.ppath')?.textContent || '')}
    : {nameTitle: '', pathText: ''};
  rows.forEach((tr, i) => {
    const name = tr.querySelector('.pname');
    name.textContent = 'aite_link_adaptation_m' + (i + 3);
    const path = tr.querySelector('.ppath');
    if (path) path.textContent = 'D:\\\\Projects\\\\dog\\\\aite_link_adaptation_m' + (i + 3);
    const goal = tr.querySelector('.goal');
    if (goal) goal.textContent = 'research=research.md · spec=research_spec.json · baseline_dir=baseline';
    const best = tr.querySelector('td.best');
    if (!best) return;
    best.textContent = '';
    best.removeAttribute('title');
    const span = document.createElement('span');
    span.className = 'best-text';
    span.title = sentence;
    span.textContent = sentence;
    best.appendChild(span);
  });
  return {count: rows.length, ...before};
}"""

_HOME_TABLE_FACTS = """() => {
  const table = document.querySelector('table.home-table');
  const wrap = table.closest('.tbl-scroll') || table.parentElement;
  const heads = [...table.querySelectorAll('thead th')];
  const path = table.querySelector('.ppath');
  const text = table.querySelector('td.best .best-text');
  const px = (length) => Math.round(length);
  const style = getComputedStyle(text);
  return {
    columns: heads.length,
    overflow: wrap.scrollWidth - wrap.clientWidth,
    lastRight: px(heads[heads.length - 1].getBoundingClientRect().right),
    wrapRight: px(wrap.getBoundingClientRect().right),
    pathShown: path ? getComputedStyle(path).display !== 'none' : null,
    minWidth: getComputedStyle(table.querySelector('.wrap-cell')).minWidth,
    textDisplay: style.display,
    textMaxWidth: style.maxWidth,
    textClipped: text.scrollWidth > text.clientWidth,
    textTitle: text.title,
  };
}"""


def test_the_home_table_keeps_its_seven_columns_in_a_narrow_window(
    playwright_browser: Browser, audit_env: AuditEnvironment
) -> None:
    """A16.1, A16.2 (WP16). In a window about 1400 px wide or less the home table's seven columns still fit: the
    project's path gives way (the name carries it as its tooltip), a sentence in the best column is one line with
    the whole of it as the cell's tooltip, and the wrapping columns may be narrower; in a wide window none of
    that applies."""
    sentence = "等待首个完成评估的可行架构，以及方法在同一句里接着说的话，很长的一句话"
    facts = {}
    for width, height in ((1100, 800), (1280, 800), (1400, 900), (1600, 1000)):
        page = playwright_browser.new_page(viewport={"width": width, "height": height})
        try:
            _open_ready(page, f"{audit_env.base_url}/#/home", "light")
            content = page.evaluate(_HOME_LONG_CONTENT, sentence)
            assert content["count"] >= 1, (width, content)
            # The tooltip of a project's name is its path, so the path is still to be read when its line is not shown
            assert content["nameTitle"] == content["pathText"], content
            facts[width] = page.evaluate(_HOME_TABLE_FACTS)
        finally:
            page.close()
    for width in (1100, 1280, 1400):
        narrow = facts[width]
        assert narrow["columns"] == 7, (width, narrow)
        assert narrow["overflow"] <= 0 and narrow["lastRight"] <= narrow["wrapRight"] + 1, (width, narrow)
        assert narrow["pathShown"] is False, (width, narrow)
        assert narrow["minWidth"] == "140px", (width, narrow)
        assert narrow["textDisplay"] == "inline-block" and narrow["textClipped"], (width, narrow)
        # What is cut off is to be read in the tooltip of the text itself, not only of the cell around it
        assert narrow["textTitle"] == sentence, (width, narrow)
    wide = facts[1600]
    assert wide["pathShown"] is True and wide["minWidth"] == "160px", wide
    assert wide["textDisplay"] == "inline" and wide["textMaxWidth"] == "none" and not wide["textClipped"], wide


def _verify_1d_milestones_and_drawer(page: Page, base: str, evo: AuditedRun) -> None:
    _open_ready(page, f"{base}/#/run/{evo.run_id}/charts?project={evo.project_id}", "light")
    assert page.locator('.gcard[data-panel-type="progress"]').count() >= 1
    assert page.locator('.gcard[data-panel-id="base-deltas"]').count() == 1
    assert page.locator('.gcard[data-panel-id="base-ranking"]').count() == 1
    assert page.locator('.gcard[data-panel-type="scatter"]').count() == 0

    milestone = page.locator('[data-milestone="1"][data-inspect-node]').first
    assert milestone.count() == 1, "Expected clickable milestone anchor on 1D progress chart"
    first_id = milestone.get_attribute("data-inspect-node") or ""
    milestone.click(force=True)
    page.wait_for_selector("#node-drawer.is-open")
    assert page.locator(".is-inspected").count() >= 1
    _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "e2e:1d:milestone-drawer")

    next_btn = page.locator('#node-drawer [data-drawer-step="1"]')
    if next_btn.is_enabled():
        next_btn.click()
        page.wait_for_timeout(100)
        assert f"inspect={first_id}" not in _hash(page) or page.locator(".dr-pos").inner_text().strip() == "1/1"

    target_id = page.locator("#node-drawer [data-open-node]").first.get_attribute("data-open-node") or first_id
    page.locator(f'#node-drawer [data-open-node="{target_id}"]').first.click()
    _wait_drawn(page, '[data-key="page:node"]')
    sjson_blocks = page.locator('[data-key^="step-sjson:"]')
    if sjson_blocks.count():
        assert "（暂无输出）" not in sjson_blocks.first.inner_text()
    _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "e2e:1d:node-detail")


def _verify_2d_adaptive_and_tables(page: Page, base: str, nas: AuditedRun) -> None:
    _open_ready(page, f"{base}/#/run/{nas.run_id}/overview?project={nas.project_id}", "light")
    assert page.locator('[data-key="ov-split"]').count() == 1
    _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "e2e:2d:ov-split")

    _open_ready(page, f"{base}/#/run/{nas.run_id}/charts?project={nas.project_id}", "light")
    assert page.locator('.gcard[data-panel-type="scatter"]').count() >= 1
    front = page.locator('.gcard[data-panel-id="base-front-compare"]')
    if front.count():
        assert "拐点" in (front.inner_text() or "")
    _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "e2e:2d:charts")

    _open_ready(page, f"{base}/#/run/{nas.run_id}/tables?project={nas.project_id}", "light")
    sort_th = page.locator("th[data-sort-col]").first
    if sort_th.count():
        sort_th.click()
        page.wait_for_timeout(80)
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "e2e:2d:tables-sorted")
    row = page.locator("tr[data-inspect-node]").first
    if row.count():
        row.click()
        page.wait_for_selector("#node-drawer.is-open")
        _assert_zero_dom_defects(page.evaluate(CHECK_DOM_GEOMETRY_JS), "e2e:2d:tables-drawer")
        page.keyboard.press("Escape")


def test_universal_point_to_node_penetration_and_adaptive_suites(
    playwright_browser: Browser, audit_env: AuditEnvironment
) -> None:
    """Verify 1D/2D adaptive suites, milestone drawer stepper, table sorting, and media loading E2E."""
    ctx = playwright_browser.new_context(viewport={"width": 1600, "height": 1000})
    page = ctx.new_page()
    try:
        _verify_1d_milestones_and_drawer(page, audit_env.base_url, audit_env.runs["evotrias"])
        _verify_2d_adaptive_and_tables(page, audit_env.base_url, audit_env.runs["nas_agent"])

        sc = audit_env.runs["showcase_13"]
        _open_ready(page, f"{audit_env.base_url}/#/run/{sc.run_id}/charts?project={sc.project_id}", "light")
        img_card = page.locator('.gcard[data-panel-id="sc-image"]')
        img_card.scroll_into_view_if_needed()
        page.wait_for_timeout(120)
        thumb = img_card.locator("img[data-media-task]").first
        loaded = thumb.evaluate("el => el.complete && el.naturalWidth > 0")
        assert loaded is True, "Expected sc-image media image to load via /api/task-media"
        lightbox_btn = img_card.locator("[data-lightbox-open]").first
        if lightbox_btn.count():
            lightbox_btn.click()
            page.wait_for_selector("#lightbox:not([hidden])")
            page.keyboard.press("Escape")
            page.wait_for_timeout(100)
            assert page.locator("#lightbox").is_hidden()
    finally:
        ctx.close()
