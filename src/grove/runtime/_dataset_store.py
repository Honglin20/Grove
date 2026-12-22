"""Crash-safe CAS blob pool, SQLite WAL index, and JSONL manifest writer for ``run.dataset``."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from grove.api import CollectionIssue, freeze_json_value, thaw_json_value
from grove.runtime._atomic import replace_file
from grove.runtime._dataset_schema import ArtifactSlotSpec, DatasetConfig, check_schema_compatibility
from grove.runtime.locks import named_lock
from grove.runtime.store import write_json_atomic
from grove.spec import ArtifactKind, DedupPolicy, InvalidRecordPolicy

_CLEAN_KEY_RE = re.compile(r"[^a-zA-Z0-9._-]+")

_DATASET_DDL = """
CREATE TABLE IF NOT EXISTS records (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    record_id TEXT NOT NULL UNIQUE,
    run_id TEXT NOT NULL,
    record_key TEXT NOT NULL,
    method_name TEXT NOT NULL,
    outcome TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    parent_key TEXT,
    parent_record_id TEXT,
    source_task_id TEXT,
    source_commit TEXT,
    base_commit TEXT,
    root_commit TEXT,
    code_tree_sha256 TEXT,
    record_rel_dir TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(run_id, record_key)
);
CREATE INDEX IF NOT EXISTS idx_records_code_hash ON records (code_tree_sha256);
CREATE TABLE IF NOT EXISTS blobs (
    sha256 TEXT PRIMARY KEY,
    size_bytes INTEGER NOT NULL,
    rel_path TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS issues (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    record_key TEXT NOT NULL,
    slot TEXT NOT NULL,
    severity TEXT NOT NULL,
    reason TEXT NOT NULL,
    quarantine_rel TEXT,
    created_at REAL NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class StagedCode:
    """Extracted source snapshot ready to place under ``records/<id>/code/``."""

    source_commit: str | None = None
    base_commit: str | None = None
    root_commit: str | None = None
    code_tree_sha256: str | None = None
    files: Mapping[str, bytes] = field(default_factory=dict)
    patch_bytes: bytes | None = None
    root_patch_bytes: bytes | None = None


@dataclass(frozen=True, slots=True)
class StagedSlot:
    """Validated artifact copied into ``.staging/`` with precomputed digest."""

    slot_name: str
    target: str
    kind: ArtifactKind
    staged_path: Path
    sha256: str
    size_bytes: int
    use_cas: bool


def _clean_segment(text: str) -> str:
    cleaned = _CLEAN_KEY_RE.sub("_", text.strip()).strip("_")
    return cleaned[:48] or "item"


def _sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1048576):
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _sha256_directory(root: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    for child in sorted(root.rglob("*")):
        if child.is_file():
            rel = child.relative_to(root).as_posix()
            f_hash, f_size = _sha256_file(child)
            digest.update(f"{rel}\0{f_hash}\n".encode())
            total += f_size
    return digest.hexdigest(), total


def ensure_no_escaping_symlinks(target: Path, allowed_roots: Sequence[Path]) -> str | None:
    """Return an error reason if ``target`` or any nested entry is a symlink escaping ``allowed_roots``."""
    resolved_roots = [r.resolve() for r in allowed_roots]

    def _escapes(candidate: Path) -> bool:
        dest = candidate.resolve(strict=False)
        return not any(dest == root or dest.is_relative_to(root) for root in resolved_roots)

    if target.is_symlink() and _escapes(target):
        return f"Symlink {target} points outside managed run/project roots"
    if target.is_dir():
        for entry in target.rglob("*"):
            if entry.is_symlink() and _escapes(entry):
                return f"Nested symlink {entry} points outside managed run/project roots"
    return None


def _validate_text_payload(slot: ArtifactSlotSpec, text: str) -> str | None:
    if slot.kind is ArtifactKind.TEXT:
        return None
    if slot.kind is ArtifactKind.JSON:
        try:
            freeze_json_value(json.loads(text), path=slot.name)
        except (ValueError, TypeError) as exc:
            return f"Invalid finite JSON: {exc}"
        return None
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < slot.min_lines:
        return f"JSONL line count {len(lines)} < min_lines {slot.min_lines}"
    for idx, ln in enumerate(lines, start=1):
        try:
            freeze_json_value(json.loads(ln), path=f"{slot.name}[{idx}]")
        except (ValueError, TypeError) as exc:
            return f"Invalid finite JSONL at line {idx}: {exc}"
    return None


def validate_staged_slot_content(slot: ArtifactSlotSpec, staged: Path, size_bytes: int) -> str | None:
    """Validate format and minimum bounds on a staged file or directory."""
    if slot.kind is ArtifactKind.DIRECTORY:
        return None if staged.is_dir() else "Expected a directory"
    if not staged.is_file():
        return "Expected a regular file"
    if size_bytes < slot.min_bytes:
        return f"File size {size_bytes} < min_bytes {slot.min_bytes}"
    if slot.kind is ArtifactKind.BINARY:
        return None
    try:
        text = staged.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return f"Invalid UTF-8 text: {exc}"
    return _validate_text_payload(slot, text)


def stage_one_slot(
    slot: ArtifactSlotSpec,
    src_path: Path,
    stage_root: Path,
    allowed_roots: Sequence[Path],
    cas_threshold: int,
) -> tuple[StagedSlot | None, str | None]:
    """Copy ``src_path`` into ``stage_root``, compute SHA-256, and validate typed slot constraints."""
    if not src_path.exists():
        return None, f"Source path does not exist: {src_path}"
    sym_err = ensure_no_escaping_symlinks(src_path, allowed_roots)
    if sym_err is not None:
        return None, sym_err
    dest = stage_root / "slots" / slot.target
    dest.parent.mkdir(parents=True, exist_ok=True)
    if slot.kind is ArtifactKind.DIRECTORY:
        if not src_path.is_dir():
            return None, f"Expected directory for slot {slot.name!r}, got file"
        shutil.copytree(src_path, dest, symlinks=False, dirs_exist_ok=True)
        digest, size_b = _sha256_directory(dest)
        use_cas = False
    else:
        if not src_path.is_file():
            return None, f"Expected regular file for slot {slot.name!r}"
        shutil.copy2(src_path, dest)
        digest, size_b = _sha256_file(dest)
        use_cas = slot.storage == "cas" or (slot.storage == "auto" and size_b >= cas_threshold)
    err = validate_staged_slot_content(slot, dest, size_b)
    if err is not None:
        return None, err
    return StagedSlot(slot.name, slot.target, slot.kind, dest, digest, size_b, use_cas), None


def _open_dataset_db(dataset_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(dataset_dir / "dataset.db"), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(_DATASET_DDL)
    return conn


def ensure_dataset_initialized(dataset_dir: Path, cfg: DatasetConfig) -> None:
    """Initialize ``<dataset_dir>/`` or check schema compatibility against an existing one."""
    dataset_dir.mkdir(parents=True, exist_ok=True)
    schema_path = dataset_dir / "dataset_schema.json"
    with named_lock(dataset_dir / ".dataset.lock"):
        if schema_path.is_file():
            existing = json.loads(schema_path.read_text(encoding="utf-8"))
            check_schema_compatibility(existing, cfg)
        else:
            write_json_atomic(schema_path, cfg.schema_document())
        for sub in ("records", "blobs/sha256", ".staging"):
            (dataset_dir / sub).mkdir(parents=True, exist_ok=True)
        conn = _open_dataset_db(dataset_dir)
        conn.close()


def _link_or_copy_cas_blob(
    dataset_dir: Path,
    conn: sqlite3.Connection,
    slot: StagedSlot,
    dest: Path,
    now: float,
) -> str:
    blob_rel = f"blobs/sha256/{slot.sha256[:2]}/{slot.sha256}"
    blob_abs = dataset_dir / blob_rel
    blob_abs.parent.mkdir(parents=True, exist_ok=True)
    if not blob_abs.is_file():
        replace_file(slot.staged_path, blob_abs)
        with contextlib.suppress(OSError):
            os.chmod(blob_abs, 0o444)
        conn.execute(
            "INSERT OR IGNORE INTO blobs (sha256, size_bytes, rel_path, created_at) VALUES (?, ?, ?, ?)",
            (slot.sha256, slot.size_bytes, blob_rel, now),
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    try:
        os.link(blob_abs, dest)
    except OSError:
        shutil.copy2(blob_abs, dest)
    return blob_rel


def _materialize_code_dir(rec_dir: Path, code: StagedCode) -> dict[str, Any]:
    code_dir = rec_dir / "code"
    summary: dict[str, Any] = {
        "source_commit": code.source_commit,
        "base_commit": code.base_commit,
        "root_commit": code.root_commit,
        "code_tree_sha256": code.code_tree_sha256,
        "file_count": len(code.files),
    }
    if code.patch_bytes is not None:
        code_dir.mkdir(parents=True, exist_ok=True)
        (code_dir / "patch.diff").write_bytes(code.patch_bytes)
        summary["patch"] = "code/patch.diff"
    if code.root_patch_bytes is not None:
        code_dir.mkdir(parents=True, exist_ok=True)
        (code_dir / "root_patch.diff").write_bytes(code.root_patch_bytes)
        summary["root_patch"] = "code/root_patch.diff"
    if code.files:
        files_root = code_dir / "files"
        for rel_p, raw in sorted(code.files.items()):
            out_f = files_root / rel_p
            out_f.parent.mkdir(parents=True, exist_ok=True)
            out_f.write_bytes(raw)
        summary["files_dir"] = "code/files"
    return summary


def _sync_index_jsonl(dataset_dir: Path, conn: sqlite3.Connection) -> None:
    """Rebuild ``index.jsonl`` atomically from authoritative ``dataset.db`` rows."""
    rows = conn.execute("SELECT payload_json FROM records ORDER BY seq ASC").fetchall()
    lines = "".join(f"{row['payload_json']}\n" for row in rows)
    tmp = dataset_dir / f".index.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    tmp.write_text(lines, encoding="utf-8")
    replace_file(tmp, dataset_dir / "index.jsonl")


def rebuild_dataset_jsonl_index(dataset_dir: Path) -> int:
    """Atomically resynchronize ``index.jsonl`` from ``dataset.db`` under ``.dataset.lock``."""
    ds_root = Path(dataset_dir).resolve()
    db_path = ds_root / "dataset.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"Dataset index not found: {db_path}")
    with named_lock(ds_root / ".dataset.lock"):
        conn = _open_dataset_db(ds_root)
        try:
            total = int(conn.execute("SELECT COUNT(*) AS c FROM records").fetchone()["c"])
            _sync_index_jsonl(ds_root, conn)
            return total
        finally:
            conn.close()


@dataclass(frozen=True, slots=True)
class CommitRecordInput:
    """Bundle passed into the short critical section of ``commit_staged_record``."""

    dataset_dir: Path
    cfg: DatasetConfig
    run_id: str
    method_name: str
    seed: int
    record_key: str
    parent_key: str | None
    source_task_id: str | None
    eval_task_ids: tuple[str, ...]
    outcome: str
    tags: tuple[str, ...]
    fidelity: Mapping[str, Any]
    fields: Mapping[str, Any]
    merge: bool
    code: StagedCode
    staged_slots: Sequence[StagedSlot]
    stage_dir: Path


def _place_slots_into_dir(
    dataset_dir: Path,
    conn: sqlite3.Connection,
    target_rec_dir: Path,
    slots: Sequence[StagedSlot],
    now: float,
) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for slot in slots:
        dest = target_rec_dir / slot.target
        dest.parent.mkdir(parents=True, exist_ok=True)
        blob_rel: str | None = None
        if slot.use_cas:
            blob_rel = _link_or_copy_cas_blob(dataset_dir, conn, slot, dest, now)
        elif slot.kind is ArtifactKind.DIRECTORY:
            if dest.exists():
                shutil.rmtree(dest)
            shutil.move(str(slot.staged_path), str(dest))
        else:
            replace_file(slot.staged_path, dest)
        entry: dict[str, Any] = {
            "path": slot.target,
            "kind": str(slot.kind),
            "sha256": slot.sha256,
            "size_bytes": slot.size_bytes,
        }
        if blob_rel is not None:
            entry["blob"] = blob_rel
        meta[slot.slot_name] = entry
    return meta


def commit_staged_record(inp: CommitRecordInput) -> dict[str, Any] | None:
    """Atomically commit a staged record under ``.dataset.lock`` (< 5ms critical section)."""
    now = time.time()
    with named_lock(inp.dataset_dir / ".dataset.lock"):
        conn = _open_dataset_db(inp.dataset_dir)
        try:
            existing = conn.execute(
                "SELECT * FROM records WHERE run_id = ? AND record_key = ?",
                (inp.run_id, inp.record_key),
            ).fetchone()
            if (
                existing is None
                and inp.cfg.dedup_policy is DedupPolicy.SKIP_SAME_CODE
                and inp.code.code_tree_sha256
                and conn.execute(
                    "SELECT 1 FROM records WHERE code_tree_sha256 = ? LIMIT 1",
                    (inp.code.code_tree_sha256,),
                ).fetchone()
            ):
                return None
            parent_rec_id: str | None = None
            if inp.parent_key:
                p_row = conn.execute(
                    "SELECT record_id FROM records WHERE run_id = ? AND record_key = ?",
                    (inp.run_id, inp.parent_key),
                ).fetchone()
                if p_row is not None:
                    parent_rec_id = str(p_row["record_id"])
            payload = _upsert_locked_record(conn, inp, existing, parent_rec_id, now)
            _sync_index_jsonl(inp.dataset_dir, conn)
            return payload
        finally:
            conn.close()


def _upsert_locked_record(
    conn: sqlite3.Connection,
    inp: CommitRecordInput,
    existing: sqlite3.Row | None,
    parent_rec_id: str | None,
    now: float,
) -> dict[str, Any]:
    assemble_dir = inp.stage_dir / "record_build"
    if existing is not None and inp.merge:
        record_id = str(existing["record_id"])
        rec_rel = str(existing["record_rel_dir"])
        prev_payload = json.loads(existing["payload_json"])
        revision = int(existing["revision"]) + 1
        created_at = float(existing["created_at"])
        old_abs = inp.dataset_dir / rec_rel
        if old_abs.is_dir():
            shutil.copytree(old_abs, assemble_dir, symlinks=False)
        else:
            assemble_dir.mkdir(parents=True, exist_ok=True)
    else:
        next_row = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM records").fetchone()
        seq_guess = int(next_row["n"]) if next_row is not None else 1
        record_id = f"{seq_guess:06d}_{_clean_segment(inp.run_id)}_{_clean_segment(inp.record_key)}"
        rec_rel = f"records/{record_id}"
        prev_payload = {}
        revision = 1
        created_at = now
        assemble_dir.mkdir(parents=True, exist_ok=True)

    code_meta = prev_payload.get("code") or {}
    if inp.code.files or inp.code.patch_bytes is not None or not code_meta:
        code_meta = _materialize_code_dir(assemble_dir, inp.code)
    new_slots = _place_slots_into_dir(inp.dataset_dir, conn, assemble_dir, inp.staged_slots, now)
    merged_arts = {**(prev_payload.get("artifacts") or {}), **new_slots}
    merged_fields = {**(prev_payload.get("fields") or {}), **dict(thaw_json_value(inp.fields))}
    merged_fidelity = {**(prev_payload.get("fidelity") or {}), **dict(thaw_json_value(inp.fidelity))}
    merged_tags = sorted(set(prev_payload.get("tags") or ()) | set(inp.tags))

    payload: dict[str, Any] = {
        "record_id": record_id,
        "run_id": inp.run_id,
        "key": inp.record_key,
        "method": inp.method_name,
        "seed": inp.seed,
        "outcome": inp.outcome,
        "revision": revision,
        "record_dir": rec_rel,
        "ancestry": {
            "parent_key": inp.parent_key or (prev_payload.get("ancestry") or {}).get("parent_key"),
            "parent_record_id": parent_rec_id or (prev_payload.get("ancestry") or {}).get("parent_record_id"),
            "source_task_id": inp.source_task_id or (prev_payload.get("ancestry") or {}).get("source_task_id"),
            "eval_task_ids": sorted(
                set((prev_payload.get("ancestry") or {}).get("eval_task_ids") or ()) | set(inp.eval_task_ids)
            ),
        },
        "fidelity": merged_fidelity,
        "tags": merged_tags,
        "fields": merged_fields,
        "code": code_meta,
        "artifacts": merged_arts,
        "created_at": created_at,
        "updated_at": now,
    }
    write_json_atomic(assemble_dir / "record.json", payload)
    final_abs = inp.dataset_dir / rec_rel
    final_abs.parent.mkdir(parents=True, exist_ok=True)
    if final_abs.exists():
        backup = inp.stage_dir / "old_backup"
        os.replace(final_abs, backup)
    os.replace(assemble_dir, final_abs)
    payload_str = json.dumps(payload, ensure_ascii=False)
    code_hash = code_meta.get("code_tree_sha256")
    with conn:
        if existing is not None:
            conn.execute(
                """UPDATE records SET outcome=?, revision=?, parent_key=?, parent_record_id=?,
                   source_task_id=?, source_commit=?, base_commit=?, root_commit=?,
                   code_tree_sha256=?, payload_json=?, updated_at=? WHERE record_id=?""",
                (
                    inp.outcome,
                    revision,
                    payload["ancestry"]["parent_key"],
                    payload["ancestry"]["parent_record_id"],
                    payload["ancestry"]["source_task_id"],
                    code_meta.get("source_commit"),
                    code_meta.get("base_commit"),
                    code_meta.get("root_commit"),
                    code_hash,
                    payload_str,
                    now,
                    record_id,
                ),
            )
        else:
            conn.execute(
                """INSERT INTO records (record_id, run_id, record_key, method_name, outcome, revision,
                   parent_key, parent_record_id, source_task_id, source_commit, base_commit, root_commit,
                   code_tree_sha256, record_rel_dir, payload_json, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record_id,
                    inp.run_id,
                    inp.record_key,
                    inp.method_name,
                    inp.outcome,
                    revision,
                    payload["ancestry"]["parent_key"],
                    payload["ancestry"]["parent_record_id"],
                    payload["ancestry"]["source_task_id"],
                    code_meta.get("source_commit"),
                    code_meta.get("base_commit"),
                    code_meta.get("root_commit"),
                    code_hash,
                    rec_rel,
                    payload_str,
                    created_at,
                    now,
                ),
            )
    return payload


def record_issues_and_quarantine(
    dataset_dir: Path,
    cfg: DatasetConfig,
    run_id: str,
    record_key: str,
    issues: Sequence[CollectionIssue],
    stage_dir: Path | None,
) -> None:
    """Persist validation issues into ``dataset.db`` and optionally preserve partial files under ``quarantine/``."""
    now = time.time()
    q_rel: str | None = None
    with named_lock(dataset_dir / ".dataset.lock"):
        if cfg.on_invalid is InvalidRecordPolicy.QUARANTINE and stage_dir is not None and stage_dir.is_dir():
            q_name = f"{int(now)}_{_clean_segment(run_id)}_{_clean_segment(record_key)}_{secrets.token_hex(3)}"
            q_rel = f"quarantine/{q_name}"
            q_abs = dataset_dir / q_rel
            q_abs.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(stage_dir, q_abs, symlinks=False, dirs_exist_ok=True)
            write_json_atomic(q_abs / "issues.json", [i.to_dict() for i in issues])
        conn = _open_dataset_db(dataset_dir)
        try:
            with conn:
                for iss in issues:
                    conn.execute(
                        """INSERT INTO issues (run_id, record_key, slot, severity, reason, quarantine_rel, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (run_id, record_key, iss.slot, iss.severity, iss.reason, q_rel, now),
                    )
        finally:
            conn.close()


def inspect_dataset_stats(dataset_dir: Path) -> dict[str, Any]:
    """Return record counts, outcome breakdown, unique code count, and blob storage summary."""
    db_path = Path(dataset_dir) / "dataset.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"Dataset index not found: {db_path}")
    conn = _open_dataset_db(Path(dataset_dir))
    try:
        total = int(conn.execute("SELECT COUNT(*) AS c FROM records").fetchone()["c"])
        unique_code = int(
            conn.execute("SELECT COUNT(DISTINCT code_tree_sha256) AS c FROM records WHERE code_tree_sha256 IS NOT NULL")
            .fetchone()["c"]
        )
        by_method = {
            str(r["method_name"]): int(r["c"])
            for r in conn.execute("SELECT method_name, COUNT(*) AS c FROM records GROUP BY method_name").fetchall()
        }
        by_outcome = {
            str(r["outcome"]): int(r["c"])
            for r in conn.execute("SELECT outcome, COUNT(*) AS c FROM records GROUP BY outcome").fetchall()
        }
        b_row = conn.execute("SELECT COUNT(*) AS c, COALESCE(SUM(size_bytes), 0) AS b FROM blobs").fetchone()
        issue_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM issues").fetchone()["c"])
        return {
            "dataset_dir": str(Path(dataset_dir).resolve()),
            "total_records": total,
            "unique_code_trees": unique_code,
            "by_method": by_method,
            "by_outcome": by_outcome,
            "cas_blobs": int(b_row["c"]),
            "cas_bytes": int(b_row["b"]),
            "issue_count": issue_cnt,
        }
    finally:
        conn.close()


def verify_dataset_integrity(dataset_dir: Path) -> dict[str, Any]:
    """Verify ``index.jsonl`` parity, ``record.json`` presence, and artifact SHA-256 digests."""
    ds_root = Path(dataset_dir).resolve()
    db_path = ds_root / "dataset.db"
    if not db_path.is_file():
        raise FileNotFoundError(f"Dataset index not found: {db_path}")
    conn = _open_dataset_db(ds_root)
    errors: list[str] = []
    try:
        rows = conn.execute("SELECT record_id, record_rel_dir, payload_json FROM records ORDER BY seq ASC").fetchall()
    finally:
        conn.close()
    idx_path = ds_root / "index.jsonl"
    raw_idx = idx_path.read_text(encoding="utf-8").splitlines() if idx_path.is_file() else []
    idx_lines = [ln for ln in raw_idx if ln.strip()]
    if len(idx_lines) != len(rows):
        errors.append(f"index.jsonl line count ({len(idx_lines)}) != SQLite record count ({len(rows)})")
    for row in rows:
        rec_dir = ds_root / str(row["record_rel_dir"])
        if not (rec_dir / "record.json").is_file():
            errors.append(f"{row['record_id']}: missing record.json")
            continue
        payload = json.loads(row["payload_json"])
        for slot_name, meta in (payload.get("artifacts") or {}).items():
            target = rec_dir / str(meta["path"])
            if not target.exists():
                errors.append(f"{row['record_id']}: missing artifact {slot_name} ({meta['path']})")
                continue
            digest, _ = _sha256_directory(target) if meta.get("kind") == "directory" else _sha256_file(target)
            if digest != meta.get("sha256"):
                errors.append(f"{row['record_id']}: digest mismatch on {slot_name}")
    return {"ok": not errors, "dataset_dir": str(ds_root), "checked_records": len(rows), "errors": errors}
