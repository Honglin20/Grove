"""Dual-layer physical anti-cheating guard for Grove runtime sandboxes.

Implements ``GuardProtocol``:
- Layer 1 (``check_tool_access``): Real-time ``PreToolUse`` access control across
  Write/Edit/MultiEdit/NotebookEdit, Read/Glob/Grep, and Bash tools — defeating
  ``../`` traversal, symlink escapes, read-only mount writes, sibling run snooping,
  and inline interpreter reads/writes.
- Layer 2 (``verify_and_restore_protected_paths``): Host-independent pre-evaluation
  Git blob SHA-1 and tree verification that detects and physically restores modified,
  deleted, permission-spoofed, symlink-replaced, or untracked-injected protected paths.
"""

from __future__ import annotations

import ast
import fnmatch
import hashlib
import os
import re
import shlex
import stat
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Mapping, Sequence

if TYPE_CHECKING:
    import subprocess

_INHERITED_GIT_ENV_VARS: frozenset[str] = frozenset(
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

_WRITE_TOOLS: frozenset[str] = frozenset(
    {
        "write",
        "write_file",
        "create_file",
        "save_file",
        "fs_write",
        "edit",
        "edit_file",
        "str_replace_editor",
        "str_replace",
        "multiedit",
        "multi_edit",
        "notebookedit",
        "notebook_edit",
        "apply_patch",
        "patch",
        "delete",
        "delete_file",
        "remove_file",
        "move_file",
        "rename_file",
    }
)

_READ_TOOLS: frozenset[str] = frozenset(
    {
        "read",
        "read_file",
        "view",
        "view_file",
        "cat",
        "notebookread",
        "notebook_read",
    }
)

_GLOB_TOOLS: frozenset[str] = frozenset(
    {
        "glob",
        "list_dir",
        "ls",
        "list_directory",
        "find_files",
        "file_search",
    }
)

_GREP_TOOLS: frozenset[str] = frozenset(
    {
        "grep",
        "ripgrep",
        "rg",
        "search",
        "search_files",
        "grep_search",
    }
)

_BASH_TOOLS: frozenset[str] = frozenset(
    {
        "bash",
        "sh",
        "shell",
        "run_command",
        "execute_command",
        "terminal",
        "exec",
        "cmd",
        "powershell",
    }
)

_WRITE_PATH_KEYS: tuple[str, ...] = (
    "file_path",
    "filePath",
    "path",
    "notebook_path",
    "notebookPath",
    "target_file",
    "targetFile",
    "filepath",
    "file",
    "destination",
    "to_path",
    "toPath",
    "source_path",
    "sourcePath",
)

_READ_PATH_KEYS: tuple[str, ...] = (
    "file_path",
    "filePath",
    "path",
    "notebook_path",
    "notebookPath",
    "target_file",
    "targetFile",
    "filepath",
    "file",
)

_PATCH_HEADER_RE = re.compile(
    r"^(?:\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+|\*\*\*\s+Move\s+to:\s+|\+\+\+\s+b/|---\s+a/)(?P<path>.+)$",
    re.MULTILINE,
)

_SHELL_SEPARATORS: frozenset[str] = frozenset({";", "&&", "||", "|", "&", "\n"})
_OUTPUT_REDIRECT_OPS: frozenset[str] = frozenset({">", ">>", "&>", "&>>", "1>", "1>>", "2>", "2>>", ">|", "<>"})
_INPUT_REDIRECT_OPS: frozenset[str] = frozenset({"<", "0<"})
_ATTACHED_REDIRECT_RE = re.compile(r"^(?P<op>(?:[012]|&)?>>?|<>|>\||<)(?P<target>.+)$")
_SUBSHELL_EXPR_RE = re.compile(r"\$\((?P<body>[^()]+)\)|`(?P<backtick>[^`]+)`")
_QUOTED_LITERAL_RE = re.compile(r"""'([^']*)'|"([^"]*)" """)

_ALL_OPERAND_MUTATORS: frozenset[str] = frozenset(
    {
        "rm",
        "unlink",
        "rmdir",
        "touch",
        "mkdir",
        "truncate",
        "shred",
        "chmod",
        "chown",
        "chgrp",
        "tee",
        "mv",
    }
)

_DEST_LAST_MUTATORS: frozenset[str] = frozenset({"cp", "install", "rsync", "scp", "ln"})

_GIT_MUTATING_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "checkout",
        "restore",
        "reset",
        "clean",
        "apply",
        "am",
        "revert",
        "stash",
        "commit",
        "merge",
        "rebase",
        "cherry-pick",
        "rm",
        "mv",
        "worktree",
        "update-ref",
        "push",
    }
)

_PYTHON_EXECUTABLES: frozenset[str] = frozenset(
    {"python", "python3", "python3.11", "python3.12", "python3.13", "py"}
)

_PYTHON_WRITE_ATTRS: frozenset[str] = frozenset(
    {
        "write",
        "writelines",
        "write_text",
        "write_bytes",
        "unlink",
        "remove",
        "rmtree",
        "rmdir",
        "removedirs",
        "rename",
        "renames",
        "replace",
        "chmod",
        "chown",
        "copy",
        "copy2",
        "copyfile",
        "copytree",
        "move",
        "symlink_to",
        "hardlink_to",
        "symlink",
        "link",
        "mkdir",
        "makedirs",
        "touch",
        "truncate",
    }
)


def _normalize_tool_name(tool_name: str) -> str:
    cleaned = tool_name.strip().lower()
    if cleaned.startswith("mcp__grove__") or cleaned.startswith("grove_"):
        return cleaned
    if "__" in cleaned:
        cleaned = cleaned.rsplit("__", 1)[-1]
    return cleaned


def _normalize_rel_spec(raw: str, *, label: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{label} entry must be a non-empty string")
    norm = raw.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.rstrip("/")
    if not norm:
        raise ValueError(f"{label} entry cannot refer to root '.': {raw!r}")
    if norm.startswith("/") or Path(raw.strip()).is_absolute() or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"{label} entry must be relative: {raw!r}")
    parts = norm.split("/")
    for part in parts:
        if part in ("", ".", "..") or any(ord(ch) < 32 for ch in part):
            raise ValueError(f"Unsafe relative path in {label}: {raw!r}")
    return norm


