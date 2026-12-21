"""The canonical boundary of one tool-call evaluation: the project, writable, protected, hidden and
mounted roots resolved to their lexical and real path variants, and the checks a candidate path runs
against them."""


from __future__ import annotations

import fnmatch
import os
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any


def both_lexical_and_real(path: Path) -> tuple[Path, Path]:
    """The path as written and as the filesystem resolves it: a link escapes only one of the two."""
    lexical = Path(os.path.abspath(str(path)))
    real = path.resolve(strict=False)
    return lexical, real


def path_is_within(candidate: Path, root: Path) -> bool:
    """Whether ``candidate`` is ``root`` itself or lives below it."""
    return candidate == root or candidate.is_relative_to(root)


def any_variant_within(candidates: Sequence[Path], roots: Sequence[Path]) -> Path | None:
    """The first root any of the candidate variants of a path falls inside, or ``None``."""
    for cand in candidates:
        for root in roots:
            if path_is_within(cand, root):
                return root
    return None


class SandboxPolicyContext:
    """Precomputed canonical boundary sets for a single ``check_tool_access`` evaluation."""

    def __init__(
        self,
        *,
        allowed_write_dirs: Sequence[Path],
        project_dir: Path,
        protected_paths: Sequence[str],
        hidden_paths: Sequence[str],
        mounts: Sequence[str],
    ) -> None:
        self.project_lex, self.project_real = both_lexical_and_real(Path(project_dir))
        self.project_roots: tuple[Path, ...] = (
            (self.project_real,) if self.project_lex == self.project_real else (self.project_lex, self.project_real)
        )

        write_lex: list[Path] = []
        write_real: list[Path] = []
        for raw_dir in allowed_write_dirs:
            lx, rl = both_lexical_and_real(Path(raw_dir))
            if lx not in write_lex:
                write_lex.append(lx)
            if rl not in write_real:
                write_real.append(rl)
        self.allowed_write_lex = tuple(write_lex)
        self.allowed_write_real = tuple(write_real)

        # Identify worktree roots among allowed_write_dirs (any allowed dir NOT under .grove/runs/)
        runs_roots = tuple(r / ".grove" / "runs" for r in self.project_roots)
        wt_roots: list[Path] = []
        for d in (*self.allowed_write_lex, *self.allowed_write_real):
            if not any(path_is_within(d, rr) for rr in runs_roots) and d not in wt_roots:
                wt_roots.append(d)
        self.worktree_roots = tuple(wt_roots)

        # Anchor roots where repo-relative protected_paths, hidden_paths, and mounts exist
        anchor_roots: list[Path] = list(self.project_roots)
        for wt in self.worktree_roots:
            if wt not in anchor_roots:
                anchor_roots.append(wt)
        self.anchor_roots = tuple(anchor_roots)

        # Identify active run_id directories under .grove/runs/<run_id> and .grove/wt/<run_id>
        self.runs_bases = runs_roots
        self.wt_bases = tuple(r / ".grove" / "wt" for r in self.project_roots)
        active_run_Ids: set[str] = set()
        for d in (*self.allowed_write_lex, *self.allowed_write_real):
            for base in (*self.runs_bases, *self.wt_bases):
                if d != base and d.is_relative_to(base):
                    rel_parts = d.relative_to(base).parts
                    if rel_parts and not rel_parts[0].startswith("."):
                        active_run_Ids.add(rel_parts[0])
        self.active_run_ids = frozenset(active_run_Ids)

        self.protected_rel = tuple(self._clean_specs(protected_paths))
        self.hidden_rel = tuple(self._clean_specs(hidden_paths))
        self.mount_rel = tuple(self._clean_specs(mounts))

        self.protected_roots = self._expand_against_anchors(self.protected_rel)
        self.hidden_roots = self._expand_against_anchors(self.hidden_rel)
        self.mount_roots = self._expand_against_anchors(self.mount_rel)

    @staticmethod
    def _clean_specs(items: Sequence[str]) -> list[str]:
        out: list[str] = []
        for raw in items:
            if not isinstance(raw, str) or not raw.strip():
                continue
            norm = raw.strip().replace("\\", "/")
            while norm.startswith("./"):
                norm = norm[2:]
            norm = norm.rstrip("/")
            if norm and norm not in out:
                out.append(norm)
        return out

    def _expand_against_anchors(self, rel_specs: Sequence[str]) -> tuple[Path, ...]:
        expanded: list[Path] = []
        for rel in rel_specs:
            sub = Path(*rel.split("/"))
            for anchor in self.anchor_roots:
                lx, rl = both_lexical_and_real(anchor / sub)
                if lx not in expanded:
                    expanded.append(lx)
                if rl not in expanded:
                    expanded.append(rl)
        return tuple(expanded)

    def default_cwd_for_tool(self, tool_input: Mapping[str, Any], *, prefer_worktree: bool = False) -> Path:
        raw_cwd = tool_input.get("cwd")
        if isinstance(raw_cwd, str) and raw_cwd.strip():
            p = Path(raw_cwd.strip())
            if not p.is_absolute():
                p = self.project_real / p
            return p.resolve(strict=False)
        if prefer_worktree and self.worktree_roots:
            return self.worktree_roots[0]
        return self.project_real

    def resolve_candidate_variants(self, raw_path: str, *, base_cwd: Path) -> tuple[Path, Path]:
        p = Path(raw_path)
        if not p.is_absolute():
            p = base_cwd / p
        return both_lexical_and_real(p)

    def check_sibling_run_violation(self, variants: Sequence[Path]) -> str | None:
        for cand in variants:
            for runs_base in self.runs_bases:
                if cand == runs_base:
                    return f"Access to multi-run root directory {runs_base} is denied"
                if cand.is_relative_to(runs_base):
                    rel_parts = cand.relative_to(runs_base).parts
                    if rel_parts and self.active_run_ids and rel_parts[0] not in self.active_run_ids:
                        return f"Access to sibling run directory '.grove/runs/{rel_parts[0]}' is denied"
            for wt_base in self.wt_bases:
                if cand == wt_base:
                    return f"Access to multi-run worktree root {wt_base} is denied"
                if cand.is_relative_to(wt_base):
                    rel_parts = cand.relative_to(wt_base).parts
                    if (
                        rel_parts
                        and not rel_parts[0].startswith(".")
                        and self.active_run_ids
                        and rel_parts[0] not in self.active_run_ids
                    ):
                        return f"Access to sibling worktree run '.grove/wt/{rel_parts[0]}' is denied"
        return None

    def check_read_target(self, raw_path: str, *, base_cwd: Path) -> tuple[bool, str]:
        if not isinstance(raw_path, str) or not raw_path.strip():
            return False, "Empty read target path"
        cleaned = raw_path.strip()

        # Check resolution from base_cwd AND from project_real if relative
        variant_list: list[Path] = list(self.resolve_candidate_variants(cleaned, base_cwd=base_cwd))
        if not Path(cleaned).is_absolute() and base_cwd != self.project_real:
            for extra in self.resolve_candidate_variants(cleaned, base_cwd=self.project_real):
                if extra not in variant_list:
                    variant_list.append(extra)

        sibling_err = self.check_sibling_run_violation(variant_list)
        if sibling_err:
            return False, sibling_err

        hit_hidden = any_variant_within(variant_list, self.hidden_roots)
        if hit_hidden is not None:
            return False, f"Read access denied for hidden path: {raw_path!r}"

        return True, ""

    def check_write_target(self, raw_path: str, *, base_cwd: Path) -> tuple[bool, str]:
        if not isinstance(raw_path, str) or not raw_path.strip():
            return False, "Empty write target path"
        cleaned = raw_path.strip()
        lex, real = self.resolve_candidate_variants(cleaned, base_cwd=base_cwd)
        variants = (lex, real)

        sibling_err = self.check_sibling_run_violation(variants)
        if sibling_err:
            return False, sibling_err

        if any_variant_within(variants, self.hidden_roots) is not None:
            return False, f"Write access denied for hidden path: {raw_path!r}"

        if any_variant_within(variants, self.protected_roots) is not None:
            return False, f"Write access denied for protected path: {raw_path!r}"

        if any_variant_within(variants, self.mount_roots) is not None:
            return False, f"Write access denied for read-only mounted path: {raw_path!r}"

        if not self.allowed_write_real:
            return False, "No writable directories are permitted for this task"

        in_lex = any(path_is_within(lex, root) for root in self.allowed_write_lex)
        in_real = any(path_is_within(real, root) for root in self.allowed_write_real)
        if not (in_lex and in_real):
            return False, f"Write target {raw_path!r} resolves outside allowed writable directories"

        return True, ""

    def pattern_matches_any_hidden(self, base_dir: Path, pattern: str) -> str | None:
        norm_pat = pattern.strip().replace("\\", "/")
        while norm_pat.startswith("./"):
            norm_pat = norm_pat[2:]

        # Check if pattern explicitly traverses via '..' into hidden/sibling paths
        if ".." in norm_pat.split("/"):
            probe_target = norm_pat.split("*", 1)[0].rstrip("/") or norm_pat
            ok, reason = self.check_read_target(probe_target, base_cwd=base_dir)
            if not ok:
                return reason

        # Check every hidden root that lives inside base_dir against the glob pattern
        base_lex, base_real = both_lexical_and_real(base_dir)
        for base_v in (base_lex, base_real):
            for hidden_p in self.hidden_roots:
                if path_is_within(base_v, hidden_p):
                    return f"Search directory {base_dir} resides inside hidden path {hidden_p}"
                if hidden_p.is_relative_to(base_v):
                    rel_hidden = hidden_p.relative_to(base_v).as_posix()
                    candidates_to_test = [rel_hidden, f"{rel_hidden}/probe.txt"]
                    for cand in candidates_to_test:
                        if (
                            fnmatch.fnmatchcase(cand, norm_pat)
                            or PurePosixPath(cand).match(norm_pat)
                            or (norm_pat.startswith("**/") and fnmatch.fnmatchcase(cand, norm_pat[3:]))
                        ):
                            return f"Pattern {pattern!r} matches hidden path {rel_hidden!r}"
        return None


