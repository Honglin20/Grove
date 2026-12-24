"""``method.yml`` manifest schema parser and input value validator."""

from __future__ import annotations

import copy
import math
import re
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

from grove.spec import NotesPolicy, is_compatible_spec_version

_METHOD_NAME_RE = re.compile(r"^[a-z0-9_]+$")

_ALLOWED_METHOD_KEYS: frozenset[str] = frozenset(
    {
        "name",
        "spec",
        "description",
        "entry",
        "notes",
        "agents",
        "inputs",
        "env",
        "when_to_use",
        "constraints",
        "recommended_max_parallel",
        "output",
    }
)
_ALLOWED_INPUT_TYPES: frozenset[str] = frozenset(
    {"string", "integer", "number", "boolean", "array", "object"}
)


class MissingInputError(ValueError):
    """Raised when one or more required ``ask`` inputs are missing from ``grove.yml``."""

    def __init__(self, missing_prompts: Mapping[str, str]) -> None:
        self.missing_prompts = dict(missing_prompts)
        details = "; ".join(f"{k!r} ({prompt})" for k, prompt in self.missing_prompts.items())
        super().__init__(f"Missing required method inputs: {details}")


def _check_input_value_type(key: str, value: Any, expected_type: str, enum_values: Any = None) -> Any:
    """Validate and normalize a single input value against ``method.yml`` type and enum constraints."""
    if expected_type == "boolean":
        if not isinstance(value, bool):
            raise TypeError(f"Input {key!r} must be a boolean, got {type(value).__name__}")
        norm: Any = value
    elif expected_type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"Input {key!r} must be an integer, got {type(value).__name__}")
        norm = value
    elif expected_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"Input {key!r} must be a number, got {type(value).__name__}")
        if not math.isfinite(float(value)):
            raise ValueError(f"Input {key!r} must be finite, got {value!r}")
        norm = float(value) if isinstance(value, float) else value
    elif expected_type == "string":
        if not isinstance(value, str):
            raise TypeError(f"Input {key!r} must be a string, got {type(value).__name__}")
        norm = value
    elif expected_type == "array":
        if not isinstance(value, (list, tuple)):
            raise TypeError(f"Input {key!r} must be an array/list, got {type(value).__name__}")
        norm = copy.deepcopy(list(value))
    elif expected_type == "object":
        if not isinstance(value, Mapping):
            raise TypeError(f"Input {key!r} must be an object/mapping, got {type(value).__name__}")
        norm = copy.deepcopy(dict(value))
    else:
        raise ValueError(f"Unsupported input schema type {expected_type!r} for {key!r}")

    if enum_values is not None and norm not in enum_values:
        raise ValueError(f"Input {key!r} value {norm!r} is not in allowed enum {list(enum_values)!r}")
    return norm


def _parse_inputs_schema(raw_inputs: Any, yml_path: Path) -> Mapping[str, Mapping[str, Any]]:
    if not isinstance(raw_inputs, Mapping):
        raise ValueError("method.yml 'inputs' must be a mapping")
    cleaned: dict[str, Mapping[str, Any]] = {}
    for inp_name, inp_def in raw_inputs.items():
        if not isinstance(inp_name, str) or not inp_name.strip():
            raise ValueError("Input parameter names in method.yml must be non-empty strings")
        if not isinstance(inp_def, Mapping):
            raise ValueError(f"Schema for input {inp_name!r} in {yml_path} must be a mapping")
        inp_type = inp_def.get("type", "string")
        if not isinstance(inp_type, str) or inp_type not in _ALLOWED_INPUT_TYPES:
            raise ValueError(
                f"Input {inp_name!r} type {inp_type!r} must be one of {sorted(_ALLOWED_INPUT_TYPES)}"
            )
        enum_vals = inp_def.get("enum")
        if enum_vals is not None and (not isinstance(enum_vals, list) or len(enum_vals) == 0):
            raise ValueError(f"Input {inp_name!r} 'enum' must be a non-empty list")
        if "default" in inp_def:
            _check_input_value_type(inp_name, inp_def["default"], inp_type, enum_vals)
        schema_copy = dict(inp_def)
        schema_copy["type"] = inp_type
        cleaned[inp_name.strip()] = MappingProxyType(schema_copy)
    return MappingProxyType(cleaned)


def _parse_env_templates(raw_env: Any) -> Mapping[str, str]:
    if not isinstance(raw_env, Mapping):
        raise ValueError("method.yml 'env' must be a mapping of str -> str")
    cleaned_env: dict[str, str] = {}
    for env_k, env_v in raw_env.items():
        if not isinstance(env_k, str) or not env_k.strip():
            raise ValueError("Environment variable names in method.yml must be non-empty strings")
        if not isinstance(env_v, str):
            raise ValueError(f"Environment template for {env_k!r} in method.yml must be a string")
        cleaned_env[env_k.strip()] = env_v
    return MappingProxyType(cleaned_env)


