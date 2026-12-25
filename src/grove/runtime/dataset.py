"""Domain-agnostic dataset collection orchestrator (``DatasetIngestor``)."""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import json
import os
import secrets
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from grove.api import ArtifactSource, CollectionIssue, CollectRecord
from grove.runtime._dataset_schema import (
    CodeSpec,
    DatasetConfig,
    parse_dataset_config,
    validate_record_fields,
)
from grove.runtime._dataset_store import (
    CommitRecordInput,
    StagedCode,
    StagedSlot,
    commit_staged_record,
    ensure_dataset_initialized,
    inspect_dataset_stats,
    rebuild_dataset_jsonl_index,
    record_issues_and_quarantine,
    stage_one_slot,
    verify_dataset_integrity,
)
from grove.runtime._workspace_git import run_git, run_git_bytes
from grove.runtime.store import SQLiteStore
from grove.spec import ArtifactKind, CodeCaptureMode, deliverable_rel_path


@dataclass(frozen=True, slots=True)
class RunIngestScope:
    """Immutable run context used by ``DatasetIngestor`` outside the SQLite write lock."""

    project_dir: Path
    run_dir: Path
    run_id: str
    method_name: str
    seed: int
    root_commit: str | None
    dataset_cfg: DatasetConfig


def _matches_any_glob(rel_posix: str, patterns: Sequence[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(rel_posix, pat):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(rel_posix, pat[3:]):
            return True
    return False


def _select_git_paths(all_paths: Sequence[str], changed_paths: Sequence[str], spec: CodeSpec) -> list[str]:
    if spec.mode in (CodeCaptureMode.NONE, CodeCaptureMode.PATCH_ONLY):
        return []
    if spec.mode is CodeCaptureMode.CHANGED_AND_PATCH:
        candidates = list(changed_paths) if not spec.include else [
            p for p in all_paths if p in changed_paths or _matches_any_glob(p, spec.include)
        ]
    elif spec.mode is CodeCaptureMode.INCLUDE_GLOBS:
        candidates = (
            [p for p in all_paths if _matches_any_glob(p, spec.include)]
            if spec.include
            else list(changed_paths)
        )
    else:
        candidates = list(all_paths)
    return [p for p in sorted(set(candidates)) if not _matches_any_glob(p, spec.exclude)]


def _compute_code_tree_hash(files: Mapping[str, bytes], fallback_patch: bytes | None) -> str | None:
    if files:
        digest = hashlib.sha256()
        for rel_p in sorted(files):
            f_sha = hashlib.sha256(files[rel_p]).hexdigest()
            digest.update(f"{rel_p}\0{f_sha}\n".encode())
        return digest.hexdigest()
    if fallback_patch:
        return hashlib.sha256(fallback_patch).hexdigest()
    return None


def _extract_git_snapshot_code(
    project_dir: Path,
    run_id: str,
    source_task_id: str,
    root_commit: str | None,
    base_commit_hint: str | None,
    spec: CodeSpec,
) -> StagedCode | None:
    if spec.mode is CodeCaptureMode.NONE:
        return StagedCode()
    task_ref = f"refs/grove/{run_id}/{source_task_id}"
    rev = run_git(project_dir, ("rev-parse", "--verify", f"{task_ref}^{{commit}}"), check=False)
    if rev.returncode != 0 or not rev.stdout.strip():
        return None
    head_sha = rev.stdout.strip()
    base_sha = base_commit_hint
    if not base_sha:
        p_proc = run_git(project_dir, ("rev-parse", "--verify", f"{head_sha}^1"), check=False)
        base_sha = p_proc.stdout.strip() if p_proc.returncode == 0 and p_proc.stdout.strip() else root_commit

    patch_bytes: bytes | None = None
    changed_paths: list[str] = []
    if base_sha:
        patch_bytes = run_git_bytes(project_dir, ("diff", "--binary", base_sha, head_sha)).stdout
        names_out = run_git(project_dir, ("diff", "--name-only", base_sha, head_sha), check=False).stdout
        changed_paths = [ln.strip() for ln in names_out.splitlines() if ln.strip()]

    root_patch: bytes | None = None
    if root_commit and root_commit != base_sha:
        r_names = run_git(project_dir, ("diff", "--name-only", root_commit, head_sha), check=False).stdout
        for ln in r_names.splitlines():
            if ln.strip() and ln.strip() not in changed_paths:
                changed_paths.append(ln.strip())
        if spec.save_root_patch or not patch_bytes:
            computed_root_patch = run_git_bytes(project_dir, ("diff", "--binary", root_commit, head_sha)).stdout
            if spec.save_root_patch:
                root_patch = computed_root_patch
            if not patch_bytes:
                patch_bytes = computed_root_patch

    ls_out = run_git(project_dir, ("ls-tree", "-r", "--name-only", head_sha), check=False).stdout
    all_paths = [ln.strip() for ln in ls_out.splitlines() if ln.strip()]
    selected = _select_git_paths(all_paths, changed_paths, spec)
    files: dict[str, bytes] = {}
    for rel_p in selected:
        cat = run_git_bytes(project_dir, ("show", f"{head_sha}:{rel_p}"), check=False)
        if cat.returncode == 0:
            files[rel_p] = cat.stdout
    return StagedCode(
        source_commit=head_sha,
        base_commit=base_sha,
        root_commit=root_commit,
        code_tree_sha256=_compute_code_tree_hash(files, patch_bytes),
        files=files,
        patch_bytes=patch_bytes,
        root_patch_bytes=root_patch,
    )


def _extract_fallback_task_code(run_dir: Path, source_task_id: str, deliverables: Sequence[Any]) -> StagedCode:
    tdir = run_dir / "tasks" / source_task_id
    files: dict[str, bytes] = {}
    for entry in deliverables:
        rel_d = deliverable_rel_path(entry).strip()
        if not rel_d:
            continue
        fp = tdir / rel_d
        if fp.is_file() and not fp.is_symlink():
            files[rel_d] = fp.read_bytes()
    patch_p = tdir / "patch.diff"
    patch_b = patch_p.read_bytes() if patch_p.is_file() else None
    return StagedCode(
        code_tree_sha256=_compute_code_tree_hash(files, patch_b),
        files=files,
        patch_bytes=patch_b,
    )


def _resolve_artifact_source_path(
    scope: RunIngestScope,
    store: SQLiteStore,
    rec: CollectRecord,
    default_task_id: str | None,
    src: ArtifactSource,
) -> Path | None:
    if src.origin == "base_dir" and src.base_dir:
        base_p = Path(src.base_dir)
        if not base_p.is_absolute():
            base_p = scope.run_dir / base_p
        resolved_base = base_p.resolve()
        allowed = (scope.run_dir.resolve(), scope.project_dir.resolve())
        if not any(resolved_base == r or resolved_base.is_relative_to(r) for r in allowed):
            return None
        return resolved_base / src.path
    if src.origin == "work_dir":
        return scope.run_dir / "work" / src.path
    tid = src.task_id or default_task_id or (rec.eval_task_ids[-1] if rec.eval_task_ids else rec.source_task_id)
    if not tid:
        return None
    if src.origin == "worktree":
        t_row = store.get_task(scope.run_id, tid)
        if t_row is not None and t_row.worktree_path:
            return Path(t_row.worktree_path) / src.path
        return None
    tdir = scope.run_dir / "tasks" / tid
    for candidate in (tdir / src.path, tdir / "artifacts" / src.path, tdir / "run-1" / src.path):
        if candidate.exists():
            return candidate
    return tdir / src.path


def _discover_declared_slot_path(
    scope: RunIngestScope,
    rec: CollectRecord,
    default_task_id: str | None,
    target_rel: str,
) -> Path | None:
    basename = Path(target_rel).name
    search_tids = list(dict.fromkeys([*reversed(rec.eval_task_ids), *([default_task_id] if default_task_id else [])]))
    for tid in search_tids:
        tdir = scope.run_dir / "tasks" / tid
        if not tdir.is_dir():
            continue
        run_subdirs = sorted(
            (p for p in tdir.iterdir() if p.is_dir() and p.name.startswith("run-")),
            reverse=True,
        )
        candidates = [
            tdir / target_rel,
            tdir / "artifacts" / basename,
            *(sub / basename for sub in run_subdirs),
            tdir / basename,
        ]
        for cand in candidates:
            if cand.exists():
                return cand
    return None


class DatasetIngestor:
    """Thread- and process-safe dataset archival coordinator."""

    def __init__(self, project_dir: Path, dataset_raw: Mapping[str, Any]) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.cfg = parse_dataset_config(dataset_raw)
        self.dataset_dir = self.cfg.resolve_dir(self.project_dir)

    def ensure_ready(self) -> Path:
        ensure_dataset_initialized(self.dataset_dir, self.cfg)
        return self.dataset_dir

    def relative_to_project(self) -> str | None:
        """Return project-relative POSIX path if ``dataset_dir`` lies inside ``project_dir``."""
        if self.dataset_dir != self.project_dir and self.dataset_dir.is_relative_to(self.project_dir):
            return self.dataset_dir.relative_to(self.project_dir).as_posix()
        return None

    def ingest_records(
        self,
        scope: RunIngestScope,
        store: SQLiteStore,
        records: Sequence[CollectRecord],
        *,
        default_task_id: str | None = None,
    ) -> list[CollectionIssue]:
        """Validate, stage, and atomically commit a batch of ``CollectRecord`` items."""
        if not records or not self.cfg.enabled:
            return []
        self.ensure_ready()
        all_issues: list[CollectionIssue] = []
        for rec in records:
            try:
                rec_issues = self._ingest_single(scope, store, rec, default_task_id=default_task_id)
                all_issues.extend(rec_issues)
            except OSError as exc:
                iss = CollectionIssue(rec.key, "_io", f"Archival I/O error: {exc}")
                all_issues.append(iss)
        return all_issues

    def _ingest_single(
        self,
        scope: RunIngestScope,
        store: SQLiteStore,
        rec: CollectRecord,
        *,
        default_task_id: str | None,
    ) -> list[CollectionIssue]:
        stage_dir = self.dataset_dir / ".staging" / f"tmp-{os.getpid()}-{secrets.token_hex(6)}"
        stage_dir.mkdir(parents=True, exist_ok=True)
        try:
            is_update = rec.merge and self._record_already_exists(scope.run_id, rec.key)
            issues = validate_record_fields(self.cfg, rec.key, rec.fields, is_merge_update=is_update)
            staged_slots, slot_issues = self._stage_record_slots(
                scope, store, rec, default_task_id, stage_dir, is_update
            )
            issues.extend(slot_issues)
            if issues:
                record_issues_and_quarantine(self.dataset_dir, self.cfg, scope.run_id, rec.key, issues, stage_dir)
                return issues
            code = self._extract_code(scope, store, rec.source_task_id)
            merged_fidelity = {**dict(self.cfg.fidelity), **dict(rec.fidelity)}
            commit_staged_record(
                CommitRecordInput(
                    dataset_dir=self.dataset_dir,
                    cfg=self.cfg,
                    run_id=scope.run_id,
                    method_name=scope.method_name,
                    seed=scope.seed,
                    record_key=rec.key,
                    parent_key=rec.parent_key,
                    source_task_id=rec.source_task_id,
                    eval_task_ids=tuple(rec.eval_task_ids),
                    outcome=rec.outcome,
                    tags=tuple(rec.tags),
                    fidelity=merged_fidelity,
                    fields=rec.fields,
                    merge=rec.merge,
                    code=code,
                    staged_slots=staged_slots,
                    stage_dir=stage_dir,
                )
            )
            return []
        finally:
            with contextlib.suppress(OSError):
                shutil.rmtree(stage_dir)

    def _record_already_exists(self, run_id: str, key: str) -> bool:
        db_file = self.dataset_dir / "dataset.db"
        if not db_file.is_file():
            return False
        import sqlite3

        conn = sqlite3.connect(str(db_file), timeout=10.0)
        try:
            row = conn.execute("SELECT 1 FROM records WHERE run_id = ? AND record_key = ?", (run_id, key)).fetchone()
            return row is not None
        finally:
            conn.close()

    def _extract_code(self, scope: RunIngestScope, store: SQLiteStore, source_task_id: str | None) -> StagedCode:
        if not source_task_id or self.cfg.code.mode is CodeCaptureMode.NONE:
            return StagedCode()
        t_row = store.get_task(scope.run_id, source_task_id)
        base_hint = t_row.base_commit if t_row is not None else None
        git_code = _extract_git_snapshot_code(
            scope.project_dir,
            scope.run_id,
            source_task_id,
            scope.root_commit,
            base_hint,
            self.cfg.code,
        )
        if git_code is not None:
            return git_code
        raw_delivs = json.loads(t_row.deliverables_json or "[]") if t_row is not None else []
        delivs = (
            [p for p in (deliverable_rel_path(d).strip() for d in raw_delivs) if p]
            if isinstance(raw_delivs, list)
            else []
        )
        return _extract_fallback_task_code(scope.run_dir, source_task_id, delivs)

    def _stage_record_slots(
        self,
        scope: RunIngestScope,
        store: SQLiteStore,
        rec: CollectRecord,
        default_task_id: str | None,
        stage_dir: Path,
        is_update: bool,
    ) -> tuple[list[StagedSlot], list[CollectionIssue]]:
        staged: list[StagedSlot] = []
        issues: list[CollectionIssue] = []
        allowed_roots = (scope.run_dir, scope.project_dir)
        all_names = list(dict.fromkeys([*self.cfg.artifacts.keys(), *rec.artifacts.keys()]))
        for slot_name in all_names:
            slot_spec = self.cfg.artifacts.get(slot_name)
            provided = rec.artifacts.get(slot_name)
            if provided is None:
                auto_p = (
                    _discover_declared_slot_path(scope, rec, default_task_id, slot_spec.target)
                    if slot_spec is not None
                    else None
                )
                if auto_p is None:
                    if slot_spec is not None and slot_spec.required and not is_update:
                        issues.append(CollectionIssue(rec.key, slot_name, "Required artifact slot not provided"))
                    continue
                eff_spec = slot_spec
                resolved_p: Path | None = auto_p
                is_optional = False
            else:
                src_desc = ArtifactSource.from_value(provided)
                eff_spec = slot_spec or self._ad_hoc_slot(slot_name, src_desc)
                resolved_p = _resolve_artifact_source_path(scope, store, rec, default_task_id, src_desc)
                is_optional = src_desc.optional
            if resolved_p is None or not resolved_p.exists():
                if (eff_spec.required and not is_optional) and not is_update:
                    missing_label = provided.path if isinstance(provided, ArtifactSource) else slot_name
                    issues.append(CollectionIssue(rec.key, slot_name, f"Artifact file missing: {missing_label}"))
                continue
            assert eff_spec is not None
            st_slot, err = stage_one_slot(eff_spec, resolved_p, stage_dir, allowed_roots, self.cfg.cas_threshold_bytes)
            if err is not None:
                issues.append(CollectionIssue(rec.key, slot_name, err))
            elif st_slot is not None:
                staged.append(st_slot)
        return staged, issues

    @staticmethod
    def _ad_hoc_slot(slot_name: str, src: ArtifactSource) -> Any:
        from grove.runtime._dataset_schema import ArtifactSlotSpec

        basename = Path(src.path).name
        target = "report.md" if slot_name == "report" else f"artifacts/{basename}"
        kind = ArtifactKind.TEXT if basename.endswith(".md") else ArtifactKind.BINARY
        return ArtifactSlotSpec(name=slot_name, kind=kind, target=target, required=not src.optional)


def resolve_project_dataset_dir(project_dir: Path) -> Path:
    """Resolve ``run.dataset.dir`` configured in ``<project_dir>/grove.yml``."""
    from grove.runtime._loader_config import load_project_config

    proj = Path(project_dir).resolve()
    proj_cfg = load_project_config(proj)
    if not proj_cfg.dataset or not proj_cfg.dataset.get("dir"):
        raise ValueError("No --dir given and grove.yml has no run.dataset.dir configured")
    return parse_dataset_config(proj_cfg.dataset).resolve_dir(proj)


def sync_run_to_dataset(project_dir: Path, *, run_id: str | None = None) -> dict[str, Any]:
    """Synchronize and rebuild ``index.jsonl`` from ``dataset.db`` for a project's configured dataset."""
    proj = Path(project_dir).resolve()
    ds_raw: Mapping[str, Any] | None = None
    if run_id:
        cfg_file = proj / ".grove" / "runs" / run_id / "config.json"
        if cfg_file.is_file():
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            ds_raw = (cfg.get("run") or {}).get("dataset")
    if ds_raw is None and (proj / "grove.yml").is_file():
        from grove.runtime._loader_config import load_project_config

        ds_raw = load_project_config(proj).dataset
    if not isinstance(ds_raw, Mapping) or not ds_raw.get("dir"):
        raise ValueError(f"No run.dataset.dir configured in {proj}")
    ingestor = DatasetIngestor(proj, ds_raw)
    ds_dir = ingestor.ensure_ready()
    rebuilt = rebuild_dataset_jsonl_index(ds_dir)
    return {
        "dataset_dir": str(ds_dir),
        "synced_records": rebuilt,
    }


__all__ = [
    "DatasetIngestor",
    "RunIngestScope",
    "inspect_dataset_stats",
    "resolve_project_dataset_dir",
    "sync_run_to_dataset",
    "verify_dataset_integrity",
]
