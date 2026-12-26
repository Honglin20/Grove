"""Safe task media resolution, deliverable merging, archive bundling, and structured previews."""

from __future__ import annotations

import base64
import csv
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Final

from grove.spec import (
    DELIVERABLE_KINDS,
    MAX_ARCHIVE_MEDIA_BYTES,
    MAX_MEDIA_FILE_BYTES,
    MEDIA_IMAGE_EXTENSIONS,
    deliverable_rel_path,
)

MEDIA_CSP_HEADER: Final[str] = "default-src 'none'; style-src 'unsafe-inline'"

_SAFE_ID_RE: Final[re.Pattern[str]] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")

_MEDIA_MIME_TYPES: Final[dict[str, str]] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}

_TABLE_EXTENSIONS: Final[frozenset[str]] = frozenset({".csv", ".tsv", ".jsonl"})
_MARKDOWN_EXTENSIONS: Final[frozenset[str]] = frozenset({".md", ".markdown"})
_CODE_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".py",
        ".js",
        ".ts",
        ".jsx",
        ".tsx",
        ".mjs",
        ".cjs",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".sh",
        ".bash",
        ".zsh",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".sql",
        ".css",
        ".html",
        ".htm",
        ".xml",
        ".r",
        ".jl",
        ".lua",
        ".diff",
        ".patch",
    }
)

_DEFAULT_INTERNAL_FILES: Final[frozenset[str]] = frozenset(
    {
        "order.md",
        "plan.md",
        "job.log",
        "output.json",
        "patch.diff",
        "execution.json",
        "command.json",
        "research.md",
        "research_spec.json",
        "media.json",
    }
)


class MediaForbiddenError(PermissionError):
    """Raised when a requested media or preview path violates safety or whitelist rules."""


class MediaTooLargeError(ValueError):
    """Raised when a requested media or preview file exceeds the configured byte limit."""


def infer_deliverable_kind(rel_path: str, explicit_kind: str | None = None) -> str:
    """Infer a deliverable kind from an explicit valid value or the file extension."""
    if isinstance(explicit_kind, str):
        cleaned = explicit_kind.strip()
        if cleaned in DELIVERABLE_KINDS:
            return cleaned
    ext = PurePosixPath(rel_path.replace("\\", "/")).suffix.lower()
    if ext in MEDIA_IMAGE_EXTENSIONS:
        return "image"
    if ext in _TABLE_EXTENSIONS:
        return "table"
    if ext == ".json":
        return "json"
    if ext in _MARKDOWN_EXTENSIONS:
        return "markdown"
    if ext in _CODE_EXTENSIONS:
        return "code"
    return "doc"


def _validate_safe_rel_path(raw_path: Any) -> tuple[str, tuple[str, ...]]:
    """Validate a strict POSIX relative path; reject schemes, backslashes, absolutes, and traversal."""
    if not isinstance(raw_path, str) or not raw_path or not raw_path.strip():
        raise MediaForbiddenError("Media path must be a non-empty string")
    if raw_path != raw_path.strip():
        raise MediaForbiddenError(f"Media path cannot have outer whitespace: {raw_path!r}")
    if any(ord(ch) < 32 for ch in raw_path):
        raise MediaForbiddenError(f"Media path contains control characters: {raw_path!r}")
    if "\\" in raw_path:
        raise MediaForbiddenError(f"Backslashes are forbidden in media path: {raw_path!r}")
    if ":" in raw_path:
        raise MediaForbiddenError(f"URL schemes or colons are forbidden in media path: {raw_path!r}")
    if raw_path.startswith("/") or raw_path.endswith("/"):
        raise MediaForbiddenError(f"Media path must be a relative file path: {raw_path!r}")
    parts = raw_path.split("/")
    for part in parts:
        if part in ("", ".", "..") or part != part.strip():
            raise MediaForbiddenError(f"Unsafe media path segment in {raw_path!r}")
    return raw_path, tuple(parts)


def _validate_task_id(task_id: Any) -> str:
    if not isinstance(task_id, str) or not task_id:
        raise MediaForbiddenError("task_id must be a non-empty string")
    if "\x00" in task_id or "/" in task_id or "\\" in task_id or ":" in task_id or ".." in task_id:
        raise MediaForbiddenError(f"Unsafe task_id: {task_id!r}")
    if _SAFE_ID_RE.fullmatch(task_id) is None:
        raise MediaForbiddenError(f"Invalid task_id characters: {task_id!r}")
    return task_id


