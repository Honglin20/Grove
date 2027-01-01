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
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from grove.api import Method
from grove.runtime import _loader_manifest
from grove.runtime._loader_cache import load_cached
from grove.runtime._loader_config import ProjectConfig, load_project_config, render_env_templates
from grove.runtime._loader_manifest import MissingInputError, _check_input_value_type
from grove.spec import NotesPolicy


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
        direct_rel = (resolved_proj / as_path).resolve()
        if "/" in cleaned or "\\" in cleaned or (direct_rel / "method.yml").is_file():
            candidates.append(direct_rel)
        candidates.append((resolved_proj / "methods" / cleaned).resolve())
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


def _register_synthetic_package(method_dir: Path, pkg_name: str, rel_parts: Sequence[str]) -> str:
    """Register ``pkg_name`` and any intermediate subpackages in ``sys.modules``; return parent package name."""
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
    return cur_pkg_name


def _synthetic_package_name(method_dir: Path, method_name: str) -> str:
    """The name the modules of ``method_dir`` are loaded under: one per method directory."""
    dir_hash = hashlib.sha256(str(Path(method_dir).resolve()).encode("utf-8")).hexdigest()[:12]
    return f"_grove_dyn_pkg_{method_name}_{dir_hash}"


def _load_method_class_from_package(method_dir: Path, method_name: str, entry: str) -> type[Method]:
    """Load ``<module_file>:<ClassName>`` inside ``method_dir`` as a synthetic package
    supporting ``from . import ...``."""
    if ":" not in entry:
        raise ValueError(f"Invalid method.yml entry {entry!r}: expected '<module>:<ClassName>'")
    mod_part, cls_name = (part.strip() for part in entry.split(":", 1))
    if not mod_part or not cls_name:
        raise ValueError(f"Invalid method.yml entry {entry!r}: expected '<module>:<ClassName>'")

    rel_file = mod_part if mod_part.endswith(".py") else f"{mod_part}.py"
    entry_file = (method_dir / rel_file).resolve()
    if not entry_file.is_relative_to(method_dir.resolve()) or not entry_file.is_file():
        raise FileNotFoundError(f"Method entry file {rel_file!r} not found inside {method_dir}")

    pkg_name = _synthetic_package_name(method_dir, method_name)
    for stale_key in [k for k in sys.modules if k == pkg_name or k.startswith(f"{pkg_name}.")]:
        sys.modules.pop(stale_key, None)

    prev_dont_write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        rel_parts = list(entry_file.relative_to(method_dir).with_suffix("").parts)
        parent_pkg = _register_synthetic_package(method_dir, pkg_name, rel_parts)
        full_mod_name = f"{pkg_name}.{'.'.join(rel_parts)}"
        mod_spec = importlib.util.spec_from_file_location(full_mod_name, entry_file)
        if mod_spec is None or mod_spec.loader is None:
            raise ImportError(f"Unable to create module spec for {entry_file}")
        entry_mod = importlib.util.module_from_spec(mod_spec)
        entry_mod.__package__ = parent_pkg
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


def _manifest_of(method_dir: Path) -> dict[str, Any]:
    """``method.yml`` of ``method_dir`` read and validated, without the cache."""
    return _loader_manifest.parse_method_manifest(method_dir)


def parse_method_manifest(method_dir: Path) -> dict[str, Any]:
    """``method.yml`` of ``method_dir`` parsed and validated; kept while the directory does not change."""
    return load_cached(Path(method_dir), parse_manifest=lambda: _manifest_of(Path(method_dir)))[0]


def load_method(project_dir: Path, method_ref: str) -> LoadedMethod:
    """Discover, validate, and instantiate ``method_ref`` as an isolated Python package.

    The manifest and the class are those the engine loaded from this directory already, when no file of the
    directory changed since (``_loader_cache``); the instance is new each time.
    """
    method_dir = resolve_method_dir(project_dir, method_ref)
    manifest, method_cls = load_cached(
        method_dir,
        parse_manifest=lambda: _manifest_of(method_dir),
        pkg_name_of=lambda parsed: _synthetic_package_name(method_dir, parsed["name"]),
        load_class=lambda parsed: _load_method_class_from_package(method_dir, parsed["name"], parsed["entry"]),
    )
    assert method_cls is not None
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
    "_builtin_methods_root",
    "_check_input_value_type",
    "discover_available_methods",
    "load_method",
    "load_project_config",
    "parse_method_manifest",
    "render_env_templates",
    "resolve_method_dir",
]
