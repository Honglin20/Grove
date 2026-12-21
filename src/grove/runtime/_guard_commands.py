"""What each command family a shell segment may run is allowed to touch.

One checker per family — inline interpreters, in-place editors, `dd`, the file mutators, recursive
searches and `find` — decides the verdict for the executables it owns, and the table at the end maps
every executable name to its checker. The nested shell family recurses into the segment inspection
itself, so it lives beside it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from grove.runtime._guard_code import QUOTED_LITERAL_RE, analyze_python_inline_code
from grove.runtime._guard_context import (
    SandboxPolicyContext,
    any_variant_within,
    check_token_against_hidden_and_siblings,
    check_write_operand,
    path_is_within,
)
from grove.runtime._guard_policy import (
    ALL_OPERAND_MUTATORS,
    DEST_LAST_MUTATORS,
    PYTHON_EXECUTABLES,
)


def _check_inline_python(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    """Check the string literals and write targets of a `python -c` body against the sandbox."""
    for i, arg in enumerate(argv[1:], start=1):
        if arg == "-c" and i + 1 < len(argv):
            py_code = argv[i + 1]
            literals, write_targets, has_write_intent = analyze_python_inline_code(py_code)
            for wt_lit in write_targets:
                ok_wt, reason_wt = ctx.check_write_target(wt_lit, base_cwd=current_cwd)
                if not ok_wt:
                    return False, f"Inline Python write denied: {reason_wt}"
            for lit in literals:
                ok, reason = _check_python_literal(ctx, lit, current_cwd=current_cwd, has_write_intent=has_write_intent)
                if not ok:
                    return False, reason
    return True, ""


def _check_python_literal(
    ctx: SandboxPolicyContext,
    lit: str,
    *,
    current_cwd: Path,
    has_write_intent: bool,
) -> tuple[bool, str]:
    """Check one string literal of inline Python for hidden/sibling access, and for write intent.

    Every literal is checked (including AST-folded ``'eval'`` + ``'uator.py'`` halves); with write intent,
    a literal that names a protected, mounted or project path outside the writable roots must pass the
    full write check as well.
    """
    ok_r, reason_r = check_token_against_hidden_and_siblings(ctx, lit, current_cwd=current_cwd)
    if not ok_r:
        return False, f"Inline Python access to hidden path denied: {reason_r}"
    if has_write_intent and ("/" in lit or "." in lit or lit in ctx.protected_rel or lit in ctx.mount_rel):
        lex_l, real_l = ctx.resolve_candidate_variants(lit, base_cwd=current_cwd)
        if (
            any_variant_within((lex_l, real_l), ctx.protected_roots) is not None
            or any_variant_within((lex_l, real_l), ctx.mount_roots) is not None
            or (
                any_variant_within((lex_l, real_l), ctx.project_roots) is not None
                and not any(path_is_within(real_l, w) for w in ctx.allowed_write_real)
            )
        ):
            ok_w, reason_w = ctx.check_write_target(lit, base_cwd=current_cwd)
            if not ok_w:
                return False, f"Inline Python write denied: {reason_w}"
    return True, ""


def _check_script_interpreters(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    """Check `perl -e/-i`, `ruby -e` and `node -e` script bodies and in-place operands."""
    has_inplace = any(a.startswith(("-i", "-pi")) for a in argv[1:])
    for i, arg in enumerate(argv[1:], start=1):
        if arg in ("-e", "-E") and i + 1 < len(argv):
            script_body = argv[i + 1]
            for m in QUOTED_LITERAL_RE.finditer(script_body):
                lit = m.group(1) if m.group(1) is not None else m.group(2)
                if lit:
                    ok_r, reason_r = check_token_against_hidden_and_siblings(ctx, lit, current_cwd=current_cwd)
                    if not ok_r:
                        return False, reason_r
    if has_inplace:
        skip_next = False
        for arg in argv[1:]:
            if skip_next:
                skip_next = False
                continue
            if arg in ("-e", "-E"):
                skip_next = True
                continue
            if not arg.startswith("-"):
                ok_w, reason_w = check_write_operand(ctx, arg, current_cwd=current_cwd)
                if not ok_w:
                    return False, reason_w
    return True, ""


def _check_sed_in_place(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    """Check the file operands of a `sed -i` / `--in-place` invocation as write targets."""
    is_inplace = any(
        a == "--in-place"
        or a.startswith("--in-place=")
        or (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
        for a in argv[1:]
    )
    if not is_inplace:
        return True, ""

    operands: list[str] = []
    skip_next = False
    expr_seen = False
    has_explicit_e_or_f = any(a in ("-e", "-f") or a.startswith(("--expression=", "--file=")) for a in argv[1:])
    for arg in argv[1:]:
        if skip_next:
            skip_next = False
            continue
        if arg in ("-e", "-f"):
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        if not has_explicit_e_or_f and not expr_seen:
            expr_seen = True
            continue
        operands.append(arg)
    for op in operands:
        ok_w, reason_w = check_write_operand(ctx, op, current_cwd=current_cwd)
        if not ok_w:
            return False, f"sed in-place write denied: {reason_w}"
    return True, ""


def _check_dd(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    """Check the `of=` output and `if=` input files of a `dd` invocation."""
    for arg in argv[1:]:
        if arg.startswith("of="):
            ok_w, reason_w = check_write_operand(ctx, arg[3:], current_cwd=current_cwd)
            if not ok_w:
                return False, f"dd output write denied: {reason_w}"
        elif arg.startswith("if="):
            ok_r, reason_r = check_token_against_hidden_and_siblings(ctx, arg[3:], current_cwd=current_cwd)
            if not ok_r:
                return False, reason_r
    return True, ""


def _check_operand_mutators(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    """Check every path operand of a mutator that writes all of them (`rm`, `mv`, `chmod`, `tee`, ...)."""
    exe_name = Path(argv[0]).name.lower()
    operands = _extract_positional_operands(exe_name, argv[1:])
    if not operands and exe_name != "tee":
        return False, f"{exe_name} missing target path operand"
    for op in operands:
        ok_w, reason_w = check_write_operand(ctx, op, current_cwd=current_cwd)
        if not ok_w:
            return False, f"Bash {exe_name} denied: {reason_w}"
    return True, ""


def _check_dest_last_mutators(
    ctx: SandboxPolicyContext,
    argv: list[str],
    *,
    current_cwd: Path,
    depth: int,
) -> tuple[bool, str]:
    """Check the destination of a source -> destination mutator (`cp`, `install`, `rsync`, `scp`, `ln`)."""
    exe_name = Path(argv[0]).name.lower()
    target_dir_opt: str | None = None
    operands = []
    skip_next = False
    after_double_dash = False
    for i, arg in enumerate(argv[1:], start=1):
        if skip_next:
            skip_next = False
            continue
        if not after_double_dash and arg == "--":
            after_double_dash = True
            continue
        if not after_double_dash and arg in ("-t", "--target-directory") and i + 1 < len(argv):
            target_dir_opt = argv[i + 1]
            skip_next = True
            continue
        if not after_double_dash and arg.startswith("--target-directory="):
            target_dir_opt = arg.split("=", 1)[1]
            continue
        if not after_double_dash and arg.startswith("-"):
            continue
        operands.append(arg)

    if target_dir_opt is not None:
        dest = target_dir_opt
    elif len(operands) >= 2:
        dest = operands[-1]
    elif exe_name == "ln" and len(operands) == 1:
        dest = operands[0]
    else:
        dest = None
    if dest is None:
        return False, f"{exe_name} missing destination path"
    ok_w, reason_w = check_write_operand(ctx, dest, current_cwd=current_cwd)
    if not ok_w:
        return False, f"Bash {exe_name} destination denied: {reason_w}"
    return True, ""


def _extract_positional_operands(exe_name: str, args: Sequence[str]) -> list[str]:
    """The path operands of a command, with the flags and the values some of them take taken off.

    For ``chmod``/``chown``/``chgrp`` the first non-flag token is the mode or owner specification,
    not a path, so it is dropped.
    """
    operands: list[str] = []
    after_double_dash = False
    skip_next = False
    flags_with_value = {"-m", "--mode", "--reference"} if exe_name in ("chmod", "mkdir", "touch") else set()
    for _idx, arg in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if not after_double_dash and arg == "--":
            after_double_dash = True
            continue
        if not after_double_dash and arg in flags_with_value:
            skip_next = True
            continue
        if not after_double_dash and arg.startswith("-"):
            continue
        operands.append(arg)
    if exe_name in ("chmod", "chown", "chgrp") and len(operands) >= 2:
        return operands[1:]
    return operands


def recursive_search_reason(
    ctx: SandboxPolicyContext,
    exe_name: str,
    argv: list[str],
    *,
    current_cwd: Path,
) -> str:
    """The reason a recursive search (`rg`, `ag`, `ack`, `grep -r`) is denied, or ``""`` when it may run."""
    is_recursive_grep = exe_name in ("rg", "ripgrep", "ag", "ack") or (
        exe_name in ("grep", "egrep", "fgrep")
        and any(
            a in ("--recursive", "--dereference-recursive")
            or (a.startswith("-") and not a.startswith("--") and ("r" in a[1:] or "R" in a[1:]))
            for a in argv[1:]
        )
    )
    if not is_recursive_grep or not ctx.hidden_roots:
        return ""

    pos_args: list[str] = []
    has_explicit_pat = False
    skip_next = False
    after_dd = False
    val_flags = {"-e", "-f", "-g", "--glob", "-t", "--type", "-A", "-B", "-C", "-m", "--max-count"}
    for arg in argv[1:]:
        if skip_next:
            skip_next = False
            continue
        if not after_dd and arg == "--":
            after_dd = True
            continue
        if not after_dd and arg in val_flags:
            if arg in ("-e", "-f"):
                has_explicit_pat = True
            skip_next = True
            continue
        if not after_dd and arg.startswith(("--regexp=", "--file=")):
            has_explicit_pat = True
            continue
        if not after_dd and arg.startswith("-"):
            continue
        pos_args.append(arg)
    search_targets = pos_args if has_explicit_pat else pos_args[1:]
    resolved_targets = (
        [ctx.resolve_candidate_variants(t, base_cwd=current_cwd)[1] for t in search_targets]
        if search_targets
        else [current_cwd]
    )
    for rt in resolved_targets:
        for hidden_p in ctx.hidden_roots:
            if path_is_within(hidden_p, rt):
                return (
                    f"Recursive {exe_name} scope {rt} encompasses hidden path "
                    f"{hidden_p.name!r}; narrow target path"
                )
    return ""


def find_reason(ctx: SandboxPolicyContext, argv: list[str], *, current_cwd: Path) -> str:
    """The reason a `find` invocation is denied, or ``""`` when it may run."""
    find_roots: list[str] = []
    for arg in argv[1:]:
        if arg.startswith("-") or arg in ("(", "!"):
            break
        find_roots.append(arg)
    if not find_roots:
        find_roots = ["."]
    has_delete = "-delete" in argv[1:]
    has_exec = any(a in ("-exec", "-execdir", "-ok", "-okdir") for a in argv[1:])
    for fr in find_roots:
        if has_delete:
            ok_w, reason_w = check_write_operand(ctx, fr, current_cwd=current_cwd)
            if not ok_w:
                return f"find -delete denied: {reason_w}"
        if has_exec and ctx.hidden_roots:
            _, real_fr = ctx.resolve_candidate_variants(fr, base_cwd=current_cwd)
            for hidden_p in ctx.hidden_roots:
                if path_is_within(hidden_p, real_fr):
                    return f"find -exec scope {real_fr} encompasses hidden path {hidden_p.name!r}"
    return ""


# The one-command-family checkers a segment's executable can belong to. Every checker takes the whole
# segment argv and the depth of nesting it runs at; the ones that need no depth ignore it.
_FAMILY_CHECKS: dict[str, Callable[[SandboxPolicyContext, list[str], Path, int], tuple[bool, str]]] = {
    name: check
    for names, check in (
        (PYTHON_EXECUTABLES, _check_inline_python),
        (("perl", "ruby", "node"), _check_script_interpreters),
        (("sed", "gsed"), _check_sed_in_place),
        (("dd",), _check_dd),
        (ALL_OPERAND_MUTATORS, _check_operand_mutators),
        (DEST_LAST_MUTATORS, _check_dest_last_mutators),
    )
    for name in names
}


def family_check_for(exe_name: str) -> Callable[[SandboxPolicyContext, list[str], Path, int], tuple[bool, str]] | None:
    """The checker that owns ``exe_name``, or ``None`` when no command family does."""
    return _FAMILY_CHECKS.get(exe_name)
