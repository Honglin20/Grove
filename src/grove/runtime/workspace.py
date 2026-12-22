"""Non-intrusive Git worktree snapshotting, permanent commit DAG, and PEP 660 shim manager.

Implements ``WorkspaceManagerProtocol`` with zero host repository pollution:
- ``HEAD``, ``refs/heads/*``, ``.git/index``, ``.gitignore``, and ``git status`` remain untouched.
- Dirty root snapshots and task worktree snapshots commit via isolated temporary ``GIT_INDEX_FILE``s
  under private ``refs/grove/<run_id>/*`` references.
- Read-only dataset ``mounts`` and ``.grove_pyshim`` editable import shims are never committed.
- Disk worktrees prune eagerly while preserving ``refs/grove/<run_id>/*`` permanently."""


from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import yaml

from grove.runtime._atomic import replace_file
from grove.runtime._contracts import CommitSnapshot, WorkdirSpec
from grove.runtime._workspace_git import (
    WorkspaceError,
    resolve_git_common_dir,
    run_git,
    run_git_bytes,
    validate_ref_segment,
)
from grove.runtime._workspace_links import (
    create_mount_link,
    detach_link,
    is_link_or_junction,
    safe_rmtree_non_link,
)
from grove.runtime._workspace_python import (
    PYSHIM_DIRNAME,
    build_worktree_pythonpath,
    render_sitecustomize_source,
)
from grove.runtime._workspace_snapshot import (
    SnapshotRef,
    commit_root_snapshot,
    commit_task_snapshot,
    resolve_base_commit,
    snapshot_base_commit,
)

_WT_META_DIRNAME = ".meta"


