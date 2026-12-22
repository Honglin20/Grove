"""Schema-driven configuration parser and validator for ``run.dataset``."""

from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from grove.api import CollectionIssue, validate_artifact_subpath
from grove.spec import ArtifactKind, CodeCaptureMode, DedupPolicy, InvalidRecordPolicy

_ALLOWED_DATASET_KEYS: frozenset[str] = frozenset(
    {
        "enabled",
        "dir",
        "name",
        "schema_version",
        "on_invalid",
        "dedup_policy",
        "cas_threshold_bytes",
        "strict_fields",
        "protocol_fingerprint",
        "fidelity",
        "code",
        "schema",
    }
)
_ALLOWED_CODE_KEYS: frozenset[str] = frozenset({"mode", "include", "exclude", "save_root_patch"})
_ALLOWED_SCHEMA_KEYS: frozenset[str] = frozenset({"fields", "artifacts"})
_ALLOWED_FIELD_TYPES: frozenset[str] = frozenset(
    {"number", "integer", "string", "boolean", "object", "array", "any"}
)
_ALLOWED_STORAGE_MODES: frozenset[str] = frozenset({"auto", "cas", "inline"})


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Validation rules for one structured field in ``record.fields``."""

    name: str
    field_type: str = "any"
    required: bool = False
    min_val: float | None = None
    max_val: float | None = None
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "type": self.field_type,
            "required": self.required,
        }
        if self.min_val is not None:
            out["min"] = self.min_val
        if self.max_val is not None:
            out["max"] = self.max_val
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True, slots=True)
class ArtifactSlotSpec:
    """Validation and placement rules for one typed file/directory slot."""

    name: str
    kind: ArtifactKind
    target: str
    required: bool = True
    min_bytes: int = 0
    min_lines: int = 0
    storage: str = "auto"

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": str(self.kind),
            "target": self.target,
            "required": self.required,
            "min_bytes": self.min_bytes,
            "min_lines": self.min_lines,
            "storage": self.storage,
        }


@dataclass(frozen=True, slots=True)
class CodeSpec:
    """Source tree extraction policy from permanent Git refs."""

    mode: CodeCaptureMode = CodeCaptureMode.CHANGED_AND_PATCH
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ("**/__pycache__/**",)
    save_root_patch: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": str(self.mode),
            "include": list(self.include),
            "exclude": list(self.exclude),
            "save_root_patch": self.save_root_patch,
        }


@dataclass(frozen=True, slots=True)
class DatasetConfig:
    """Validated ``run.dataset`` runtime configuration."""

    raw_dir: str
    enabled: bool = True
    name: str = "dataset"
    schema_version: str = "1.0"
    on_invalid: InvalidRecordPolicy = InvalidRecordPolicy.WARN_AND_SKIP
    dedup_policy: DedupPolicy = DedupPolicy.KEEP_ALL_INDEX_HASH
    cas_threshold_bytes: int = 1048576
    strict_fields: bool = False
    protocol_fingerprint: Mapping[str, Any] = field(default_factory=dict)
    fidelity: Mapping[str, Any] = field(default_factory=dict)
    code: CodeSpec = field(default_factory=CodeSpec)
    fields: Mapping[str, FieldSpec] = field(default_factory=dict)
    artifacts: Mapping[str, ArtifactSlotSpec] = field(default_factory=dict)

    def resolve_dir(self, project_dir: Path) -> Path:
        expanded = Path(self.raw_dir).expanduser()
        if expanded.is_absolute():
            return expanded.resolve()
        return (Path(project_dir).resolve() / expanded).resolve()

    def schema_document(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "schema_version": self.schema_version,
            "strict_fields": self.strict_fields,
            "protocol_fingerprint": copy.deepcopy(dict(self.protocol_fingerprint)),
            "code": self.code.to_dict(),
            "fields": {k: v.to_dict() for k, v in self.fields.items()},
            "artifacts": {k: v.to_dict() for k, v in self.artifacts.items()},
        }


def _parse_field_spec(name: Any, raw: Any) -> FieldSpec:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Dataset schema field names must be non-empty strings")
    if not isinstance(raw, Mapping):
        raise ValueError(f"Dataset schema field {name!r} must be a mapping")
    ftype = str(raw.get("type", "any")).strip()
    if ftype not in _ALLOWED_FIELD_TYPES:
        raise ValueError(f"Unsupported dataset field type {ftype!r} on {name!r}")
    min_v = raw.get("min")
    max_v = raw.get("max")
    for bound_name, bound in (("min", min_v), ("max", max_v)):
        is_bad_num = isinstance(bound, bool) or not isinstance(bound, (int, float)) or not math.isfinite(float(bound))
        if bound is not None and is_bad_num:
            raise ValueError(f"Dataset field {name!r} {bound_name} must be a finite number")
    return FieldSpec(
        name=name.strip(),
        field_type=ftype,
        required=bool(raw.get("required", False)),
        min_val=float(min_v) if min_v is not None else None,
        max_val=float(max_v) if max_v is not None else None,
        description=str(raw.get("description") or ""),
    )


def _parse_artifact_slot(name: Any, raw: Any) -> ArtifactSlotSpec:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Dataset artifact slot names must be non-empty strings")
    if not isinstance(raw, Mapping):
        raise ValueError(f"Dataset artifact slot {name!r} must be a mapping")
    kind = ArtifactKind(str(raw.get("kind", "binary")).strip())
    default_target = f"artifacts/{name.strip()}"
    target = validate_artifact_subpath(str(raw.get("target") or default_target), field_name=f"slot {name!r} target")
    min_bytes = int(raw.get("min_bytes", 0))
    min_lines = int(raw.get("min_lines", 0))
    if min_bytes < 0 or min_lines < 0:
        raise ValueError(f"Dataset artifact slot {name!r} min_bytes/min_lines must be >= 0")
    storage = str(raw.get("storage", "auto")).strip()
    if storage not in _ALLOWED_STORAGE_MODES:
        raise ValueError(f"Dataset artifact slot {name!r} storage must be in {sorted(_ALLOWED_STORAGE_MODES)}")
    return ArtifactSlotSpec(
        name=name.strip(),
        kind=kind,
        target=target,
        required=bool(raw.get("required", True)),
        min_bytes=min_bytes,
        min_lines=min_lines,
        storage=storage,
    )


def _parse_code_spec(raw: Any) -> CodeSpec:
    if raw is None:
        return CodeSpec()
    if not isinstance(raw, Mapping):
        raise ValueError("run.dataset.code must be a mapping")
    unknown = set(raw.keys()) - _ALLOWED_CODE_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in run.dataset.code: {sorted(unknown)}")
    mode = CodeCaptureMode(str(raw.get("mode", "changed_and_patch")).strip())
    inc = raw.get("include") or []
    exc = raw.get("exclude") if "exclude" in raw else ["**/__pycache__/**"]
    for label, seq in (("include", inc), ("exclude", exc)):
        if not isinstance(seq, list) or not all(isinstance(x, str) and x.strip() for x in seq):
            raise ValueError(f"run.dataset.code.{label} must be a list of non-empty strings")
    return CodeSpec(
        mode=mode,
        include=tuple(x.strip() for x in inc),
        exclude=tuple(x.strip() for x in (exc or [])),
        save_root_patch=bool(raw.get("save_root_patch", True)),
    )


def _parse_fp_and_fidelity(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    raw_fp = raw.get("protocol_fingerprint")
    if raw_fp is None:
        fp: dict[str, Any] = {}
    elif isinstance(raw_fp, str) and raw_fp.strip():
        fp = {"id": raw_fp.strip()}
    elif isinstance(raw_fp, Mapping):
        fp = copy.deepcopy(dict(raw_fp))
    else:
        raise ValueError("run.dataset.protocol_fingerprint must be a mapping or non-empty string")

    raw_fid = raw.get("fidelity") or {}
    if not isinstance(raw_fid, Mapping):
        raise ValueError("run.dataset.fidelity must be a mapping")
    return fp, copy.deepcopy(dict(raw_fid))


def parse_dataset_config(raw: Mapping[str, Any]) -> DatasetConfig:
    """Validate and normalize ``run.dataset`` from ``grove.yml``."""
    if not isinstance(raw, Mapping):
        raise ValueError("grove.yml run.dataset must be a mapping")
    unknown = set(raw.keys()) - _ALLOWED_DATASET_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in grove.yml run.dataset: {sorted(unknown)}")
    raw_dir = raw.get("dir")
    if not isinstance(raw_dir, str) or not raw_dir.strip():
        raise ValueError("grove.yml run.dataset.dir must be a non-empty path string")
    cas_thresh = raw.get("cas_threshold_bytes", 1048576)
    if isinstance(cas_thresh, bool) or not isinstance(cas_thresh, int) or cas_thresh < 0:
        raise ValueError("run.dataset.cas_threshold_bytes must be an integer >= 0")
    fp, fid = _parse_fp_and_fidelity(raw)
    schema_raw = raw.get("schema") or {}
    if not isinstance(schema_raw, Mapping) or (set(schema_raw.keys()) - _ALLOWED_SCHEMA_KEYS):
        raise ValueError("run.dataset.schema only allows 'fields' and 'artifacts'")
    fields_raw = schema_raw.get("fields") or {}
    arts_raw = schema_raw.get("artifacts") or {}
    if not isinstance(fields_raw, Mapping) or not isinstance(arts_raw, Mapping):
        raise ValueError("run.dataset.schema fields and artifacts must be mappings")
    fields = {k.strip(): _parse_field_spec(k, v) for k, v in fields_raw.items()}
    artifacts = {k.strip(): _parse_artifact_slot(k, v) for k, v in arts_raw.items()}
    targets = [slot.target for slot in artifacts.values()]
    if len(targets) != len(set(targets)):
        raise ValueError("run.dataset.schema.artifacts cannot assign duplicate target paths")
    return DatasetConfig(
        raw_dir=raw_dir.strip(),
        enabled=bool(raw.get("enabled", True)),
        name=str(raw.get("name") or "dataset").strip() or "dataset",
        schema_version=str(raw.get("schema_version") or "1.0").strip(),
        on_invalid=InvalidRecordPolicy(str(raw.get("on_invalid", "warn_and_skip")).strip()),
        dedup_policy=DedupPolicy(str(raw.get("dedup_policy", "keep_all_index_hash")).strip()),
        cas_threshold_bytes=cas_thresh,
        strict_fields=bool(raw.get("strict_fields", False)),
        protocol_fingerprint=fp,
        fidelity=fid,
        code=_parse_code_spec(raw.get("code")),
        fields=fields,
        artifacts=artifacts,
    )


def _matches_field_type(val: Any, ftype: str) -> bool:
    if ftype == "any":
        return True
    if ftype == "boolean":
        return isinstance(val, bool)
    if ftype == "integer":
        return not isinstance(val, bool) and isinstance(val, int)
    if ftype == "number":
        return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))
    if ftype == "string":
        return isinstance(val, str)
    if ftype == "object":
        return isinstance(val, Mapping)
    if ftype == "array":
        return isinstance(val, (list, tuple))
    return False


def validate_record_fields(
    cfg: DatasetConfig,
    record_key: str,
    fields: Mapping[str, Any],
    *,
    is_merge_update: bool = False,
) -> list[CollectionIssue]:
    """Validate structured fields of a record against ``cfg.fields``."""
    issues: list[CollectionIssue] = []
    if cfg.strict_fields:
        extra_keys = sorted(set(fields.keys()) - set(cfg.fields.keys()))
        issues.extend(
            CollectionIssue(record_key, f"fields.{extra}", "Undeclared field under strict_fields")
            for extra in extra_keys
        )
    for name, spec in cfg.fields.items():
        if name not in fields or fields[name] is None:
            if spec.required and not is_merge_update:
                issues.append(CollectionIssue(record_key, f"fields.{name}", "Required field is missing or null"))
            continue
        val = fields[name]
        if not _matches_field_type(val, spec.field_type):
            msg = f"Expected {spec.field_type}, got {type(val).__name__}"
            issues.append(CollectionIssue(record_key, f"fields.{name}", msg))
            continue
        if spec.field_type in ("number", "integer"):
            fval = float(val)
            if spec.min_val is not None and fval < spec.min_val:
                issues.append(CollectionIssue(record_key, f"fields.{name}", f"Value {fval} < min {spec.min_val}"))
            if spec.max_val is not None and fval > spec.max_val:
                issues.append(CollectionIssue(record_key, f"fields.{name}", f"Value {fval} > max {spec.max_val}"))
    return issues


def check_schema_compatibility(existing: Mapping[str, Any], incoming: DatasetConfig) -> None:
    """Verify an existing dataset directory's frozen schema and protocol fingerprint match ``incoming``."""
    old_fp = existing.get("protocol_fingerprint") or {}
    if old_fp and incoming.protocol_fingerprint and dict(old_fp) != dict(incoming.protocol_fingerprint):
        raise ValueError(
            f"Dataset protocol_fingerprint mismatch in existing directory: "
            f"existing={dict(old_fp)!r} vs incoming={dict(incoming.protocol_fingerprint)!r}"
        )
    old_fields = existing.get("fields") or {}
    for fname, fspec in incoming.fields.items():
        if (
            fname in old_fields
            and fspec.field_type != "any"
            and old_fields[fname].get("type") not in (None, "any", fspec.field_type)
        ):
            raise ValueError(
                f"Incompatible dataset field type for {fname!r}: "
                f"existing={old_fields[fname].get('type')!r} vs incoming={fspec.field_type!r}"
            )
    old_arts = existing.get("artifacts") or {}
    for sname, sspec in incoming.artifacts.items():
        if sname in old_arts and old_arts[sname].get("kind") != str(sspec.kind):
            raise ValueError(
                f"Incompatible dataset artifact slot kind for {sname!r}: "
                f"existing={old_arts[sname].get('kind')!r} vs incoming={str(sspec.kind)!r}"
            )