def _norm_string_tuple(raw: Mapping[str, Any], field_name: str) -> tuple[str, ...]:
    val = raw.get(field_name)
    if val is None:
        return ()
    if isinstance(val, str):
        s = val.strip()
        return (s,) if s else ()
    if isinstance(val, list) and all(isinstance(x, str) and x.strip() for x in val):
        return tuple(x.strip() for x in val)
    raise ValueError(f"method.yml {field_name!r} must be a non-empty string or list of non-empty strings")


def _parse_recommended_max_parallel(raw_rec_par: Any) -> str:
    if raw_rec_par is None:
        return ""
    if isinstance(raw_rec_par, bool):
        raise ValueError("method.yml 'recommended_max_parallel' must be a string or positive integer")
    if isinstance(raw_rec_par, int):
        if raw_rec_par < 1:
            raise ValueError("method.yml 'recommended_max_parallel' integer must be >= 1")
        return str(raw_rec_par)
    if isinstance(raw_rec_par, str):
        return raw_rec_par.strip()
    raise ValueError("method.yml 'recommended_max_parallel' must be a string or positive integer")


def _parse_output(raw_output: Any, yml_path: Path) -> dict[str, list[Any]]:
    """The ``output`` section: what the method's jobs print as progress and as readings, declared in templates
    (work order WP15). A template that cannot be read is refused here."""
    from grove.runtime.patterns import normalise_output

    return normalise_output(raw_output, where=f"{yml_path.name} output")


def parse_method_manifest(method_dir: Path) -> dict[str, Any]:
    """Parse and validate ``<method_dir>/method.yml`` metadata without importing ``flow.py``."""
    resolved_dir = Path(method_dir).resolve()
    yml_path = resolved_dir / "method.yml"
    if not yml_path.is_file():
        raise FileNotFoundError(f"method.yml not found in {resolved_dir}")

    raw = yaml.safe_load(yml_path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise ValueError(f"{yml_path} must be a YAML mapping")

    unknown = set(raw.keys()) - _ALLOWED_METHOD_KEYS
    if unknown:
        raise ValueError(f"Unknown keys in {yml_path}: {sorted(unknown)}")

    name = raw.get("name")
    if not isinstance(name, str) or not _METHOD_NAME_RE.match(name.strip()):
        raise ValueError(f"method.yml 'name' must match [a-z0-9_]+, got {name!r}")
    name = name.strip()
    if name != resolved_dir.name:
        raise ValueError(
            f"method.yml 'name' ({name!r}) must match directory name ({resolved_dir.name!r})"
        )

    spec_ver = str(raw.get("spec", "")).strip()
    if not is_compatible_spec_version(spec_ver):
        raise ValueError(
            f"Incompatible method spec version {spec_ver!r} in {yml_path} (requires major version 3, e.g. '3.2')"
        )

    description = raw.get("description")
    if not isinstance(description, str) or not description.strip():
        raise ValueError(f"method.yml in {resolved_dir} requires a non-empty 'description'")

    entry = raw.get("entry")
    if not isinstance(entry, str) or ":" not in entry:
        raise ValueError(f"method.yml in {resolved_dir} requires 'entry' formatted as '<module>:<ClassName>'")

    raw_notes = raw.get("notes", "accept")
    try:
        notes_policy = NotesPolicy(str(raw_notes).strip())
    except ValueError as exc:
        raise ValueError(f"method.yml 'notes' must be 'accept' or 'reject', got {raw_notes!r}") from exc

    agents_glob = raw.get("agents", "agents/*.md")
    if not isinstance(agents_glob, str) or not agents_glob.strip():
        raise ValueError("method.yml 'agents' must be a non-empty glob pattern string")
    agents_glob = agents_glob.strip()
    agent_files = tuple(sorted(p.resolve() for p in resolved_dir.glob(agents_glob) if p.is_file()))

    return {
        "name": name,
        "spec": spec_ver,
        "description": description.strip(),
        "entry": entry.strip(),
        "notes": notes_policy,
        "agents_glob": agents_glob,
        "agent_files": agent_files,
        "inputs_schema": _parse_inputs_schema(raw.get("inputs") or {}, yml_path),
        "env_templates": _parse_env_templates(raw.get("env") or {}),
        "method_dir": resolved_dir,
        "when_to_use": _norm_string_tuple(raw, "when_to_use"),
        "constraints": _norm_string_tuple(raw, "constraints"),
        "recommended_max_parallel": _parse_recommended_max_parallel(raw.get("recommended_max_parallel", "")),
        "output": _parse_output(raw.get("output"), yml_path),
    }


__all__ = [
    "MissingInputError",
    "_check_input_value_type",
    "parse_method_manifest",
]
