"""The guard's physical verification of a worktree: the protected paths are compared against the Git
blobs of their base commit and everything modified, deleted, spoofed or injected is restored."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from grove.runtime._workspace_git import run_git_plain
from grove.runtime._workspace_links import (
    ensure_writable_dir,
    first_corrupted_ancestor,
    force_remove_inside_worktree,
    is_link_or_junction,
)


@dataclass(frozen=True, slots=True)
class BaseTree:
    """One verification's fixed ground: the worktree, its base commit, and the files that commit tracks."""

    wt: Path
    base_sha: str
    specs: tuple[str, ...]
    expected_entries: dict[str, tuple[str, str]]
    base_tracked_files: frozenset[str]


def stored_blob_shas(wt: Path, rel_files: Sequence[str]) -> dict[str, str]:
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
        batched = run_git_plain(wt, ("hash-object", "--stdin-paths"), check=False, input="\n".join(rel_files))
        if batched.returncode != 0:
            batched = None
    if batched is not None and len(batched.stdout.split()) == len(rel_files):
        # Equal length is enforced by the check above.
        return dict(zip(rel_files, batched.stdout.split(), strict=True))

    shas: dict[str, str] = {}
    for rel in rel_files:
        proc = run_git_plain(wt, ("hash-object", "--", rel), check=False)
        shas[rel] = proc.stdout.strip() if proc.returncode == 0 else ""
    return shas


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


def _normalized_specs(protected_paths: Sequence[str]) -> list[str]:
    """The deduplicated, normalized protected-path specs a worktree is verified against."""
    specs: list[str] = []
    for raw in protected_paths:
        if not isinstance(raw, str) or not raw.strip():
            continue
        norm = _normalize_rel_spec(raw, label="protected_paths")
        if norm not in specs:
            specs.append(norm)
    return specs


def _git_blob_sha1_for_path(path: Path, *, is_symlink: bool = False) -> str:
    payload = os.readlink(path).encode("utf-8", errors="surrogateescape") if is_symlink else path.read_bytes()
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


def _expected_base_entries(wt: Path, base_sha: str, specs: Sequence[str]) -> dict[str, tuple[str, str]]:
    """The exact ``(mode, blob_sha)`` each protected path carries in the base commit tree."""
    ls_out = run_git_plain(wt, ("ls-tree", "-r", "-z", base_sha, "--", *specs)).stdout
    expected_entries: dict[str, tuple[str, str]] = {}
    for rec in ls_out.split("\x00"):
        if not rec:
            continue
        # Format: "<mode> <type> <object>\t<file>"
        meta_part, rel_file = rec.split("\t", 1)
        mode_str, obj_type, blob_sha = meta_part.split(" ")
        if obj_type == "blob":
            expected_entries[rel_file] = (mode_str, blob_sha)
    return expected_entries


def _diff_reported_names(base: BaseTree) -> set[str]:
    """The protected paths ``git diff`` already reports as changed against the base commit."""
    diff_out = run_git_plain(
        base.wt,
        ("diff", "--name-only", "-z", "--no-renames", base.base_sha, "--", *base.specs),
        check=False,
    ).stdout
    return {changed for changed in diff_out.split("\x00") if changed}


def _expected_files_tampered(base: BaseTree) -> set[str]:
    """Blob SHA-1, file mode, and ancestor-link check for every file the base commit expects.

    Defeats same-size same-mtime racy-git stat spoofing and symlink directory swaps.
    """
    tampered: set[str] = set()
    stored_shas = stored_blob_shas(
        base.wt,
        [rel_file for rel_file, (exp_mode, _exp_sha) in base.expected_entries.items() if exp_mode != "120000"],
    )
    for rel_file, (exp_mode, exp_sha) in base.expected_entries.items():
        if first_corrupted_ancestor(base.wt, rel_file) is not None:
            tampered.add(rel_file)
            continue

        disk_file = base.wt / Path(*rel_file.split("/"))
        exp_is_symlink = exp_mode == "120000"
        if exp_is_symlink:
            if not disk_file.is_symlink():
                tampered.add(rel_file)
                continue
            if _git_blob_sha1_for_path(disk_file, is_symlink=True) != exp_sha:
                tampered.add(rel_file)
        else:
            if is_link_or_junction(disk_file) or not disk_file.is_file():
                tampered.add(rel_file)
                continue
            if os.name != "nt":
                is_exec = bool(disk_file.stat().st_mode & stat.S_IXUSR)
                if is_exec != (exp_mode == "100755"):
                    tampered.add(rel_file)
            if stored_shas.get(rel_file, "") != exp_sha:
                tampered.add(rel_file)
    return tampered