def _resolve_without_symlinks(root_dir: Path, parts: Sequence[str]) -> Path:
    """Walk every segment below ``root_dir``, rejecting symlinks and root escapes."""
    cur = root_dir
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise MediaForbiddenError(f"Symlink forbidden in path segment: {part!r}")
    resolved_root = root_dir.resolve()
    resolved_target = cur.resolve()
    if resolved_target == resolved_root or not resolved_target.is_relative_to(resolved_root):
        raise MediaForbiddenError("Resolved path escapes allowed directory")
    return resolved_target


def _clean_optional_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def list_task_media_manifest(task_dir: Path) -> list[dict[str, Any]]:
    """Safely read optional ``media.json`` from ``task_dir``."""
    base = Path(task_dir)
    if base.is_symlink() or not base.is_dir():
        return []
    manifest_path = base / "media.json"
    if manifest_path.is_symlink() or not manifest_path.is_file():
        return []
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return []

    raw_items: Any = payload.get("items") if isinstance(payload, Mapping) else payload
    if not isinstance(raw_items, list):
        return []

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        try:
            rel_path, parts = _validate_safe_rel_path(item.get("path"))
            _resolve_without_symlinks(base, parts)
        except MediaForbiddenError:
            continue
        if rel_path in seen:
            continue
        seen.add(rel_path)
        explicit_kind = _clean_optional_str(item.get("kind")) or None
        out.append(
            {
                "path": rel_path,
                "kind": infer_deliverable_kind(rel_path, explicit_kind),
                "label": _clean_optional_str(item.get("label")),
                "caption": _clean_optional_str(item.get("caption")),
            }
        )
    return out


def _make_deliverable_record(
    task_dir: Path,
    rel_raw: str,
    *,
    explicit_kind: str | None,
    label: str,
    caption: str,
    source: str,
) -> dict[str, Any] | None:
    try:
        rel_path, parts = _validate_safe_rel_path(rel_raw)
        target = _resolve_without_symlinks(task_dir, parts)
    except MediaForbiddenError:
        return None
    exists = target.is_file()
    size_bytes = target.stat().st_size if exists else 0
    kind = infer_deliverable_kind(rel_path, explicit_kind)
    ext = PurePosixPath(rel_path).suffix.lower()
    is_image = ext in MEDIA_IMAGE_EXTENSIONS or kind == "image"
    return {
        "path": rel_path,
        "kind": kind,
        "label": label,
        "caption": caption,
        "exists": exists,
        "size_bytes": size_bytes,
        "is_image": is_image,
        "too_large": is_image and exists and size_bytes > MAX_MEDIA_FILE_BYTES,
        "source": source,
    }


def merge_task_deliverables(
    task_dir: Path,
    raw_deliverables: Any,
    *,
    internal_files: frozenset[str] = _DEFAULT_INTERNAL_FILES,
) -> list[dict[str, Any]]:
    """Merge declared ``Task.deliverables``, ``media.json`` entries, and discovered top-level files."""
    base = Path(task_dir)
    if base.is_symlink():
        return []
    manifest_items = list_task_media_manifest(base)
    manifest_by_path = {item["path"]: item for item in manifest_items}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    if isinstance(raw_deliverables, Sequence) and not isinstance(raw_deliverables, (str, bytes)):
        for entry in raw_deliverables:
            rel = deliverable_rel_path(entry).strip()
            if not rel or rel in seen:
                continue
            explicit_kind = _clean_optional_str(entry.get("kind")) if isinstance(entry, Mapping) else ""
            label = _clean_optional_str(entry.get("label")) if isinstance(entry, Mapping) else ""
            caption = _clean_optional_str(entry.get("caption")) if isinstance(entry, Mapping) else ""
            meta = manifest_by_path.get(rel)
            if meta is not None:
                explicit_kind = explicit_kind or meta["kind"]
                label = label or meta["label"]
                caption = caption or meta["caption"]
            record = _make_deliverable_record(
                base,
                rel,
                explicit_kind=explicit_kind or None,
                label=label,
                caption=caption,
                source="declared",
            )
            if record is not None:
                seen.add(record["path"])
                out.append(record)

    for item in manifest_items:
        if item["path"] in seen:
            continue
        record = _make_deliverable_record(
            base,
            item["path"],
            explicit_kind=item["kind"],
            label=item["label"],
            caption=item["caption"],
            source="manifest",
        )
        if record is not None:
            seen.add(record["path"])
            out.append(record)

    if base.is_dir():
        for entry in sorted(base.iterdir(), key=lambda p: p.name):
            name = entry.name
            if name.startswith(".") or name == "media.json" or name in internal_files or name in seen:
                continue
            if entry.is_symlink() or not entry.is_file():
                continue
            record = _make_deliverable_record(
                base,
                name,
                explicit_kind=None,
                label="",
                caption="",
                source="discovered",
            )
            if record is not None:
                seen.add(record["path"])
                out.append(record)
    return out


