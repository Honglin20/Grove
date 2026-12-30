"""The code a task changed: its Git patch parsed into files and hunks with the changed characters marked,
and the files a task left, read from the run's snapshot."""


from __future__ import annotations

import difflib
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from grove.runtime import NO_WINDOW
from grove.web.files import open_db_readonly, validate_safe_rel_path
from grove.web.media import MediaForbiddenError

_HUNK_HEADER_RE = re.compile(r"^@@ -(?P<old_start>[0-9]+)(?:,[0-9]+)? \+(?P<new_start>[0-9]+)(?:,[0-9]+)? @@")


def _patch_file(files: list[dict[str, Any]], path: str) -> dict[str, Any]:
    """A file of a patch as the page reads it: its path, its counts of changed lines, and its hunks."""
    entry: dict[str, Any] = {"path": path, "additions": 0, "deletions": 0, "hunks": []}
    files.append(entry)
    return entry


def _append_hunk_line(
    cur_file: dict[str, Any],
    cur_hunk: dict[str, Any],
    line: str,
    old_ln: int,
    new_ln: int,
) -> tuple[int, int]:
    """Append one unified-diff body line to ``cur_hunk`` and return updated ``(old_ln, new_ln)``."""
    if line.startswith("+"):
        cur_file["additions"] += 1
        cur_hunk["lines"].append({"kind": "add", "old_no": None, "new_no": new_ln, "text": line[1:]})
        return old_ln, new_ln + 1
    if line.startswith("-"):
        cur_file["deletions"] += 1
        cur_hunk["lines"].append({"kind": "del", "old_no": old_ln, "new_no": None, "text": line[1:]})
        return old_ln + 1, new_ln
    if line.startswith("\\"):
        return old_ln, new_ln
    txt = line[1:] if line.startswith(" ") else line
    cur_hunk["lines"].append({"kind": "ctx", "old_no": old_ln, "new_no": new_ln, "text": txt})
    return old_ln + 1, new_ln + 1


def parse_unified_diff(raw_diff: str) -> list[dict[str, Any]]:
    """Parse a unified Git patch into structured per-file hunks for Unified & Side-by-Side views."""
    if not raw_diff or not raw_diff.strip():
        return []

    files: list[dict[str, Any]] = []
    cur_file: dict[str, Any] | None = None
    cur_hunk: dict[str, Any] | None = None
    old_ln = 0
    new_ln = 0

    for line in raw_diff.splitlines():
        if line.startswith("diff --git "):
            parts = line.split()
            cur_file = _patch_file(files, parts[-1].removeprefix("b/") if len(parts) >= 4 else parts[-1])
            cur_hunk = None
            continue

        if line.startswith("+++ "):
            target = line[4:].strip()
            if target != "/dev/null":
                if cur_file is None:
                    cur_file = _patch_file(files, target.removeprefix("b/"))
                else:
                    cur_file["path"] = target.removeprefix("b/")
            continue

        if line.startswith("--- "):
            continue

        m = _HUNK_HEADER_RE.match(line)
        if m:
            if cur_file is None:
                cur_file = _patch_file(files, "patch")
            old_ln = int(m.group("old_start"))
            new_ln = int(m.group("new_start"))
            cur_hunk = {"header": line, "lines": []}
            cur_file["hunks"].append(cur_hunk)
            continue

        if cur_hunk is not None and cur_file is not None:
            old_ln, new_ln = _append_hunk_line(cur_file, cur_hunk, line, old_ln, new_ln)

    for parsed in files:
        _mark_intra_line_changes(parsed["hunks"])
    return files


_INTRALINE_MAX_CHARS = 4000


