"""The projects and runs the dashboard knows (``docs/web/pages.md`` §2.1): ``<GROVE_HOME>/projects/*.json``
and every run directory under them, read only."""


from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.runtime.baseline import BASELINE_FILE
from grove.runtime.engine_mark import ENGINE_FILE, engine_of
from grove.runtime.patterns import PATTERNS_FILE
from grove.spec import resolve_grove_home
from grove.web.files import file_stamp
from grove.web.payload import build_run_summary
from grove.web.status import ACTIVE_STATUS_ORDER, TERMINAL_RUN_STATUSES

_SEP = os.sep


def _plans_stamp(tasks_dir: Path) -> tuple[int, int, int]:
    """``(count, newest mtime, total size)`` of the ``plan.md`` files in a run's task directories.

    Each is asked for by its path, after one listing of the task directories. A walk that opens every task
    directory to look for the file costs ten times as much on Windows, and this is read with every answer
    about a run that is still going (``docs/status/2026-12-23-node-page-work-order.md``, WP7).
    """
    count, newest, total = 0, 0, 0
    try:
        with os.scandir(tasks_dir) as entries:
            for entry in entries:
                try:
                    stat = os.stat(entry.path + _SEP + "plan.md")
                except OSError:
                    continue  # there is none (an empty one has a time)
                count += 1
                newest = max(newest, stat.st_mtime_ns)
                total += stat.st_size
    except OSError:
        pass
    return count, newest, total


