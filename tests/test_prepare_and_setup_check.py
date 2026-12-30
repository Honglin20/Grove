"""Tests for ``/grove-prepare`` onboarding skill installation and ``grove setup-check`` sandbox verifier."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from grove import cli
from grove.doctor import run_doctor
from grove.host import install_host
from grove.spec import HostName


@pytest.fixture(autouse=True)
def _isolated_grove_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    gh = tmp_path / "grove_home"
    monkeypatch.setenv("GROVE_HOME", str(gh))
    return gh


def _git_commit_all(repo: Path, msg: str = "commit") -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", msg], cwd=repo, check=True, capture_output=True)


def _seed_prepared_project(proj: Path, dataset_dir: Path, *, pollute_worktree: bool = False) -> None:
    proj.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "prep@grove.local"], cwd=proj, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Grove Prepare"], cwd=proj, check=True, capture_output=True)

    (proj / ".gitignore").write_text("data_mount/\n", encoding="utf-8")
    (proj / "data_mount").mkdir()
    (proj / "data_mount" / "samples.txt").write_text("1,2,3\n", encoding="utf-8")
    (proj / "model.py").write_text("SCALE = 2.0\n", encoding="utf-8")
    (proj / "research.md").write_text(
        "---\n"
        "title: Prepared Model Structure Task\n"
        "base_branch: baseline\n"
        "max_concurrent_workers: 2\n"
        "max_proposals: 4\n"
        "---\n"
        "Cut latency by 50% using the profiling tool.\n",
        encoding="utf-8",
    )
    spec = {
        "directions": {"loss": "min", "latency_us": "min"},
        "metrics_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["primary", "auxiliary"],
            "properties": {
                "primary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["loss"],
                    "properties": {"loss": {"type": "number"}},
                },
                "auxiliary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["latency_us"],
                    "properties": {"latency_us": {"type": "number"}},
                },
            },
        },
        "result_schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["selected_runs", "primary", "auxiliary"],
            "properties": {
                "selected_runs": {
                    "type": "array",
                    "minItems": 1,
                    "uniqueItems": True,
                    "items": {"type": "integer", "minimum": 1},
                },
                "primary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["loss"],
                    "properties": {"loss": {"type": "number"}},
                },
                "auxiliary": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["latency_us"],
                    "properties": {"latency_us": {"type": "number"}},
                },
            },
        },
    }
    (proj / "research_spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")

    for idx, loss_v in ((1, 0.50), (2, 0.54)):
        rdir = proj / "baseline" / f"run-{idx}"
        rdir.mkdir(parents=True)
        (rdir / "metrics.json").write_text(
            json.dumps({"primary": {"loss": loss_v}, "auxiliary": {"latency_us": 40.0}}),
            encoding="utf-8",
        )
    (proj / "baseline" / "result.json").write_text(
        json.dumps({"selected_runs": [1, 2], "primary": {"loss": 0.52}, "auxiliary": {"latency_us": 40.0}}),
        encoding="utf-8",
    )

    pollute_line = "    Path('stray_pollution.tmp').write_text('bad', encoding='utf-8')\n" if pollute_worktree else ""
    (proj / "evaluator.py").write_text(
        "import argparse, json, sys\n"
        "from pathlib import Path\n"
        "sys.dont_write_bytecode = True\n"
        "def main():\n"
        "    p = argparse.ArgumentParser()\n"
        "    p.add_argument('--output-dir', type=Path, required=True)\n"
        "    p.add_argument('--profile', default='quick')\n"
        "    args = p.parse_args()\n"
        "    assert Path('data_mount/samples.txt').is_file()\n"
        f"{pollute_line}"
        "    args.output_dir.mkdir(parents=True, exist_ok=True)\n"
        "    (args.output_dir / 'metrics.json').write_text(\n"
        "        json.dumps({'primary': {'loss': 0.48}, 'auxiliary': {'latency_us': 22.0}}), encoding='utf-8'\n"
        "    )\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    (proj / "grove.yml").write_text(
        yaml.safe_dump(
            {
                "method": "evoresearch",
                "run": {
                    "max_parallel": 2,
                    "workspace": {
                        "mounts": ["data_mount"],
                        "protected_paths": ["research.md", "research_spec.json", "baseline", "evaluator.py"],
                    },
                    "dataset": {
                        "dir": str(dataset_dir),
                        "protocol_fingerprint": "bench-v1-proxy20pct",
                        "fidelity": {"subset": 0.2, "val": 1.0},
                    },
                },
                "inputs": {
                    "evaluator": ["$GROVE_PYTHON", "evaluator.py", "--output-dir", "{output_dir}", "{profile}"],
                    "profiles": {"quick": ["--profile", "quick"], "full": ["--profile", "full"]},
                    "fixed_paths": ["evaluator.py"],
                },
            }
        ),
        encoding="utf-8",
    )
    _git_commit_all(proj, "prepared baseline")


@pytest.mark.parametrize(
    "host,cfg_dir",
    [
        (HostName.CLAUDE, ".claude"),
        (HostName.CAC, ".cac"),
        (HostName.CODEX, ".agents"),
        (HostName.OPENCODE, ".opencode"),
    ],
)
def test_prepare_skill_installed_across_all_four_hosts_and_verified_by_doctor(
    tmp_path: Path, host: HostName, cfg_dir: str
) -> None:
    proj = tmp_path / f"proj_{host.value}"
    ds = tmp_path / f"ds_{host.value}"
    _seed_prepared_project(proj, ds)

    receipt = install_host(proj, host=host, method_ref="evoresearch")
    rel_skill = f"{cfg_dir}/skills/grove-prepare/SKILL.md"
    assert rel_skill in receipt.written_files
    skill_file = proj / rel_skill
    assert skill_file.is_file()
    skill_text = skill_file.read_text(encoding="utf-8")
    assert "name: grove-prepare" in skill_text
    assert "grove setup-check --json" in skill_text

    doc = run_doctor(proj)
    assert doc["ok"] is True


def test_setup_check_passes_on_clean_project_and_cleans_up_temp_worktree(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    proj = tmp_path / "clean_proj"
    ds = tmp_path / "shared_ds"
    _seed_prepared_project(proj, ds)

    rc = cli.main(["setup-check", "--project-dir", str(proj), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["ok"] is True
    by_name = {c["name"]: c for c in out["checks"]}
    assert by_name["git_repository"]["ok"] is True
    assert by_name["project_config"]["ok"] is True
    assert by_name["workspace_mounts"]["ok"] is True
    assert by_name["dataset_pool"]["ok"] is True
    assert by_name["experiment_contract"]["ok"] is True
    assert by_name["experiment_contract"]["baseline_std"]["loss"] > 0.0
    assert by_name["worktree_sandbox"]["ok"] is True

    # Ensure zero temporary worktree checkouts or temporary git refs remain after setup-check
    wt_root = proj / ".grove" / "wt"
    if wt_root.exists():
        assert list(wt_root.iterdir()) == []
    refs_out = subprocess.run(
        ["git", "for-each-ref", "refs/grove/"], cwd=proj, check=True, capture_output=True, text=True
    ).stdout.strip()
    assert refs_out == ""


def test_setup_check_detects_worktree_pollution_and_protocol_fingerprint_mismatch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Evaluator polluting worktree outside {output_dir} must fail worktree_sandbox
    dirty_proj = tmp_path / "dirty_eval_proj"
    ds1 = tmp_path / "ds1"
    _seed_prepared_project(dirty_proj, ds1, pollute_worktree=True)

    rc = cli.main(["setup-check", "--project-dir", str(dirty_proj), "--json"])
    report = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert report["ok"] is False
    by_name = {c["name"]: c for c in report["checks"]}
    assert by_name["worktree_sandbox"]["ok"] is False
    assert "polluted the Git worktree" in by_name["worktree_sandbox"]["detail"]

    # 2. Mixing incompatible protocol_fingerprint into the same dataset pool must fail dataset_pool
    proj2 = tmp_path / "mismatch_proj"
    _seed_prepared_project(proj2, ds1, pollute_worktree=False)
    cfg = yaml.safe_load((proj2 / "grove.yml").read_text(encoding="utf-8"))
    cfg["run"]["dataset"]["protocol_fingerprint"] = "different-benchmark-v2"
    (proj2 / "grove.yml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    _git_commit_all(proj2, "change fingerprint")

    rc2 = cli.main(["setup-check", "--project-dir", str(proj2), "--json"])
    report2 = json.loads(capsys.readouterr().out)
    assert rc2 == 1
    by_name2 = {c["name"]: c for c in report2["checks"]}
    assert by_name2["dataset_pool"]["ok"] is False
    assert "protocol_fingerprint" in by_name2["dataset_pool"]["detail"]
