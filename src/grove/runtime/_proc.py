"""Processes Grove starts: one flag and one interpreter shared by every call site.

Grove runs in processes that may have no console. The job wrapper and the dashboard daemon are
started detached, and how a host starts the MCP server is not Grove's choice. A console program
started from such a process gets a console of its own, and on Windows that is a visible window
(a Windows Terminal window wherever that is the default terminal): one per evaluator script.
``CREATE_NO_WINDOW`` gives the child a console without a window. The value is the Win32 constant;
it is spelled out here so that importing this module costs nothing on the hook path.

``interpreter_launch`` is the other half. Under a venv ``sys.executable`` is a launcher that starts
the real interpreter (``sys._base_executable``) and tells it about the venv through
``__PYVENV_LAUNCHER__``. On Windows the launcher starts that interpreter with a console session of
its own whenever the launcher itself has none, whatever flags the launcher was started with. That
is a terminal window for every job wrapper and one for the dashboard daemon, for as long as each
runs, wherever new console sessions are shown, and the session is also what made a start take
0.4-7 s on one machine. So Grove starts the interpreter itself, the way the launcher would have,
and the flags Grove passes are the ones that apply. Without a venv nothing changes.
"""

from __future__ import annotations

import functools
import os
import sys
from collections.abc import Mapping
from typing import Final, NamedTuple

NO_WINDOW: Final[int] = 0x0800_0000 if sys.platform == "win32" else 0

# Set in the environment of a process that was started through the hand-over, so that it does not
# probe again: the interpreter that started it has just checked that the hand-over works.
_HANDOVER_CHECKED: Final[str] = "GROVE_VENV_HANDOVER"


class InterpreterLaunch(NamedTuple):
    """How to start the interpreter that runs this Grove."""

    executable: str  # what goes at argv[0]
    env: Mapping[str, str]  # what its environment needs in addition
    launcher: str  # the venv's python.exe, or ``executable`` when there is no venv
    handover: bool  # whether ``executable`` is the real interpreter behind a venv's launcher


def _same_path(left: str, right: str) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _handover_reproduces_prefix(base: str, handover_env: Mapping[str, str]) -> bool:
    """Does the real interpreter take the venv as its home when told about it the launcher's way?"""
    import subprocess

    try:
        probe = subprocess.run(
            [base, "-c", "import sys; print(sys.prefix)"],
            env={**os.environ, **handover_env},
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probe.returncode == 0 and _same_path(probe.stdout.strip(), sys.prefix)


@functools.cache
def interpreter_launch() -> InterpreterLaunch:
    """The interpreter to start Grove's own processes with, and what their environment needs.

    Found once: asking costs a process start, and nothing it depends on changes while Grove runs.
    A test that changes those clears it with ``interpreter_launch.cache_clear()``.
    """
    executable = sys.executable
    base = getattr(sys, "_base_executable", None) or ""
    if sys.platform != "win32" or not executable or not base or _same_path(base, executable):
        return InterpreterLaunch(executable, {}, executable, False)
    handover_env = {"__PYVENV_LAUNCHER__": executable, _HANDOVER_CHECKED: "1"}
    if os.environ.get(_HANDOVER_CHECKED) == "1" or _handover_reproduces_prefix(base, handover_env):
        return InterpreterLaunch(base, handover_env, executable, True)
    return InterpreterLaunch(executable, {}, executable, False)


def _is_venv_launcher(path: str, launcher: str) -> bool:
    name = os.path.basename(path).lower()
    return (
        name.startswith("python")
        and name.endswith(".exe")
        and os.path.normcase(os.path.dirname(os.path.abspath(path)))
        == os.path.normcase(os.path.dirname(os.path.abspath(launcher)))
    )


def interpreter_for(program: str, env: Mapping[str, str], cwd: str) -> tuple[str, dict[str, str]]:
    """``program`` as a job names it, without the venv's launcher when it is that launcher.

    A task names its interpreter however it likes: ``$GROVE_PYTHON``, ``python`` found on the job's
    PATH, or a path. Returns the program to put at argv[0] and what the environment needs for it;
    anything that is not this venv's launcher is returned as it is.
    """
    launch = interpreter_launch()
    if not launch.handover:
        return program, {}
    candidate = program
    if not os.path.dirname(program):
        import shutil

        candidate = shutil.which(program, path=env.get("PATH") or None) or ""
        if not candidate:
            return program, {}
    elif not os.path.isabs(candidate):
        candidate = os.path.join(cwd, candidate)
    if _is_venv_launcher(candidate, launch.launcher):
        return launch.executable, dict(launch.env)
    return program, {}


__all__ = ["NO_WINDOW", "InterpreterLaunch", "interpreter_for", "interpreter_launch"]
