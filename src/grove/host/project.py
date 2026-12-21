"""What installing Grove puts into a project around the agents: the ``.grove/bin/grove`` shim, the entries
of ``.git/info/exclude``, and the methods whose roles a project-scope install compiles."""


from __future__ import annotations

import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from grove.host.files import record_written
from grove.runtime import NO_WINDOW


def install_cli_shim(project_dir: Path, written: list[str]) -> Path:
    """Create executable ``.grove/bin/grove`` shim invoking the active Python interpreter."""
    from grove.runtime.store import write_text_atomic

    bin_dir = project_dir / ".grove" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    posix_shim = bin_dir / "grove"
    py_quoted = shlex.quote(sys.executable)
    repo_src = Path(__file__).resolve().parents[2]
    shim_script = (
        "#!/usr/bin/env sh\n"
        f'if [ -n "$PYTHONPATH" ]; then\n'
        f'  export PYTHONPATH={shlex.quote(str(repo_src))}:"$PYTHONPATH"\n'
        f"else\n"
        f"  export PYTHONPATH={shlex.quote(str(repo_src))}\n"
        f"fi\n"
        f"exec {py_quoted} -m grove \"$@\"\n"
    )
    write_text_atomic(posix_shim, shim_script, mode=0o755)
    record_written(posix_shim, project_dir, written)

    if os.name == "nt":
        cmd_shim = bin_dir / "grove.cmd"
        cmd_script = f'@echo off\r\n"{sys.executable}" -m grove %*\r\n'
        write_text_atomic(cmd_shim, cmd_script)
        record_written(cmd_shim, project_dir, written)
    return posix_shim


def is_git_tracked(project_dir: Path, rel_entry: str) -> bool:
    import subprocess

    cleaned = rel_entry.strip("/")
    if not cleaned:
        return False
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--error-unmatch", cleaned],
            creationflags=NO_WINDOW,
            cwd=project_dir,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
        return proc.returncode == 0
    except OSError:
        return False


def ensure_project_git_excludes(project_dir: Path, candidate_entries: Sequence[str]) -> tuple[str, ...]:
    """Append untracked Grove & host entries to ``<git_common_dir>/info/exclude`` without touching ``.gitignore``."""
    import subprocess

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            creationflags=NO_WINDOW,
            cwd=project_dir,
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
        )
    except OSError:
        return ()
    if proc.returncode != 0 or not proc.stdout.strip():
        return ()

    raw_git_dir = Path(proc.stdout.strip())
    git_common = raw_git_dir if raw_git_dir.is_absolute() else (project_dir / raw_git_dir).resolve()
    info_dir = git_common / "info"
    info_dir.mkdir(parents=True, exist_ok=True)
    exclude_file = info_dir / "exclude"

    existing_text = exclude_file.read_text(encoding="utf-8") if exclude_file.is_file() else ""
    existing_lines = {line.strip() for line in existing_text.splitlines() if line.strip()}

    to_enforce = [entry for entry in candidate_entries if not is_git_tracked(project_dir, entry)]
    appended: list[str] = []
    new_lines: list[str] = []
    for entry in to_enforce:
        if entry not in existing_lines:
            existing_lines.add(entry)
            new_lines.append(entry)
            appended.append(entry)

    if new_lines:
        prefix = existing_text if (not existing_text or existing_text.endswith("\n")) else f"{existing_text}\n"
        from grove.runtime.store import write_text_atomic

        write_text_atomic(exclude_file, prefix + "\n".join(new_lines) + "\n")

    return tuple(to_enforce)


def collect_target_method_manifests(project_dir: Path, method_ref: str | None) -> list[dict[str, Any]]:
    """Collect the method manifests to compile during a project-scope ``grove install``.

    Only the method named by ``method_ref`` or by the project's ``grove.yml``: role files of every
    other method are none of this project's business and are refreshed by ``grove_start`` anyway.
    """
    from grove.runtime.loader import load_project_config, parse_method_manifest, resolve_method_dir

    ref: str | None = method_ref
    if ref is None and (project_dir / "grove.yml").is_file():
        try:
            ref = load_project_config(project_dir).method_ref
        except Exception:
            ref = None
    if ref is None:
        return []
    return [parse_method_manifest(resolve_method_dir(project_dir, ref))]


__all__ = [
    "collect_target_method_manifests",
    "ensure_project_git_excludes",
    "install_cli_shim",
    "is_git_tracked",
]
