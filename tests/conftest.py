"""Hermeticity for the whole suite.

``grove install`` at user scope writes into the home directory, so every test gets a private one: a
test that reached the real ``~/.claude`` or ``~/.claude.json`` would edit the developer's own Claude
Code configuration. ``GROVE_HOME`` is isolated the same way (one directory per session unless a test
sets its own), and the read-only dashboard daemons that tests spawn are stopped when the test, or at
the latest the session, ends: each one is a pair of processes, and on Windows it keeps the test's
temporary tree open, which breaks the cleanup of the next run.

Git would look for its global configuration under the private ``HOME``, so it is pointed back at the
developer's real file through ``GIT_CONFIG_GLOBAL`` (identity, ``core.autocrlf``).
"""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

_REAL_HOME = Path.home()
_GLOBAL_GITCONFIG = next(
    (path for path in (_REAL_HOME / ".gitconfig", _REAL_HOME / ".config" / "git" / "config") if path.is_file()),
    None,
)


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "_home"
    home.mkdir()
    for var in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(var, str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("GROVE_CODEX_HOST", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(_GLOBAL_GITCONFIG) if _GLOBAL_GITCONFIG is not None else os.devnull)


@pytest.fixture(autouse=True)
def _transcripts_forgotten() -> Iterator[None]:
    """What was looked for in one test's hosts is not remembered in the next: looking for a transcript
    remembers a miss for ten seconds and a listing for five (``grove.host.transcripts``)."""
    from grove.host.transcripts import forget_transcripts

    forget_transcripts()
    yield
    forget_transcripts()


@pytest.fixture(autouse=True)
def _node_facts_forgotten() -> Iterator[None]:
    """What was read of a node in one test is not used in the next: a node's facts are kept with what they
    were read from (``grove.web.nodes``)."""
    from grove.web.nodes import forget_node_facts

    forget_node_facts()
    yield
    forget_node_facts()


_NO_SYMLINK_PRIVILEGE_SKIP = (
    "no symlink privilege on this machine (Windows WinError 1314): creating symbolic links "
    "requires a privilege this session lacks, so the symlink-based scenarios cannot run"
)


@pytest.fixture()
def require_symlink_privilege(tmp_path: Path) -> None:
    """Skip tests that create symbolic links when the OS denies it.

    The probe lives in its own subdirectory of ``tmp_path`` so its files never end up
    inside a project/worktree directory a test may hash or assert on via ``git status``.
    """
    probe_dir = tmp_path / "_symlink_probe"
    probe_dir.mkdir(parents=True, exist_ok=True)
    target = probe_dir / "target"
    target.mkdir(exist_ok=True)
    try:
        (probe_dir / "link").symlink_to(target, target_is_directory=True)
    except OSError as exc:
        winerror = getattr(exc, "winerror", None)
        if winerror == 1314 or (winerror is None and exc.errno in (errno.EPERM, errno.EACCES)):
            pytest.skip(_NO_SYMLINK_PRIVILEGE_SKIP)
        raise


_NO_LONG_PATH_SKIP = (
    "no long-path support on this machine (Windows with LongPathsEnabled off): a path longer than "
    "260 characters cannot be created, so the long-path scenarios cannot run"
)


@pytest.fixture()
def require_long_paths(tmp_path: Path) -> None:
    """Skip tests that write a path longer than 260 characters when the OS refuses it.

    The probe lives in its own subdirectory of ``tmp_path``, as the symlink probe does.
    """
    probe = tmp_path / "_long_path_probe"
    probe.mkdir(parents=True, exist_ok=True)
    try:
        (probe / ("d" * 150) / ("d" * 150)).mkdir(parents=True)
    except OSError as exc:
        if getattr(exc, "winerror", None) in (3, 206):
            pytest.skip(_NO_LONG_PATH_SKIP)
        raise


@pytest.fixture(scope="session", autouse=True)
def _late_job_starts(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """``GROVE_TEST_SLOW_START=<seconds>``: every job Grove starts begins that many seconds late.

    The job's wrapper and its script then import a ``sitecustomize`` that sleeps first, which is
    what a slow machine, or a venv's launcher on Windows, does to a process. Off unless the
    variable is set. The suite is meant to pass with it on: a job is a real process, and nothing
    in the engine promises how soon one is up.
    """
    raw = os.environ.get("GROVE_TEST_SLOW_START", "").strip()
    if not raw or float(raw) <= 0.0:
        yield
        return
    delay_dir = tmp_path_factory.mktemp("late_start")
    (delay_dir / "sitecustomize.py").write_text(
        "import os, time\n"
        "time.sleep(float(os.environ['GROVE_TEST_SLOW_START']))\n",
        encoding="utf-8",
    )
    from grove.runtime.jobs import ProcessSupervisor

    spawn = ProcessSupervisor.spawn_job

    def late_spawn(self: ProcessSupervisor, *args: Any, **kwargs: Any) -> Any:
        env = dict(kwargs["env"])
        # A job started with the real interpreter on purpose keeps its fast start.
        if "__PYVENV_LAUNCHER__" not in env:
            env["PYTHONPATH"] = os.pathsep.join(part for part in (str(delay_dir), env.get("PYTHONPATH", "")) if part)
            kwargs["env"] = env
        return spawn(self, *args, **kwargs)

    patch = pytest.MonkeyPatch()
    patch.setattr(ProcessSupervisor, "spawn_job", late_spawn)
    try:
        yield
    finally:
        patch.undo()


def _daemon_pid(grove_home: Path) -> int:
    """PID recorded in ``<grove_home>/web.json``, or 0 when there is no readable registration."""
    try:
        return int(json.loads((grove_home / "web.json").read_text(encoding="utf-8")).get("pid") or 0)
    except (OSError, ValueError):
        return 0


def _stop_web_daemon(grove_home: Path) -> bool:
    pid = _daemon_pid(grove_home)
    if pid <= 0:
        return False
    try:
        if sys.platform == "win32":
            # The venv launcher on Windows is the parent of the real interpreter: take the whole tree.
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False, timeout=15)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        return False
    return True


@pytest.fixture(scope="session")
def _web_daemon_homes() -> Iterator[set[Path]]:
    """Every ``GROVE_HOME`` in which a test had a dashboard daemon spawned."""
    from grove.spec import resolve_grove_home
    from grove.web.export import WebExporter

    homes: set[Path] = set()
    spawn = WebExporter.ensure_server

    def recording_spawn(self: WebExporter, **kwargs: object) -> str:
        homes.add(resolve_grove_home())
        return spawn(self, **kwargs)  # type: ignore[arg-type]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(WebExporter, "ensure_server", recording_spawn)
        yield homes


@pytest.fixture(autouse=True)
def _stop_web_daemons_of_test(tmp_path: Path, _web_daemon_homes: set[Path]) -> Iterator[None]:
    """Stop the daemons a test started under its own directory; the session-wide one stays up."""
    yield
    for grove_home in [home for home in _web_daemon_homes if home.is_relative_to(tmp_path)]:
        _stop_web_daemon(grove_home)
        _web_daemon_homes.discard(grove_home)


@pytest.fixture(scope="session", autouse=True)
def _session_grove_home(tmp_path_factory: pytest.TempPathFactory, _web_daemon_homes: set[Path]) -> Iterator[None]:
    grove_home = tmp_path_factory.mktemp("grove_home")
    previous = os.environ.get("GROVE_HOME")
    os.environ["GROVE_HOME"] = str(grove_home)
    try:
        yield
    finally:
        basetemp = tmp_path_factory.getbasetemp()
        # Every web.json under the base directory belongs to this session.
        for meta in basetemp.rglob("web.json"):
            _stop_web_daemon(meta.parent)
        for home in _web_daemon_homes:
            _stop_web_daemon(home)
        if previous is None:
            os.environ.pop("GROVE_HOME", None)
        else:
            os.environ["GROVE_HOME"] = previous
