"""Files a host adapter writes or reads: paths relative to a project, the backup taken before a file is
changed, the record of what was written, and JSON objects another program keeps in memory."""


from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    pass


def rel_posix(path: Path, project_dir: Path) -> str:
    resolved_p = Path(path).resolve()
    resolved_proj = Path(project_dir).resolve()
    if resolved_p.is_relative_to(resolved_proj):
        return resolved_p.relative_to(resolved_proj).as_posix()
    return resolved_p.as_posix()


def backup_before_modify(target: Path, project_dir: Path, backups: list[str]) -> None:
    """Create ``<target>.bak`` once, before the first modification, and never overwrite it afterwards.

    The backup is the user's last state before Grove touched the file; re-installing must not replace
    it with a version that already contains Grove's own edits.
    """
    import shutil

    if not target.is_file():
        return
    bak = Path(f"{target}.bak")
    if not bak.exists():
        shutil.copy2(target, bak)
    rel_bak = rel_posix(bak, project_dir)
    if rel_bak not in backups:
        backups.append(rel_bak)


def record_written(target: Path, project_dir: Path, written: list[str]) -> None:
    rel = rel_posix(target, project_dir)
    if rel not in written:
        written.append(rel)


def read_json_object(path: Path) -> dict[str, Any]:
    """Return the JSON object stored in ``path``, or ``{}`` when it is missing, unreadable, or not an object."""
    if not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def write_json_object(path: Path, payload: Mapping[str, Any]) -> None:
    """Write ``payload`` and read it back: a file another program keeps in memory must never be left invalid."""
    from grove.runtime.store import write_json_atomic

    write_json_atomic(path, dict(payload))
    if not isinstance(json.loads(path.read_text(encoding="utf-8")), dict):
        raise ValueError(f"{path} was not written as a JSON object")


__all__ = [
    "backup_before_modify",
    "read_json_object",
    "record_written",
    "rel_posix",
    "write_json_object",
]
