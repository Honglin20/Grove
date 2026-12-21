"""The permanent snapshot DAG of a run: the root and task snapshots a temporary index commits under
`refs/grove/<run_id>/`, the base commit a worktree branches from, and the pathspecs a temporary index
must exclude so Grove's own state is never committed."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from grove.runtime._contracts import WorkdirSpec
from grove.runtime._workspace_git import (
    WorkspaceError,
    resolve_git_index_path,
    run_git,
    validate_ref_segment,
)
from grove.runtime._workspace_links import is_link_or_junction
from grove.runtime._workspace_python import PYSHIM_DIRNAME


@dataclass(frozen=True, slots=True)
class SnapshotRef:
    """The project repository a run's snapshot DAG lives in, and the run's slice of its ``refs/grove/`` namespace."""

    proj: Path
    run_id: str

    @property
    def root_ref(self) -> str:
        """The permanent ref the run's root snapshot is committed under."""
        return f"refs/grove/{self.run_id}/root"

    def task_ref(self, task_id: str) -> str:
        """The permanent ref a task snapshot of this run is committed under."""
        return f"refs/grove/{self.run_id}/{task_id}"


def _unignored_exclude_pathspecs(repo_dir: Path, rel_paths: Sequence[str]) -> list[str]:
    """``:(exclude)`` pathspecs for the paths that are on disk and neither ignored nor tracked.

    Git refuses ``git add -A -- . :(exclude)x`` when ``x`` is tracked and ignored at the same time.
    Such a path is left to the ``git rm --cached`` of the snapshot instead, which drops it from
    the temporary index either way.
    """
    specs: list[str] = []
    for rel in rel_paths:
        disk_target = repo_dir / Path(*rel.split("/"))
        if not disk_target.exists() and not is_link_or_junction(disk_target):
            continue
        ignored = run_git(repo_dir, ("check-ignore", "-q", rel), check=False).returncode == 0
        tracked = bool(run_git(repo_dir, ("ls-files", "--", rel), check=False).stdout.strip())
        if not ignored and not tracked:
            specs.append(f":(exclude){rel}")
    return specs


def snapshot_base_commit(ref: SnapshotRef, *, head_sha: str) -> str:
    """The commit a snapshot's diff is taken against: the run's root, the parent, or the empty tree."""
    root_proc = run_git(ref.proj, ("rev-parse", "--verify", f"{ref.root_ref}^{{commit}}"), check=False)
    if root_proc.returncode == 0 and root_proc.stdout.strip():
        return root_proc.stdout.strip()

    parent_proc = run_git(ref.proj, ("rev-parse", "--verify", f"{head_sha}^1"), check=False)
    if parent_proc.returncode == 0 and parent_proc.stdout.strip():
        return parent_proc.stdout.strip()

    # Git canonical empty tree SHA-1
    empty_tree = run_git(
        ref.proj, ("hash-object", "-t", "tree", "/dev/null" if os.name != "nt" else "NUL"), check=False
    ).stdout.strip()
    return empty_tree or "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def resolve_base_commit(ref: SnapshotRef, *, spec: WorkdirSpec, root_commit: str) -> str:
    """The commit a worktree branches from: the run's root snapshot, a task snapshot, or an explicit ref."""
    from_ref = spec.from_ref.strip()
    if from_ref == "HEAD":
        candidate = root_commit.strip() if root_commit and root_commit.strip() else ref.root_ref
        proc = run_git(ref.proj, ("rev-parse", "--verify", f"{candidate}^{{commit}}"), check=False)
        if proc.returncode != 0:
            raise WorkspaceError(f"Root commit {candidate!r} not found in {ref.proj}")
        return proc.stdout.strip()

    if from_ref.startswith("task:"):
        raw_tid = from_ref[len("task:") :].strip()
        clean_tid = validate_ref_segment(raw_tid, field_name="spec.from_ref task_id")
        task_ref = ref.task_ref(clean_tid)
        proc = run_git(ref.proj, ("rev-parse", "--verify", f"{task_ref}^{{commit}}"), check=False)
        if proc.returncode != 0:
            raise WorkspaceError(f"Task snapshot ref {task_ref!r} does not exist in {ref.proj}")
        return proc.stdout.strip()

    if from_ref.startswith("-"):
        raise ValueError(f"Invalid git ref in WorkdirSpec.from_ref: {from_ref!r}")

    proc = run_git(ref.proj, ("rev-parse", "--verify", f"{from_ref}^{{commit}}"), check=False)
    if proc.returncode != 0:
        raise WorkspaceError(f"Git ref {from_ref!r} could not be resolved in {ref.proj}")
    return proc.stdout.strip()


