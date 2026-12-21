"""Whether a shell command may run inside the guarded workspace.

A bash tool call is split into the segments chained by ``;``, ``&&`` and pipes; each segment's
redirections and leading environment assignments are checked first, then every token, and finally
the command itself — the per-command families and the git subcommands each have their own check,
and a ``cd`` is tracked across segments.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from grove.runtime._guard_code import (
    ATTACHED_REDIRECT_RE,
    INPUT_REDIRECT_OPS,
    OUTPUT_REDIRECT_OPS,
    SUBSHELL_EXPR_RE,
    split_shell_segments,
    tokenize_shell_preserving_operators,
)
from grove.runtime._guard_commands import family_check_for, find_reason, recursive_search_reason
from grove.runtime._guard_context import (
    SandboxPolicyContext,
    check_token_against_hidden_and_siblings,
    check_write_operand,
    path_is_within,
)
from grove.runtime._guard_policy import GIT_MUTATING_SUBCOMMANDS

# The executables whose body is another shell command line: they recurse into the segment inspection.
_NESTED_SHELL_NAMES = ("bash", "sh", "zsh", "dash", "ksh")


def check_bash_tool(ctx: SandboxPolicyContext, tool_input: Mapping[str, Any]) -> tuple[bool, str]:
    """Check the command a bash-like tool was asked to run against the sandbox context."""
    raw_cmd = tool_input.get("command")
    if raw_cmd is None:
        raw_cmd = tool_input.get("cmd")
    if raw_cmd is None and isinstance(tool_input.get("argv"), Sequence):
        argv_seq = tool_input["argv"]
        if not isinstance(argv_seq, (str, bytes)):
            raw_cmd = " ".join(shlex.quote(str(x)) for x in argv_seq)

    if not isinstance(raw_cmd, str) or not raw_cmd.strip():
        return False, "Bash tool invocation missing command string"

    start_cwd = ctx.default_cwd_for_tool(tool_input, prefer_worktree=False)
    return _inspect_shell_command(ctx, raw_cmd, start_cwd=start_cwd, depth=0)


def _inspect_shell_command(
    ctx: SandboxPolicyContext,
    command: str,
    *,
    start_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    if depth > 6:
        return False, "Excessive nested subshell depth in Bash command"

    # Inspect nested $(...) and `...` command substitutions first
    for sub_match in SUBSHELL_EXPR_RE.finditer(command):
        inner = sub_match.group("body") or sub_match.group("backtick") or ""
        if inner.strip():
            ok, reason = _inspect_shell_command(ctx, inner, start_cwd=start_cwd, depth=depth + 1)
            if not ok:
                return False, reason

    tokens = tokenize_shell_preserving_operators(command)
    segments = split_shell_segments(tokens)
    current_cwd = start_cwd

    for seg in segments:
        ok, reason, current_cwd = _inspect_shell_segment(
            ctx,
            seg,
            current_cwd=current_cwd,
            depth=depth,
        )
        if not ok:
            return False, reason

    return True, ""


def _check_redirections(
    ctx: SandboxPolicyContext,
    seg: list[str],
    *,
    current_cwd: Path,
) -> tuple[bool, str, list[str]]:
    """Check every I/O redirection of a segment and return the command tokens left of them."""
    cmd_tokens: list[str] = []
    idx = 0
    while idx < len(seg):
        tok = seg[idx]
        if tok in OUTPUT_REDIRECT_OPS:
            if idx + 1 >= len(seg):
                return False, f"Malformed shell redirection operator {tok!r}", cmd_tokens
            target = seg[idx + 1]
            ok, reason = check_write_operand(ctx, target, current_cwd=current_cwd)
            if not ok:
                return False, f"Bash redirection denied: {reason}", cmd_tokens
            idx += 2
            continue
        if tok in INPUT_REDIRECT_OPS:
            if idx + 1 >= len(seg):
                return False, f"Malformed shell input redirection {tok!r}", cmd_tokens
            target = seg[idx + 1]
            ok, reason = check_token_against_hidden_and_siblings(ctx, target, current_cwd=current_cwd)
            if not ok:
                return False, f"Bash input redirection denied: {reason}", cmd_tokens
            idx += 2
            continue

        attached = ATTACHED_REDIRECT_RE.match(tok)
        if attached:
            op = attached.group("op")
            target = attached.group("target")
            if op in INPUT_REDIRECT_OPS:
                ok, reason = check_token_against_hidden_and_siblings(ctx, target, current_cwd=current_cwd)
            else:
                ok, reason = check_write_operand(ctx, target, current_cwd=current_cwd)
            if not ok:
                return False, f"Bash redirection denied: {reason}", cmd_tokens
            idx += 1
            continue

        cmd_tokens.append(tok)
        idx += 1

    return True, "", cmd_tokens


def _check_command_head(
    ctx: SandboxPolicyContext,
    cmd_tokens: list[str],
    *,
    current_cwd: Path,
) -> tuple[bool, str, list[str]]:
    """Check leading ``VAR=VALUE`` assignments and wrapper commands, and return the argv left to run.

    A segment made of assignments alone returns an empty argv: nothing is executed.
    """
    pos = 0
    while pos < len(cmd_tokens):
        head = cmd_tokens[pos]
        if "=" in head and not head.startswith(("-", "/", ".")) and head.split("=", 1)[0].isidentifier():
            rhs = head.split("=", 1)[1]
            ok, reason = check_token_against_hidden_and_siblings(ctx, rhs, current_cwd=current_cwd)
            if not ok:
                return False, reason, []
            pos += 1
            continue
        if Path(head).name.lower() in ("env", "nohup", "time", "nice", "command", "stdbuf"):
            pos += 1
            while pos < len(cmd_tokens) and cmd_tokens[pos].startswith("-"):
                pos += 1
            continue
        break

    if pos >= len(cmd_tokens):
        return True, "", []
    return True, "", cmd_tokens[pos:]


def _check_cd(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
) -> tuple[bool, str, Path]:
    """Resolve a ``cd`` argument so the directories of the segments after it are checked there."""
    target_dir = current_cwd
    non_flags = [a for a in argv[1:] if not a.startswith("-")]
    if non_flags:
        cand_dir = Path(non_flags[0]).expanduser()
        if not cand_dir.is_absolute():
            cand_dir = current_cwd / cand_dir
        target_dir = cand_dir.resolve(strict=False)
        ok, reason = ctx.check_read_target(str(target_dir), base_cwd=current_cwd)
        if not ok:
            return False, reason, current_cwd
    return True, "", target_dir


def _check_all_tokens(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
) -> tuple[bool, str]:
    """Check every argument token (the executable path included) against hidden paths and sibling runs."""
    for tok in argv:
        ok, reason = check_token_against_hidden_and_siblings(ctx, tok, current_cwd=current_cwd)
        if not ok:
            return False, reason
    return True, ""


def _check_nested_shell(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    """Re-inspect the bodies of `bash -c` / `sh -c` style nested invocations."""
    for i, arg in enumerate(argv[1:], start=1):
        if arg == "-c" and i + 1 < len(argv):
            ok, reason = _inspect_shell_command(
                ctx,
                argv[i + 1],
                start_cwd=current_cwd,
                depth=depth + 1,
            )
            if not ok:
                return False, reason
    return True, ""


def _check_command_tail(
    ctx: SandboxPolicyContext,
    exe_name: str,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str, Path]:
    """Check the command a segment runs once its redirections, assignments and tokens passed.

    ``cd`` reports the directory the following segments run in; recursive searches and ``find``
    neither run nor stop here, so their scope is the last thing checked.
    """
    if exe_name == "cd":
        return _check_cd(ctx, argv, current_cwd=current_cwd)
    if exe_name == "git":
        return _inspect_git_command(ctx, argv[1:], current_cwd=current_cwd)
    if exe_name in _NESTED_SHELL_NAMES:
        ok, reason = _check_nested_shell(ctx, argv, current_cwd=current_cwd, depth=depth)
        return ok, reason, current_cwd
    family_check = family_check_for(exe_name)
    if family_check is not None:
        ok, reason = family_check(ctx, argv, current_cwd=current_cwd, depth=depth)
        return ok, reason, current_cwd
    reason = recursive_search_reason(
        ctx, exe_name, argv, current_cwd=current_cwd
    ) or find_reason(ctx, argv, current_cwd=current_cwd)
    return not reason, reason or "", current_cwd


def _inspect_shell_segment(
    ctx: SandboxPolicyContext,
    seg: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str, Path]:
    """Check one ``;``/``&&``-chained segment in order, and report the directory the next one runs in."""
    ok, reason, cmd_tokens = _check_redirections(ctx, seg, current_cwd=current_cwd)
    if not ok:
        return False, reason, current_cwd

    ok, reason, argv = _check_command_head(ctx, cmd_tokens, current_cwd=current_cwd)
    if not ok:
        return False, reason, current_cwd
    if not argv:
        return True, "", current_cwd

    exe_name = Path(argv[0]).name.lower()

    ok, reason = _check_all_tokens(ctx, argv, current_cwd=current_cwd)
    if not ok:
        return False, reason, current_cwd

    return _check_command_tail(ctx, exe_name, argv, current_cwd=current_cwd, depth=depth)


def _inspect_git_command(
    ctx: SandboxPolicyContext,
    git_args: Sequence[str],
    *,
    current_cwd: Path,
) -> tuple[bool, str, Path]:
    """Check a `git` invocation: only mutating subcommands inside an allowed worktree are decidable here."""
    repo_cwd, subcmd, sub_args = _resolve_git_repo(git_args, current_cwd=current_cwd)
    if subcmd is None or not _git_is_mutating(subcmd, sub_args):
        return True, "", current_cwd

    # Mutating git command MUST run inside an allowed writable worktree, NEVER directly on host project_dir
    if not any(path_is_within(repo_cwd, w) for w in ctx.allowed_write_real):
        return False, f"Git {subcmd} denied outside allowed writable worktree ({repo_cwd})", current_cwd

    if subcmd in ("reset", "clean", "worktree", "stash", "merge", "rebase", "cherry-pick"):
        ok, reason = _check_git_tree_wide(ctx, subcmd, sub_args, repo_cwd=repo_cwd)
        return ok, reason, current_cwd

    if subcmd in ("checkout", "restore", "rm", "mv", "revert", "apply", "am"):
        ok, reason = _check_git_pathspecs(ctx, subcmd, sub_args, repo_cwd=repo_cwd)
        return ok, reason, current_cwd

    return True, "", current_cwd


def _resolve_git_repo(
    git_args: Sequence[str],
    *,
    current_cwd: Path,
) -> tuple[Path, str | None, list[str]]:
    """Skip the global git options and return the repository directory, subcommand and its arguments."""
    repo_cwd = current_cwd
    subcmd: str | None = None
    sub_args: list[str] = []

    idx = 0
    while idx < len(git_args):
        tok = git_args[idx]
        if subcmd is None:
            if tok == "-C" and idx + 1 < len(git_args):
                cand = Path(git_args[idx + 1]).expanduser()
                repo_cwd = (cand if cand.is_absolute() else (current_cwd / cand)).resolve(strict=False)
                idx += 2
                continue
            if tok in ("-c", "--git-dir", "--work-tree", "--namespace") and idx + 1 < len(git_args):
                if tok == "--work-tree":
                    cand = Path(git_args[idx + 1]).expanduser()
                    repo_cwd = (cand if cand.is_absolute() else (current_cwd / cand)).resolve(strict=False)
                idx += 2
                continue
            if tok.startswith("--work-tree="):
                cand = Path(tok.split("=", 1)[1]).expanduser()
                repo_cwd = (cand if cand.is_absolute() else (current_cwd / cand)).resolve(strict=False)
                idx += 1
                continue
            if tok.startswith("-"):
                idx += 1
                continue
            subcmd = tok.lower()
            sub_args = list(git_args[idx + 1 :])
            break
        idx += 1

    return repo_cwd, subcmd, sub_args


def _git_is_mutating(subcmd: str, sub_args: Sequence[str]) -> bool:
    """Whether a git subcommand rewrites worktree or ref state (a force-delete branch counts too)."""
    return subcmd in GIT_MUTATING_SUBCOMMANDS or (
        subcmd == "branch" and any(a in ("-d", "-D", "-f", "--force", "-m", "-M") for a in sub_args)
    )


def _check_git_tree_wide(
    ctx: SandboxPolicyContext,
    subcmd: str,
    sub_args: Sequence[str],
    *,
    repo_cwd: Path,
) -> tuple[bool, str]:
    """Check a tree-wide git operation: either explicit safe pathspecs, or nothing.

    Blanket reset / clean / stash / worktree operations can overwrite protected paths or mounts.
    """
    if "--" not in sub_args:
        return False, f"Blanket 'git {subcmd}' is denied inside guarded worktree"
    pathspecs = sub_args[sub_args.index("--") + 1 :]
    for ps in pathspecs:
        ok_w, reason_w = check_write_operand(ctx, ps, current_cwd=repo_cwd)
        if not ok_w:
            return False, f"Git {subcmd} denied on protected/mounted path: {reason_w}"
    return True, ""


def _check_git_pathspecs(
    ctx: SandboxPolicyContext,
    subcmd: str,
    sub_args: Sequence[str],
    *,
    repo_cwd: Path,
) -> tuple[bool, str]:
    """Check the pathspecs (or operands) a path-limiting git operation would rewrite."""
    if "--" in sub_args:
        pathspecs = sub_args[sub_args.index("--") + 1 :]
        if not pathspecs:
            return False, f"Blanket 'git {subcmd} --' without explicit non-protected pathspec is denied"
        for ps in pathspecs:
            ok_w, reason_w = check_write_operand(ctx, ps, current_cwd=repo_cwd)
            if not ok_w:
                return False, f"Git {subcmd} denied: {reason_w}"
        return True, ""

    non_flags = [a for a in sub_args if not a.startswith("-")]
    if subcmd in ("checkout", "restore") and not non_flags:
        return False, f"Blanket 'git {subcmd}' is denied"
    for operand in non_flags:
        # In `git checkout <ref>`, switching branches without `-- <safe_file>` rewrites entire worktree
        if subcmd == "checkout":
            return False, "Branch-switching 'git checkout' without '-- <allowed_path>' is denied"
        ok_w, reason_w = check_write_operand(ctx, operand, current_cwd=repo_cwd)
        if not ok_w:
            return False, f"Git {subcmd} denied: {reason_w}"
    return True, ""


__all__ = ["check_bash_tool"]