def _normalize_mount_subpath(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Mount path must be a non-empty relative path string")
    norm = raw.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.rstrip("/")
    if not norm or norm.startswith("/") or Path(raw.strip()).is_absolute() or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"Mount path must be relative to project_dir: {raw!r}")
    parts = norm.split("/")
    for part in parts:
        if part in ("", ".", "..") or any(ord(ch) < 32 for ch in part):
            raise ValueError(f"Unsafe mount relative path: {raw!r}")
    if parts[0] in (".git", ".grove", PYSHIM_DIRNAME):
        raise ValueError(f"Reserved directory cannot be mounted: {raw!r}")
    return norm


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        replace_file(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _merge_mount_names(recorded: Sequence[str], mounts: Sequence[str]) -> tuple[str, ...]:
    """The mounts a finalize keeps out of the snapshot: the ones recorded at prepare plus this call's."""
    merged: list[str] = list(recorded)
    for raw_m in mounts:
        norm = _normalize_mount_subpath(raw_m)
        if norm not in merged:
            merged.append(norm)
    return tuple(merged)


def _normalize_parent_and_refs(
    parent_task_id: str | None,
    ref_task_ids: Sequence[str],
) -> tuple[str | None, list[str]]:
    """The clean task ids a snapshot commit records: its parent, and the snapshots it merges."""
    norm_parent_tid: str | None = None
    if parent_task_id is not None and parent_task_id.strip():
        raw_ptid = parent_task_id.strip()
        if raw_ptid.startswith("task:"):
            raw_ptid = raw_ptid[len("task:") :].strip()
        norm_parent_tid = validate_ref_segment(raw_ptid, field_name="parent_task_id")

    norm_ref_tids: list[str] = []
    for item in ref_task_ids:
        if not isinstance(item, str) or not item.strip():
            continue
        rtid = item.strip()
        if rtid.startswith("task:"):
            rtid = rtid[len("task:") :].strip()
        clean_rtid = validate_ref_segment(rtid, field_name="ref_task_ids")
        if clean_rtid not in norm_ref_tids:
            norm_ref_tids.append(clean_rtid)
    return norm_parent_tid, norm_ref_tids


def _detach_outward_links(worktree_path: Path, wt_resolved: Path, proj_resolved: Path) -> None:
    """Detach any symlink or junction inside the worktree that points outside it (`.git` is skipped)."""
    for root, dirs, files in os.walk(worktree_path, topdown=True, followlinks=False):
        root_p = Path(root)
        if root_p.name == ".git":
            dirs[:] = []
            continue
        kept_dirs: list[str] = []
        for dname in dirs:
            if dname == ".git":
                continue
            dp = root_p / dname
            if is_link_or_junction(dp):
                try:
                    resolved_target = dp.resolve(strict=False)
                except OSError:
                    resolved_target = proj_resolved
                if not resolved_target.is_relative_to(wt_resolved):
                    detach_link(dp)
                    continue
            kept_dirs.append(dname)
        dirs[:] = kept_dirs

        for fname in files:
            fp = root_p / fname
            if is_link_or_junction(fp):
                try:
                    resolved_target = fp.resolve(strict=False)
                except OSError:
                    resolved_target = proj_resolved
                if not resolved_target.is_relative_to(wt_resolved):
                    detach_link(fp)


class WorkspaceManager:
    """Zero-intrusion Git worktree, read-only mount, and snapshot DAG manager."""

    def __init__(self) -> None:
        self._recorded_mounts: dict[Path, tuple[str, ...]] = {}
        self._recorded_redirect: dict[Path, bool] = {}

    def _discover_configured_mounts(self, project_dir: Path) -> tuple[str, ...]:
        """The read-only mounts a project's ``grove.yml`` configures, normalized."""
        cfg_file = project_dir / "grove.yml"
        if not cfg_file.is_file():
            return ()
        try:
            loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            return ()
        if not isinstance(loaded, Mapping):
            return ()
        run_cfg = loaded.get("run")
        if not isinstance(run_cfg, Mapping):
            return ()
        ws_cfg = run_cfg.get("workspace")
        raw_mounts = ws_cfg.get("mounts") if isinstance(ws_cfg, Mapping) else ()
        result: list[str] = []
        if not isinstance(raw_mounts, (str, bytes)) and isinstance(raw_mounts, Sequence):
            for item in raw_mounts:
                if isinstance(item, str) and item.strip():
                    with contextlib.suppress(ValueError):
                        norm = _normalize_mount_subpath(item)
                        if norm not in result:
                            result.append(norm)
        ds_cfg = run_cfg.get("dataset")
        if isinstance(ds_cfg, Mapping) and isinstance(ds_cfg.get("dir"), str) and ds_cfg["dir"].strip():
            ds_path = Path(ds_cfg["dir"].strip()).expanduser()
            resolved_ds = ds_path.resolve() if ds_path.is_absolute() else (project_dir.resolve() / ds_path).resolve()
            if resolved_ds != project_dir.resolve() and resolved_ds.is_relative_to(project_dir.resolve()):
                rel_ds = resolved_ds.relative_to(project_dir.resolve()).as_posix()
                with contextlib.suppress(ValueError):
                    norm_ds = _normalize_mount_subpath(rel_ds)
                    if norm_ds not in result:
                        result.append(norm_ds)
        return tuple(result)

    def _meta_file_path(self, project_dir: Path, run_id: str, task_id: str) -> Path:
        return project_dir / ".grove" / "wt" / run_id / _WT_META_DIRNAME / f"{task_id}.json"

    def _save_worktree_meta(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        worktree_path: Path,
        mounts: tuple[str, ...],
        python_editable_redirect: bool,
    ) -> None:
        wt_resolved = worktree_path.resolve()
        self._recorded_mounts[wt_resolved] = mounts
        self._recorded_redirect[wt_resolved] = python_editable_redirect
        meta_path = self._meta_file_path(project_dir, run_id, task_id)
        payload = json.dumps(
            {
                "mounts": list(mounts),
                "python_editable_redirect": python_editable_redirect,
            },
            indent=2,
        ).encode("utf-8")
        _atomic_write_bytes(meta_path, payload)

    def _load_worktree_meta(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        worktree_path: Path,
    ) -> tuple[tuple[str, ...], bool]:
        wt_resolved = worktree_path.resolve()
        mounts_list: list[str] = list(self._recorded_mounts.get(wt_resolved, ()))
        redirect = self._recorded_redirect.get(wt_resolved, False)

        meta_path = self._meta_file_path(project_dir, run_id, task_id)
        if meta_path.is_file():
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(data, Mapping):
                    for m in data.get("mounts") or ():
                        if isinstance(m, str) and m.strip():
                            norm = _normalize_mount_subpath(m)
                            if norm not in mounts_list:
                                mounts_list.append(norm)
                    if bool(data.get("python_editable_redirect", False)):
                        redirect = True
            except Exception:
                pass
        return tuple(mounts_list), redirect

    def _attach_mounts(self, *, project_dir: Path, worktree_path: Path, mounts: Sequence[str]) -> tuple[str, ...]:
        normalized: list[str] = []
        for raw_m in mounts:
            norm = _normalize_mount_subpath(raw_m)
            if norm not in normalized:
                normalized.append(norm)

        for rel_m in normalized:
            src_target = project_dir / Path(*rel_m.split("/"))
            if not src_target.exists():
                continue
            dst_target = worktree_path / Path(*rel_m.split("/"))
            if is_link_or_junction(dst_target):
                detach_link(dst_target)
            elif dst_target.exists():
                safe_rmtree_non_link(dst_target)
            create_mount_link(src_target, dst_target)

        return tuple(normalized)

    def _detach_mounts_and_shim(
        self,
        *,
        project_dir: Path,
        worktree_path: Path,
        mounts: Sequence[str],
    ) -> None:
        """Detach the worktree's mounts and every remaining outward link, and remove the shim directory."""
        wt_resolved = worktree_path.resolve()
        proj_resolved = project_dir.resolve()

        # Detach explicitly known mounts first
        for rel_m in mounts:
            dst = worktree_path / Path(*rel_m.split("/"))
            if is_link_or_junction(dst):
                detach_link(dst)

        # Defensive sweep: detach any remaining symlink/junction inside worktree pointing outside worktree
        if worktree_path.is_dir():
            _detach_outward_links(worktree_path, wt_resolved, proj_resolved)

        # Remove .grove_pyshim directory if present
        shim_dir = worktree_path / PYSHIM_DIRNAME
        if is_link_or_junction(shim_dir) or shim_dir.exists():
            safe_rmtree_non_link(shim_dir)

    def _write_pyshim(self, *, project_dir: Path, worktree_path: Path) -> None:
        shim_dir = worktree_path / PYSHIM_DIRNAME
        shim_dir.mkdir(parents=True, exist_ok=True)
        code = render_sitecustomize_source(project_dir=project_dir, worktree_path=worktree_path)
        _atomic_write_bytes(shim_dir / "sitecustomize.py", code.encode("utf-8"))

    def ensure_git_exclude(self, project_dir: Path, entries: Sequence[str]) -> tuple[str, ...]:
        """Idempotently append missing entries to ``<git_common_dir>/info/exclude`` without touching ``.gitignore``."""
        proj = Path(project_dir).resolve()
        common_dir = resolve_git_common_dir(proj)
        exclude_path = common_dir / "info" / "exclude"
        exclude_path.parent.mkdir(parents=True, exist_ok=True)

        existing_text = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
        existing_entries = {
            line.strip()
            for line in existing_text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }

        normalized: list[str] = []
        to_append: list[str] = []
        for raw in entries:
            if not isinstance(raw, str):
                raise TypeError(f"Git exclude entry must be str, got {type(raw).__name__}")
            cleaned = raw.strip()
            if not cleaned:
                continue
            if "\n" in cleaned or "\r" in cleaned or "\x00" in cleaned:
                raise ValueError(f"Invalid characters in git exclude entry: {raw!r}")
            if cleaned not in normalized:
                normalized.append(cleaned)
            if cleaned not in existing_entries:
                existing_entries.add(cleaned)
                to_append.append(cleaned)

        if to_append:
            prefix = existing_text
            if prefix and not prefix.endswith("\n"):
                prefix += "\n"
            updated_bytes = (prefix + "\n".join(to_append) + "\n").encode("utf-8")
            _atomic_write_bytes(exclude_path, updated_bytes)

        return tuple(normalized)

    def capture_root_snapshot(
        self,
        project_dir: Path,
        run_id: str,
        *,
        mounts: Sequence[str] | None = None,
    ) -> str:
        """Capture exact working tree state (including dirty & untracked files) into ``refs/grove/<run_id>/root``."""
        proj = Path(project_dir).resolve()
        clean_run_id = validate_ref_segment(run_id, field_name="run_id")
        effective_mounts = (
            tuple(_normalize_mount_subpath(m) for m in mounts)
            if mounts is not None
            else self._discover_configured_mounts(proj)
        )
        return commit_root_snapshot(SnapshotRef(proj=proj, run_id=clean_run_id), mounts=effective_mounts)

    def prepare_worktree(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        spec: WorkdirSpec,
        root_commit: str,
        mounts: Sequence[str] = (),
        python_editable_redirect: bool = False,
    ) -> Path:
        """Checkout detached worktree ``.grove/wt/<run_id>/<task_id>``, attach mounts, and inject PEP 660 shim."""
        proj = Path(project_dir).resolve()
        clean_run_id = validate_ref_segment(run_id, field_name="run_id")
        clean_task_id = validate_ref_segment(task_id, field_name="task_id")
        parsed_spec = spec if isinstance(spec, WorkdirSpec) else WorkdirSpec.from_mapping(spec)

        # Ensure /.grove/ and /.grove_pyshim/ are excluded in .git/info/exclude so active
        # worktrees never pollute git status
        self.ensure_git_exclude(proj, ("/.grove/", f"/{PYSHIM_DIRNAME}/"))

        base_sha = resolve_base_commit(
            SnapshotRef(proj=proj, run_id=clean_run_id),
            spec=parsed_spec,
            root_commit=root_commit,
        )

        wt_path = (proj / ".grove" / "wt" / clean_run_id / clean_task_id).resolve()
        if wt_path.exists() or is_link_or_junction(wt_path):
            prev_mounts, _ = self._load_worktree_meta(
                project_dir=proj,
                run_id=clean_run_id,
                task_id=clean_task_id,
                worktree_path=wt_path,
            )
            self._detach_mounts_and_shim(project_dir=proj, worktree_path=wt_path, mounts=prev_mounts)
            run_git(proj, ("worktree", "remove", "--force", str(wt_path)), check=False)
            if wt_path.exists() or is_link_or_junction(wt_path):
                safe_rmtree_non_link(wt_path)
            run_git(proj, ("worktree", "prune"), check=False)

        wt_path.parent.mkdir(parents=True, exist_ok=True)
        run_git(proj, ("worktree", "add", "--detach", str(wt_path), base_sha))

        normalized_mounts = self._attach_mounts(project_dir=proj, worktree_path=wt_path, mounts=mounts)
        if python_editable_redirect:
            self._write_pyshim(project_dir=proj, worktree_path=wt_path)

        self._save_worktree_meta(
            project_dir=proj,
            run_id=clean_run_id,
            task_id=clean_task_id,
            worktree_path=wt_path,
            mounts=normalized_mounts,
            python_editable_redirect=python_editable_redirect,
        )
        return wt_path

    def finalize_worktree(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        worktree_path: Path,
        base_commit: str,
        patch_out_path: Path,
        parent_task_id: str | None = None,
        ref_task_ids: Sequence[str] = (),
        mounts: Sequence[str] = (),
    ) -> CommitSnapshot:
        """Commit clean worktree snapshot into ``refs/grove/<run_id>/<task_id>`` and write unified binary diff."""
        proj = Path(project_dir).resolve()
        clean_run_id = validate_ref_segment(run_id, field_name="run_id")
        clean_task_id = validate_ref_segment(task_id, field_name="task_id")
        wt_path = Path(worktree_path).resolve()
        patch_target = Path(patch_out_path)

        if not wt_path.is_dir():
            raise WorkspaceError(f"Worktree directory does not exist: {wt_path}")

        base_sha = run_git(proj, ("rev-parse", "--verify", f"{base_commit.strip()}^{{commit}}")).stdout.strip()

        recorded_mounts, recorded_redirect = self._load_worktree_meta(
            project_dir=proj,
            run_id=clean_run_id,
            task_id=clean_task_id,
            worktree_path=wt_path,
        )
        had_pyshim = recorded_redirect or (wt_path / PYSHIM_DIRNAME / "sitecustomize.py").is_file()
        all_mounts = _merge_mount_names(recorded_mounts, mounts)
        norm_parent_tid, norm_ref_tids = _normalize_parent_and_refs(parent_task_id, ref_task_ids)

        self._detach_mounts_and_shim(project_dir=proj, worktree_path=wt_path, mounts=all_mounts)
        try:
            ref_name, head_sha = commit_task_snapshot(
                SnapshotRef(proj=proj, run_id=clean_run_id),
                wt_path=wt_path,
                base_sha=base_sha,
                task_id=clean_task_id,
                ref_task_ids=norm_ref_tids,
                mounts=all_mounts,
            )

            diff_bytes = run_git_bytes(proj, ("diff", "--binary", base_sha, head_sha)).stdout
            _atomic_write_bytes(patch_target, diff_bytes)

            names_raw = run_git(proj, ("diff", "--name-only", "-z", base_sha, head_sha)).stdout
            changed_files = tuple(entry for entry in names_raw.split("\x00") if entry)
            diff_stat = run_git(proj, ("diff", "--shortstat", base_sha, head_sha)).stdout.strip()
        finally:
            # Always restore mounts and pyshim on worktree_path so downstream script tasks (cwd="task:<id>") work
            if wt_path.is_dir():
                self._attach_mounts(project_dir=proj, worktree_path=wt_path, mounts=all_mounts)
                if had_pyshim:
                    self._write_pyshim(project_dir=proj, worktree_path=wt_path)

        return CommitSnapshot(
            run_id=clean_run_id,
            task_id=clean_task_id,
            ref_name=ref_name,
            base_commit=base_sha,
            head_commit=head_sha,
            parent_task_id=norm_parent_tid,
            ref_task_ids=tuple(norm_ref_tids),
            changed_files=changed_files,
            diff_stat=diff_stat,
            patch_path=patch_target,
        )

    def prune_unreferenced(
        self,
        *,
        project_dir: Path,
        run_id: str,
        referenced_task_ids: frozenset[str] | Iterable[str],
    ) -> list[str]:
        """Remove unreferenced ``.grove/wt/<run_id>/<tid>`` checkouts while preserving ``refs/grove/<run_id>/*``."""
        proj = Path(project_dir).resolve()
        clean_run_id = validate_ref_segment(run_id, field_name="run_id")
        run_wt_root = proj / ".grove" / "wt" / clean_run_id
        if not run_wt_root.is_dir():
            return []

        keep_ids: set[str] = set()
        for raw_id in referenced_task_ids:
            if not isinstance(raw_id, str):
                continue
            tid = raw_id.strip()
            if tid.startswith("task:"):
                tid = tid[len("task:") :].strip()
            if tid:
                keep_ids.add(tid)

        pruned: list[str] = []
        for entry in sorted(run_wt_root.iterdir(), key=lambda p: p.name):
            if entry.name.startswith("."):
                continue
            tid = entry.name
            if tid in keep_ids:
                continue

            wt_resolved = entry.resolve()
            recorded_mounts, _ = self._load_worktree_meta(
                project_dir=proj,
                run_id=clean_run_id,
                task_id=tid,
                worktree_path=entry,
            )
            self._detach_mounts_and_shim(project_dir=proj, worktree_path=entry, mounts=recorded_mounts)
            run_git(proj, ("worktree", "remove", "--force", str(entry)), check=False)
            if entry.exists() or is_link_or_junction(entry):
                safe_rmtree_non_link(entry)

            meta_file = self._meta_file_path(proj, clean_run_id, tid)
            meta_file.unlink(missing_ok=True)
            self._recorded_mounts.pop(wt_resolved, None)
            self._recorded_redirect.pop(wt_resolved, None)
            pruned.append(tid)

        if pruned:
            run_git(proj, ("worktree", "prune"), check=False)

        # Clean up empty .meta and run_wt_root directories if all worktrees were pruned
        meta_dir = run_wt_root / _WT_META_DIRNAME
        if meta_dir.is_dir() and not any(meta_dir.iterdir()):
            meta_dir.rmdir()
        if run_wt_root.is_dir() and not any(run_wt_root.iterdir()):
            run_wt_root.rmdir()

        return pruned

    def apply_snapshot(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        branch: str | None = None,
        patch_out: Path | None = None,
        in_place: bool = False,
        force: bool = False,
        checkout: bool = False,
    ) -> Path | str:
        """Export unified diff patch, create/checkout a Git branch, or apply snapshot files in-place."""
        proj = Path(project_dir).resolve()
        clean_run_id = validate_ref_segment(run_id, field_name="run_id")
        raw_tid = task_id.strip() if isinstance(task_id, str) else ""
        if raw_tid.startswith("task:"):
            raw_tid = raw_tid[len("task:") :].strip()
        clean_task_id = validate_ref_segment(raw_tid, field_name="task_id")

        if checkout and branch is None:
            raise ValueError("--checkout requires --branch <name>")

        target_ref = f"refs/grove/{clean_run_id}/{clean_task_id}"
        head_proc = run_git(proj, ("rev-parse", "--verify", f"{target_ref}^{{commit}}"), check=False)
        if head_proc.returncode != 0:
            raise WorkspaceError(f"Snapshot ref {target_ref!r} not found in {proj}")
        head_sha = head_proc.stdout.strip()
        base_sha = snapshot_base_commit(SnapshotRef(proj=proj, run_id=clean_run_id), head_sha=head_sha)

        clean_branch = _create_snapshot_branch(proj, branch, head_sha, force=force, checkout=checkout)
        applied_paths = (
            _apply_snapshot_files_in_place(proj, base_sha=base_sha, head_sha=head_sha, force=force)
            if in_place
            else []
        )

        if patch_out is not None:
            out_path = Path(patch_out).resolve()
            diff_bytes = run_git_bytes(proj, ("diff", "--binary", base_sha, head_sha)).stdout
            _atomic_write_bytes(out_path, diff_bytes)
            return out_path
        if in_place:
            if not applied_paths:
                return f"No file changes to apply from {clean_run_id}/{clean_task_id}"
            return (
                f"Applied {len(applied_paths)} file(s) in-place from {clean_run_id}/{clean_task_id}: "
                f"{', '.join(applied_paths)}"
            )
        if clean_branch is not None:
            return clean_branch

        diff_bytes = run_git_bytes(proj, ("diff", "--binary", base_sha, head_sha)).stdout
        return diff_bytes.decode("utf-8", errors="replace")


def _create_snapshot_branch(
    proj: Path,
    branch: str | None,
    head_sha: str,
    *,
    force: bool,
    checkout: bool,
) -> str | None:
    if branch is None:
        return None
    if not isinstance(branch, str) or not branch.strip() or branch.strip().startswith("-"):
        raise ValueError(f"Invalid branch name: {branch!r}")
    clean_branch = branch.strip()
    chk = run_git(proj, ("check-ref-format", "--branch", clean_branch), check=False)
    if chk.returncode != 0:
        raise ValueError(f"Invalid Git branch name: {branch!r}")
    branch_args = ("branch", "-f", clean_branch, head_sha) if force else ("branch", clean_branch, head_sha)
    run_git(proj, branch_args)
    if checkout:
        co_args = ("checkout", "-f", clean_branch) if force else ("checkout", clean_branch)
        run_git(proj, co_args)
    return clean_branch


def _diff_snapshot_entries(proj: Path, base_sha: str, head_sha: str) -> list[tuple[str, str]]:
    ns_bytes = run_git_bytes(proj, ("diff", "--name-status", "-z", "--no-renames", base_sha, head_sha)).stdout
    tokens = [tok.decode("utf-8", errors="surrogateescape") for tok in ns_bytes.split(b"\x00") if tok]
    entries: list[tuple[str, str]] = []
    for idx in range(0, len(tokens) - 1, 2):
        st_code, rel_p = tokens[idx][:1], tokens[idx + 1]
        if not (proj / rel_p).resolve().is_relative_to(proj):
            raise WorkspaceError(f"Snapshot path escapes project root: {rel_p!r}")
        rel_parts = Path(rel_p).parts
        if rel_parts and rel_parts[0] in (".git", ".grove", PYSHIM_DIRNAME):
            continue
        entries.append((st_code, rel_p))
    return entries


def _verify_in_place_clean(
    proj: Path,
    entries: Sequence[tuple[str, str]],
    *,
    base_sha: str,
    head_sha: str,
) -> None:
    for st_code, rel_p in entries:
        target_p = proj / rel_p
        if not target_p.exists():
            continue
        if st_code == "A":
            head_blob = run_git_bytes(proj, ("show", f"{head_sha}:{rel_p}")).stdout
            if not target_p.is_file() or target_p.read_bytes() != head_blob:
                raise WorkspaceError(
                    f"Refusing to overwrite existing local file {rel_p!r}; pass --force to overwrite"
                )
        else:
            base_res = run_git_bytes(proj, ("show", f"{base_sha}:{rel_p}"), check=False)
            if base_res.returncode != 0:
                continue
            # A clean Windows checkout may have CRLF where the stored blob has LF.
            actual = target_p.read_bytes() if target_p.is_file() else None
            if actual == base_res.stdout:
                continue
            checkout = run_git_bytes(proj, ("cat-file", "--filters", f"{base_sha}:{rel_p}")).stdout
            if actual != checkout:
                raise WorkspaceError(
                    f"Refusing to overwrite locally modified file {rel_p!r}; pass --force to overwrite"
                )


def _apply_snapshot_files_in_place(
    proj: Path,
    *,
    base_sha: str,
    head_sha: str,
    force: bool,
) -> list[str]:
    entries = _diff_snapshot_entries(proj, base_sha, head_sha)
    if not force:
        _verify_in_place_clean(proj, entries, base_sha=base_sha, head_sha=head_sha)
    applied_paths: list[str] = []
    for st_code, rel_p in entries:
        target_p = proj / rel_p
        if st_code == "D":
            target_p.unlink(missing_ok=True)
            applied_paths.append(f"-{rel_p}")
        else:
            blob = run_git_bytes(proj, ("show", f"{head_sha}:{rel_p}")).stdout
            _atomic_write_bytes(target_p, blob)
            ls_line = run_git(proj, ("ls-tree", head_sha, "--", rel_p), check=False).stdout.strip()
            if ls_line.startswith("100755") and os.name != "nt":
                os.chmod(target_p, 0o755)
            applied_paths.append(rel_p)
    return applied_paths


__all__ = [
    "WorkspaceError",
    "WorkspaceManager",
    "build_worktree_pythonpath",
]
