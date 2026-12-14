"""Windows detached process-group supervision backend (`CREATE_NEW_PROCESS_GROUP` + `taskkill /T /F`).

Uses Win32 `OpenProcess` / `GetExitCodeProcess` / `GetProcessTimes` for creation-time
identity checks (never calling `os.kill` on Windows) and `taskkill /T /F /PID` for full
process-tree cleanup. Contains zero domain-specific or method-specific vocabulary.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Final, Mapping, Sequence

CREATE_NEW_PROCESS_GROUP: Final[int] = 0x00000200
DETACHED_PROCESS: Final[int] = 0x00000008
CREATE_NO_WINDOW: Final[int] = 0x08000000

_PROCESS_QUERY_LIMITED_INFORMATION: Final[int] = 0x1000
_STILL_ACTIVE: Final[int] = 259
_WIN32_UNIX_TIME_OFFSET_SECONDS: Final[float] = 11644473600.0
_HUNDRED_NANOSECONDS_PER_SECOND: Final[float] = 10_000_000.0
_POLITE_REQUEST_MIN_GRACE_SECONDS: Final[float] = 0.5


class _FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


def _filetime_to_unix_seconds(low: int, high: int) -> float:
    """Convert Win32 `FILETIME` (100ns ticks since 1601-01-01 UTC) to Unix timestamp seconds."""
    ticks_100ns = ((int(high) & 0xFFFFFFFF) << 32) | (int(low) & 0xFFFFFFFF)
    unix_secs = (ticks_100ns / _HUNDRED_NANOSECONDS_PER_SECOND) - _WIN32_UNIX_TIME_OFFSET_SECONDS
    return max(0.0, unix_secs)


def read_process_create_time(pid: int) -> float | None:
    """Return Unix creation timestamp for an active Windows process `pid`, or `None` if exited/absent."""
    if pid <= 0 or sys.platform != "win32":
        return None

    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None
    kernel32 = windll.kernel32

    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        exit_code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return None
        if int(exit_code.value) != _STILL_ACTIVE:
            return None

        creation_ft = _FILETIME()
        exit_ft = _FILETIME()
        kernel_ft = _FILETIME()
        user_ft = _FILETIME()
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation_ft),
            ctypes.byref(exit_ft),
            ctypes.byref(kernel_ft),
            ctypes.byref(user_ft),
        ):
            return None
        return _filetime_to_unix_seconds(creation_ft.dwLowDateTime, creation_ft.dwHighDateTime)
    finally:
        kernel32.CloseHandle(handle)


def is_process_alive(
    pid: int,
    expected_create_time: float | None = None,
    *,
    tolerance: float = 1.5,
) -> bool:
    """Return True iff `pid` is active and its creation timestamp matches `expected_create_time`."""
    ctime = read_process_create_time(pid)
    if ctime is None:
        return False
    if expected_create_time is not None and abs(ctime - expected_create_time) > tolerance:
        return False
    return True


def terminate_process_tree(
    pid: int,
    *,
    expected_create_time: float | None = None,
    grace_seconds: float = 3.0,
) -> None:
    """Terminate a Windows process and all descendants via `taskkill /T /F /PID`."""
    if pid <= 0:
        return
    if not is_process_alive(pid, expected_create_time):
        return

    # The polite request only reaches processes that own a window, and costs a taskkill call of its
    # own (0.3-0.5 s measured on Windows 11). It is worth making only when the processes get longer
    # than that to act on it; the abort and watch paths ask for a few hundredths of a second.
    if grace_seconds >= _POLITE_REQUEST_MIN_GRACE_SECONDS:
        try:
            subprocess.run(
                ["taskkill", "/T", "/PID", str(pid)],
                creationflags=CREATE_NO_WINDOW,
                capture_output=True,
                text=True,
                errors="replace",  # taskkill prints in the console code page; never fail on decoding it
                check=False,
                timeout=5.0,
            )
        except (OSError, subprocess.SubprocessError):
            pass

        deadline = time.monotonic() + float(grace_seconds)
        while time.monotonic() < deadline:
            if not is_process_alive(pid, expected_create_time):
                return
            time.sleep(0.02)

    if not is_process_alive(pid, expected_create_time):
        return

    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            creationflags=CREATE_NO_WINDOW,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=10.0,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def spawn_detached_wrapper(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
) -> subprocess.Popen[bytes]:
    """Spawn a detached Windows process group surviving parent exit."""
    flags = CREATE_NEW_PROCESS_GROUP | DETACHED_PROCESS | CREATE_NO_WINDOW
    return subprocess.Popen(
        list(argv),
        cwd=str(cwd),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )


__all__ = [
    "CREATE_NEW_PROCESS_GROUP",
    "CREATE_NO_WINDOW",
    "DETACHED_PROCESS",
    "is_process_alive",
    "read_process_create_time",
    "spawn_detached_wrapper",
    "terminate_process_tree",
]
