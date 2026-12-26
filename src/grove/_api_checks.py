"""What a method hands over to the runtime, checked and made immutable: a deliverable's path, a workdir
or a watch mapping, resources, environment variables, a command line, and any JSON value that is kept."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Any

from grove.spec import (
    DELIVERABLE_KINDS,
    FORBIDDEN_DELIVERABLE_PREFIXES,
    parse_duration_seconds,
)

DELIVERABLE_ALLOWED_KEYS: frozenset[str] = frozenset({"path", "kind", "label", "caption"})
WORKDIR_ALLOWED_KEYS: frozenset[str] = frozenset({"from", "parents"})


WATCH_ALLOWED_KEYS: frozenset[str] = frozenset({"abort_regex", "idle_timeout", "metrics_regex", "output_regex"})


def validate_deliverable_path(raw: str) -> str:
    """Validate a relative deliverable file path and enforce case-insensitive prefix rules."""
    if not isinstance(raw, str):
        raise TypeError(f"Deliverable path must be str, got {type(raw).__name__}")
    if not raw or not raw.strip():
        raise ValueError("Deliverable path cannot be empty")
    if raw != raw.strip():
        raise ValueError(f"Deliverable path cannot have leading or trailing whitespace: {raw!r}")
    if raw.endswith(("/", "\\")):
        raise ValueError(f"Deliverable path must name a file, not a directory: {raw!r}")

    norm = raw.replace("\\", "/")
    if norm.startswith("/") or Path(raw).is_absolute() or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"Deliverable path must be relative to the task directory: {raw!r}")

    parts = norm.split("/")
    for part in parts:
        if part in ("", ".", "..") or part != part.strip() or any(ord(ch) < 32 for ch in part):
            raise ValueError(f"Unsafe relative deliverable path: {raw!r}")

    basename = parts[-1]
    lowered = basename.lower()
    for prefix in FORBIDDEN_DELIVERABLE_PREFIXES:
        if lowered.startswith(prefix):
            raise ValueError(
                f"Forbidden deliverable filename {basename!r} (in {raw!r}): "
                f"deliverables must not start with {FORBIDDEN_DELIVERABLE_PREFIXES} (case-insensitive)"
            )
    return norm


def validate_deliverable_entry(raw: Any) -> str | Mapping[str, str]:
    """Validate a deliverable entry: plain relative path string or typed mapping."""
    if isinstance(raw, str):
        return validate_deliverable_path(raw)
    if not isinstance(raw, Mapping):
        raise TypeError(f"Deliverable entry must be str or mapping, got {type(raw).__name__}")

    unknown = set(raw.keys()) - DELIVERABLE_ALLOWED_KEYS
    if unknown:
        raise ValueError(
            f"Unknown keys in deliverable entry: {sorted(unknown)}; allowed: {sorted(DELIVERABLE_ALLOWED_KEYS)}"
        )
    if "path" not in raw:
        raise ValueError("Deliverable entry mapping requires 'path'")

    entry: dict[str, str] = {"path": validate_deliverable_path(raw["path"])}
    raw_kind = raw.get("kind")
    if raw_kind is not None:
        if not isinstance(raw_kind, str):
            raise TypeError(f"Deliverable 'kind' must be str, got {type(raw_kind).__name__}")
        cleaned_kind = raw_kind.strip()
        if cleaned_kind not in DELIVERABLE_KINDS:
            raise ValueError(f"Deliverable 'kind' must be one of {DELIVERABLE_KINDS}, got {raw_kind!r}")
        entry["kind"] = cleaned_kind

    for opt_key in ("label", "caption"):
        raw_val = raw.get(opt_key)
        if raw_val is not None:
            if not isinstance(raw_val, str):
                raise TypeError(f"Deliverable {opt_key!r} must be str, got {type(raw_val).__name__}")
            cleaned = raw_val.strip()
            if cleaned:
                entry[opt_key] = cleaned
    return MappingProxyType(entry)


def validate_workdir_mapping(workdir: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(workdir, Mapping):
        raise TypeError(f"workdir must be a mapping, got {type(workdir).__name__}")
    unknown = set(workdir.keys()) - WORKDIR_ALLOWED_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in workdir: {sorted(unknown)}; allowed: {sorted(WORKDIR_ALLOWED_KEYS)}")

    from_raw = workdir.get("from", "HEAD")
    if not isinstance(from_raw, str) or not from_raw.strip():
        raise ValueError("workdir['from'] must be a non-empty string")
    from_ref = from_raw.strip()
    if from_ref.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in from_ref):
        raise ValueError(f"Invalid git ref in workdir['from']: {from_raw!r}")
    if from_ref.startswith("task:") and not from_ref[len("task:") :].strip():
        raise ValueError("workdir['from'] with 'task:' prefix must specify a non-empty task_id")

    parents_raw = workdir.get("parents", ())
    if parents_raw is None:
        parents_raw = ()
    if isinstance(parents_raw, (str, bytes)) or not isinstance(parents_raw, Sequence):
        raise ValueError("workdir['parents'] must be a sequence of task ID strings")

    parents_list: list[str] = []
    for item in parents_raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("Each entry in workdir['parents'] must be a non-empty string")
        pid = item.strip()
        if pid.startswith("task:"):
            pid = pid[len("task:") :].strip()
            if not pid:
                raise ValueError(f"Invalid parent task reference in workdir['parents']: {item!r}")
        if pid.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in pid):
            raise ValueError(f"Invalid parent task reference in workdir['parents']: {item!r}")
        if pid not in parents_list:
            parents_list.append(pid)

    return MappingProxyType({"from": from_ref, "parents": tuple(parents_list)})


def compile_regex_list(raw: Any, *, field_name: str, require_named_group: bool = False) -> tuple[str, ...]:
    if isinstance(raw, str):
        items: Sequence[Any] = (raw,)
    elif isinstance(raw, Sequence) and not isinstance(raw, (bytes, bytearray)):
        items = raw
    else:
        raise ValueError(f"{field_name} must be a regex string or sequence of regex strings")

    if not items:
        raise ValueError(f"{field_name} cannot be empty when specified")

    compiled_patterns: list[str] = []
    for pat in items:
        if not isinstance(pat, str) or not pat:
            raise ValueError(f"{field_name} entries must be non-empty regex strings")
        try:
            compiled = re.compile(pat)
        except re.error as exc:
            raise ValueError(f"Invalid regex in {field_name}: {pat!r}: {exc}") from exc
        if require_named_group and not compiled.groupindex:
            raise ValueError(f"{field_name} pattern {pat!r} must define at least one named capture group (?P<name>...)")
        compiled_patterns.append(pat)
    return tuple(compiled_patterns)


def validate_watch_mapping(watch: Mapping[str, Any]) -> Mapping[str, Any]:
    if not isinstance(watch, Mapping):
        raise TypeError(f"watch must be a mapping, got {type(watch).__name__}")
    unknown = set(watch.keys()) - WATCH_ALLOWED_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in watch: {sorted(unknown)}; allowed: {sorted(WATCH_ALLOWED_KEYS)}")

    normalized: dict[str, Any] = {}
    if watch.get("abort_regex") is not None:
        normalized["abort_regex"] = compile_regex_list(
            watch["abort_regex"], field_name="watch.abort_regex", require_named_group=False
        )

    if watch.get("idle_timeout") is not None:
        raw_idle = watch["idle_timeout"]
        parse_duration_seconds(raw_idle)
        normalized["idle_timeout"] = raw_idle.strip() if isinstance(raw_idle, str) else raw_idle

    if watch.get("output_regex") is not None:
        raw_out = watch["output_regex"]
        checked = compile_regex_list(raw_out, field_name="watch.output_regex", require_named_group=True)
        normalized["output_regex"] = checked[0] if isinstance(raw_out, str) else checked

    # What the job prints as a metric over time: each pattern names the value it reads
    if watch.get("metrics_regex") is not None:
        raw_metrics = watch["metrics_regex"]
        checked_metrics = compile_regex_list(raw_metrics, field_name="watch.metrics_regex", require_named_group=False)
        for pat in checked_metrics:
            if "value" not in re.compile(pat).groupindex:
                raise ValueError(
                    f"watch.metrics_regex pattern {pat!r} must define a named capture group (?P<value>...)"
                )
        normalized["metrics_regex"] = checked_metrics[0] if isinstance(raw_metrics, str) else checked_metrics

    return MappingProxyType(normalized)


def validate_resources_mapping(resources: Mapping[str, int]) -> Mapping[str, int]:
    if not isinstance(resources, Mapping):
        raise TypeError(f"resources must be a mapping of pool_name -> positive int, got {type(resources).__name__}")
    normalized: dict[str, int] = {}
    for pool, count in resources.items():
        if not isinstance(pool, str) or not pool.strip():
            raise ValueError("Resource pool name must be a non-empty string")
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(f"Resource count for {pool!r} must be an integer, got {type(count).__name__}")
        if count < 1:
            raise ValueError(f"Resource count for {pool!r} must be >= 1, got {count}")
        normalized[pool.strip()] = count
    return MappingProxyType(normalized)


def validate_env_mapping(env: Mapping[str, str]) -> Mapping[str, str]:
    if not isinstance(env, Mapping):
        raise TypeError(f"env must be a mapping of str -> str, got {type(env).__name__}")
    normalized: dict[str, str] = {}
    for key, val in env.items():
        if not isinstance(key, str) or not key.strip() or "=" in key or "\x00" in key:
            raise ValueError(f"Invalid environment variable name: {key!r}")
        if not isinstance(val, str) or "\x00" in val:
            raise ValueError(f"Invalid environment variable value for {key!r}")
        normalized[key.strip()] = val
    return MappingProxyType(normalized)


def validated_argv(argv: Sequence[str] | None) -> tuple[str, ...]:
    """The command line of a script task: a non-empty sequence of strings whose first is the executable."""
    if argv is None or isinstance(argv, (str, bytes)) or not isinstance(argv, Sequence) or len(argv) == 0:
        raise ValueError("Script Task requires a non-empty 'argv' sequence of strings")
    for idx, arg in enumerate(argv):
        if not isinstance(arg, str):
            raise TypeError(f"Task.argv[{idx}] must be str, got {type(arg).__name__}")
    if not argv[0].strip():
        raise ValueError("Task.argv[0] (executable) cannot be empty")
    return tuple(argv)


ARTIFACT_ORIGINS: frozenset[str] = frozenset({"task_dir", "worktree", "work_dir", "base_dir"})


def validate_artifact_subpath(raw: str, *, field_name: str = "artifact path") -> str:
    """Validate a safe relative file or directory subpath for dataset artifact slots."""
    if not isinstance(raw, str):
        raise TypeError(f"{field_name} must be str, got {type(raw).__name__}")
    cleaned = raw.strip()
    if not cleaned or raw != cleaned:
        raise ValueError(f"{field_name} must be a non-empty string without outer whitespace: {raw!r}")
    norm = cleaned.replace("\\", "/").rstrip("/")
    if not norm or norm.startswith("/") or Path(cleaned).is_absolute() or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"{field_name} must be a relative path: {raw!r}")
    for part in norm.split("/"):
        if part in ("", ".", "..") or part != part.strip() or any(ord(ch) < 32 for ch in part):
            raise ValueError(f"Unsafe relative {field_name}: {raw!r}")
    return norm


__all__ = [
    "ARTIFACT_ORIGINS",
    "DELIVERABLE_ALLOWED_KEYS",
    "WATCH_ALLOWED_KEYS",
    "WORKDIR_ALLOWED_KEYS",
    "compile_regex_list",
    "validate_artifact_subpath",
    "validate_deliverable_entry",
    "validate_deliverable_path",
    "validate_env_mapping",
    "validate_resources_mapping",
    "validate_watch_mapping",
    "validate_workdir_mapping",
    "validated_argv",
]