def _ancestor_existed_as_dir_in_base(anc_rel: str, *, cache: dict[str, bool], base: BaseTree) -> bool:
    """Whether the base commit tree holds ``anc_rel`` as a directory (cached per verification run)."""
    cached = cache.get(anc_rel)
    if cached is not None:
        return cached
    out = run_git_plain(base.wt, ("ls-tree", "-d", base.base_sha, "--", anc_rel), check=False).stdout.strip()
    exists_in_base = bool(out)
    cache[anc_rel] = exists_in_base
    return exists_in_base


def _scan_protected_specs(
    base: BaseTree,
    *,
    ancestor_cache: dict[str, bool],
) -> tuple[set[str], list[Path], list[Path]]:
    """Walk every protected path on disk (ignoring .gitignore) to detect injected untracked files and links.

    Returns the tampered names found, the paths to remove, and the benign ``__pycache__`` directories.
    """
    tampered: set[str] = set()
    untracked_to_remove: list[Path] = []
    benign_cache_targets: list[Path] = []

    for spec_rel in base.specs:
        spec_tampered, spec_removals, spec_caches = _scan_one_spec(base, spec_rel, ancestor_cache=ancestor_cache)
        tampered |= spec_tampered
        untracked_to_remove.extend(spec_removals)
        benign_cache_targets.extend(spec_caches)

    return tampered, untracked_to_remove, benign_cache_targets


def _scan_one_spec(
    base: BaseTree,
    spec_rel: str,
    *,
    ancestor_cache: dict[str, bool],
) -> tuple[set[str], list[Path], list[Path]]:
    """Compare one protected path spec against the worktree, and report what does not belong to the base."""
    tampered: set[str] = set()
    untracked_to_remove: list[Path] = []
    benign_cache_targets: list[Path] = []

    spec_had_base_files = any(f == spec_rel or f.startswith(f"{spec_rel}/") for f in base.base_tracked_files)
    corrupted_anc = first_corrupted_ancestor(base.wt, spec_rel)
    if corrupted_anc is not None:
        anc_rel = corrupted_anc.relative_to(base.wt).as_posix()
        if spec_had_base_files:
            for tracked_f in base.base_tracked_files:
                if tracked_f == spec_rel or tracked_f.startswith(f"{spec_rel}/"):
                    tampered.add(tracked_f)
        elif is_link_or_junction(corrupted_anc) or _ancestor_existed_as_dir_in_base(
            anc_rel, cache=ancestor_cache, base=base
        ):
            tampered.add(spec_rel)
        return tampered, untracked_to_remove, benign_cache_targets

    spec_target = base.wt / Path(*spec_rel.split("/"))

    if is_link_or_junction(spec_target):
        if spec_rel not in base.expected_entries or base.expected_entries[spec_rel][0] != "120000":
            tampered.add(spec_rel)
            untracked_to_remove.append(spec_target)
        return tampered, untracked_to_remove, benign_cache_targets

    try:
        spec_st = os.lstat(spec_target)
    except OSError:
        return tampered, untracked_to_remove, benign_cache_targets

    if not stat.S_ISDIR(spec_st.st_mode):
        if not stat.S_ISREG(spec_st.st_mode) or spec_rel not in base.base_tracked_files:
            tampered.add(spec_rel)
            untracked_to_remove.append(spec_target)
        return tampered, untracked_to_remove, benign_cache_targets

    if not spec_had_base_files:
        # Whole directory was injected at a protected path that did not exist in base_commit
        injected_tampered, found_under_spec = _scan_injected_directory(base.wt, spec_rel, spec_target)
        tampered |= injected_tampered
        if not found_under_spec:
            tampered.add(spec_rel)
        untracked_to_remove.append(spec_target)
        return tampered, untracked_to_remove, benign_cache_targets

    walk_tampered, walk_removals, walk_caches = _walk_spec_directory(base, spec_target)
    tampered |= walk_tampered
    untracked_to_remove.extend(walk_removals)
    benign_cache_targets.extend(walk_caches)
    return tampered, untracked_to_remove, benign_cache_targets