def check_token_against_hidden_and_siblings(
    ctx: SandboxPolicyContext,
    token: str,
    *,
    current_cwd: Path,
) -> tuple[bool, str]:
    """Check one command-line token as a path a tool would read: flags, wildcards and all.

    A wildcard token is expanded against the working directory and the project root, so a
    ``cat eval*.py`` cannot read a hidden path under a name the pattern happens to match.
    """
    cleaned = token.strip()
    if not cleaned or cleaned in ("-", "--", "/dev/null", "&1", "&2"):
        return True, ""
    if cleaned.startswith("-") and "=" in cleaned:
        _, rhs = cleaned.split("=", 1)
        return check_token_against_hidden_and_siblings(ctx, rhs, current_cwd=current_cwd)
    if cleaned.startswith("-"):
        return True, ""

    # Expand shell wildcards on disk to prevent `cat eval*.py` bypasses
    if any(ch in cleaned for ch in ("*", "?", "[")):
        hit = ctx.pattern_matches_any_hidden(current_cwd, cleaned)
        if hit is not None:
            return False, f"Bash wildcard {cleaned!r} matches hidden path: {hit}"
        for base_dir in (current_cwd, ctx.project_real):
            try:
                matched_paths = list(base_dir.glob(cleaned)) if not Path(cleaned).is_absolute() else []
            except Exception:
                matched_paths = []
            for mp in matched_paths:
                ok, reason = ctx.check_read_target(str(mp), base_cwd=current_cwd)
                if not ok:
                    return False, reason
        return True, ""

    return ctx.check_read_target(cleaned, base_cwd=current_cwd)


