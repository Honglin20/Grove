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
from pathlib import Path
from typing import Iterator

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
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(_GLOBAL_GITCONFIG) if _GLOBAL_GITCONFIG is not None else os.devnull)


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
    from grove.plot.export import WebExporter
    from grove.spec import resolve_grove_home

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