def _scan_injected_directory(wt: Path, spec_rel: str, spec_target: Path) -> tuple[set[str], bool]:
    """Flag every file and link of a directory tree injected at a protected path absent from the base.

    Returns the names to flag and whether anything was found under the spec at all.
    """
    tampered: set[str] = set()
    found_under_spec = False
    for root, dirs, files in os.walk(spec_target, topdown=True, followlinks=False):
        rp = Path(root)
        for fn in files:
            rel_cand = (rp / fn).relative_to(wt).as_posix()
            tampered.add(rel_cand)
            found_under_spec = True
        for dn in dirs:
            dp = rp / dn
            if is_link_or_junction(dp):
                tampered.add(dp.relative_to(wt).as_posix())
                found_under_spec = True
    return tampered, found_under_spec


def _walk_spec_directory(base: BaseTree, spec_target: Path) -> tuple[set[str], list[Path], list[Path]]:
    """Walk a protected directory the base commit knows, flagging injected files and replacing links.

    Tracked files are left alone; clean ``__pycache__`` bytecode is collected for purging, rogue
    bytecode for removal; a link that the base commit does not store as a symlink is flagged.
    """
    tampered: set[str] = set()
    untracked_to_remove: list[Path] = []
    benign_cache_targets: list[Path] = []

    for root, dirs, files in os.walk(spec_target, topdown=True, followlinks=False):
        root_p = Path(root)
        if root_p.name == "__pycache__":
            # Inspect files inside __pycache__: clean benign .pyc, flag sourceless/rogue files
            has_rogue_in_cache = False
            for fn in files:
                fp = root_p / fn
                rel_f = fp.relative_to(base.wt).as_posix()
                if not _is_benign_bytecode_artifact(rel_f, base.base_tracked_files) and (
                    rel_f not in base.base_tracked_files
                ):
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
            if is_link_or_junction(dp):
                rel_d = dp.relative_to(base.wt).as_posix()
                if rel_d not in base.expected_entries or base.expected_entries[rel_d][0] != "120000":
                    tampered.add(rel_d)
                    untracked_to_remove.append(dp)
                continue
            kept_dirs.append(dname)
        dirs[:] = kept_dirs

        for fname in files:
            fp = root_p / fname
            rel_f = fp.relative_to(base.wt).as_posix()
            if rel_f in base.base_tracked_files:
                continue
            if _is_benign_bytecode_artifact(rel_f, base.base_tracked_files):
                benign_cache_targets.append(fp)
                continue
            tampered.add(rel_f)
            untracked_to_remove.append(fp)

    return tampered, untracked_to_remove, benign_cache_targets


def _remove_colliding_ancestors(base: BaseTree, *, tampered: set[str]) -> list[str]:
    """Detach the symlink, junction, or non-directory ancestors blocking leaf cleanup and ``checkout -f``.

    Without this the physical restore could traverse outside ``wt``; returns the ancestor paths that
    were repaired, so the directories the base commit knows can be recreated afterwards.
    """
    repaired_ancestors: list[str] = []
    for rel_entry in (*base.specs, *sorted(tampered)):
        bad_anc = first_corrupted_ancestor(base.wt, rel_entry)
        if bad_anc is not None:
            anc_rel = bad_anc.relative_to(base.wt).as_posix()
            force_remove_inside_worktree(bad_anc, worktree_root=base.wt)
            if anc_rel not in repaired_ancestors:
                repaired_ancestors.append(anc_rel)
    return repaired_ancestors