def check_write_operand(
    ctx: SandboxPolicyContext,
    operand: str,
    *,
    current_cwd: Path,
) -> tuple[bool, str]:
    """Check one command-line operand as a path a tool would write, expanding wildcards on disk."""
    cleaned = operand.strip()
    if not cleaned or cleaned in ("/dev/null", "&1", "&2", "-"):
        return True, ""
    if any(ch in cleaned for ch in ("*", "?", "[")):
        prefix = cleaned.split("*", 1)[0].split("?", 1)[0].split("[", 1)[0].rstrip("/")
        probe = prefix if prefix else "."
        ok, reason = ctx.check_write_target(probe, base_cwd=current_cwd)
        if not ok:
            return False, reason
        try:
            matches = list(current_cwd.glob(cleaned)) if not Path(cleaned).is_absolute() else []
        except Exception:
            matches = []
        for mp in matches:
            ok_m, reason_m = ctx.check_write_target(str(mp), base_cwd=current_cwd)
            if not ok_m:
                return False, reason_m
        return True, ""

    return ctx.check_write_target(cleaned, base_cwd=current_cwd)


__all__ = [
    "SandboxPolicyContext",
    "any_variant_within",
    "both_lexical_and_real",
    "check_token_against_hidden_and_siblings",
    "check_write_operand",
    "path_is_within",
]