def _line_segments(old: str, new: str, *, added: bool) -> list[list[Any]]:
    """One line cut into ``[text, changed]`` pieces, the changed pieces being those the edit touched."""
    if old == new:
        return [[new, False]]
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    out: list[list[Any]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            out.append([new[j1:j2] if added else old[i1:i2], False])
        elif added:
            if j2 > j1:
                out.append([new[j1:j2], True])
        elif i2 > i1:
            out.append([old[i1:i2], True])
    return out


def _mark_intra_line_changes(hunks: list[dict[str, Any]]) -> None:
    """Mark inside each replaced line the characters that changed (``segs``).

    A run of removed lines followed directly by a run of added ones is paired line by line; a line with no
    partner gets no ``segs`` and is shown whole. Very long lines are shown whole too.
    """
    for hunk in hunks:
        _pair_replaced_lines(hunk.get("lines") or [])


def _pair_replaced_lines(lines: list[dict[str, Any]]) -> None:
    i = 0
    while i < len(lines):
        if lines[i].get("kind") != "del":
            i += 1
            continue
        removed_end = _run_end(lines, i, "del")
        added_end = _run_end(lines, removed_end, "add")
        _mark_line_pairs(lines[i:removed_end], lines[removed_end:added_end])
        i = added_end


def _run_end(lines: list[dict[str, Any]], start: int, kind: str) -> int:
    """The index just past the run of lines of ``kind`` that starts at ``start`` (``start`` when it is none)."""
    end = start
    while end < len(lines) and lines[end].get("kind") == kind:
        end += 1
    return end


def _mark_line_pairs(removed: list[dict[str, Any]], added: list[dict[str, Any]]) -> None:
    for old, new in zip(removed, added, strict=False):
        old_text, new_text = str(old.get("text") or ""), str(new.get("text") or "")
        if max(len(old_text), len(new_text)) <= _INTRALINE_MAX_CHARS:
            old["segs"] = _line_segments(old_text, new_text, added=False)
            new["segs"] = _line_segments(old_text, new_text, added=True)


def read_raw_diff_for_task(
    run_dir: Path,
    project_dir: Path,
    run_id: str,
    task_id: str,
    *,
    patch_path_str: str | None = None,
    base_commit: str | None = None,
    head_commit: str | None = None,
) -> str:
    candidates: list[Path] = []
    if patch_path_str:
        candidates.append(Path(patch_path_str))
    candidates.append(run_dir / "tasks" / task_id / "patch.diff")

    for p in candidates:
        if p.is_file():
            try:
                return p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                pass

    if (project_dir / ".git").exists():
        ref_name = f"refs/grove/{run_id}/{task_id}"
        target_ref = head_commit or ref_name
        cmd = (
            ["git", "-C", str(project_dir), "diff", base_commit, target_ref]
            if base_commit
            else ["git", "-C", str(project_dir), "show", "--format=", target_ref]
        )
        try:
            res = subprocess.run(
                cmd,
                creationflags=NO_WINDOW,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5.0,
                check=False,
            )
            if res.returncode == 0 and res.stdout:
                return res.stdout
        except (OSError, subprocess.SubprocessError):
            pass
    return ""


_SAFE_TASK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _validate_task_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("Missing task_id")
    cleaned = task_id.strip()
    if ".." in cleaned or _SAFE_TASK_ID_RE.fullmatch(cleaned) is None:
        raise ValueError(f"Unsafe task_id: {task_id!r}")
    return cleaned


def _resolve_no_symlinks(root_dir: Path, parts: Sequence[str]) -> Path:
    """Resolve ``parts`` below ``root_dir``, rejecting symlinks and root escapes."""
    if root_dir.is_symlink():
        raise MediaForbiddenError("Symlinked root directory is forbidden")
    cur = root_dir
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise MediaForbiddenError(f"Symlink forbidden in path segment: {part!r}")
    resolved_root = root_dir.resolve()
    resolved_target = cur.resolve()
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise MediaForbiddenError("Resolved path escapes allowed directory")
    return resolved_target


def _lookup_task_commit_meta(run_dir: Path, task_id: str) -> dict[str, Any] | None:
    db_path = run_dir / "grove.db"
    if not db_path.is_file():
        return None
    conn = open_db_readonly(db_path)
    try:
        row = conn.execute(
            "SELECT base_commit, head_commit, patch_path FROM tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        return dict(row) if row is not None else None
    finally:
        conn.close()


def _read_git_blob_bytes(
    project_dir: Path, run_id: str, task_id: str, norm_path: str, head_commit: str | None
) -> bytes | None:
    if not (project_dir / ".git").exists():
        return None
    refs_to_try = [f"refs/grove/{run_id}/{task_id}"]
    if head_commit:
        refs_to_try.append(head_commit)
    for git_ref in refs_to_try:
        try:
            res = subprocess.run(
                ["git", "-C", str(project_dir), "show", f"{git_ref}:{norm_path}"],
                creationflags=NO_WINDOW,
                capture_output=True,
                text=False,
                timeout=5.0,
                check=False,
            )
            if res.returncode == 0:
                return res.stdout
        except (OSError, subprocess.SubprocessError):
            continue
    return None


def _read_task_dir_bytes(run_dir: Path, safe_tid: str, norm_path: str) -> bytes | None:
    tasks_root = Path(run_dir) / "tasks"
    if tasks_root.is_symlink():
        raise MediaForbiddenError("Symlinked tasks directory is forbidden")
    target = _resolve_no_symlinks(tasks_root, (safe_tid, *norm_path.split("/")))
    return target.read_bytes() if target.is_file() else None


def read_task_file_bytes(
    run_dir: Path,
    project_dir: Path,
    run_id: str,
    task_id: str,
    rel_path: str,
    *,
    prefer_task_dir: bool = False,
) -> tuple[bytes, str, str]:
    """Read raw bytes of a task deliverable or Git snapshot file as ``(data, norm_path, source)``."""
    safe_tid = _validate_task_id(task_id)
    norm_path = validate_safe_rel_path(rel_path)
    meta = _lookup_task_commit_meta(run_dir, safe_tid) or {}
    head_commit = meta.get("head_commit")

    if prefer_task_dir:
        task_bytes = _read_task_dir_bytes(run_dir, safe_tid, norm_path)
        if task_bytes is not None:
            return task_bytes, norm_path, "task_dir"
        git_bytes = _read_git_blob_bytes(project_dir, run_id, safe_tid, norm_path, head_commit)
        if git_bytes is not None:
            return git_bytes, norm_path, "git_ref"
    else:
        git_bytes = _read_git_blob_bytes(project_dir, run_id, safe_tid, norm_path, head_commit)
        if git_bytes is not None:
            return git_bytes, norm_path, "git_ref"
        task_bytes = _read_task_dir_bytes(run_dir, safe_tid, norm_path)
        if task_bytes is not None:
            return task_bytes, norm_path, "task_dir"

    raise FileNotFoundError(f"Snapshot file {norm_path!r} not found for task {safe_tid!r}")


def read_task_file(
    run_dir: Path,
    project_dir: Path,
    run_id: str,
    task_id: str,
    rel_path: str,
    *,
    prefer_task_dir: bool = False,
) -> dict[str, Any]:
    """Read a full file snapshot from ``refs/grove/<run_id>/<task_id>`` or the task directory."""
    data, norm_path, source = read_task_file_bytes(
        run_dir,
        project_dir,
        run_id,
        task_id,
        rel_path,
        prefer_task_dir=prefer_task_dir,
    )
    return {
        "task_id": task_id,
        "path": norm_path,
        "content": data.decode("utf-8", errors="replace"),
        "source": source,
    }


def read_work_file_bytes(run_dir: Path, rel_path: str) -> tuple[bytes, str]:
    """Read raw bytes of a shared run deliverable strictly inside ``<run_dir>/work/<rel_path>``."""
    norm_path = validate_safe_rel_path(rel_path)
    work_dir = Path(run_dir) / "work"
    if Path(run_dir).is_symlink():
        raise MediaForbiddenError("Symlinked run directory is forbidden")
    target = _resolve_no_symlinks(work_dir, tuple(norm_path.split("/")))
    if not target.is_file():
        raise FileNotFoundError(f"Work file {norm_path!r} not found")
    return target.read_bytes(), norm_path


def read_task_patch_text(run_dir: Path, project_dir: Path, run_id: str, task_id: str) -> str:
    """Read the raw unified Git patch for ``task_id``, raising ``FileNotFoundError`` when none exists."""
    safe_tid = _validate_task_id(task_id)
    meta = _lookup_task_commit_meta(run_dir, safe_tid)
    if (run_dir / "grove.db").is_file() and meta is None:
        raise KeyError(f"Unknown task_id {safe_tid!r}")
    info = meta or {}
    raw = read_raw_diff_for_task(
        run_dir,
        project_dir,
        run_id,
        safe_tid,
        patch_path_str=info.get("patch_path"),
        base_commit=info.get("base_commit"),
        head_commit=info.get("head_commit"),
    )
    if not raw.strip():
        raise FileNotFoundError(f"No diff patch for task {safe_tid!r}")
    return raw


__all__ = [
    "parse_unified_diff",
    "read_raw_diff_for_task",
    "read_task_file",
    "read_task_file_bytes",
    "read_task_patch_text",
    "read_work_file_bytes",
]
