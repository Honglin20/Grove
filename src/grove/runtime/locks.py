"""Cross-platform advisory locks that serialize every state change of one Grove run.

``run_lock`` guards one run with an in-process re-entrant lock plus an OS file lock on
``<run_dir>/advance.lock`` (``msvcrt.locking`` on Windows, ``fcntl.flock`` elsewhere). The OS drops
the file lock when the owning process dies, so a crash never leaves a stale lock behind.
``project_lock`` guards project-wide transitions (creating a run) the same way.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

LOCK_TIMEOUT_SECONDS: float = 60.0
_POLL_SECONDS: float = 0.01

_REGISTRY_GUARD = threading.Lock()
_REGISTRY: dict[str, threading.RLock] = {}
_DEPTH = threading.local()


class LockTimeout(RuntimeError):
    """Raised when another caller held the lock for longer than the wait budget."""


def _lock_key(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _try_lock_fd(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_fd(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


@contextmanager
def file_lock(path: Path, *, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Hold an exclusive OS lock on ``path`` until the block exits (released on process death)."""
    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            try:
                _try_lock_fd(fd)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"Timed out waiting for lock {lock_path}") from None
                time.sleep(_POLL_SECONDS)
        try:
            yield
        finally:
            _unlock_fd(fd)
    finally:
        os.close(fd)


@contextmanager
def named_lock(path: Path, *, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Re-entrant per-thread lock keyed by ``path``; the OS file lock is taken at the outermost level only."""
    key = _lock_key(path)
    with _REGISTRY_GUARD:
        guard = _REGISTRY.setdefault(key, threading.RLock())
    depths = getattr(_DEPTH, "depths", None)
    if depths is None:
        depths = {}
        _DEPTH.depths = depths

    guard.acquire()
    try:
        if depths.get(key, 0) > 0:
            depths[key] += 1
            try:
                yield
            finally:
                depths[key] -= 1
        else:
            with file_lock(path, timeout=timeout):
                depths[key] = 1
                try:
                    yield
                finally:
                    depths[key] = 0
    finally:
        guard.release()


def run_lock_path(run_dir: Path) -> Path:
    """Return the lock file that serializes the run stored under ``run_dir``."""
    return Path(run_dir) / "advance.lock"


@contextmanager
def run_lock(run_dir: Path, *, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Serialize all state transitions of the run stored under ``run_dir``."""
    with named_lock(run_lock_path(run_dir), timeout=timeout):
        yield


@contextmanager
def project_lock(project_dir: Path, *, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Serialize project-wide transitions (creating a run, refreshing installed role files)."""
    with named_lock(Path(project_dir) / ".grove" / "start.lock", timeout=timeout):
        yield


class HeldLock:
    """A named lock held by the calling thread for as long as the ``with`` block runs.

    ``suspend()`` / ``resume()`` bracket a long blocking call that must not keep the lock (a 20-minute
    long poll must not stall every other caller of the same run).
    """

    def __init__(self, path: Path, *, timeout: float = LOCK_TIMEOUT_SECONDS) -> None:
        self._path = Path(path)
        self._timeout = timeout
        self._held: object | None = None

    def __enter__(self) -> HeldLock:
        self.resume()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        held, self._held = self._held, None
        if held is not None:
            held.__exit__(exc_type, exc, tb)  # type: ignore[attr-defined]

    def suspend(self) -> None:
        """Release the lock while a blocking call runs; the caller must not hold a DB transaction here."""
        held, self._held = self._held, None
        if held is not None:
            held.__exit__(None, None, None)  # type: ignore[attr-defined]

    def resume(self) -> None:
        """Take the lock back after a ``suspend()``."""
        if self._held is None:
            self._held = named_lock(self._path, timeout=self._timeout).__enter__()


__all__ = [
    "LOCK_TIMEOUT_SECONDS",
    "HeldLock",
    "LockTimeout",
    "file_lock",
    "named_lock",
    "project_lock",
    "run_lock",
    "run_lock_path",
]
