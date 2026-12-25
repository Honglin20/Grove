"""The code a task changed: its Git patch parsed into files and hunks with the changed characters marked,
and the files a task left, read from the run's snapshot."""


from __future__ import annotations

import difflib
import re
import subprocess
from pathlib import Path
from typing import Any

from grove.runtime import NO_WINDOW
from grove.web.files import open_db_readonly, validate_safe_rel_path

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


def read_task_file(run_dir: Path, project_dir: Path, run_id: str, task_id: str, rel_path: str) -> dict[str, Any]:
    """Read a full file snapshot from ``refs/grove/<run_id>/<task_id>`` (surviving worktree pruning)."""
    norm_path = validate_safe_rel_path(rel_path)

    head_commit: str | None = None
    db_path = run_dir / "grove.db"
    if db_path.is_file():
        conn = open_db_readonly(db_path)
        try:
            row = conn.execute("SELECT head_commit FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
            if row is not None:
                head_commit = dict(row).get("head_commit")
        finally:
            conn.close()

    if (project_dir / ".git").exists():
        refs_to_try = [f"refs/grove/{run_id}/{task_id}"]
        if head_commit:
            refs_to_try.append(head_commit)
        for git_ref in refs_to_try:
            try:
                res = subprocess.run(
                    ["git", "-C", str(project_dir), "show", f"{git_ref}:{norm_path}"],
                    creationflags=NO_WINDOW,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5.0,
                    check=False,
                )
                if res.returncode == 0:
                    return {"task_id": task_id, "path": norm_path, "content": res.stdout, "source": "git_ref"}
            except (OSError, subprocess.SubprocessError):
                continue

    # Fallback to task directory deliverable
    task_dir = (run_dir / "tasks" / task_id).resolve()
    raw_candidate = task_dir / norm_path
    if raw_candidate.is_symlink():
        raise FileNotFoundError(f"Snapshot file {norm_path!r} not found for task {task_id!r}")
    candidate = raw_candidate.resolve()
    if candidate.is_relative_to(task_dir) and candidate.is_file():
        return {
            "task_id": task_id,
            "path": norm_path,
            "content": candidate.read_text(encoding="utf-8", errors="replace"),
            "source": "task_dir",
        }

    raise FileNotFoundError(f"Snapshot file {norm_path!r} not found for task {task_id!r}")


__all__ = [
    "parse_unified_diff",
    "read_raw_diff_for_task",
    "read_task_file",
]