def resolve_run_media_bytes(
    run_dir: Path,
    task_id: str,
    rel_path: str,
    *,
    max_bytes: int = MAX_MEDIA_FILE_BYTES,
) -> tuple[bytes, str, dict[str, str]]:
    """Validate and read image bytes from ``<run_dir>/tasks/<task_id>/<rel_path>``."""
    safe_tid = _validate_task_id(task_id)
    norm_rel, parts = _validate_safe_rel_path(rel_path)
    ext = PurePosixPath(norm_rel).suffix.lower()
    if ext not in MEDIA_IMAGE_EXTENSIONS:
        raise MediaForbiddenError(f"Unsupported media file extension: {ext!r}")

    target = _resolve_without_symlinks(Path(run_dir), ("tasks", safe_tid, *parts))
    if not target.is_file():
        raise FileNotFoundError(f"Media file not found: {safe_tid}/{norm_rel}")

    size = target.stat().st_size
    if size > max_bytes:
        raise MediaTooLargeError(f"Media file exceeds byte limit ({size} > {max_bytes})")

    data = target.read_bytes()
    if len(data) > max_bytes:
        raise MediaTooLargeError(f"Media file exceeds byte limit ({len(data)} > {max_bytes})")

    headers = {
        "Content-Security-Policy": MEDIA_CSP_HEADER,
        "X-Content-Type-Options": "nosniff",
    }
    return data, _MEDIA_MIME_TYPES[ext], headers


def _task_raw_deliverables(task: Mapping[str, Any]) -> Any:
    if "deliverables" in task and task["deliverables"] is not None:
        return task["deliverables"]
    raw_json = task.get("deliverables_json")
    if isinstance(raw_json, str) and raw_json.strip():
        try:
            return json.loads(raw_json)
        except json.JSONDecodeError:
            return []
    return []


def collect_archive_media(
    run_dir: Path,
    tasks: Sequence[Mapping[str, Any]],
    *,
    max_file_bytes: int = MAX_MEDIA_FILE_BYTES,
    max_total_bytes: int = MAX_ARCHIVE_MEDIA_BYTES,
) -> dict[str, dict[str, Any]]:
    """Bundle safe task image deliverables as data URIs within per-file and archive budgets."""
    base_run = Path(run_dir)
    out: dict[str, dict[str, Any]] = {}
    used_bytes = 0

    for task in tasks:
        task_id = str(task.get("task_id") or task.get("id") or "").strip()
        if not task_id:
            continue
        merged = merge_task_deliverables(base_run / "tasks" / task_id, _task_raw_deliverables(task))
        for item in merged:
            if not item["is_image"] or not item["exists"]:
                continue
            rel = item["path"]
            key = f"{task_id}|{rel}"
            if key in out:
                continue
            size = int(item["size_bytes"])
            if size > max_file_bytes:
                out[key] = {"omitted": "file_too_large", "size_bytes": size}
                continue
            if used_bytes + size > max_total_bytes:
                out[key] = {"omitted": "budget_exceeded", "size_bytes": size}
                continue
            try:
                data, mime, _ = resolve_run_media_bytes(base_run, task_id, rel, max_bytes=max_file_bytes)
            except MediaTooLargeError:
                out[key] = {"omitted": "file_too_large", "size_bytes": size}
                continue
            except (MediaForbiddenError, FileNotFoundError):
                continue
            if used_bytes + len(data) > max_total_bytes:
                out[key] = {"omitted": "budget_exceeded", "size_bytes": len(data)}
                continue
            used_bytes += len(data)
            encoded = base64.b64encode(data).decode("ascii")
            out[key] = {"data_uri": f"data:{mime};base64,{encoded}", "size_bytes": len(data)}
    return out


