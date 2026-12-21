"""The workspace guard a host consults around every tool call (``GuardProtocol``).

``WorkspaceGuard`` decides in real time whether a tool call may touch the workspace
(``check_tool_access``) and, before a run is evaluated, verifies the protected paths of a worktree
against the Git blobs of its base commit and physically restores whatever was tampered with
(``verify_and_restore_protected_paths``). The file-tool checks sit beside the class here; the shell
and verification layers live in the private modules below it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.runtime._guard_context import SandboxPolicyContext, both_lexical_and_real, path_is_within
from grove.runtime._guard_policy import (
    BASH_TOOLS,
    GLOB_TOOLS,
    GREP_TOOLS,
    PATCH_HEADER_RE,
    READ_PATH_KEYS,
    READ_TOOLS,
    WRITE_PATH_KEYS,
    WRITE_TOOLS,
    normalize_tool_name,
)
from grove.runtime._guard_shell import check_bash_tool
from grove.runtime._guard_verify import verify_and_restore_protected_paths
from grove.runtime._workspace_links import force_remove_inside_worktree as _force_remove_inside_worktree


def _write_targets(tool_input: Mapping[str, Any]) -> list[str]:
    """Every file path a write-style tool call names: direct keys, edit-list items, and patch headers."""
    targets: list[str] = []
    for key in WRITE_PATH_KEYS:
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            targets.append(val.strip())

    for list_key in ("edits", "files", "operations"):
        seq = tool_input.get(list_key)
        if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
            for item in seq:
                if isinstance(item, Mapping):
                    for key in WRITE_PATH_KEYS:
                        val = item.get(key)
                        if isinstance(val, str) and val.strip():
                            targets.append(val.strip())

    for patch_key in ("patch", "diff", "input"):
        patch_val = tool_input.get(patch_key)
        if isinstance(patch_val, str) and ("*** " in patch_val or "+++ b/" in patch_val):
            for match in PATCH_HEADER_RE.finditer(patch_val):
                extracted = match.group("path").strip()
                if extracted and extracted != "/dev/null":
                    targets.append(extracted)
    return targets


def _check_write_tool(ctx: SandboxPolicyContext, tool_input: Mapping[str, Any]) -> tuple[bool, str]:
    """Check every file a Write/Edit-style call would touch against the writable, protected and hidden roots."""
    base_cwd = ctx.default_cwd_for_tool(tool_input, prefer_worktree=False)
    targets = _write_targets(tool_input)

    if not targets:
        return False, "Write/Edit tool invocation missing target file path"

    for target in targets:
        allowed, reason = ctx.check_write_target(target, base_cwd=base_cwd)
        if not allowed:
            return False, reason
    return True, ""


def _check_read_tool(ctx: SandboxPolicyContext, tool_input: Mapping[str, Any]) -> tuple[bool, str]:
    """Check the files a Read-style call would open against the hidden roots and sibling runs."""
    base_cwd = ctx.default_cwd_for_tool(tool_input, prefer_worktree=True)
    targets: list[str] = []
    for key in READ_PATH_KEYS:
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            targets.append(val.strip())

    if not targets:
        return False, "Read tool invocation missing target file path"

    for target in targets:
        allowed, reason = ctx.check_read_target(target, base_cwd=base_cwd)
        if not allowed:
            return False, reason
    return True, ""


def _check_glob_tool(ctx: SandboxPolicyContext, tool_input: Mapping[str, Any]) -> tuple[bool, str]:
    """Check the directory a Glob call searches and whether its pattern matches a hidden path."""
    base_cwd = ctx.default_cwd_for_tool(tool_input, prefer_worktree=True)
    raw_dir: str | None = None
    for key in ("path", "dir", "directory", "root"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            raw_dir = val.strip()
            break

    search_dir = base_cwd
    if raw_dir is not None:
        ok, reason = ctx.check_read_target(raw_dir, base_cwd=base_cwd)
        if not ok:
            return False, reason
        _, search_dir = ctx.resolve_candidate_variants(raw_dir, base_cwd=base_cwd)
    else:
        sibling_err = ctx.check_sibling_run_violation(both_lexical_and_real(search_dir))
        if sibling_err:
            return False, sibling_err

    raw_pattern = ""
    for key in ("pattern", "glob", "file_pattern", "include"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            raw_pattern = val.strip()
            break

    if raw_pattern:
        if ".grove/runs" in raw_pattern.replace("\\", "/"):
            probe = raw_pattern.split("*", 1)[0].rstrip("/") or ".grove/runs"
            ok, reason = ctx.check_read_target(probe, base_cwd=search_dir)
            if not ok:
                return False, reason
        hit = ctx.pattern_matches_any_hidden(search_dir, raw_pattern)
        if hit is not None:
            return False, hit
    else:
        hit = ctx.pattern_matches_any_hidden(search_dir, "*")
        if hit is not None:
            return False, hit

    return True, ""


def _check_grep_tool(ctx: SandboxPolicyContext, tool_input: Mapping[str, Any]) -> tuple[bool, str]:
    """Check the scope a Grep call reads: its target directory, and what its file pattern can match."""
    base_cwd = ctx.default_cwd_for_tool(tool_input, prefer_worktree=True)
    raw_target: str | None = None
    for key in ("path", "file_path", "dir", "directory"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            raw_target = val.strip()
            break

    target_path = base_cwd
    if raw_target is not None:
        ok, reason = ctx.check_read_target(raw_target, base_cwd=base_cwd)
        if not ok:
            return False, reason
        _, target_path = ctx.resolve_candidate_variants(raw_target, base_cwd=base_cwd)
    else:
        ok, reason = ctx.check_read_target(str(target_path), base_cwd=base_cwd)
        if not ok:
            return False, reason

    file_glob = ""
    for key in ("glob", "include", "file_pattern"):
        val = tool_input.get(key)
        if isinstance(val, str) and val.strip():
            file_glob = val.strip()
            break

    if file_glob:
        hit = ctx.pattern_matches_any_hidden(target_path, file_glob)
        if hit is not None:
            return False, hit
    else:
        # Unfiltered Grep recursively reads files under target_path: block if any hidden path resides inside
        target_lex, target_real = both_lexical_and_real(target_path)
        for tv in (target_lex, target_real):
            for hidden_p in ctx.hidden_roots:
                if path_is_within(hidden_p, tv):
                    return (
                        False,
                        f"Grep scope {target_path} encompasses hidden path "
                        f"{hidden_p.name!r}; narrow 'path' or 'glob'",
                    )

    return True, ""


class WorkspaceGuard:
    """Dual-layer PreToolUse and Git blob-hash anti-cheating guard."""

    def check_tool_access(
        self,
        *,
        tool_name: str,
        tool_input: Mapping[str, Any],
        allowed_write_dirs: Sequence[Path],
        project_dir: Path,
        protected_paths: Sequence[str],
        hidden_paths: Sequence[str],
        mounts: Sequence[str] = (),
    ) -> tuple[bool, str]:
        """Evaluate one PreToolUse tool call and return ``(allowed, deny_reason)``."""
        if not isinstance(tool_name, str) or not tool_name.strip():
            return False, "Tool name must be non-empty"
        if not isinstance(tool_input, Mapping):
            return False, "tool_input must be a mapping"

        norm_tool = normalize_tool_name(tool_name)
        if norm_tool.startswith(("mcp__grove__", "grove_")):
            return True, ""

        ctx = SandboxPolicyContext(
            allowed_write_dirs=allowed_write_dirs,
            project_dir=project_dir,
            protected_paths=protected_paths,
            hidden_paths=hidden_paths,
            mounts=mounts,
        )

        for family, check in (
            (WRITE_TOOLS, _check_write_tool),
            (READ_TOOLS, _check_read_tool),
            (GLOB_TOOLS, _check_glob_tool),
            (GREP_TOOLS, _check_grep_tool),
            (BASH_TOOLS, check_bash_tool),
        ):
            if norm_tool in family:
                return check(ctx, tool_input)
        return True, ""

    def verify_and_restore_protected_paths(
        self,
        *,
        worktree_path: Path,
        base_commit: str,
        protected_paths: Sequence[str],
    ) -> tuple[bool, tuple[str, ...]]:
        """Inspect ``protected_paths`` against ``base_commit`` Git blobs and physically restore tampering."""
        return verify_and_restore_protected_paths(
            worktree_path=worktree_path,
            base_commit=base_commit,
            protected_paths=protected_paths,
        )


__all__ = [
    "WorkspaceGuard",
    "_force_remove_inside_worktree",
]
