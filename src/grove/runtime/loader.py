"""Dynamic filesystem discovery, schema validation, and isolated package loading for Grove methods.

Discovers ``method.yml`` from explicit paths, project-local ``methods/<name>/``, or repository
``methods/<name>/`` directories and loads ``entry`` (``<module>:<ClassName>``) as an isolated
synthetic Python package via ``importlib.util.spec_from_file_location`` (supporting relative
imports ``from . import ...`` inside the method directory) with zero static imports.
"""

from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType, ModuleType
from typing import Any, Mapping

import yaml

from grove.api import Method
from grove.spec import (
    NotesPolicy,
    is_compatible_spec_version,
    parse_duration_seconds,
)

_METHOD_NAME_RE = re.compile(r"^[a-z0-9_]+$")
_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")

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
    }
)
_ALLOWED_INPUT_TYPES: frozenset[str] = frozenset(
    {"string", "integer", "number", "boolean", "array", "object"}
)
_ALLOWED_GROVE_TOP_KEYS: frozenset[str] = frozenset({"method", "run", "inputs"})
_ALLOWED_RUN_KEYS: frozenset[str] = frozenset(
    {"max_parallel", "seed", "resources", "workspace", "budget"}
)
_ALLOWED_WORKSPACE_KEYS: frozenset[str] = frozenset(
    {"mounts", "env", "python_editable_redirect", "protected_paths", "hidden_paths"}
)
_ALLOWED_BUDGET_KEYS: frozenset[str] = frozenset({"walltime", "active_time", "tasks"})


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

    if enum_values is not None:
        if norm not in enum_values:
            raise ValueError(f"Input {key!r} value {norm!r} is not in allowed enum {list(enum_values)!r}")
    return norm


def render_env_templates(
    templates: Mapping[str, str],
    *,
    inputs: Mapping[str, Any],
    project_dir: Path,
    method_dir: Path,
    run_dir: Path | None = None,
    work_dir: Path | None = None,
    task_workdir: Path | None = None,
) -> dict[str, str]:
    """Resolve ``{{ inputs.x }}``, ``{{ run.dir }}``, ``{{ work.dir }}``, ``{{ project.dir }}``, ``{{ method.dir }}``, and ``{{ task.workdir }}``."""
    proj_str = str(Path(project_dir).resolve())
    meth_str = str(Path(method_dir).resolve())
    run_str = str(Path(run_dir).resolve()) if run_dir is not None else proj_str
    work_str = str(Path(work_dir).resolve()) if work_dir is not None else proj_str
    task_wt_str = str(Path(task_workdir).resolve()) if task_workdir is not None else proj_str

    lookup: dict[str, str] = {
        "run.dir": run_str,
        "work.dir": work_str,
        "project.dir": proj_str,
        "method.dir": meth_str,
        "task.workdir": task_wt_str,
    }
    for k, v in inputs.items():
        if isinstance(v, (dict, list)):
            import json

            lookup[f"inputs.{k}"] = json.dumps(v, ensure_ascii=False)
        elif isinstance(v, bool):
            lookup[f"inputs.{k}"] = "true" if v else "false"
        elif v is None:
            lookup[f"inputs.{k}"] = ""
        else:
            lookup[f"inputs.{k}"] = str(v)

    def _replace_match(match: re.Match[str]) -> str:
        expr = match.group(1).strip()
        if expr not in lookup:
            raise ValueError(f"Unknown template placeholder {{{{ {expr} }}}} in environment template")
        return lookup[expr]

    rendered: dict[str, str] = {}
    for var_name, raw_tpl in templates.items():
        if not isinstance(var_name, str) or not var_name.strip() or "=" in var_name or "\x00" in var_name:
            raise ValueError(f"Invalid environment variable name: {var_name!r}")
        if not isinstance(raw_tpl, str):
            raise TypeError(f"Environment template for {var_name!r} must be a string")
        rendered[var_name.strip()] = _TEMPLATE_VAR_RE.sub(_replace_match, raw_tpl)
    return rendered


