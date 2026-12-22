"""Deterministic project readiness and temporary Git worktree sandbox verification (``grove setup-check``).

Validates before starting an optimization or research run:
1. Git repository health, ``HEAD`` revision, and working-tree cleanliness.
2. ``grove.yml`` syntax, method input schema, directory-only ``workspace.mounts``, and ``protected_paths``.
3. ``run.dataset`` directory writability, SQLite WAL readiness, and ``protocol_fingerprint`` compatibility.
4. Unified ``{output_dir}`` experiment contract (``research.md``, ``research_spec.json``, ``baseline/result.json``,
   and committed ``fixed_paths``) when active.
5. Real detached Git worktree sandbox rehearsal (including ``mounts``, ``python_editable_redirect``, subprocess
   smoke execution into an external output directory, and post-run clean-worktree ``git status`` verification).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.runtime import NO_WINDOW
from grove.runtime._dataset_schema import parse_dataset_config
from grove.runtime._dataset_store import ensure_dataset_initialized
from grove.runtime._experiment_runner import parse_research_markdown
from grove.runtime._measurements import (
    aggregate_runs,
    check_research_spec,
    compute_noise_std,
    validate_measurement,
)
from grove.runtime.dataset import verify_dataset_integrity
from grove.runtime.loader import ProjectConfig, load_method, load_project_config
from grove.runtime.workspace import WorkdirSpec, WorkspaceManager, run_git


def _check_item(name: str, status: str, detail: str, **extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": name,
        "status": status,
        "ok": status != "error",
        "detail": detail,
    }
    if extra:
        item.update(extra)
    return item


def _uses_unified_contract(proj: Path, inputs: Mapping[str, Any]) -> bool:
    evaluator = inputs.get("evaluator")
    if (
        isinstance(evaluator, Sequence)
        and not isinstance(evaluator, (str, bytes))
        and "{output_dir}" in [str(tok) for tok in evaluator]
    ):
        return True
    return (proj / "research.md").is_file() and (proj / "research_spec.json").is_file()


def _check_git_repo(proj: Path) -> tuple[dict[str, Any], str | None]:
    inside = run_git(proj, ("rev-parse", "--is-inside-work-tree"), check=False)
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        return (
            _check_item("git_repository", "error", f"{proj} is not a Git working tree"),
            None,
        )
    head_proc = run_git(proj, ("rev-parse", "--verify", "HEAD"), check=False)
    if head_proc.returncode != 0:
        return (
            _check_item("git_repository", "error", "Git repository has no initial HEAD commit"),
            None,
        )
    head_sha = head_proc.stdout.strip()
    status_proc = run_git(proj, ("status", "--porcelain", "--untracked-files=all"), check=False)
    dirty_lines = [ln for ln in status_proc.stdout.splitlines() if ln.strip()]
    if dirty_lines:
        return (
            _check_item(
                "git_repository",
                "warn",
                f"HEAD={head_sha[:12]}; {len(dirty_lines)} uncommitted path(s) present "
                "(commit baseline files before starting formal runs)",
                dirty_paths=dirty_lines[:20],
            ),
            head_sha,
        )
    return (
        _check_item("git_repository", "ok", f"Clean Git working tree at HEAD={head_sha[:12]}"),
        head_sha,
    )


def _check_project_and_mounts(
    proj: Path,
) -> tuple[list[dict[str, Any]], ProjectConfig | None, dict[str, Any] | None]:
    checks: list[dict[str, Any]] = []
    cfg_file = proj / "grove.yml"
    if not cfg_file.is_file():
        checks.append(_check_item("project_config", "error", f"Missing grove.yml in {proj}"))
        return checks, None, None

    try:
        proj_cfg = load_project_config(proj)
        loaded_method = load_method(proj, proj_cfg.method_ref)
        validated_inputs = loaded_method.validate_inputs(proj_cfg.raw_inputs)
    except Exception as exc:
        checks.append(_check_item("project_config", "error", f"Invalid grove.yml or method inputs: {exc}"))
        return checks, None, None

    checks.append(
        _check_item(
            "project_config",
            "ok",
            f"grove.yml valid for method={loaded_method.name!r} (max_parallel={proj_cfg.max_parallel})",
            method=loaded_method.name,
        )
    )

    mounts = tuple(str(m) for m in (proj_cfg.workspace.get("mounts") or ()))
    bad_mounts: list[str] = []
    for rel_mount in mounts:
        target = proj / rel_mount
        if not target.exists():
            bad_mounts.append(f"{rel_mount!r} does not exist")
        elif not target.is_dir():
            bad_mounts.append(f"{rel_mount!r} is a file (workspace.mounts requires directories)")
        else:
            tracked = run_git(proj, ("ls-files", "--", rel_mount), check=False)
            if tracked.returncode == 0 and tracked.stdout.strip():
                bad_mounts.append(
                    f"{rel_mount!r} is tracked in Git (worktrees check out tracked paths automatically; "
                    "only list untracked/gitignored directories in workspace.mounts)"
                )
    if bad_mounts:
        checks.append(_check_item("workspace_mounts", "error", "; ".join(bad_mounts)))
    elif mounts:
        checks.append(
            _check_item(
                "workspace_mounts",
                "ok",
                f"{len(mounts)} mounted directory path(s) verified",
            )
        )
    return checks, proj_cfg, validated_inputs


def _check_dataset_readiness(proj: Path, proj_cfg: ProjectConfig) -> dict[str, Any]:
    if not proj_cfg.dataset or not proj_cfg.dataset.get("dir"):
        return _check_item("dataset_pool", "warn", "run.dataset is not configured in grove.yml")
    try:
        ds_cfg = parse_dataset_config(proj_cfg.dataset)
        if not ds_cfg.enabled:
            return _check_item("dataset_pool", "warn", "run.dataset.enabled is false")
        ds_dir = ds_cfg.resolve_dir(proj)
        ensure_dataset_initialized(ds_dir, ds_cfg)
        integrity = verify_dataset_integrity(ds_dir)
    except Exception as exc:
        return _check_item("dataset_pool", "error", f"Dataset pool check failed: {exc}")

    if not integrity.get("ok", False):
        errs = "; ".join(str(x) for x in (integrity.get("errors") or ())[:3])
        return _check_item("dataset_pool", "error", f"Dataset integrity errors in {ds_dir}: {errs}")
    fp_note = f", protocol_fingerprint={ds_cfg.protocol_fingerprint!r}" if ds_cfg.protocol_fingerprint else ""
    return _check_item(
        "dataset_pool",
        "ok",
        f"Ready at {ds_dir} (records={integrity['checked_records']}{fp_note})",
        dataset_dir=str(ds_dir),
    )


def _verify_tracked_frozen_paths(
    proj: Path,
    head_sha: str | None,
    required_tracked: Sequence[str],
) -> None:
    if not head_sha:
        return
    untracked_frozen: list[str] = []
    for rel_item in required_tracked:
        clean_rel = Path(rel_item).as_posix()
        ver = run_git(proj, ("rev-parse", "--verify", f"{head_sha}:{clean_rel}"), check=False)
        if ver.returncode != 0:
            untracked_frozen.append(clean_rel)
    if untracked_frozen:
        raise ValueError(
            f"Frozen contract paths are not committed in HEAD: {untracked_frozen} "
            "(git add & commit them before running)"
        )


def _check_experiment_contract(
    proj: Path,
    inputs: Mapping[str, Any],
    head_sha: str | None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    research_rel = str(inputs.get("research") or "research.md")
    spec_rel = str(inputs.get("spec") or "research_spec.json")
    research_path = proj / research_rel
    spec_path = proj / spec_rel

    try:
        if not research_path.is_file() or not spec_path.is_file():
            raise ValueError(f"Missing {research_rel} or {spec_rel}")
        settings, _ = parse_research_markdown(research_path.read_text(encoding="utf-8-sig"))
        spec = json.loads(spec_path.read_text(encoding="utf-8-sig"))
        check_research_spec(spec)

        base_rel = str(inputs.get("baseline_dir") or settings.get("base_branch") or "baseline")
        baseline_dir = proj / base_rel
        if not baseline_dir.is_dir():
            raise ValueError(f"Missing baseline directory {base_rel!r}")
        if any(p.is_symlink() for p in baseline_dir.rglob("*")):
            raise ValueError(f"Symlink detected inside baseline directory {base_rel!r}")

        expected = json.loads((baseline_dir / "result.json").read_text(encoding="utf-8-sig"))
        validate_measurement(expected, spec["result_schema"], "baseline/result.json")
        runs: list[dict[str, Any]] = []
        for num in expected["selected_runs"]:
            if type(num) is not int:
                raise ValueError("selected_runs must contain integers")
            m_file = baseline_dir / f"run-{num}" / "metrics.json"
            if not m_file.is_file():
                raise ValueError(f"Missing baseline run measurement {m_file.relative_to(proj)}")
            m_data = json.loads(m_file.read_text(encoding="utf-8-sig"))
            validate_measurement(m_data, spec["metrics_schema"], f"baseline/run-{num}/metrics.json")
            runs.append({"number": num, "metrics": m_data})

        recomputed = aggregate_runs(spec, runs)
        for group in ("primary", "auxiliary"):
            if recomputed[group] != expected[group]:
                raise ValueError(
                    f"baseline/result.json {group} values do not match aggregated median across selected_runs"
                )
        noise_std = compute_noise_std(spec, runs)

        fixed_raw = list(inputs.get("fixed_paths") or ())
        if not fixed_raw:
            raise ValueError("fixed_paths must freeze the evaluator script(s)")
        _verify_tracked_frozen_paths(
            proj,
            head_sha,
            [research_rel, spec_rel, base_rel, *(str(x) for x in fixed_raw)],
        )
    except Exception as exc:
        return (_check_item("experiment_contract", "error", str(exc)), None)

    return (
        _check_item(
            "experiment_contract",
            "ok",
            f"Verified {research_rel}, {spec_rel}, {base_rel}/result.json "
            f"(runs={len(runs)}, noise_std={noise_std})",
            baseline=expected,
            baseline_std=noise_std,
        ),
        {"spec": spec, "settings": settings},
    )


def _build_default_smoke_argv(
    inputs: Mapping[str, Any],
    out_dir: Path,
) -> list[str] | None:
    raw_eval = inputs.get("evaluator")
    if not isinstance(raw_eval, Sequence) or isinstance(raw_eval, (str, bytes)):
        return None
    tokens = [str(x) for x in raw_eval]
    if "{output_dir}" not in tokens:
        return None

    profiles = inputs.get("profiles")
    prof_args: list[str] = []
    if isinstance(profiles, Mapping) and profiles:
        chosen = "quick" if "quick" in profiles else next(iter(profiles))
        raw_opts = profiles.get(chosen)
        if isinstance(raw_opts, Sequence) and not isinstance(raw_opts, (str, bytes)):
            prof_args = [str(p) for p in raw_opts]

    argv: list[str] = []
    for tok in tokens:
        if tok == "{profile}":
            argv.extend(prof_args)
        elif tok == "$GROVE_PYTHON":
            argv.append(sys.executable)
        else:
            argv.append(tok.replace("$GROVE_PYTHON", sys.executable).replace("{output_dir}", str(out_dir)))
    return argv


def _run_worktree_sandbox_smoke(
    proj: Path,
    proj_cfg: ProjectConfig,
    inputs: Mapping[str, Any],
    contract_info: Mapping[str, Any] | None,
    *,
    smoke_argv: Sequence[str] | None,
    timeout_seconds: float,
) -> dict[str, Any]:
    ws = WorkspaceManager()
    check_run_id = f"r-setupcheck-{uuid.uuid4().hex[:8]}"
    task_id = "t-smoke"
    mounts = tuple(str(m) for m in (proj_cfg.workspace.get("mounts") or ()))
    editable_redirect = bool(proj_cfg.workspace.get("python_editable_redirect", False))
    try:
        root_sha = ws.capture_root_snapshot(proj, check_run_id, mounts=mounts)
        wt_path = ws.prepare_worktree(
            project_dir=proj,
            run_id=check_run_id,
            task_id=task_id,
            spec=WorkdirSpec.from_mapping({"from": "HEAD"}),
            root_commit=root_sha,
            mounts=mounts,
            python_editable_redirect=editable_redirect,
        )
        with tempfile.TemporaryDirectory(prefix="grove-setup-out-") as out_tmp:
            out_dir = Path(out_tmp) / "run-1"
            out_dir.mkdir(parents=True, exist_ok=True)
            resolved_argv = (
                [
                    sys.executable if tok == "$GROVE_PYTHON" else tok.replace("{output_dir}", str(out_dir))
                    for tok in smoke_argv
                ]
                if smoke_argv
                else _build_default_smoke_argv(inputs, out_dir)
            )

            env = os.environ.copy()
            env["GROVE_PYTHON"] = sys.executable
            env["GROVE_PROJECT_DIR"] = str(proj)
            env["GROVE_WORKTREE_DIR"] = str(wt_path)
            env["GROVE_ARTIFACTS_DIR"] = str(out_dir)
            if editable_redirect:
                shim_dir = proj / ".grove_pyshim" / check_run_id / task_id
                if shim_dir.is_dir():
                    old_pp = env.get("PYTHONPATH", "")
                    env["PYTHONPATH"] = f"{shim_dir}{os.pathsep}{old_pp}" if old_pp else str(shim_dir)

            if resolved_argv:
                proc = subprocess.run(
                    resolved_argv,
                    cwd=wt_path,
                    env=env,
                    creationflags=NO_WINDOW,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                    check=False,
                )
                if proc.returncode != 0:
                    tail = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()[-800:]
                    return _check_item(
                        "worktree_sandbox",
                        "error",
                        f"Sandbox smoke command exited {proc.returncode}: {tail}",
                    )
                if any(p.is_symlink() for p in out_dir.rglob("*")):
                    return _check_item(
                        "worktree_sandbox",
                        "error",
                        "Evaluator wrote symlink(s) inside {output_dir}; write regular files only",
                    )
                if contract_info is not None and not smoke_argv:
                    m_path = out_dir / "metrics.json"
                    if not m_path.is_file():
                        return _check_item(
                            "worktree_sandbox",
                            "error",
                            "Evaluator exited 0 without writing {output_dir}/metrics.json",
                        )
                    try:
                        m_payload = json.loads(m_path.read_text(encoding="utf-8-sig"))
                        validate_measurement(
                            m_payload,
                            contract_info["spec"]["metrics_schema"],
                            "smoke metrics.json",
                        )
                    except Exception as exc:
                        return _check_item(
                            "worktree_sandbox",
                            "error",
                            f"Smoke metrics.json failed schema validation: {exc}",
                        )

            from grove.runtime._experiment_runner import unmounted_dirty_status

            dirty_proc = run_git(wt_path, ("status", "--porcelain", "--untracked-files=all"), check=False)
            dirty_txt = unmounted_dirty_status(wt_path, dirty_proc.stdout)
            if dirty_txt:
                return _check_item(
                    "worktree_sandbox",
                    "error",
                    "Evaluator polluted the Git worktree outside {output_dir}: "
                    f"{dirty_txt[:400]}",
                )

            cmd_note = f"ran {resolved_argv[0]!r} cleanly" if resolved_argv else "worktree checkout & mounts clean"
            return _check_item(
                "worktree_sandbox",
                "ok",
                f"Detached worktree sandbox verified ({cmd_note}; zero worktree pollution)",
            )
    except subprocess.TimeoutExpired:
        return _check_item(
            "worktree_sandbox",
            "error",
            f"Sandbox smoke command timed out after {timeout_seconds}s",
        )
    except Exception as exc:
        return _check_item("worktree_sandbox", "error", f"Worktree sandbox rehearsal failed: {exc}")
    finally:
        ws.prune_unreferenced(project_dir=proj, run_id=check_run_id, referenced_task_ids=frozenset())
        run_git(proj, ("update-ref", "-d", f"refs/grove/{check_run_id}/root"), check=False)


def run_setup_check(
    project_dir: Path | None = None,
    *,
    smoke: bool = True,
    smoke_argv: Sequence[str] | None = None,
    timeout_seconds: float = 300.0,
) -> dict[str, Any]:
    """Verify project configuration, dataset pool, contract files, and detached worktree sandbox."""
    proj = Path(project_dir).resolve() if project_dir is not None else Path.cwd().resolve()
    checks: list[dict[str, Any]] = []

    git_chk, head_sha = _check_git_repo(proj)
    checks.append(git_chk)

    cfg_checks, proj_cfg, validated_inputs = _check_project_and_mounts(proj)
    checks.extend(cfg_checks)

    contract_info: dict[str, Any] | None = None
    if proj_cfg is not None and validated_inputs is not None:
        checks.append(_check_dataset_readiness(proj, proj_cfg))
        if _uses_unified_contract(proj, validated_inputs):
            c_chk, contract_info = _check_experiment_contract(proj, validated_inputs, head_sha)
            checks.append(c_chk)

        has_prior_error = any(not c["ok"] for c in checks)
        if smoke and not has_prior_error and head_sha is not None:
            checks.append(
                _run_worktree_sandbox_smoke(
                    proj,
                    proj_cfg,
                    validated_inputs,
                    contract_info,
                    smoke_argv=smoke_argv,
                    timeout_seconds=timeout_seconds,
                )
            )

    overall_ok = all(bool(c.get("ok")) and c.get("status") != "error" for c in checks)
    warnings_count = sum(1 for c in checks if c.get("status") == "warn")
    return {
        "ok": overall_ok,
        "project_dir": str(proj),
        "warnings_count": warnings_count,
        "checks": checks,
    }


def format_setup_check_report(report: Mapping[str, Any]) -> str:
    """Format ``run_setup_check`` output for terminal reading."""
    badges = {"ok": "[OK]  ", "warn": "[WARN]", "error": "[ERR] "}
    lines = [f"Grove Setup Check — {report.get('project_dir', '')}"]
    for chk in report.get("checks") or ():
        prefix = badges.get(str(chk.get("status", "ok")), "[INFO]")
        lines.append(f"  {prefix} {chk.get('name', '')}: {chk.get('detail', '')}")
    verdict = "READY" if report.get("ok") else "NOT READY"
    lines.append(f"Overall: {verdict} (warnings={report.get('warnings_count', 0)})")
    return "\n".join(lines)


__all__ = ["format_setup_check_report", "run_setup_check"]
