"""The git plumbing every workspace operation shares: the environment a Grove git subprocess runs in,
the runners and the error they raise, where git keeps its state, and the identifier rules a git ref
must satisfy."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from grove.runtime._proc import NO_WINDOW

INHERITED_GIT_ENV_VARS: frozenset[str] = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_PREFIX",
    }
)

_FORBIDDEN_REF_CHARS: frozenset[str] = frozenset({"/", "\\", "~", "^", ":", "?", "*", "["})


class WorkspaceError(RuntimeError):
    """Raised when a Git worktree or snapshot operation fails."""


def base_git_env(extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """The environment a Grove git subprocess runs with.

    The git variables of the host checkout are stripped (a stale ``GIT_DIR`` would redirect every
    command), Grove's own committer identity is added, and prompting is disabled.
    """
    env = {k: v for k, v in os.environ.items() if k not in INHERITED_GIT_ENV_VARS}
    env.setdefault("GIT_AUTHOR_NAME", "Grove Runtime")
    env.setdefault("GIT_AUTHOR_EMAIL", "grove@localhost")
    env.setdefault("GIT_COMMITTER_NAME", "Grove Runtime")
    env.setdefault("GIT_COMMITTER_EMAIL", "grove@localhost")
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra_env:
        env.update(extra_env)
    return env


def run_git(
    cwd: Path,
    args: Sequence[str],
    *,
    extra_env: Mapping[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run a git command in ``cwd`` and capture its text output, raising ``WorkspaceError`` on failure."""
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        creationflags=NO_WINDOW,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=base_git_env(extra_env),
    )
    if check and proc.returncode != 0:
        cmd_str = " ".join(("git", *args))
        detail = (proc.stderr or proc.stdout).strip()
        raise WorkspaceError(f"Git command failed ({cmd_str}) in {cwd}: {detail}")
    return proc


def run_git_plain(
    cwd: Path,
    args: Sequence[str],
    *,
    check: bool = True,
    input: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a git command in ``cwd`` as no one in particular, raising ``RuntimeError`` on failure.

    The guard reads a worktree with it and puts files back: nothing of that makes a commit, so Grove's
    committer identity is not added, and a failure is reported as a failed verification. ``input`` is what
    git reads on its stdin.
    """
    env = {k: v for k, v in os.environ.items() if k not in INHERITED_GIT_ENV_VARS}
    env["GIT_TERMINAL_PROMPT"] = "0"
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        creationflags=NO_WINDOW,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        input=input,
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError(f"Git verification failed ({' '.join(args)}) in {cwd}: {detail}")
    return proc


def run_git_bytes(
    cwd: Path,
    args: Sequence[str],
    *,
    extra_env: Mapping[str, str] | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[bytes]:
    """Run a git command in ``cwd`` and capture its raw bytes (a binary diff), raising on failure."""
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        creationflags=NO_WINDOW,
        check=False,
        capture_output=True,
        env=base_git_env(extra_env),
    )
    if check and proc.returncode != 0:
        cmd_str = " ".join(("git", *args))
        detail = proc.stderr.decode("utf-8", errors="replace").strip()
        raise WorkspaceError(f"Git command failed ({cmd_str}) in {cwd}: {detail}")
    return proc


def resolve_git_common_dir(project_dir: Path) -> Path:
    """The ``.git`` directory all worktrees of the project share."""
    proc = run_git(project_dir, ("rev-parse", "--git-common-dir"))
    raw = proc.stdout.strip()
    if not raw:
        raise WorkspaceError(f"Unable to determine Git common dir for {project_dir}")
    common = Path(raw)
    if not common.is_absolute():
        common = project_dir / common
    return common.resolve()


def resolve_git_index_path(repo_dir: Path) -> Path:
    """The index file git reads for ``repo_dir`` (a linked worktree's own, or the common one)."""
    proc = run_git(repo_dir, ("rev-parse", "--git-path", "index"))
    raw = proc.stdout.strip()
    idx_path = Path(raw)
    if not idx_path.is_absolute():
        idx_path = repo_dir / idx_path
    return idx_path


def validate_ref_segment(value: str, *, field_name: str) -> str:
    """Check one identifier that becomes part of a git ref, and return it cleaned of surrounding space."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    cleaned = value.strip()
    if cleaned != value:
        raise ValueError(f"{field_name} cannot have leading or trailing whitespace: {value!r}")
    if (
        cleaned.startswith(("-", "."))
        or cleaned.endswith((".", ".lock"))
        or ".." in cleaned
        or "@{" in cleaned
        or any(ch in _FORBIDDEN_REF_CHARS or ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
    ):
        raise ValueError(f"Unsafe Git identifier for {field_name}: {value!r}")
    return cleaned


__all__ = [
    "INHERITED_GIT_ENV_VARS",
    "WorkspaceError",
    "base_git_env",
    "resolve_git_common_dir",
    "resolve_git_index_path",
    "run_git",
    "run_git_bytes",
    "validate_ref_segment",
]
