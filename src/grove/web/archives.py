"""The archive builds of the dashboard daemon. A run's page is built at most once at a time however many ask
for it, whoever asks is told how far along it is, and a page built is kept in memory for as long as the run does
not change, so that asking for it again is answered at once."""

from __future__ import annotations

import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from grove.web.archive import archive_html, build_archive_bundle

# How many runs keep the page built for them in memory (a page is 1 to 10 MB for a run of up to a hundred tasks)
ARCHIVE_BUILDS_KEPT: int = 3

BUILDING = "building"
READY = "ready"
FAILED = "failed"


@dataclass
class ArchiveBuild:
    """One build of one run's page: how far along it is while it is built, and the page once it is."""

    run_id: str
    stamp: Any
    started_at: float
    state: str = BUILDING
    done: int = 0
    total: int = 0
    body: bytes | None = None
    finished_at: float | None = None
    ended: threading.Event = field(default_factory=threading.Event, repr=False)

    def status(self) -> dict[str, Any]:
        """What the page is told of this build."""
        return {
            "run_id": self.run_id,
            "state": self.state,
            "done": self.done,
            "total": self.total,
            "elapsed": round((self.finished_at or time.time()) - self.started_at, 2),
            "bytes": len(self.body) if self.body is not None else 0,
        }

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the build to end; whether it has."""
        return self.ended.wait(timeout)


def _build_page(build: ArchiveBuild, run_dir: Path, project_name: str | None, project_id: str | None) -> None:
    def count(done: int, total: int) -> None:
        build.done, build.total = done, total

    try:
        _, bundle = build_archive_bundle(run_dir, project_name=project_name, project_id=project_id, progress=count)
        build.body = archive_html(bundle).encode("utf-8")
        build.state = READY
    except Exception:
        # The cause goes to the daemon's output, where the person who started it can read it, as for a request
        traceback.print_exc()
        build.state = FAILED
    finally:
        build.finished_at = time.time()
        build.ended.set()


class ArchiveBuilds:
    """The builds of one daemon, by run directory: the build under way, or the last one built for the run."""

    def __init__(self, kept: int = ARCHIVE_BUILDS_KEPT) -> None:
        self._kept = kept
        self._lock = threading.Lock()
        self._builds: dict[str, ArchiveBuild] = {}

    def ask(
        self,
        run_id: str,
        *,
        run_dir: Path,
        stamp: Any,
        project_name: str | None,
        project_id: str | None,
        retry: bool = False,
    ) -> ArchiveBuild:
        """The build of ``run_id``'s page to wait for: the one under way (whoever asks meanwhile waits for the same
        page), the page built while the run already looked as ``stamp`` says, or a build started here and now.

        A build that failed is answered as failed to whoever asks after it while the run is as it was, so that no
        one is left waiting or asking again and again; it is built anew for a run that changed since, or for
        whoever asks with ``retry`` (the download itself, and the control on the page after the person's click).
        """
        key = str(run_dir)
        with self._lock:
            current = self._builds.get(key)
            if current is not None and (
                current.state == BUILDING
                or (current.stamp == stamp and not (current.state == FAILED and retry))
            ):
                return current
            build = ArchiveBuild(run_id=run_id, stamp=stamp, started_at=time.time())
            self._builds[key] = build
            self._forget_oldest_finished()
        threading.Thread(
            target=_build_page,
            args=(build, run_dir, project_name, project_id),
            name=f"grove-archive-{run_id}",
            daemon=True,
        ).start()
        return build

    def building(self) -> int:
        """How many builds are under way (what the tests ask)."""
        with self._lock:
            return sum(1 for build in self._builds.values() if build.state == BUILDING)

    def _forget_oldest_finished(self) -> None:
        """Called under the lock: past ``kept`` runs, the page built longest ago is let go; a build under way stays."""
        finished = sorted(
            ((build.finished_at or 0.0, key) for key, build in self._builds.items() if build.state != BUILDING),
        )
        for _, key in finished[: max(len(self._builds) - self._kept, 0)]:
            del self._builds[key]


__all__ = [
    "ARCHIVE_BUILDS_KEPT",
    "BUILDING",
    "FAILED",
    "READY",
    "ArchiveBuild",
    "ArchiveBuilds",
]