@dataclass(frozen=True, slots=True)
class ProjectConfig:
    """Validated representation of a project's ``grove.yml`` configuration."""

    project_dir: Path
    method_ref: str
    max_parallel: int = 1
    seed: int | None = None
    resources: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    workspace: Mapping[str, Any] = field(default_factory=dict)
    budget: Mapping[str, Any] = field(default_factory=dict)
    raw_inputs: Mapping[str, Any] = field(default_factory=dict)
    # False when grove.yml does not set run.max_parallel and the default of 1 is in effect.
    max_parallel_explicit: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_dir": str(self.project_dir),
            "method": self.method_ref,
            "run": {
                "max_parallel": self.max_parallel,
                "seed": self.seed,
                "resources": copy.deepcopy(dict(self.resources)),
                "workspace": copy.deepcopy(dict(self.workspace)),
                "budget": copy.deepcopy(dict(self.budget)),
            },
            "inputs": copy.deepcopy(dict(self.raw_inputs)),
        }


def load_project_config(project_dir: Path) -> ProjectConfig:
    """Read and validate ``<project_dir>/grove.yml`` (Spec v3.2 §3.5)."""
    resolved_proj = Path(project_dir).resolve()
    cfg_path = resolved_proj / "grove.yml"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Project configuration file not found: {cfg_path}")

    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"grove.yml root must be a YAML mapping, got {type(raw).__name__}")

    unknown_top = set(raw.keys()) - _ALLOWED_GROVE_TOP_KEYS
    if unknown_top:
        raise ValueError(f"Unknown top-level keys in grove.yml: {sorted(unknown_top)}")

    method_ref = raw.get("method")
    if not isinstance(method_ref, str) or not method_ref.strip():
        raise ValueError("grove.yml requires a non-empty string 'method'")

    run_raw = raw.get("run") or {}
    if not isinstance(run_raw, Mapping):
        raise ValueError("grove.yml 'run' section must be a mapping")
    unknown_run = set(run_raw.keys()) - _ALLOWED_RUN_KEYS
    if unknown_run:
        raise ValueError(f"Unknown keys in grove.yml 'run' section: {sorted(unknown_run)}")

    max_parallel = run_raw.get("max_parallel", 1)
    if isinstance(max_parallel, bool) or not isinstance(max_parallel, int) or max_parallel < 1:
        raise ValueError(f"grove.yml run.max_parallel must be an integer >= 1, got {max_parallel!r}")

    seed_raw = run_raw.get("seed")
    if seed_raw is not None and (isinstance(seed_raw, bool) or not isinstance(seed_raw, int)):
        raise ValueError(f"grove.yml run.seed must be an integer, got {seed_raw!r}")

    # Validate resources section
    resources_raw = run_raw.get("resources") or {}
    if not isinstance(resources_raw, Mapping):
        raise ValueError("grove.yml run.resources must be a mapping")
    cleaned_resources: dict[str, dict[str, Any]] = {}
    for pool_name, pool_cfg in resources_raw.items():
        if not isinstance(pool_name, str) or not pool_name.strip():
            raise ValueError("Resource pool names in grove.yml must be non-empty strings")
        if not isinstance(pool_cfg, Mapping):
            raise ValueError(f"Resource pool config for {pool_name!r} must be a mapping")
        has_tokens = "tokens" in pool_cfg and pool_cfg["tokens"] is not None
        has_ports = "port_range" in pool_cfg and pool_cfg["port_range"] is not None
        if not has_tokens and not has_ports:
            raise ValueError(f"Resource pool {pool_name!r} must specify 'tokens' or 'port_range'")
        if has_tokens:
            toks = pool_cfg["tokens"]
            if not isinstance(toks, list) or not toks:
                raise ValueError(f"Resource pool {pool_name!r} 'tokens' must be a non-empty list")
        if has_ports:
            pr = pool_cfg["port_range"]
            if (
                not isinstance(pr, list)
                or len(pr) != 2
                or any(isinstance(x, bool) or not isinstance(x, int) for x in pr)
                or pr[0] <= 0
                or pr[1] < pr[0]
            ):
                raise ValueError(f"Resource pool {pool_name!r} 'port_range' must be [start_port, end_port]")
        env_map = pool_cfg.get("env") or {}
        if not isinstance(env_map, Mapping):
            raise ValueError(f"Resource pool {pool_name!r} 'env' must be a mapping")
        cleaned_resources[pool_name.strip()] = {
            **({"tokens": [str(t) for t in pool_cfg["tokens"]]} if has_tokens else {}),
            **({"port_range": [int(pool_cfg["port_range"][0]), int(pool_cfg["port_range"][1])]} if has_ports else {}),
            "env": {str(k): str(v) for k, v in env_map.items()},
        }

    # Validate workspace section
    ws_raw = run_raw.get("workspace") or {}
    if not isinstance(ws_raw, Mapping):
        raise ValueError("grove.yml run.workspace must be a mapping")
    unknown_ws = set(ws_raw.keys()) - _ALLOWED_WORKSPACE_KEYS
    if unknown_ws:
        raise ValueError(f"Unknown keys in grove.yml run.workspace: {sorted(unknown_ws)}")
    mounts = ws_raw.get("mounts") or []
    protected_paths = ws_raw.get("protected_paths") or []
    hidden_paths = ws_raw.get("hidden_paths") or []
    ws_env = ws_raw.get("env") or {}
    editable_redir = ws_raw.get("python_editable_redirect", False)
    for list_name, list_val in (
        ("mounts", mounts),
        ("protected_paths", protected_paths),
        ("hidden_paths", hidden_paths),
    ):
        if not isinstance(list_val, list) or not all(isinstance(x, str) and x.strip() for x in list_val):
            raise ValueError(f"grove.yml run.workspace.{list_name} must be a list of non-empty strings")
    if not isinstance(ws_env, Mapping) or not all(isinstance(k, str) and isinstance(v, str) for k, v in ws_env.items()):
        raise ValueError("grove.yml run.workspace.env must be a string->string mapping")
    if not isinstance(editable_redir, bool):
        raise ValueError("grove.yml run.workspace.python_editable_redirect must be a boolean")
    cleaned_workspace: dict[str, Any] = {
        "mounts": [x.strip() for x in mounts],
        "protected_paths": [x.strip() for x in protected_paths],
        "hidden_paths": [x.strip() for x in hidden_paths],
        "env": dict(ws_env),
        "python_editable_redirect": editable_redir,
    }

    # Validate budget section
    budget_raw = run_raw.get("budget") or {}
    if not isinstance(budget_raw, Mapping):
        raise ValueError("grove.yml run.budget must be a mapping")
    unknown_budget = set(budget_raw.keys()) - _ALLOWED_BUDGET_KEYS
    if unknown_budget:
        raise ValueError(f"Unknown keys in grove.yml run.budget: {sorted(unknown_budget)}")
    cleaned_budget: dict[str, Any] = {}
    for dur_key in ("walltime", "active_time"):
        if budget_raw.get(dur_key) is not None:
            parse_duration_seconds(budget_raw[dur_key])
            cleaned_budget[dur_key] = budget_raw[dur_key]
    if budget_raw.get("tasks") is not None:
        t_cap = budget_raw["tasks"]
        if isinstance(t_cap, bool) or not isinstance(t_cap, int) or t_cap < 1:
            raise ValueError(f"grove.yml run.budget.tasks must be an integer >= 1, got {t_cap!r}")
        cleaned_budget["tasks"] = t_cap

    inputs_raw = raw.get("inputs") or {}
    if not isinstance(inputs_raw, Mapping):
        raise ValueError("grove.yml 'inputs' section must be a mapping")

    return ProjectConfig(
        project_dir=resolved_proj,
        method_ref=method_ref.strip(),
        max_parallel=max_parallel,
        seed=seed_raw,
        resources=MappingProxyType(cleaned_resources),
        workspace=MappingProxyType(cleaned_workspace),
        budget=MappingProxyType(cleaned_budget),
        raw_inputs=MappingProxyType(copy.deepcopy(dict(inputs_raw))),
        max_parallel_explicit="max_parallel" in run_raw,
    )


