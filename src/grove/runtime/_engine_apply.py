"""Polymorphic ``grove apply`` snapshot and deliverable output application for ``RuntimeEngine``."""

from __future__ import annotations

import difflib
import json
import os
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from grove.runtime._atomic import replace_file
from grove.runtime._contracts import RunRow, TaskRow
from grove.runtime._proc import NO_WINDOW
from grove.runtime.store import SQLiteStore, write_text_atomic
from grove.spec import TaskKind, TaskStatus, deliverable_rel_path


@dataclass(frozen=True, slots=True)
class ApplyRequest:
    """Bundled options for polymorphic ``grove apply``."""

    run_id: str | None = None
    task_id: str | None = None
    branch: str | None = None
    patch_out: Path | None = None
    in_place: bool = False
    force: bool = False
    checkout: bool = False


def _match_task_by_meta_alias(store: SQLiteStore, run_id: str, lookup_tid: str) -> TaskRow | None:
    """Resolve metadata identifier alias (preferring worktree snapshot tasks over post-mortem tasks)."""
    candidates_wt: list[TaskRow] = []
    candidates_deliv: list[TaskRow] = []
    for cand_t in reversed(store.list_tasks(run_id)):
        if cand_t.status is not TaskStatus.DONE:
            continue
        try:
            meta_map = json.loads(cand_t.meta_json or "{}")
        except json.JSONDecodeError:
            meta_map = {}
        meta_vals = {str(v) for v in meta_map.values() if isinstance(v, (str, int))}
        if lookup_tid not in meta_vals:
            continue
        if cand_t.head_commit:
            candidates_wt.append(cand_t)
        elif cand_t.kind is TaskKind.AGENT:
            candidates_deliv.append(cand_t)
    return (candidates_wt or candidates_deliv or [None])[0]


def _resolve_apply_db_target(
    store: SQLiteStore,
    resolved_run_id: str,
    raw_task: str | None,
) -> tuple[RunRow | None, TaskRow | None, str]:
    """Resolve ``(run_row, task_row, resolved_task_id)`` from ``grove.db``."""
    run_row = store.get_run(resolved_run_id)
    if raw_task is None:
        if run_row is not None and run_row.finish_task_id:
            raw_task = run_row.finish_task_id
        else:
            done_agents = [
                t
                for t in store.list_tasks(resolved_run_id, kind=TaskKind.AGENT, statuses=(TaskStatus.DONE,))
                if t.head_commit or (t.deliverables_json and t.deliverables_json != "[]")
            ]
            if not done_agents:
                raise ValueError(
                    f"Run {resolved_run_id!r} has no recorded finish_task_id or completed "
                    f"deliverable task; specify task_id explicitly"
                )
            raw_task = done_agents[-1].task_id

    lookup_tid = raw_task[len("task:") :].strip() if raw_task.startswith("task:") else raw_task
    task_row = store.get_task(resolved_run_id, lookup_tid)
    if task_row is not None:
        return run_row, task_row, task_row.task_id

    matched = _match_task_by_meta_alias(store, resolved_run_id, lookup_tid)
    if matched is not None:
        return run_row, matched, matched.task_id
    return run_row, None, lookup_tid


def _collect_deliverable_pairs(
    project_dir: Path,
    task_dir: Path,
    task_row: TaskRow,
) -> list[tuple[str, Path, Path]]:
    """Collect validated ``(rel_path, src_path, dst_path)`` pairs for a deliverable-backed task."""
    raw_declared = json.loads(task_row.deliverables_json or "[]")
    declared = (
        [rel for rel in (deliverable_rel_path(x).strip() for x in raw_declared) if rel]
        if isinstance(raw_declared, list)
        else []
    )
    rel_files: list[str] = []
    for rel in declared:
        src_cand = (task_dir / rel).resolve()
        if src_cand.is_relative_to(task_dir.resolve()) and src_cand.is_file():
            rel_files.append(rel.replace("\\", "/"))
    if len(rel_files) > 1:
        filtered = [r for r in rel_files if not (r == "plan.json" and not (project_dir / r).exists())]
        if filtered:
            rel_files = filtered

    if not rel_files and task_dir.is_dir():
        reserved = {"order.md", "plan.md", "plan.json", "patch.diff", "output.json"}
        for fpath in sorted(task_dir.rglob("*")):
            if fpath.is_file():
                rel_norm = fpath.relative_to(task_dir).as_posix()
                if rel_norm not in reserved:
                    rel_files.append(rel_norm)

    if not rel_files:
        raise FileNotFoundError(
            f"Task {task_row.task_id!r} has neither a Git worktree snapshot nor deliverable files in {task_dir}"
        )

    pairs: list[tuple[str, Path, Path]] = []
    for rel in rel_files:
        src_p = (task_dir / rel).resolve()
        dst_p = (project_dir / rel).resolve()
        if not dst_p.is_relative_to(project_dir):
            raise ValueError(f"Deliverable path escapes project directory: {rel!r}")
        rel_parts = Path(rel).parts
        if rel_parts and rel_parts[0] in (".git", ".grove"):
            raise ValueError(f"Refusing to apply into reserved directory: {rel!r}")
        pairs.append((rel, src_p, dst_p))
    return pairs