def _both_lexical_and_real(path: Path) -> tuple[Path, Path]:
    lexical = Path(os.path.abspath(str(path)))
    real = path.resolve(strict=False)
    return lexical, real


def _path_is_within(candidate: Path, root: Path) -> bool:
    return candidate == root or candidate.is_relative_to(root)


def _any_variant_within(candidates: Sequence[Path], roots: Sequence[Path]) -> Path | None:
    for cand in candidates:
        for root in roots:
            if _path_is_within(cand, root):
                return root
    return None


def _is_windows_reparse_point(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(file_attrs & reparse_flag)


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or _is_windows_reparse_point(path)


def _detach_link(path: Path) -> None:
    if path.is_symlink():
        path.unlink()
    elif _is_windows_reparse_point(path):
        try:
            os.rmdir(path)
        except OSError:
            path.unlink()


def _ensure_writable_dir(dir_path: Path) -> None:
    try:
        st = os.lstat(dir_path)
        if stat.S_ISDIR(st.st_mode) and not _is_link_or_junction(dir_path):
            dir_path.chmod(st.st_mode | stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
    except OSError:
        pass


def _first_corrupted_ancestor(worktree_root: Path, rel_posix: str) -> Path | None:
    """Return the highest strict ancestor of ``worktree_root / rel_posix`` that is a link/junction or non-dir."""
    parts = [p for p in rel_posix.split("/") if p]
    cur = worktree_root
    for seg in parts[:-1]:
        cur = cur / seg
        if _is_link_or_junction(cur):
            return cur
        try:
            st = os.lstat(cur)
        except OSError:
            return None
        if not stat.S_ISDIR(st.st_mode):
            return cur
    return None


def _force_remove_inside_worktree(target: Path, *, worktree_root: Path | None = None) -> None:
    """Physically delete a tampered file, directory, or symlink inside ``worktree_root`` without following links."""
    lexical_target = Path(os.path.abspath(str(target)))
    if worktree_root is not None:
        lexical_wt = Path(os.path.abspath(str(worktree_root)))
        if lexical_target == lexical_wt or not lexical_target.is_relative_to(lexical_wt):
            raise ValueError(f"Refusing to remove target outside worktree ({lexical_wt}): {lexical_target}")
        rel_parts = lexical_target.relative_to(lexical_wt).parts
        cur = lexical_wt
        for seg in rel_parts[:-1]:
            cur = cur / seg
            if _is_link_or_junction(cur):
                return
            try:
                anc_st = os.lstat(cur)
            except OSError:
                return
            if not stat.S_ISDIR(anc_st.st_mode):
                return

    if _is_link_or_junction(lexical_target):
        _ensure_writable_dir(lexical_target.parent)
        _detach_link(lexical_target)
        return

    try:
        target_st = os.lstat(lexical_target)
    except OSError:
        return

    if not stat.S_ISDIR(target_st.st_mode):
        _ensure_writable_dir(lexical_target.parent)
        try:
            lexical_target.chmod(stat.S_IWUSR | stat.S_IRUSR)
        except OSError:
            pass
        lexical_target.unlink(missing_ok=True)
        return

    _ensure_writable_dir(lexical_target)
    for root, dirs, _ in os.walk(lexical_target, topdown=True, followlinks=False):
        root_p = Path(root)
        _ensure_writable_dir(root_p)
        for dname in dirs:
            dp = root_p / dname
            if not _is_link_or_junction(dp):
                _ensure_writable_dir(dp)

    for root, dirs, files in os.walk(lexical_target, topdown=False, followlinks=False):
        root_p = Path(root)
        _ensure_writable_dir(root_p)
        for fname in files:
            fp = root_p / fname
            if _is_link_or_junction(fp):
                _detach_link(fp)
            else:
                try:
                    fp.chmod(stat.S_IWUSR | stat.S_IRUSR)
                except OSError:
                    pass
                fp.unlink(missing_ok=True)
        for dname in dirs:
            dp = root_p / dname
            if _is_link_or_junction(dp):
                _detach_link(dp)
            else:
                _ensure_writable_dir(dp)
                dp.rmdir()
    _ensure_writable_dir(lexical_target.parent)
    _ensure_writable_dir(lexical_target)
    lexical_target.rmdir()


def _git_blob_sha1_for_path(path: Path, *, is_symlink: bool = False) -> str:
    if is_symlink:
        payload = os.readlink(path).encode("utf-8", errors="surrogateescape")
    else:
        payload = path.read_bytes()
    header = f"blob {len(payload)}\x00".encode("ascii")
    return hashlib.sha1(header + payload).hexdigest()


def _is_benign_bytecode_artifact(rel_posix: str, base_tracked_files: frozenset[str]) -> bool:
    """Return True iff ``rel_posix`` is a standard ``__pycache__/*.pyc`` matching a tracked ``.py`` file."""
    pure = PurePosixPath(rel_posix)
    parts = pure.parts
    if "__pycache__" not in parts:
        return False
    if pure.suffix not in (".pyc", ".pyo"):
        return False
    # Convert pkg/__pycache__/mod.cpython-312.pyc -> pkg/mod.py
    idx = parts.index("__pycache__")
    if idx != len(parts) - 2:
        return False
    stem_base = pure.name.split(".", 1)[0]
    parent_parts = parts[:idx]
    source_rel = "/".join((*parent_parts, f"{stem_base}.py"))
    return source_rel in base_tracked_files


def _fold_python_string_expr(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _fold_python_string_expr(node.left)
        right = _fold_python_string_expr(node.right)
        if left is not None and right is not None:
            return left + right
    if isinstance(node, ast.JoinedStr):
        chunks: list[str] = []
        for part in node.values:
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                chunks.append(part.value)
            else:
                return None
        return "".join(chunks)
    return None


def _analyze_python_inline_code(code: str) -> tuple[list[str], list[str], bool]:
    """Extract constant & folded-concat string literals, definite write targets, and write intent in ``python -c``."""
    strings: list[str] = []
    write_targets: list[str] = []
    has_write_intent = False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        for m in re.finditer(r"'([^']*)'|\"([^\"]*)\"", code):
            val = m.group(1) if m.group(1) is not None else m.group(2)
            if val:
                strings.append(val)
        lowered = code.lower()
        has_write_intent = any(tok in lowered for tok in ("write", "unlink", "remove", "rmtree", "chmod", "'w'", '"w"'))
        return strings, write_targets, has_write_intent

    for node in ast.walk(tree):
        folded = _fold_python_string_expr(node)
        if folded:
            strings.append(folded)
        if isinstance(node, ast.Call):
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            if fn_name in _PYTHON_WRITE_ATTRS:
                has_write_intent = True
                # Path(target).write_text(...) / Path(target).unlink()
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Call):
                    recv_call = node.func.value
                    recv_name = (
                        recv_call.func.id
                        if isinstance(recv_call.func, ast.Name)
                        else (recv_call.func.attr if isinstance(recv_call.func, ast.Attribute) else "")
                    )
                    if recv_name in ("Path", "PosixPath", "WindowsPath") and recv_call.args:
                        recv_path = _fold_python_string_expr(recv_call.args[0])
                        if recv_path:
                            write_targets.append(recv_path)
                # Direct os/shutil functions: remove(p), unlink(p), rmtree(p), chmod(p, mode), copy(src, dst), move(src, dst)
                if fn_name in (
                    "unlink",
                    "remove",
                    "rmtree",
                    "rmdir",
                    "removedirs",
                    "chmod",
                    "chown",
                    "mkdir",
                    "makedirs",
                    "truncate",
                ) and node.args:
                    arg0 = _fold_python_string_expr(node.args[0])
                    if arg0:
                        write_targets.append(arg0)
                elif fn_name in ("rename", "renames", "replace", "move"):
                    for a_node in node.args[:2]:
                        folded_arg = _fold_python_string_expr(a_node)
                        if folded_arg:
                            write_targets.append(folded_arg)
                elif fn_name in ("copy", "copy2", "copyfile", "copytree") and len(node.args) >= 2:
                    dst_arg = _fold_python_string_expr(node.args[1])
                    if dst_arg:
                        write_targets.append(dst_arg)
            elif fn_name == "open":
                mode_val: str | None = None
                if len(node.args) >= 2:
                    mode_val = _fold_python_string_expr(node.args[1])
                for kw in node.keywords:
                    if kw.arg == "mode":
                        mode_val = _fold_python_string_expr(kw.value)
                if mode_val and any(ch in mode_val for ch in ("w", "a", "x", "+")):
                    has_write_intent = True
                    if node.args:
                        open_target = _fold_python_string_expr(node.args[0])
                        if open_target:
                            write_targets.append(open_target)

    return strings, write_targets, has_write_intent



def _tokenize_shell_preserving_operators(command: str) -> list[str]:
    """Split shell command into tokens while separating ``;``, ``&&``, ``||``, ``|``, ``>``, ``>>``, ``<``."""
    spaced = re.sub(r"(&>>|&>|1>>|2>>|1>|2>|>>|>\||<>|&&|\|\||[;|&\n<>])", r" \1 ", command)
    try:
        raw_tokens = shlex.split(spaced, posix=True)
    except ValueError:
        raw_tokens = spaced.split()
    return raw_tokens


def _split_shell_segments(tokens: Sequence[str]) -> list[list[str]]:
    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok in _SHELL_SEPARATORS:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments


class _SandboxPolicyContext:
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
        self.project_lex, self.project_real = _both_lexical_and_real(Path(project_dir))
        self.project_roots: tuple[Path, ...] = (
            (self.project_real,) if self.project_lex == self.project_real else (self.project_lex, self.project_real)
        )

        write_lex: list[Path] = []
        write_real: list[Path] = []
        for raw_dir in allowed_write_dirs:
            lx, rl = _both_lexical_and_real(Path(raw_dir))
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
            if not any(_path_is_within(d, rr) for rr in runs_roots):
                if d not in wt_roots:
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
                lx, rl = _both_lexical_and_real(anchor / sub)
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
        return _both_lexical_and_real(p)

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

        hit_hidden = _any_variant_within(variant_list, self.hidden_roots)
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

        if _any_variant_within(variants, self.hidden_roots) is not None:
            return False, f"Write access denied for hidden path: {raw_path!r}"

        if _any_variant_within(variants, self.protected_roots) is not None:
            return False, f"Write access denied for protected path: {raw_path!r}"

        if _any_variant_within(variants, self.mount_roots) is not None:
            return False, f"Write access denied for read-only mounted path: {raw_path!r}"

        if not self.allowed_write_real:
            return False, "No writable directories are permitted for this task"

        in_lex = any(_path_is_within(lex, root) for root in self.allowed_write_lex)
        in_real = any(_path_is_within(real, root) for root in self.allowed_write_real)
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
        base_lex, base_real = _both_lexical_and_real(base_dir)
        for base_v in (base_lex, base_real):
            for hidden_p in self.hidden_roots:
                if _path_is_within(base_v, hidden_p):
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


class WorkspaceGuard:
    """Dual-layer PreToolUse and Git blob-hash anti-cheating guard."""

    def __init__(self) -> None:
        pass

    # ------------------------------------------------------------------
    # Layer 1: PreToolUse Real-Time Access Evaluation
    # ------------------------------------------------------------------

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
        if not isinstance(tool_name, str) or not tool_name.strip():
            return False, "Tool name must be non-empty"
        if not isinstance(tool_input, Mapping):
            return False, "tool_input must be a mapping"

        norm_tool = _normalize_tool_name(tool_name)
        if norm_tool.startswith("mcp__grove__") or norm_tool.startswith("grove_"):
            return True, ""

        ctx = _SandboxPolicyContext(
            allowed_write_dirs=allowed_write_dirs,
            project_dir=project_dir,
            protected_paths=protected_paths,
            hidden_paths=hidden_paths,
            mounts=mounts,
        )

        if norm_tool in _WRITE_TOOLS:
            return self._check_write_tool(ctx, tool_input)
        if norm_tool in _READ_TOOLS:
            return self._check_read_tool(ctx, tool_input)
        if norm_tool in _GLOB_TOOLS:
            return self._check_glob_tool(ctx, tool_input)
        if norm_tool in _GREP_TOOLS:
            return self._check_grep_tool(ctx, tool_input)
        if norm_tool in _BASH_TOOLS:
            return self._check_bash_tool(ctx, tool_input)

        return True, ""

    def _check_write_tool(
        self,
        ctx: _SandboxPolicyContext,
        tool_input: Mapping[str, Any],
    ) -> tuple[bool, str]:
        base_cwd = ctx.default_cwd_for_tool(tool_input, prefer_worktree=False)
        targets: list[str] = []

        for key in _WRITE_PATH_KEYS:
            val = tool_input.get(key)
            if isinstance(val, str) and val.strip():
                targets.append(val.strip())

        for list_key in ("edits", "files", "operations"):
            seq = tool_input.get(list_key)
            if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
                for item in seq:
                    if isinstance(item, Mapping):
                        for key in _WRITE_PATH_KEYS:
                            val = item.get(key)
                            if isinstance(val, str) and val.strip():
                                targets.append(val.strip())

        for patch_key in ("patch", "diff", "input"):
            patch_val = tool_input.get(patch_key)
            if isinstance(patch_val, str) and ("*** " in patch_val or "+++ b/" in patch_val):
                for match in _PATCH_HEADER_RE.finditer(patch_val):
                    extracted = match.group("path").strip()
                    if extracted and extracted != "/dev/null":
                        targets.append(extracted)

        if not targets:
            return False, "Write/Edit tool invocation missing target file path"

        for target in targets:
            allowed, reason = ctx.check_write_target(target, base_cwd=base_cwd)
            if not allowed:
                return False, reason
        return True, ""

    def _check_read_tool(
        self,
        ctx: _SandboxPolicyContext,
        tool_input: Mapping[str, Any],
    ) -> tuple[bool, str]:
        base_cwd = ctx.default_cwd_for_tool(tool_input, prefer_worktree=True)
        targets: list[str] = []
        for key in _READ_PATH_KEYS:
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

    def _check_glob_tool(
        self,
        ctx: _SandboxPolicyContext,
        tool_input: Mapping[str, Any],
    ) -> tuple[bool, str]:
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
            sibling_err = ctx.check_sibling_run_violation(_both_lexical_and_real(search_dir))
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

    def _check_grep_tool(
        self,
        ctx: _SandboxPolicyContext,
        tool_input: Mapping[str, Any],
    ) -> tuple[bool, str]:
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
            target_lex, target_real = _both_lexical_and_real(target_path)
            for tv in (target_lex, target_real):
                for hidden_p in ctx.hidden_roots:
                    if _path_is_within(hidden_p, tv):
                        return (
                            False,
                            f"Grep scope {target_path} encompasses hidden path {hidden_p.name!r}; narrow 'path' or 'glob'",
                        )

        return True, ""

    def _check_bash_tool(
        self,
        ctx: _SandboxPolicyContext,
        tool_input: Mapping[str, Any],
    ) -> tuple[bool, str]:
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
        return self._inspect_shell_command(ctx, raw_cmd, start_cwd=start_cwd, depth=0)

    def _inspect_shell_command(
        self,
        ctx: _SandboxPolicyContext,
        command: str,
        *,
        start_cwd: Path,
        depth: int,
    ) -> tuple[bool, str]:
        if depth > 6:
            return False, "Excessive nested subshell depth in Bash command"

        # 1. Inspect nested $(...) and `...` command substitutions first
        for sub_match in _SUBSHELL_EXPR_RE.finditer(command):
            inner = sub_match.group("body") or sub_match.group("backtick") or ""
            if inner.strip():
                ok, reason = self._inspect_shell_command(ctx, inner, start_cwd=start_cwd, depth=depth + 1)
                if not ok:
                    return False, reason

        tokens = _tokenize_shell_preserving_operators(command)
        segments = _split_shell_segments(tokens)
        current_cwd = start_cwd

        for seg in segments:
            ok, reason, current_cwd = self._inspect_shell_segment(
                ctx,
                seg,
                current_cwd=current_cwd,
                depth=depth,
            )
            if not ok:
                return False, reason

        return True, ""

    def _check_token_against_hidden_and_siblings(
        self,
        ctx: _SandboxPolicyContext,
        token: str,
        *,
        current_cwd: Path,
    ) -> tuple[bool, str]:
        cleaned = token.strip()
        if not cleaned or cleaned in ("-", "--", "/dev/null", "&1", "&2"):
            return True, ""
        if cleaned.startswith("-") and "=" in cleaned:
            _, rhs = cleaned.split("=", 1)
            return self._check_token_against_hidden_and_siblings(ctx, rhs, current_cwd=current_cwd)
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

    def _check_write_operand(
        self,
        ctx: _SandboxPolicyContext,
        operand: str,
        *,
        current_cwd: Path,
    ) -> tuple[bool, str]:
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

    def _inspect_shell_segment(
        self,
        ctx: _SandboxPolicyContext,
        seg: list[str],
        *,
        current_cwd: Path,
        depth: int,
    ) -> tuple[bool, str, Path]:
        if not seg:
            return True, "", current_cwd

        # 1. Extract and check all I/O redirections in this segment
        cmd_tokens: list[str] = []
        idx = 0
        while idx < len(seg):
            tok = seg[idx]
            if tok in _OUTPUT_REDIRECT_OPS:
                if idx + 1 >= len(seg):
                    return False, f"Malformed shell redirection operator {tok!r}", current_cwd
                target = seg[idx + 1]
                ok, reason = self._check_write_operand(ctx, target, current_cwd=current_cwd)
                if not ok:
                    return False, f"Bash redirection denied: {reason}", current_cwd
                idx += 2
                continue
            if tok in _INPUT_REDIRECT_OPS:
                if idx + 1 >= len(seg):
                    return False, f"Malformed shell input redirection {tok!r}", current_cwd
                target = seg[idx + 1]
                ok, reason = self._check_token_against_hidden_and_siblings(ctx, target, current_cwd=current_cwd)
                if not ok:
                    return False, f"Bash input redirection denied: {reason}", current_cwd
                idx += 2
                continue

            attached = _ATTACHED_REDIRECT_RE.match(tok)
            if attached:
                op = attached.group("op")
                target = attached.group("target")
                if op in _INPUT_REDIRECT_OPS:
                    ok, reason = self._check_token_against_hidden_and_siblings(ctx, target, current_cwd=current_cwd)
                else:
                    ok, reason = self._check_write_operand(ctx, target, current_cwd=current_cwd)
                if not ok:
                    return False, f"Bash redirection denied: {reason}", current_cwd
                idx += 1
                continue

            cmd_tokens.append(tok)
            idx += 1

        # Strip leading VAR=VAL environment assignments and wrapper commands (env, sudo, nohup, time, command)
        pos = 0
        while pos < len(cmd_tokens):
            head = cmd_tokens[pos]
            if "=" in head and not head.startswith(("-", "/", ".")) and head.split("=", 1)[0].isidentifier():
                rhs = head.split("=", 1)[1]
                ok, reason = self._check_token_against_hidden_and_siblings(ctx, rhs, current_cwd=current_cwd)
                if not ok:
                    return False, reason, current_cwd
                pos += 1
                continue
            if Path(head).name.lower() in ("env", "nohup", "time", "nice", "command", "stdbuf"):
                pos += 1
                while pos < len(cmd_tokens) and cmd_tokens[pos].startswith("-"):
                    pos += 1
                continue
            break

        if pos >= len(cmd_tokens):
            return True, "", current_cwd

        argv = cmd_tokens[pos:]
        exe_raw = argv[0]
        exe_name = Path(exe_raw).name.lower()

        # 2. Check every argument token (including executable path itself!) against hidden_paths & sibling runs
        for tok in argv:
            ok, reason = self._check_token_against_hidden_and_siblings(ctx, tok, current_cwd=current_cwd)
            if not ok:
                return False, reason, current_cwd

        # 3. Track `cd <dir>` across chained shell segments
        if exe_name == "cd":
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

        # 4. Nested shell invocations (`bash -c "..."`, `sh -c "..."`)
        if exe_name in ("bash", "sh", "zsh", "dash", "ksh"):
            for i, arg in enumerate(argv[1:], start=1):
                if arg == "-c" and i + 1 < len(argv):
                    ok, reason = self._inspect_shell_command(
                        ctx,
                        argv[i + 1],
                        start_cwd=current_cwd,
                        depth=depth + 1,
                    )
                    if not ok:
                        return False, reason, current_cwd
            return True, "", current_cwd

        # 5. Inline Python interpreter invocations (`python -c "..."`)
        if exe_name in _PYTHON_EXECUTABLES:
            for i, arg in enumerate(argv[1:], start=1):
                if arg == "-c" and i + 1 < len(argv):
                    py_code = argv[i + 1]
                    literals, write_targets, has_write_intent = _analyze_python_inline_code(py_code)
                    for wt_lit in write_targets:
                        ok_wt, reason_wt = ctx.check_write_target(wt_lit, base_cwd=current_cwd)
                        if not ok_wt:
                            return False, f"Inline Python write denied: {reason_wt}", current_cwd
                    for lit in literals:
                        # Check every string literal (including AST-folded 'eval' + 'uator.py') for hidden/sibling access
                        ok_r, reason_r = self._check_token_against_hidden_and_siblings(
                            ctx,
                            lit,
                            current_cwd=current_cwd,
                        )
                        if not ok_r:
                            return False, f"Inline Python access to hidden path denied: {reason_r}", current_cwd
                        if has_write_intent and ("/" in lit or "." in lit or lit in ctx.protected_rel or lit in ctx.mount_rel):
                            lex_l, real_l = ctx.resolve_candidate_variants(lit, base_cwd=current_cwd)
                            if (
                                _any_variant_within((lex_l, real_l), ctx.protected_roots) is not None
                                or _any_variant_within((lex_l, real_l), ctx.mount_roots) is not None
                                or (
                                    _any_variant_within((lex_l, real_l), ctx.project_roots) is not None
                                    and not any(_path_is_within(real_l, w) for w in ctx.allowed_write_real)
                                )
                            ):
                                ok_w, reason_w = ctx.check_write_target(lit, base_cwd=current_cwd)
                                if not ok_w:
                                    return False, f"Inline Python write denied: {reason_w}", current_cwd
            return True, "", current_cwd

        # 6. Other inline scripting interpreters (`perl -e/-i`, `ruby -e`, `node -e`)
        if exe_name in ("perl", "ruby", "node"):
            has_inplace = any(a.startswith("-i") or a.startswith("-pi") for a in argv[1:])
            for i, arg in enumerate(argv[1:], start=1):
                if arg in ("-e", "-E") and i + 1 < len(argv):
                    script_body = argv[i + 1]
                    for m in _QUOTED_LITERAL_RE.finditer(script_body):
                        lit = m.group(1) if m.group(1) is not None else m.group(2)
                        if lit:
                            ok_r, reason_r = self._check_token_against_hidden_and_siblings(
                                ctx,
                                lit,
                                current_cwd=current_cwd,
                            )
                            if not ok_r:
                                return False, reason_r, current_cwd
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
                        ok_w, reason_w = self._check_write_operand(ctx, arg, current_cwd=current_cwd)
                        if not ok_w:
                            return False, reason_w, current_cwd
            return True, "", current_cwd

        # 7. `sed -i` / `--in-place`
        if exe_name in ("sed", "gsed"):
            is_inplace = any(
                a == "--in-place"
                or a.startswith("--in-place=")
                or (a.startswith("-") and not a.startswith("--") and "i" in a[1:])
                for a in argv[1:]
            )
            if is_inplace:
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
                    ok_w, reason_w = self._check_write_operand(ctx, op, current_cwd=current_cwd)
                    if not ok_w:
                        return False, f"sed in-place write denied: {reason_w}", current_cwd
            return True, "", current_cwd

        # 8. `dd of=...`
        if exe_name == "dd":
            for arg in argv[1:]:
                if arg.startswith("of="):
                    ok_w, reason_w = self._check_write_operand(ctx, arg[3:], current_cwd=current_cwd)
                    if not ok_w:
                        return False, f"dd output write denied: {reason_w}", current_cwd
                elif arg.startswith("if="):
                    ok_r, reason_r = self._check_token_against_hidden_and_siblings(
                        ctx,
                        arg[3:],
                        current_cwd=current_cwd,
                    )
                    if not ok_r:
                        return False, reason_r, current_cwd
            return True, "", current_cwd

        # 9. Single/all-operand file mutators (`rm`, `mv`, `chmod`, `touch`, `mkdir`, `tee`, ...)
        if exe_name in _ALL_OPERAND_MUTATORS:
            operands = self._extract_positional_operands(exe_name, argv[1:])
            if not operands and exe_name != "tee":
                return False, f"{exe_name} missing target path operand", current_cwd
            for op in operands:
                ok_w, reason_w = self._check_write_operand(ctx, op, current_cwd=current_cwd)
                if not ok_w:
                    return False, f"Bash {exe_name} denied: {reason_w}", current_cwd
            return True, "", current_cwd

        # 10. Source -> destination file mutators (`cp`, `install`, `rsync`, `scp`, `ln`)
        if exe_name in _DEST_LAST_MUTATORS:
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

            dest = target_dir_opt if target_dir_opt is not None else (operands[-1] if len(operands) >= 2 else (operands[0] if exe_name == "ln" and len(operands) == 1 else None))
            if dest is None:
                return False, f"{exe_name} missing destination path", current_cwd
            ok_w, reason_w = self._check_write_operand(ctx, dest, current_cwd=current_cwd)
            if not ok_w:
                return False, f"Bash {exe_name} destination denied: {reason_w}", current_cwd
            return True, "", current_cwd

        # 11. Git state-mutating subcommands (`git checkout`, `git reset`, `git restore`, `git clean`, ...)
        if exe_name == "git":
            return self._inspect_git_command(ctx, argv[1:], current_cwd=current_cwd)

        # 12. Recursive search (`rg`, `ag`, `ack`, `grep -r`) & `find` encompassing hidden paths
        is_recursive_grep = exe_name in ("rg", "ripgrep", "ag", "ack") or (
            exe_name in ("grep", "egrep", "fgrep")
            and any(
                a in ("--recursive", "--dereference-recursive")
                or (a.startswith("-") and not a.startswith("--") and ("r" in a[1:] or "R" in a[1:]))
                for a in argv[1:]
            )
        )
        if is_recursive_grep and ctx.hidden_roots:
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
                if not after_dd and (arg.startswith("--regexp=") or arg.startswith("--file=")):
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
                    if _path_is_within(hidden_p, rt):
                        return (
                            False,
                            f"Recursive {exe_name} scope {rt} encompasses hidden path {hidden_p.name!r}; narrow target path",
                            current_cwd,
                        )

        if exe_name == "find":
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
                    ok_w, reason_w = self._check_write_operand(ctx, fr, current_cwd=current_cwd)
                    if not ok_w:
                        return False, f"find -delete denied: {reason_w}", current_cwd
                if has_exec and ctx.hidden_roots:
                    _, real_fr = ctx.resolve_candidate_variants(fr, base_cwd=current_cwd)
                    for hidden_p in ctx.hidden_roots:
                        if _path_is_within(hidden_p, real_fr):
                            return (
                                False,
                                f"find -exec scope {real_fr} encompasses hidden path {hidden_p.name!r}",
                                current_cwd,
                            )

        return True, "", current_cwd

    @staticmethod
    def _extract_positional_operands(exe_name: str, args: Sequence[str]) -> list[str]:
        operands: list[str] = []
        after_double_dash = False
        skip_next = False
        flags_with_value = {"-m", "--mode", "--reference"} if exe_name in ("chmod", "mkdir", "touch") else set()
        for idx, arg in enumerate(args):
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
        # For chmod/chown/chgrp, the first non-flag token is the mode/owner specification!
        if exe_name in ("chmod", "chown", "chgrp") and len(operands) >= 2:
            return operands[1:]
        return operands

    def _inspect_git_command(
        self,
        ctx: _SandboxPolicyContext,
        git_args: Sequence[str],
        *,
        current_cwd: Path,
    ) -> tuple[bool, str, Path]:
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

        if subcmd is None:
            return True, "", current_cwd

        is_mutating = subcmd in _GIT_MUTATING_SUBCOMMANDS or (
            subcmd == "branch" and any(a in ("-d", "-D", "-f", "--force", "-m", "-M") for a in sub_args)
        )
        if not is_mutating:
            return True, "", current_cwd

        # Mutating git command MUST run inside an allowed writable worktree, NEVER directly on host project_dir
        if not any(_path_is_within(repo_cwd, w) for w in ctx.allowed_write_real):
            return False, f"Git {subcmd} denied outside allowed writable worktree ({repo_cwd})", current_cwd

        # Blanket tree-wide reset / clean / stash / worktree operations can overwrite protected_paths or mounts
        if subcmd in ("reset", "clean", "worktree", "stash", "merge", "rebase", "cherry-pick"):
            if "--" in sub_args:
                pathspecs = sub_args[sub_args.index("--") + 1 :]
                for ps in pathspecs:
                    ok_w, reason_w = self._check_write_operand(ctx, ps, current_cwd=repo_cwd)
                    if not ok_w:
                        return False, f"Git {subcmd} denied on protected/mounted path: {reason_w}", current_cwd
                return True, "", current_cwd
            return False, f"Blanket 'git {subcmd}' is denied inside guarded worktree", current_cwd

        if subcmd in ("checkout", "restore", "rm", "mv", "revert", "apply", "am"):
            if "--" in sub_args:
                pathspecs = sub_args[sub_args.index("--") + 1 :]
                if not pathspecs:
                    return False, f"Blanket 'git {subcmd} --' without explicit non-protected pathspec is denied", current_cwd
                for ps in pathspecs:
                    ok_w, reason_w = self._check_write_operand(ctx, ps, current_cwd=repo_cwd)
                    if not ok_w:
                        return False, f"Git {subcmd} denied: {reason_w}", current_cwd
                return True, "", current_cwd

            non_flags = [a for a in sub_args if not a.startswith("-")]
            if subcmd in ("checkout", "restore") and not non_flags:
                return False, f"Blanket 'git {subcmd}' is denied", current_cwd
            for operand in non_flags:
                # In `git checkout <ref>`, switching branches without `-- <safe_file>` rewrites entire worktree
                if subcmd == "checkout":
                    return False, "Branch-switching 'git checkout' without '-- <allowed_path>' is denied", current_cwd
                ok_w, reason_w = self._check_write_operand(ctx, operand, current_cwd=repo_cwd)
                if not ok_w:
                    return False, f"Git {subcmd} denied: {reason_w}", current_cwd

        return True, "", current_cwd

    # ------------------------------------------------------------------
    # Layer 2: Host-Independent Physical Git Blob Verification & Restore
    # ------------------------------------------------------------------

    @staticmethod
    def _run_git(
        cwd: Path,
        args: Sequence[str],
        *,
        check: bool = True,
        input: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        from grove.runtime._proc import NO_WINDOW
        import subprocess

        env = {k: v for k, v in os.environ.items() if k not in _INHERITED_GIT_ENV_VARS}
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

    @staticmethod
    def _stored_blob_shas(wt: Path, rel_files: Sequence[str]) -> dict[str, str]:
        """Blob SHA-1 of each file as Git would store it (clean filter and end-of-line conversion applied).

        Hashing the bytes on disk is wrong wherever Git converts line endings: with ``core.autocrlf=true``
        (the Git for Windows default) every checkout differs from its blob and every protected file
        would count as tampered. ``git hash-object`` reads the file itself, not the index, so a
        same-size same-mtime spoof is still caught. A file Git cannot read maps to ``""``.
        """
        if not rel_files:
            return {}
        if any("\n" in rel for rel in rel_files):
            batched = None
        else:
            batched = WorkspaceGuard._run_git(wt, ("hash-object", "--stdin-paths"), check=False, input="\n".join(rel_files))
            if batched.returncode != 0:
                batched = None
        if batched is not None and len(batched.stdout.split()) == len(rel_files):
            return dict(zip(rel_files, batched.stdout.split()))

        shas: dict[str, str] = {}
        for rel in rel_files:
            proc = WorkspaceGuard._run_git(wt, ("hash-object", "--", rel), check=False)
            shas[rel] = proc.stdout.strip() if proc.returncode == 0 else ""
        return shas

    def verify_and_restore_protected_paths(
        self,
        *,
        worktree_path: Path,
        base_commit: str,
        protected_paths: Sequence[str],
    ) -> tuple[bool, tuple[str, ...]]:
        """Inspect ``protected_paths`` against ``base_commit`` Git blobs and physically restore tampering."""
        wt = Path(worktree_path).resolve()
        if not wt.is_dir():
            raise ValueError(f"worktree_path does not exist: {wt}")
        if not isinstance(base_commit, str) or not base_commit.strip():
            raise ValueError("base_commit must be a non-empty commit reference")

        normalized_specs: list[str] = []
        for raw in protected_paths:
            if not isinstance(raw, str) or not raw.strip():
                continue
            norm = _normalize_rel_spec(raw, label="protected_paths")
            if norm not in normalized_specs:
                normalized_specs.append(norm)

        if not normalized_specs:
            return True, ()

        base_sha = self._run_git(wt, ("rev-parse", "--verify", f"{base_commit.strip()}^{{commit}}")).stdout.strip()

        # 1. Read exact expected (mode, blob_sha) entries from base_commit tree
        ls_out = self._run_git(wt, ("ls-tree", "-r", "-z", base_sha, "--", *normalized_specs)).stdout
        expected_entries: dict[str, tuple[str, str]] = {}
        for rec in ls_out.split("\x00"):
            if not rec:
                continue
            # Format: "<mode> <type> <object>\t<file>"
            meta_part, rel_file = rec.split("\t", 1)
            mode_str, obj_type, blob_sha = meta_part.split(" ")
            if obj_type == "blob":
                expected_entries[rel_file] = (mode_str, blob_sha)

        base_tracked_files = frozenset(expected_entries.keys())
        tampered: set[str] = set()
        benign_cache_targets: list[Path] = []

        # 2. Check git diff --name-only against base_commit
        diff_out = self._run_git(
            wt,
            ("diff", "--name-only", "-z", "--no-renames", base_sha, "--", *normalized_specs),
            check=False,
        ).stdout
        for changed in diff_out.split("\x00"):
            if changed:
                tampered.add(changed)

        # 3. Direct Git blob SHA-1 + mode + ancestor-symlink check for every expected file
        #    (defeats same-size same-mtime racy-git stat spoofing and symlink directory swaps!)
        stored_shas = self._stored_blob_shas(
            wt, [rel_file for rel_file, (exp_mode, _exp_sha) in expected_entries.items() if exp_mode != "120000"]
        )
        for rel_file, (exp_mode, exp_sha) in expected_entries.items():
            if _first_corrupted_ancestor(wt, rel_file) is not None:
                tampered.add(rel_file)
                continue

            parts = rel_file.split("/")
            disk_file = wt / Path(*parts)
            exp_is_symlink = exp_mode == "120000"
            if exp_is_symlink:
                if not disk_file.is_symlink():
                    tampered.add(rel_file)
                    continue
                actual_sha = _git_blob_sha1_for_path(disk_file, is_symlink=True)
                if actual_sha != exp_sha:
                    tampered.add(rel_file)
            else:
                if _is_link_or_junction(disk_file) or not disk_file.is_file():
                    tampered.add(rel_file)
                    continue
                if os.name != "nt":
                    is_exec = bool(disk_file.stat().st_mode & stat.S_IXUSR)
                    exp_exec = exp_mode == "100755"
                    if is_exec != exp_exec:
                        tampered.add(rel_file)
                if stored_shas.get(rel_file, "") != exp_sha:
                    tampered.add(rel_file)

        # 4. Walk every protected path on disk (ignoring .gitignore!) to detect injected untracked files/symlinks
        untracked_to_remove: list[Path] = []
        base_tree_ancestors_cache: dict[str, bool] = {}

        def _ancestor_existed_as_dir_in_base(anc_rel: str) -> bool:
            cached = base_tree_ancestors_cache.get(anc_rel)
            if cached is not None:
                return cached
            out = self._run_git(wt, ("ls-tree", "-d", base_sha, "--", anc_rel), check=False).stdout.strip()
            exists_in_base = bool(out)
            base_tree_ancestors_cache[anc_rel] = exists_in_base
            return exists_in_base

        for spec_rel in normalized_specs:
            spec_had_base_files = any(
                f == spec_rel or f.startswith(f"{spec_rel}/") for f in base_tracked_files
            )
            corrupted_anc = _first_corrupted_ancestor(wt, spec_rel)
            if corrupted_anc is not None:
                anc_rel = corrupted_anc.relative_to(wt).as_posix()
                if spec_had_base_files:
                    for tracked_f in base_tracked_files:
                        if tracked_f == spec_rel or tracked_f.startswith(f"{spec_rel}/"):
                            tampered.add(tracked_f)
                elif _is_link_or_junction(corrupted_anc) or _ancestor_existed_as_dir_in_base(anc_rel):
                    tampered.add(spec_rel)
                continue

            spec_target = wt / Path(*spec_rel.split("/"))

            if _is_link_or_junction(spec_target):
                if spec_rel not in expected_entries or expected_entries[spec_rel][0] != "120000":
                    tampered.add(spec_rel)
                    untracked_to_remove.append(spec_target)
                continue

            try:
                spec_st = os.lstat(spec_target)
            except OSError:
                continue

            if not stat.S_ISDIR(spec_st.st_mode):
                if not stat.S_ISREG(spec_st.st_mode) or spec_rel not in base_tracked_files:
                    tampered.add(spec_rel)
                    untracked_to_remove.append(spec_target)
                continue

            if not spec_had_base_files:
                # Whole directory was injected at a protected path that did not exist in base_commit
                found_under_spec = False
                for root, dirs, files in os.walk(spec_target, topdown=True, followlinks=False):
                    rp = Path(root)
                    for fn in files:
                        rel_cand = (rp / fn).relative_to(wt).as_posix()
                        tampered.add(rel_cand)
                        found_under_spec = True
                    for dn in dirs:
                        dp = rp / dn
                        if _is_link_or_junction(dp):
                            tampered.add(dp.relative_to(wt).as_posix())
                            found_under_spec = True
                if not found_under_spec:
                    tampered.add(spec_rel)
                untracked_to_remove.append(spec_target)
                continue

            for root, dirs, files in os.walk(spec_target, topdown=True, followlinks=False):
                root_p = Path(root)
                if root_p.name == "__pycache__":
                    # Inspect files inside __pycache__: clean benign .pyc, flag sourceless/rogue files!
                    has_rogue_in_cache = False
                    for fn in files:
                        fp = root_p / fn
                        rel_f = fp.relative_to(wt).as_posix()
                        if not _is_benign_bytecode_artifact(rel_f, base_tracked_files) and rel_f not in base_tracked_files:
                            tampered.add(rel_f)
                            has_rogue_in_cache = True
                    if has_rogue_in_cache:
                        untracked_to_remove.append(root_p)
                    else:
                        benign_cache_targets.append(root_p)
                    dirs[:] = []
                    continue

                kept_dirs: list[str] = []
                for dname in dirs:
                    dp = root_p / dname
                    if _is_link_or_junction(dp):
                        rel_d = dp.relative_to(wt).as_posix()
                        if rel_d not in expected_entries or expected_entries[rel_d][0] != "120000":
                            tampered.add(rel_d)
                            untracked_to_remove.append(dp)
                        continue
                    kept_dirs.append(dname)
                dirs[:] = kept_dirs

                for fname in files:
                    fp = root_p / fname
                    rel_f = fp.relative_to(wt).as_posix()
                    if rel_f in base_tracked_files:
                        continue
                    if _is_benign_bytecode_artifact(rel_f, base_tracked_files):
                        benign_cache_targets.append(fp)
                        continue
                    tampered.add(rel_f)
                    untracked_to_remove.append(fp)

        # Always purge benign __pycache__ bytecode inside protected paths so clean base source executes
        for cache_path in benign_cache_targets:
            _force_remove_inside_worktree(cache_path, worktree_root=wt)

        if not tampered:
            return True, ()

        # 5. Physical Restoration to exact base_commit state
        # Detach/remove any symlink, junction, or non-directory colliding strict ancestor first
        # so leaf cleanup and `git checkout --force` never traverse outside `wt`.
        repaired_ancestors: list[str] = []
        for rel_entry in (*normalized_specs, *sorted(tampered)):
            bad_anc = _first_corrupted_ancestor(wt, rel_entry)
            if bad_anc is not None:
                anc_rel = bad_anc.relative_to(wt).as_posix()
                _force_remove_inside_worktree(bad_anc, worktree_root=wt)
                if anc_rel not in repaired_ancestors:
                    repaired_ancestors.append(anc_rel)

        for extra_path in untracked_to_remove:
            _force_remove_inside_worktree(extra_path, worktree_root=wt)

        # Clear any read-only or type-mismatched tampered targets before `git checkout -f`
        specs_existing_in_base: list[str] = []
        for spec_rel in normalized_specs:
            has_base = any(f == spec_rel or f.startswith(f"{spec_rel}/") for f in base_tracked_files)
            spec_disk = wt / Path(*spec_rel.split("/"))
            if not has_base:
                _force_remove_inside_worktree(spec_disk, worktree_root=wt)
                continue
            specs_existing_in_base.append(spec_rel)
            is_single_file_in_base = spec_rel in base_tracked_files
            if _is_link_or_junction(spec_disk):
                _force_remove_inside_worktree(spec_disk, worktree_root=wt)
            elif is_single_file_in_base and spec_disk.is_dir():
                _force_remove_inside_worktree(spec_disk, worktree_root=wt)
            elif not is_single_file_in_base and spec_disk.exists() and not spec_disk.is_dir():
                _force_remove_inside_worktree(spec_disk, worktree_root=wt)

        for rel_tampered in tampered:
            tp = wt / Path(*rel_tampered.split("/"))
            _force_remove_inside_worktree(tp, worktree_root=wt)

        _ensure_writable_dir(wt)
        for spec_rel in specs_existing_in_base:
            cur_dir = wt
            for seg in spec_rel.split("/")[:-1]:
                cur_dir = cur_dir / seg
                if _is_link_or_junction(cur_dir) or not cur_dir.exists():
                    break
                _ensure_writable_dir(cur_dir)

        if specs_existing_in_base:
            self._run_git(wt, ("checkout", "--force", base_sha, "--", *specs_existing_in_base))

        for anc_rel in repaired_ancestors:
            anc_disk = wt / Path(*anc_rel.split("/"))
            if not anc_disk.exists() and _ancestor_existed_as_dir_in_base(anc_rel):
                anc_disk.mkdir(parents=True, exist_ok=True)

        return False, tuple(sorted(tampered))


__all__ = ["WorkspaceGuard"]