@dataclass(frozen=True, slots=True)
class LoadedMethod:
    """Validated and dynamically loaded Grove method package (``master-plan.md`` §4.1)."""

    name: str
    spec: str
    description: str
    entry: str
    notes: NotesPolicy
    agents_glob: str
    agent_files: tuple[Path, ...]
    inputs_schema: Mapping[str, Mapping[str, Any]]
    env_templates: Mapping[str, str]
    method_dir: Path
    method_cls: type[Method]
    instance: Method
    when_to_use: tuple[str, ...] = ()
    constraints: tuple[str, ...] = ()
    recommended_max_parallel: str = ""

    def validate_inputs(self, raw_inputs: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Validate ``raw_inputs`` against ``method.yml`` ``inputs`` schema and populate defaults."""
        supplied = dict(raw_inputs or {})
        unknown = set(supplied.keys()) - set(self.inputs_schema.keys())
        if unknown:
            raise ValueError(f"Unknown input parameters for method {self.name!r}: {sorted(unknown)}")

        missing_prompts: dict[str, str] = {}
        resolved: dict[str, Any] = {}

        for param_name, schema in self.inputs_schema.items():
            expected_type = str(schema["type"])
            enum_vals = schema.get("enum")
            if param_name in supplied and supplied[param_name] is not None:
                resolved[param_name] = _check_input_value_type(
                    param_name,
                    supplied[param_name],
                    expected_type,
                    enum_vals,
                )
            elif "default" in schema:
                resolved[param_name] = _check_input_value_type(
                    param_name,
                    copy.deepcopy(schema["default"]),
                    expected_type,
                    enum_vals,
                )
            elif "ask" in schema:
                missing_prompts[param_name] = str(schema["ask"])
            else:
                raise ValueError(
                    f"Input {param_name!r} in method {self.name!r} is missing and has neither 'default' nor 'ask'"
                )

        if missing_prompts:
            raise MissingInputError(missing_prompts)
        return resolved

    def resolve_env(
        self,
        *,
        inputs: Mapping[str, Any],
        project_dir: Path,
        run_dir: Path | None = None,
        work_dir: Path | None = None,
        task_workdir: Path | None = None,
    ) -> dict[str, str]:
        """Render ``method.yml`` ``env`` templates for run context or task execution."""
        return render_env_templates(
            self.env_templates,
            inputs=inputs,
            project_dir=project_dir,
            method_dir=self.method_dir,
            run_dir=run_dir,
            work_dir=work_dir,
            task_workdir=task_workdir,
        )


def _builtin_methods_root() -> Path:
    """Directory of the built-in methods: ``GROVE_METHODS_DIR``, the installed package, then the repository."""
    override = os.environ.get("GROVE_METHODS_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    grove_dir = Path(__file__).resolve().parents[1]
    installed = grove_dir / "builtin_methods"
    if installed.is_dir():
        return installed
    return (grove_dir.parents[1] / "methods").resolve()


def resolve_method_dir(project_dir: Path, method_ref: str) -> Path:
    """Resolve ``method_ref`` to a directory containing ``method.yml``."""
    if not isinstance(method_ref, str) or not method_ref.strip():
        raise ValueError("method_ref must be a non-empty string")
    cleaned = method_ref.strip()
    resolved_proj = Path(project_dir).resolve()

    candidates: list[Path] = []
    as_path = Path(cleaned)
    if as_path.is_absolute():
        candidates.append(as_path.resolve())
    else:
        # 1. Explicit relative directory path if it contains path separators or exists directly
        direct_rel = (resolved_proj / as_path).resolve()
        if "/" in cleaned or "\\" in cleaned or (direct_rel / "method.yml").is_file():
            candidates.append(direct_rel)
        # 2. Project-local methods/<name>/
        candidates.append((resolved_proj / "methods" / cleaned).resolve())
        # 3. Built-in methods (GROVE_METHODS_DIR, installed package, or repository) <name>/
        candidates.append((_builtin_methods_root() / cleaned).resolve())

    for cand in candidates:
        if (cand / "method.yml").is_file():
            return cand

    searched = ", ".join(str(c) for c in candidates)
    available = [p.name for p in discover_available_methods(resolved_proj)]
    avail_tail = f"; available methods: {', '.join(available)}" if available else ""
    raise FileNotFoundError(f"Could not locate method {method_ref!r} (searched: {searched}){avail_tail}")


def discover_available_methods(project_dir: Path) -> list[Path]:
    """List all valid method directories containing ``method.yml`` visible to ``project_dir``."""
    resolved_proj = Path(project_dir).resolve()
    seen_names: set[str] = set()
    found: list[Path] = []
    for root in (resolved_proj / "methods", _builtin_methods_root()):
        if not root.is_dir():
            continue
        for child in sorted(root.iterdir()):
            if child.is_dir() and (child / "method.yml").is_file() and child.name not in seen_names:
                seen_names.add(child.name)
                found.append(child.resolve())
    return found


def _load_method_class_from_package(method_dir: Path, method_name: str, entry: str) -> type[Method]:
    """Load ``<module_file>:<ClassName>`` inside ``method_dir`` as a synthetic package supporting ``from . import ...``."""
    if ":" not in entry:
        raise ValueError(f"Invalid method.yml entry {entry!r}: expected '<module_file>:<ClassName>'")
    mod_part, cls_name = entry.split(":", 1)
    mod_part = mod_part.strip()
    cls_name = cls_name.strip()
    if not mod_part or not cls_name:
        raise ValueError(f"Invalid method.yml entry {entry!r}: expected '<module_file>:<ClassName>'")

    rel_file = mod_part if mod_part.endswith(".py") else f"{mod_part}.py"
    entry_file = (method_dir / rel_file).resolve()
    if not entry_file.is_relative_to(method_dir.resolve()) or not entry_file.is_file():
        raise FileNotFoundError(f"Method entry file {rel_file!r} not found inside {method_dir}")

    # Deterministic synthetic package name isolated per resolved method_dir + mtime
    dir_hash = hashlib.sha256(str(method_dir.resolve()).encode("utf-8")).hexdigest()[:12]
    pkg_name = f"_grove_dyn_pkg_{method_name}_{dir_hash}"

    # Evict any prior modules under pkg_name so edits on disk (e.g. crash fix + resume) reload fresh!
    stale_keys = [k for k in sys.modules if k == pkg_name or k.startswith(f"{pkg_name}.")]
    for k in stale_keys:
        sys.modules.pop(k, None)

    prev_dont_write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        init_file = method_dir / "__init__.py"
        if init_file.is_file():
            pkg_spec = importlib.util.spec_from_file_location(
                pkg_name,
                init_file,
                submodule_search_locations=[str(method_dir)],
            )
            if pkg_spec is None or pkg_spec.loader is None:
                raise ImportError(f"Unable to create package spec for {method_dir}")
            pkg_mod = importlib.util.module_from_spec(pkg_spec)
            sys.modules[pkg_name] = pkg_mod
            pkg_spec.loader.exec_module(pkg_mod)
        else:
            pkg_spec = importlib.machinery.ModuleSpec(pkg_name, loader=None, is_package=True)
            pkg_spec.submodule_search_locations = [str(method_dir)]
            pkg_mod = ModuleType(pkg_name)
            pkg_mod.__spec__ = pkg_spec
            pkg_mod.__path__ = [str(method_dir)]
            pkg_mod.__package__ = pkg_name
            pkg_mod.__file__ = str(method_dir / "__init__.py")
            sys.modules[pkg_name] = pkg_mod

        rel_parts = list(entry_file.relative_to(method_dir).with_suffix("").parts)
        # Create any intermediate subpackages if entry is nested like sub/flow.py
        cur_pkg_name = pkg_name
        cur_dir = method_dir
        for sub_part in rel_parts[:-1]:
            cur_pkg_name = f"{cur_pkg_name}.{sub_part}"
            cur_dir = cur_dir / sub_part
            sub_spec = importlib.machinery.ModuleSpec(cur_pkg_name, loader=None, is_package=True)
            sub_spec.submodule_search_locations = [str(cur_dir)]
            sub_mod = ModuleType(cur_pkg_name)
            sub_mod.__spec__ = sub_spec
            sub_mod.__path__ = [str(cur_dir)]
            sub_mod.__package__ = cur_pkg_name
            sys.modules[cur_pkg_name] = sub_mod

        full_mod_name = f"{pkg_name}.{'.'.join(rel_parts)}"
        mod_spec = importlib.util.spec_from_file_location(full_mod_name, entry_file)
        if mod_spec is None or mod_spec.loader is None:
            raise ImportError(f"Unable to create module spec for {entry_file}")

        entry_mod = importlib.util.module_from_spec(mod_spec)
        entry_mod.__package__ = cur_pkg_name
        sys.modules[full_mod_name] = entry_mod
        mod_spec.loader.exec_module(entry_mod)
    finally:
        sys.dont_write_bytecode = prev_dont_write_bytecode

    if not hasattr(entry_mod, cls_name):
        raise AttributeError(f"Entry module {entry_file} does not define class {cls_name!r}")
    target_cls = getattr(entry_mod, cls_name)
    if not isinstance(target_cls, type) or not issubclass(target_cls, Method):
        raise TypeError(f"Entry symbol {cls_name!r} in {entry_file} must subclass grove.api.Method")
    return target_cls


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

    raw_inputs = raw.get("inputs") or {}
    if not isinstance(raw_inputs, Mapping):
        raise ValueError("method.yml 'inputs' must be a mapping")
    cleaned_inputs_schema: dict[str, Mapping[str, Any]] = {}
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
        cleaned_inputs_schema[inp_name.strip()] = MappingProxyType(schema_copy)

    raw_env = raw.get("env") or {}
    if not isinstance(raw_env, Mapping):
        raise ValueError("method.yml 'env' must be a mapping of str -> str")
    cleaned_env: dict[str, str] = {}
    for env_k, env_v in raw_env.items():
        if not isinstance(env_k, str) or not env_k.strip():
            raise ValueError("Environment variable names in method.yml must be non-empty strings")
        if not isinstance(env_v, str):
            raise ValueError(f"Environment template for {env_k!r} in method.yml must be a string")
        cleaned_env[env_k.strip()] = env_v

    def _norm_string_tuple(field_name: str) -> tuple[str, ...]:
        val = raw.get(field_name)
        if val is None:
            return ()
        if isinstance(val, str):
            s = val.strip()
            return (s,) if s else ()
        if isinstance(val, list) and all(isinstance(x, str) and x.strip() for x in val):
            return tuple(x.strip() for x in val)
        raise ValueError(f"method.yml {field_name!r} must be a non-empty string or list of non-empty strings")

    when_to_use = _norm_string_tuple("when_to_use")
    constraints = _norm_string_tuple("constraints")
    raw_rec_par = raw.get("recommended_max_parallel", "")
    if raw_rec_par is None:
        rec_par = ""
    elif isinstance(raw_rec_par, bool):
        raise ValueError("method.yml 'recommended_max_parallel' must be a string or positive integer")
    elif isinstance(raw_rec_par, int):
        if raw_rec_par < 1:
            raise ValueError("method.yml 'recommended_max_parallel' integer must be >= 1")
        rec_par = str(raw_rec_par)
    elif isinstance(raw_rec_par, str):
        rec_par = raw_rec_par.strip()
    else:
        raise ValueError("method.yml 'recommended_max_parallel' must be a string or positive integer")

    return {
        "name": name,
        "spec": spec_ver,
        "description": description.strip(),
        "entry": entry.strip(),
        "notes": notes_policy,
        "agents_glob": agents_glob,
        "agent_files": agent_files,
        "inputs_schema": MappingProxyType(cleaned_inputs_schema),
        "env_templates": MappingProxyType(cleaned_env),
        "method_dir": resolved_dir,
        "when_to_use": when_to_use,
        "constraints": constraints,
        "recommended_max_parallel": rec_par,
    }


def load_method(project_dir: Path, method_ref: str) -> LoadedMethod:
    """Discover, validate, and instantiate ``method_ref`` as an isolated Python package."""
    method_dir = resolve_method_dir(project_dir, method_ref)
    manifest = parse_method_manifest(method_dir)
    method_cls = _load_method_class_from_package(
        method_dir,
        manifest["name"],
        manifest["entry"],
    )
    instance = method_cls()
    return LoadedMethod(
        name=manifest["name"],
        spec=manifest["spec"],
        description=manifest["description"],
        entry=manifest["entry"],
        notes=manifest["notes"],
        agents_glob=manifest["agents_glob"],
        agent_files=manifest["agent_files"],
        inputs_schema=manifest["inputs_schema"],
        env_templates=manifest["env_templates"],
        method_dir=method_dir,
        method_cls=method_cls,
        instance=instance,
        when_to_use=manifest["when_to_use"],
        constraints=manifest["constraints"],
        recommended_max_parallel=manifest["recommended_max_parallel"],
    )


__all__ = [
    "LoadedMethod",
    "MissingInputError",
    "ProjectConfig",
    "discover_available_methods",
    "load_method",
    "load_project_config",
    "parse_method_manifest",
    "render_env_templates",
    "resolve_method_dir",
]