def _read_csv_preview(target: Path, norm_rel: str, *, delimiter: str, max_rows: int) -> dict[str, Any]:
    columns: list[str] = []
    rows: list[list[str]] = []
    total_rows = 0
    with target.open("r", encoding="utf-8", errors="replace", newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter)
        header = next(reader, None)
        if header is not None:
            columns = list(header)
        for row in reader:
            total_rows += 1
            if len(rows) < max_rows:
                rows.append(list(row))
    return {
        "kind": "table",
        "path": norm_rel,
        "columns": columns,
        "rows": rows,
        "total_rows": total_rows,
        "truncated": total_rows > max_rows,
    }


def _read_jsonl_preview(target: Path, norm_rel: str, *, max_rows: int) -> dict[str, Any]:
    columns: list[str] = []
    col_seen: set[str] = set()
    sampled_objs: list[Mapping[str, Any]] = []
    total_rows = 0

    with target.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            total_rows += 1
            if len(sampled_objs) >= max_rows:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                parsed = {"value": stripped}
            row_map = parsed if isinstance(parsed, Mapping) else {"value": parsed}
            for key in row_map:
                k_str = str(key)
                if k_str not in col_seen:
                    col_seen.add(k_str)
                    columns.append(k_str)
            sampled_objs.append(row_map)

    rows = [[obj.get(col) for col in columns] for obj in sampled_objs]
    return {
        "kind": "table",
        "path": norm_rel,
        "columns": columns,
        "rows": rows,
        "total_rows": total_rows,
        "truncated": total_rows > max_rows,
    }


def read_structured_preview(
    task_dir: Path,
    rel_path: str,
    *,
    max_rows: int = 200,
) -> dict[str, Any]:
    """Read a bounded read-only preview for ``.csv``, ``.tsv``, ``.jsonl``, or ``.json`` deliverables."""
    base = Path(task_dir)
    if base.is_symlink():
        raise MediaForbiddenError("Task directory cannot be a symlink")
    norm_rel, parts = _validate_safe_rel_path(rel_path)
    target = _resolve_without_symlinks(base, parts)
    if not target.is_file():
        raise FileNotFoundError(f"Deliverable not found: {norm_rel}")
    size = target.stat().st_size
    if size > MAX_MEDIA_FILE_BYTES:
        raise MediaTooLargeError(f"File exceeds preview byte limit ({size} > {MAX_MEDIA_FILE_BYTES})")

    ext = PurePosixPath(norm_rel).suffix.lower()
    row_limit = max(1, int(max_rows))
    if ext == ".json":
        content = json.loads(target.read_text(encoding="utf-8", errors="replace"))
        return {"kind": "json", "path": norm_rel, "content": content}
    if ext in (".csv", ".tsv"):
        return _read_csv_preview(target, norm_rel, delimiter="\t" if ext == ".tsv" else ",", max_rows=row_limit)
    if ext == ".jsonl":
        return _read_jsonl_preview(target, norm_rel, max_rows=row_limit)
    raise MediaForbiddenError(f"Unsupported structured preview extension: {ext!r}")


def read_run_structured_preview(
    run_dir: Path,
    task_id: str,
    rel_path: str,
    *,
    max_rows: int = 200,
) -> dict[str, Any]:
    """Validate ``tasks/<task_id>`` below ``run_dir`` without symlinks, then read bounded preview."""
    safe_tid = _validate_task_id(task_id)
    task_dir = _resolve_without_symlinks(Path(run_dir), ("tasks", safe_tid))
    return read_structured_preview(task_dir, rel_path, max_rows=max_rows)


__all__ = [
    "MEDIA_CSP_HEADER",
    "MediaForbiddenError",
    "MediaTooLargeError",
    "collect_archive_media",
    "infer_deliverable_kind",
    "list_task_media_manifest",
    "merge_task_deliverables",
    "read_run_structured_preview",
    "read_structured_preview",
    "resolve_run_media_bytes",
]
