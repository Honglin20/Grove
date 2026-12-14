"""Hermeticity for the whole suite.

``grove install`` at user scope writes into the home directory, so every test gets a private one: a
test that reached the real ``~/.claude`` or ``~/.claude.json`` would edit the developer's own Claude
Code configuration. ``GROVE_HOME`` is isolated the same way (one directory per session unless a test
sets its own), and the read-only dashboard daemons that tests spawn are stopped when the session ends.

Git would look for its global configuration under the private ``HOME``, so it is pointed back at the
developer's real file through ``GIT_CONFIG_GLOBAL`` (identity, ``core.autocrlf``).
"""

from __future__ import annotations

import json
import os
import signal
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


def _stop_web_daemons_under(root: Path) -> int:
    """Stop every dashboard daemon whose ``web.json`` lies under ``root`` (they all belong to this session)."""
    stopped = 0
    for meta in root.rglob("web.json"):
        try:
            pid = int(json.loads(meta.read_text(encoding="utf-8")).get("pid") or 0)
        except (OSError, ValueError):
            continue
        if pid <= 0:
            continue
        try:
            if sys.platform == "win32":
                # The venv launcher on Windows is the parent of the real interpreter: take the whole tree.
                import subprocess

                subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, check=False, timeout=15)
            else:
                os.kill(pid, signal.SIGTERM)
            stopped += 1
        except OSError:
            pass
    return stopped


@pytest.fixture(scope="session", autouse=True)
def _session_grove_home(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    grove_home = tmp_path_factory.mktemp("grove_home")
    previous = os.environ.get("GROVE_HOME")
    os.environ["GROVE_HOME"] = str(grove_home)
    try:
        yield
    finally:
        _stop_web_daemons_under(tmp_path_factory.getbasetemp())
        if previous is None:
            os.environ.pop("GROVE_HOME", None)
        else:
            os.environ["GROVE_HOME"] = previous