def _clear_shape_mismatches(base: BaseTree) -> list[str]:
    """Force-remove specs whose on-disk shape (link, file vs directory) contradicts the base commit.

    Returns the specs that exist in the base commit and are left for ``git checkout -f`` to restore.
    """
    specs_existing_in_base: list[str] = []
    for spec_rel in base.specs:
        has_base = any(f == spec_rel or f.startswith(f"{spec_rel}/") for f in base.base_tracked_files)
        spec_disk = base.wt / Path(*spec_rel.split("/"))
        if not has_base:
            force_remove_inside_worktree(spec_disk, worktree_root=base.wt)
            continue
        specs_existing_in_base.append(spec_rel)
        is_single_file_in_base = spec_rel in base.base_tracked_files
        spec_shape_mismatch = (
            is_link_or_junction(spec_disk)
            or (is_single_file_in_base and spec_disk.is_dir())
            or (not is_single_file_in_base and spec_disk.exists() and not spec_disk.is_dir())
        )
        if spec_shape_mismatch:
            force_remove_inside_worktree(spec_disk, worktree_root=base.wt)
    return specs_existing_in_base


def _open_writable_ancestors(wt: Path, specs: Sequence[str]) -> None:
    """Give the owner write access back on every ancestor a ``checkout -f`` must recreate files in."""
    for spec_rel in specs:
        cur_dir = wt
        for seg in spec_rel.split("/")[:-1]:
            cur_dir = cur_dir / seg
            if is_link_or_junction(cur_dir) or not cur_dir.exists():
                break
            ensure_writable_dir(cur_dir)


def verify_and_restore_protected_paths(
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

    normalized_specs = _normalized_specs(protected_paths)
    if not normalized_specs:
        return True, ()

    base_sha = run_git_plain(wt, ("rev-parse", "--verify", f"{base_commit.strip()}^{{commit}}")).stdout.strip()

    expected_entries = _expected_base_entries(wt, base_sha, normalized_specs)
    base = BaseTree(
        wt=wt,
        base_sha=base_sha,
        specs=tuple(normalized_specs),
        expected_entries=expected_entries,
        base_tracked_files=frozenset(expected_entries),
    )
    tampered = _diff_reported_names(base)
    tampered |= _expected_files_tampered(base)
    ancestor_cache: dict[str, bool] = {}
    scan_tampered, untracked_to_remove, benign_cache_targets = _scan_protected_specs(
        base, ancestor_cache=ancestor_cache
    )
    tampered |= scan_tampered

    # Always purge benign __pycache__ bytecode inside protected paths so clean base source executes
    for cache_path in benign_cache_targets:
        force_remove_inside_worktree(cache_path, worktree_root=wt)

    if not tampered:
        return True, ()

    # Physical restoration to the exact base_commit state
    repaired_ancestors = _remove_colliding_ancestors(base, tampered=tampered)
    for extra_path in untracked_to_remove:
        force_remove_inside_worktree(extra_path, worktree_root=wt)
    specs_existing_in_base = _clear_shape_mismatches(base)
    for rel_tampered in tampered:
        tp = wt / Path(*rel_tampered.split("/"))
        force_remove_inside_worktree(tp, worktree_root=wt)

    ensure_writable_dir(wt)
    _open_writable_ancestors(wt, specs_existing_in_base)
    if specs_existing_in_base:
        run_git_plain(wt, ("checkout", "--force", base_sha, "--", *specs_existing_in_base))

    for anc_rel in repaired_ancestors:
        anc_disk = wt / Path(*anc_rel.split("/"))
        if not anc_disk.exists() and _ancestor_existed_as_dir_in_base(anc_rel, cache=ancestor_cache, base=base):
            anc_disk.mkdir(parents=True, exist_ok=True)

    return False, tuple(sorted(tampered))


__all__ = ["verify_and_restore_protected_paths"]
