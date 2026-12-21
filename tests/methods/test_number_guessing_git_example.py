"""The Git worktree example: ``examples/number-guessing-git``, turned into a repository and run end to end."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from grove.runtime.loader import load_method, load_project_config
from grove.runtime.run import RuntimeEngine
from grove.spec import RunStatus
from grove.web.detail import build_task_detail
from grove.web.diffs import read_task_file
from grove.web.payload import build_run_payload

EXAMPLE_DIR = Path(__file__).resolve().parents[2] / "examples" / "number-guessing-git"
SECRET = 42424


def _load_make_repo():
    spec = importlib.util.spec_from_file_location("example_make_repo", EXAMPLE_DIR / "make_repo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True).stdout.strip()


def _read(path: Path) -> str:
    with open(path, encoding="utf-8", newline="") as handle:  # keep the checkout's own line endings
        return handle.read()


def _write(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as handle:
        handle.write(text)


def test_make_repo_leaves_a_clean_repository_whose_baseline_the_evaluator_scores(tmp_path: Path) -> None:
    make_repo = _load_make_repo().make_repo
    target = tmp_path / "guess-repo"
    assert make_repo(target) == target.resolve()
    assert _git(target, "log", "--oneline").endswith("baseline: guess the middle of the range")
    assert _git(target, "status", "--porcelain") == ""
    assert sorted(
        p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file() and ".git" not in p.parts
    ) == [
        ".gitignore",
        "evaluator.py",
        "grove.yml",
        "guess.py",
        "solver/__init__.py",
        "solver/strategy.py",
    ]

    config = load_project_config(target)
    resolved = load_method(target, config.method_ref).validate_inputs(config.raw_inputs)
    assert config.method_ref == "greedy"
    assert resolved["use_worktree"] is True
    assert resolved["max_concurrent_tasks"] == 3 and resolved["max_total_tasks"] == 12
    assert resolved["evaluator"][0] == sys.executable.replace("\\", "/")  # the placeholder became this interpreter
    assert config.workspace.get("protected_paths") == ["evaluator.py"]

    result = tmp_path / "baseline.json"
    scored = subprocess.run(
        [sys.executable, "evaluator.py", "--artifact", "guess.py", "--out", str(result)],
        cwd=str(target),
        check=False,
        capture_output=True,
        text=True,
    )
    assert scored.returncode == 0, scored.stderr
    assert json.loads(result.read_text(encoding="utf-8")) == {
        "fitness": 1.0 - (50000 - SECRET) / 100000,
        "metrics": {"guess": 50000, "distance": 50000 - SECRET},
    }

    with pytest.raises(SystemExit, match="not empty"):
        make_repo(target)


def test_worktree_run_leaves_a_diff_and_a_full_file_for_every_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROVE_HOME", str(tmp_path / "grove_home"))
    repo = _load_make_repo().make_repo(tmp_path / "guess-repo")
    config = _read(repo / "grove.yml").replace("max_total_tasks: 12", "max_total_tasks: 6").replace(
        "max_debug_attempts: 2", "max_debug_attempts: 0"
    )
    _write(repo / "grove.yml", config)
    _git(repo, "-c", "user.name=grove-test", "-c", "user.email=grove-test@localhost", "commit", "-qam", "shorter run")
    head_before = _git(repo, "rev-parse", "HEAD")
    # What each candidate's agent does. Round 1 (c0001..c0003) starts from the baseline, 50000; the best of it,
    # 46000, is the root of round 2 (c0004..c0006). 52000 scores exactly what the baseline does, which is not an
    # improvement.
    moves = {
        "c0001": (30000, "先往低了试一大步，看离目标多远"),
        "c0002": (46000, "往低处小步试，同时保住另一半区间"),
        "c0003": (52000, "反方向验证一次，排除目标在 50000 以上"),
        "c0004": (43000, "在 46000 下方继续收窄"),
        "c0005": (SECRET, "按距离提示直接跳到估计的目标点"),
        "c0006": (45000, "离 46000 近一点，确认不会更差"),
    }
    played: dict[str, dict[str, object]] = {}

    engine = RuntimeEngine(repo)
    run_id = engine.start_or_resume()["run_id"]
    for _ in range(60):
        step = engine.next_step(run_id)
        if step.get("finished"):
            break
        for disp in step.get("dispatch") or []:
            tid = disp["task_id"]
            with engine._open_store(run_id) as store:
                row = store.get_task(run_id, tid)
            assert row is not None and row.worktree_path
            worktree = Path(row.worktree_path)
            cand_id = str(json.loads(row.meta_json)["cand"])
            guess, plan = moves[cand_id]
            order_path = Path(disp["order_path"])
            order_path = order_path if order_path.is_absolute() else repo / order_path
            strategy = worktree / "solver" / "strategy.py"
            inherited = re.search(r"GUESS = (\d+)", _read(strategy)).group(1)
            assert "plan.md" in _read(order_path)  # the order asks for the purpose to be written down first
            _write(order_path.parent / "plan.md", f"## 目的\n{plan}\n")
            _write(strategy, re.sub(r"GUESS = \d+", f"GUESS = {guess}", _read(strategy)))
            engine.complete_task(
                run_id, tid, disp["dispatch"], status="ok", summary=f"把 GUESS 从 {inherited} 改成 {guess}"
            )
            played[cand_id] = {"task": tid, "inherited": int(inherited), "plan": plan}
        if not step.get("dispatch"):
            engine.wait_for_change(run_id, seconds=5.0)

    assert engine.next_step(run_id)["status"] == str(RunStatus.FINISHED)
    assert set(played) == set(moves)
    run_dir = engine.run_dir(run_id)
    with engine._open_store(run_id) as store:
        run_row = store.get_run(run_id)
    assert run_row is not None
    state = json.loads(run_row.state_json)
    cands = state["candidates"]

    # Two rounds from one root each; the better of each round is the root of what follows
    assert [rnd["members"] for rnd in state["rounds"]] == [["c0001", "c0002", "c0003"], ["c0004", "c0005", "c0006"]]
    assert [rnd["anchor"] for rnd in state["rounds"]] == [None, "c0002"]
    assert {cid: c["outcome"] for cid, c in cands.items()} == {
        "c0001": "rejected",
        "c0002": "accepted",
        "c0003": "rejected",
        "c0004": "rejected",
        "c0005": "accepted",
        "c0006": "rejected",
    }
    # equal to the baseline: not better
    assert cands["c0003"]["score"] == pytest.approx(1.0 - (52000 - SECRET) / 100000)
    assert state["best_cand_id"] == "c0005" and state["best_score"] == pytest.approx(1.0)
    assert {cid: p["inherited"] for cid, p in played.items()} == {
        "c0001": 50000,
        "c0002": 50000,
        "c0003": 50000,
        "c0004": 46000,
        "c0005": 46000,
        "c0006": 46000,
    }

    # The repository itself is untouched; every step left its own commit, patch and full file behind
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert _git(repo, "status", "--porcelain") == ""
    assert (
        _read(repo / "solver" / "strategy.py").endswith("GUESS = 50000\r\n")
        or _read(repo / "solver" / "strategy.py").endswith("GUESS = 50000\n")
    )
    assert f"refs/grove/{run_id}/root" in _git(repo, "for-each-ref", f"refs/grove/{run_id}/")

    svg = build_run_payload(run_dir)["process_canvas"]["svg_html"]
    for cid, info in played.items():
        tid = str(info["task"])
        guess = moves[cid][0]
        patch = _read(run_dir / "tasks" / tid / "patch.diff")
        assert re.search(rf"^\+GUESS = {guess}$", patch, flags=re.M) and re.search(r"^-GUESS = \d+$", patch, flags=re.M)

        detail = build_task_detail(run_dir, repo, run_id, tid)
        assert detail["changed_files"] == [{"path": "solver/strategy.py", "additions": 1, "deletions": 1}]
        snapshot = read_task_file(run_dir, repo, run_id, tid, "solver/strategy.py")
        assert snapshot["source"] == "git_ref"
        assert re.search(rf"GUESS = {guess}\b", snapshot["content"])
        # The sentence the agent wrote before starting is what its node is called
        assert f'data-node-id="{cid}"' in svg and info["plan"] in svg