class ProjectRegistryReader:
    """Read-only multi-project discovery over ``<GROVE_HOME>/projects/*.json``."""

    def __init__(self, *, grove_home: Path | None = None, default_project_dir: Path | None = None) -> None:
        self._explicit_home = Path(grove_home).resolve() if grove_home is not None else None
        self._default_project_dir = Path(default_project_dir).resolve() if default_project_dir is not None else None
        self._lock = threading.Lock()
        # Per run dir: ``(count, newest mtime, total size)`` of its tasks' ``plan.md`` files
        self._plan_stamps: dict[str, tuple[int, int, int]] = {}
        # Per run dir: the logs of its running jobs, which change while nothing else does
        self._job_logs: dict[str, tuple[str, ...]] = {}
        # Run dirs that ended: nothing under them changes any more, so their stamps are not looked up again
        self._settled: set[str] = set()

    @property
    def grove_home(self) -> Path:
        return self._explicit_home if self._explicit_home is not None else resolve_grove_home()

    def discover_projects(self) -> list[dict[str, Any]]:
        projects_by_dir: dict[str, dict[str, Any]] = {}
        reg_dir = self.grove_home / "projects"
        if reg_dir.is_dir():
            for jf in sorted(reg_dir.glob("*.json")):
                try:
                    data = json.loads(jf.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(data, Mapping):
                    continue
                raw_pdir = data.get("project_dir") or data.get("dir") or data.get("path")
                if not isinstance(raw_pdir, str) or not raw_pdir.strip():
                    continue
                pdir = Path(raw_pdir).resolve()
                key = str(pdir)
                pid = jf.stem
                projects_by_dir[key] = {
                    "project_id": pid,
                    "project_name": str(data.get("project_name") or data.get("name") or pdir.name),
                    "project_dir": key,
                    "updated_at": float(data.get("updated_at") or 0.0),
                    "latest_run_id": data.get("latest_run_id"),
                }

        if self._default_project_dir is not None:
            key = str(self._default_project_dir)
            if key not in projects_by_dir and (self._default_project_dir / ".grove" / "runs").is_dir():
                pid = hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]
                projects_by_dir[key] = {
                    "project_id": pid,
                    "project_name": self._default_project_dir.name,
                    "project_dir": key,
                    "updated_at": 0.0,
                    "latest_run_id": None,
                }

        return list(projects_by_dir.values())

    def _run_dirs(self, project_filter: str | None = None) -> list[tuple[dict[str, Any], Path]]:
        """``(project, run dir)`` for every run that has a database, in a stable order."""
        out: list[tuple[dict[str, Any], Path]] = []
        for proj in self.discover_projects():
            if project_filter and project_filter not in (proj["project_id"], proj["project_dir"], proj["project_name"]):
                continue
            runs_root = Path(proj["project_dir"]) / ".grove" / "runs"
            if not runs_root.is_dir():
                continue
            out.extend(
                (proj, rdir) for rdir in sorted(runs_root.iterdir()) if rdir.is_dir() and (rdir / "grove.db").is_file()
            )
        return out

    def note_status(self, run_dir: Path, status: str) -> None:
        """Remember that a run ended, so its file stamps are not looked up again on every request."""
        if status in TERMINAL_RUN_STATUSES:
            with self._lock:
                self._settled.add(str(run_dir))

    def note_job_logs(self, run_dir: Path, logs: Sequence[str]) -> None:
        """Remember the logs of the jobs a run's payload says how far along: their stamps join the run's."""
        with self._lock:
            self._job_logs[str(run_dir)] = tuple(sorted(set(logs)))

    def run_stamp(
        self,
        run_dir: Path,
        *,
        with_jobs: bool = True,
        plans: tuple[int, int, int] | None = None,
        empty_wal_is_none: bool = False,
    ) -> tuple[Any, ...]:
        """What a run's payload is read from, as file stamps: the database and its write-ahead log, the panels,
        the baseline, the ``plan.md`` files that name tree nodes, and (``with_jobs``) the logs of the running
        jobs, which say how far along they are. When none changed, the payload is the one sent before.

        ``plans`` is that stamp of the ``plan.md`` files as read a moment ago in the same answer: the task
        directories are then not walked a second time.

        ``empty_wal_is_none``: a write-ahead log with nothing in it counts as no log. Reading the database (a
        run's archive, a task's page) opens it and leaves an empty log behind; whoever compares the stamp across
        its own reads, as the archive's build does, must not take that for the run having changed.
        """
        wal = file_stamp(run_dir / "grove.db-wal")
        if empty_wal_is_none and wal[1] == 0:
            wal = (0, 0)
        base = (
            file_stamp(run_dir / "grove.db"),
            wal,
            file_stamp(run_dir / "views.json"),
            file_stamp(run_dir / BASELINE_FILE),
            file_stamp(run_dir / PATTERNS_FILE),
        )
        key = str(run_dir)
        remembered = self._plan_stamps.get(key)
        if plans is not None:
            found = plans
        elif remembered is None or key not in self._settled:
            found = _plans_stamp(run_dir / "tasks")
        else:
            found = remembered
        if found is not remembered:
            with self._lock:
                self._plan_stamps[key] = found
        logs = self._job_logs.get(key, ()) if with_jobs and key not in self._settled else ()
        # Whether the process that advances the run is still there (``runtime/engine_mark``): its going is
        # written in no file of the run, so the page is told of it by the stamp changing. A run that is over
        # does not depend on it.
        engine = None
        if key not in self._settled:
            engine = (file_stamp(run_dir / ENGINE_FILE), engine_of(run_dir)["alive"])
        return base, found, tuple(file_stamp(Path(named)) for named in logs), engine

    def task_stamp(self, run_dir: Path, task_id: str) -> tuple[Any, ...]:
        """What one task's detail and log are read from, as file stamps."""
        task_dir = run_dir / "tasks" / task_id
        files = tuple(file_stamp(task_dir / name) for name in ("plan.md", "order.md", "result.json", "job.log"))
        return self.run_stamp(run_dir), files, file_stamp(task_dir / "orders"), file_stamp(task_dir)

    def list_stamp(self, project_filter: str | None = None) -> list[Any]:
        """What the home table is read from, as file stamps: the registry files and every run's stamp."""
        out: list[Any] = []
        reg_dir = self.grove_home / "projects"
        if reg_dir.is_dir():
            out.extend(("registry", jf.name, file_stamp(jf)) for jf in sorted(reg_dir.glob("*.json")))
        for proj, rdir in self._run_dirs(project_filter):
            out.append((proj["project_id"], rdir.name, self.run_stamp(rdir, with_jobs=False)))
        return out

    def list_runs(self, *, project_filter: str | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Every project, and one row per run for the home table, runs still going first."""
        projects = self.discover_projects()
        runs_summary: list[dict[str, Any]] = []
        for proj, rdir in self._run_dirs(project_filter):
            try:
                snap = build_run_summary(
                    rdir,
                    project_name=proj["project_name"],
                    project_id=proj["project_id"],
                )
            except (sqlite3.Error, KeyError, OSError):
                continue
            self.note_status(rdir, str(snap.get("status") or ""))
            runs_summary.append(snap)

        # Sort active/running runs FIRST, then by updated_at descending (`docs/web/pages.md` §2.1)
        runs_summary.sort(
            key=lambda r: (ACTIVE_STATUS_ORDER.get(str(r["status"]), 9), -float(r.get("updated_at") or 0.0))
        )
        return projects, runs_summary

    def locate_run_dir(self, run_id: str, *, project_filter: str | None = None) -> tuple[Path, Path, str, str]:
        """Return ``(run_dir, project_dir, project_name, project_id)`` for ``run_id``."""
        if not run_id or "/" in run_id or "\\" in run_id or ".." in run_id:
            raise KeyError(f"Invalid run_id {run_id!r}")
        for proj in self.discover_projects():
            if project_filter and project_filter not in (proj["project_id"], proj["project_dir"], proj["project_name"]):
                continue
            pdir = Path(proj["project_dir"])
            candidate = pdir / ".grove" / "runs" / run_id
            if (candidate / "grove.db").is_file():
                return candidate, pdir, proj["project_name"], proj["project_id"]
        raise KeyError(f"Run {run_id!r} not found")


__all__ = [
    "ProjectRegistryReader",
]