def _verify_deliverable_overwrite_safe(
    project_dir: Path,
    run_row: RunRow | None,
    pairs: Sequence[tuple[str, Path, Path]],
) -> None:
    """Refuse to overwrite files modified after the run's baseline unless ``--force`` was set."""
    for rel, src_p, dst_p in pairs:
        if not dst_p.exists() or (dst_p.is_file() and dst_p.read_bytes() == src_p.read_bytes()):
            continue
        if run_row is not None and run_row.root_commit:
            show_proc = subprocess.run(
                ["git", "show", f"{run_row.root_commit}:{rel}"],
                creationflags=NO_WINDOW,
                cwd=project_dir,
                capture_output=True,
                check=False,
            )
            if show_proc.returncode == 0 and (not dst_p.is_file() or dst_p.read_bytes() != show_proc.stdout):
                raise RuntimeError(
                    f"Refusing to overwrite locally modified file {rel!r}; pass --force to overwrite"
                )
        elif run_row is not None:
            guard_ts = float(run_row.finished_at or run_row.updated_at or 0.0)
            if guard_ts > 0.0 and dst_p.stat().st_mtime > guard_ts + 1.0:
                raise RuntimeError(
                    f"Refusing to overwrite file {rel!r} modified after the run completed; "
                    f"pass --force to overwrite"
                )


def _write_deliverables_in_place(pairs: Sequence[tuple[str, Path, Path]]) -> list[str]:
    """Atomically write each deliverable file into the project working tree."""
    applied: list[str] = []
    for rel, src_p, dst_p in pairs:
        raw_bytes = src_p.read_bytes()
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{dst_p.name}.", suffix=".tmp", dir=str(dst_p.parent))
        tmp_p = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            replace_file(tmp_p, dst_p)
        except BaseException:
            tmp_p.unlink(missing_ok=True)
            raise
        applied.append(rel)
    return applied


def apply_deliverable_task(
    project_dir: Path,
    run_row: RunRow | None,
    task_row: TaskRow,
    rdir: Path,
    req: ApplyRequest,
) -> Path | str:
    """Export unified diff or write deliverables in-place for a non-worktree task."""
    task_dir = rdir / "tasks" / task_row.task_id
    pairs = _collect_deliverable_pairs(project_dir, task_dir, task_row)

    diff_chunks: list[str] = []
    for rel, src_p, dst_p in pairs:
        old_text = dst_p.read_text(encoding="utf-8", errors="replace") if dst_p.is_file() else ""
        new_text = src_p.read_text(encoding="utf-8", errors="replace")
        from_hdr = f"a/{rel}" if dst_p.is_file() else "/dev/null"
        diff_chunks.extend(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=from_hdr,
                tofile=f"b/{rel}",
            )
        )
    diff_text = "".join(diff_chunks)

    if req.in_place:
        if not req.force:
            _verify_deliverable_overwrite_safe(project_dir, run_row, pairs)
        applied = _write_deliverables_in_place(pairs)
        if req.patch_out is None:
            return (
                f"Applied {len(applied)} file(s) in-place from {task_row.run_id}/{task_row.task_id}: "
                f"{', '.join(applied)}"
            )

    if req.patch_out is not None:
        out_p = Path(req.patch_out).resolve()
        write_text_atomic(out_p, diff_text)
        return out_p
    return diff_text


def apply_task_snapshot(engine: Any, req: ApplyRequest) -> dict[str, Any]:
    """Polymorphic ``grove apply`` supporting both Git worktree snapshots and deliverable files."""
    raw_run = req.run_id.strip() if isinstance(req.run_id, str) and req.run_id.strip() else None
    raw_task = req.task_id.strip() if isinstance(req.task_id, str) and req.task_id.strip() else None

    if (
        raw_run is not None
        and raw_task is None
        and not (engine.run_dir(raw_run) / "grove.db").is_file()
        and engine.runs_root.is_dir()
        and any((p / "grove.db").is_file() for p in engine.runs_root.iterdir() if p.is_dir())
    ):
        raw_task = raw_run
        raw_run = None

    resolved_run_id = raw_run or engine._resolve_target_run_id(None, allow_terminal=True)
    rdir = engine.run_dir(resolved_run_id)
    db_file = rdir / "grove.db"

    run_row: RunRow | None = None
    task_row: TaskRow | None = None
    if db_file.is_file():
        with SQLiteStore(db_file) as store:
            run_row, task_row, resolved_task_id = _resolve_apply_db_target(store, resolved_run_id, raw_task)
    else:
        if raw_task is None:
            raise FileNotFoundError(f"Run {resolved_run_id!r} not found at {db_file}")
        resolved_task_id = raw_task[len("task:") :].strip() if raw_task.startswith("task:") else raw_task

    if task_row is None or bool(task_row.head_commit):
        extra_kw: dict[str, Any] = {}
        if req.in_place or req.force or req.checkout:
            extra_kw = {"in_place": req.in_place, "force": req.force, "checkout": req.checkout}
        res = engine.workspace.apply_snapshot(
            project_dir=engine.project_dir,
            run_id=resolved_run_id,
            task_id=resolved_task_id,
            branch=req.branch,
            patch_out=req.patch_out,
            **extra_kw,
        )
        return {
            "run_id": resolved_run_id,
            "task_id": resolved_task_id,
            "mode": "worktree",
            "branch": req.branch,
            "checkout": req.checkout,
            "in_place": req.in_place,
            "patch_out": str(req.patch_out) if req.patch_out is not None else None,
            "result": str(res),
        }

    if req.branch is not None or req.checkout:
        raise ValueError(
            f"Task {resolved_task_id!r} was executed without Git worktree mode; "
            f"use --in-place or --patch-out instead of --branch/--checkout"
        )
    res_deliv = apply_deliverable_task(engine.project_dir, run_row, task_row, rdir, req)
    return {
        "run_id": resolved_run_id,
        "task_id": resolved_task_id,
        "mode": "deliverables",
        "branch": None,
        "checkout": False,
        "in_place": req.in_place,
        "patch_out": str(req.patch_out) if req.patch_out is not None else None,
        "result": str(res_deliv),
    }