def commit_root_snapshot(ref: SnapshotRef, *, mounts: Sequence[str]) -> str:
    """Capture exact working tree state (including dirty & untracked files) into the run's root ref.

    The real index is copied to a temporary one so ``HEAD``, ``.git/index`` and ``git status`` stay
    untouched; untracked mount directories are excluded from what the snapshot hashes.
    """
    # Exclude untracked mount directories from being hashed into the root snapshot
    untracked_mounts: list[str] = []
    for rel_m in mounts:
        tracked_out = run_git(ref.proj, ("ls-files", "--", rel_m)).stdout.strip()
        if not tracked_out:
            untracked_mounts.append(rel_m)

    real_index = resolve_git_index_path(ref.proj)

    with tempfile.TemporaryDirectory(prefix="grove-root-idx-") as tmp_dir:
        tmp_index = Path(tmp_dir) / "index"
        if real_index.is_file():
            shutil.copy2(real_index, tmp_index)

        idx_env = {"GIT_INDEX_FILE": str(tmp_index)}
        exclude_candidates = [".grove", PYSHIM_DIRNAME, *untracked_mounts]
        exclude_specs = _unignored_exclude_pathspecs(ref.proj, exclude_candidates)
        add_args: list[str] = ["add", "-A", "--", ".", *exclude_specs]
        run_git(ref.proj, add_args, extra_env=idx_env)

        run_git(
            ref.proj,
            ("rm", "--cached", "-r", "--ignore-unmatch", "--", *exclude_candidates),
            extra_env=idx_env,
        )

        tree_sha = run_git(ref.proj, ("write-tree",), extra_env=idx_env).stdout.strip()

        head_proc = run_git(ref.proj, ("rev-parse", "--verify", "HEAD^{commit}"), check=False)
        commit_args: list[str] = ["commit-tree", tree_sha]
        if head_proc.returncode == 0 and head_proc.stdout.strip():
            commit_args.extend(("-p", head_proc.stdout.strip()))
        commit_args.extend(("-m", f"grove root snapshot ({ref.run_id})"))

        root_sha = run_git(ref.proj, commit_args, extra_env=idx_env).stdout.strip()

    run_git(ref.proj, ("update-ref", ref.root_ref, root_sha))
    return root_sha


def commit_task_snapshot(
    ref: SnapshotRef,
    *,
    wt_path: Path,
    base_sha: str,
    task_id: str,
    ref_task_ids: Sequence[str],
    mounts: Sequence[str],
) -> tuple[str, str]:
    """Commit the worktree's tree through a temporary index under the task's permanent ref.

    The parents are the base commit plus every referenced task snapshot that exists; the mounts and
    Grove's own directories are reset out of the index. Returns the ref name and the new commit.
    """
    with tempfile.TemporaryDirectory(prefix="grove-wt-idx-") as tmp_dir:
        tmp_index = Path(tmp_dir) / "index"
        idx_env = {"GIT_INDEX_FILE": str(tmp_index)}

        run_git(wt_path, ("read-tree", base_sha), extra_env=idx_env)
        wt_exclude_specs = _unignored_exclude_pathspecs(wt_path, (".grove", PYSHIM_DIRNAME))
        run_git(
            wt_path,
            ("add", "-A", "--", ".", *wt_exclude_specs),
            extra_env=idx_env,
        )
        run_git(
            wt_path,
            ("rm", "--cached", "-r", "--ignore-unmatch", "--", ".grove", PYSHIM_DIRNAME),
            extra_env=idx_env,
        )
        for rel_m in mounts:
            run_git(wt_path, ("reset", "-q", base_sha, "--", rel_m), extra_env=idx_env)

        tree_sha = run_git(wt_path, ("write-tree",), extra_env=idx_env).stdout.strip()

        parent_shas: list[str] = [base_sha]
        for rtid in ref_task_ids:
            ref_proc = run_git(
                ref.proj,
                ("rev-parse", "--verify", f"{ref.task_ref(rtid)}^{{commit}}"),
                check=False,
            )
            if ref_proc.returncode == 0:
                r_sha = ref_proc.stdout.strip()
                if r_sha and r_sha not in parent_shas:
                    parent_shas.append(r_sha)

        commit_args: list[str] = ["commit-tree", tree_sha]
        for p_sha in parent_shas:
            commit_args.extend(("-p", p_sha))
        commit_args.extend(("-m", f"grove task snapshot ({ref.run_id}/{task_id})"))

        head_sha = run_git(wt_path, commit_args, extra_env=idx_env).stdout.strip()

    ref_name = ref.task_ref(task_id)
    run_git(ref.proj, ("update-ref", ref_name, head_sha))
    return ref_name, head_sha


__all__ = [
    "SnapshotRef",
    "commit_root_snapshot",
    "commit_task_snapshot",
    "resolve_base_commit",
    "snapshot_base_commit",
]
