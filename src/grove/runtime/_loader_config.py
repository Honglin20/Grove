"""Project ``grove.yml`` configuration loader and environment template renderer."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

from grove.spec import MAX_WAIT_SECONDS, parse_duration_seconds

_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")
_ALLOWED_GROVE_TOP_KEYS: frozenset[str] = frozenset({"method", "run", "inputs", "output"})
_ALLOWED_RUN_KEYS: frozenset[str] = frozenset(
    {
        "max_parallel",
        "seed",
        "resources",
        "workspace",
        "budget",
        "dataset",
        "agent_idle_timeout",
        "patrol_interval",
        "baseline",
    }
)
_ALLOWED_WORKSPACE_KEYS: frozenset[str] = frozenset(
    {"mounts", "env", "python_editable_redirect", "protected_paths", "hidden_paths"}
)
_ALLOWED_BUDGET_KEYS: frozenset[str] = frozenset({"walltime", "active_time", "tasks"})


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
    """Resolve ``{{ inputs.x }}``, ``{{ run.dir }}``, ``{{ work.dir }}``, ``{{ project.dir }}``,
    ``{{ method.dir }}``, and ``{{ task.workdir }}``."""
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
    dataset: Mapping[str, Any] = field(default_factory=dict)
    baseline: Mapping[str, Any] = field(default_factory=dict)
    agent_idle_timeout: str | float | None = None
    patrol_interval: str | float | None = None
    raw_inputs: Mapping[str, Any] = field(default_factory=dict)
    # What the project's jobs print as progress and as readings (``grove.yml`` ``output:``), as declared
    output: Mapping[str, Any] = field(default_factory=dict)
    # False when grove.yml does not set run.max_parallel and the default of 1 is in effect.
    max_parallel_explicit: bool = False

    def to_dict(self) -> dict[str, Any]:
        run_section: dict[str, Any] = {
            "max_parallel": self.max_parallel,
            "seed": self.seed,
            "resources": copy.deepcopy(dict(self.resources)),
            "workspace": copy.deepcopy(dict(self.workspace)),
            "budget": copy.deepcopy(dict(self.budget)),
        }
        if self.dataset:
            run_section["dataset"] = copy.deepcopy(dict(self.dataset))
        if self.baseline:
            run_section["baseline"] = copy.deepcopy(dict(self.baseline))
        if self.agent_idle_timeout is not None:
            run_section["agent_idle_timeout"] = self.agent_idle_timeout
        if self.patrol_interval is not None:
            run_section["patrol_interval"] = self.patrol_interval
        out: dict[str, Any] = {
            "project_dir": str(self.project_dir),
            "method": self.method_ref,
            "run": run_section,
            "inputs": copy.deepcopy(dict(self.raw_inputs)),
        }
        if self.output:
            out["output"] = copy.deepcopy(dict(self.output))
        return out


def _validate_single_resource_pool(pool_name: Any, pool_cfg: Any) -> tuple[str, dict[str, Any]]:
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
        valid_pr = (
            isinstance(pr, list)
            and len(pr) == 2
            and not any(isinstance(x, bool) or not isinstance(x, int) for x in pr)
            and pr[0] > 0
            and pr[1] >= pr[0]
        )
        if not valid_pr:
            raise ValueError(f"Resource pool {pool_name!r} 'port_range' must be [start_port, end_port]")
    env_map = pool_cfg.get("env") or {}
    if not isinstance(env_map, Mapping):
        raise ValueError(f"Resource pool {pool_name!r} 'env' must be a mapping")
    cleaned = {
        **({"tokens": [str(t) for t in pool_cfg["tokens"]]} if has_tokens else {}),
        **({"port_range": [int(pool_cfg["port_range"][0]), int(pool_cfg["port_range"][1])]} if has_ports else {}),
        "env": {str(k): str(v) for k, v in env_map.items()},
    }
    return pool_name.strip(), cleaned


def _validate_resources_section(resources_raw: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(resources_raw, Mapping):
        raise ValueError("grove.yml run.resources must be a mapping")
    cleaned: dict[str, dict[str, Any]] = {}
    for pool_name, pool_cfg in resources_raw.items():
        clean_name, clean_cfg = _validate_single_resource_pool(pool_name, pool_cfg)
        cleaned[clean_name] = clean_cfg
    return cleaned


def _validate_workspace_section(ws_raw: Any) -> dict[str, Any]:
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
    return {
        "mounts": [x.strip() for x in mounts],
        "protected_paths": [x.strip() for x in protected_paths],
        "hidden_paths": [x.strip() for x in hidden_paths],
        "env": dict(ws_env),
        "python_editable_redirect": editable_redir,
    }


def _validate_budget_section(budget_raw: Any) -> dict[str, Any]:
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
    return cleaned_budget


def _validate_output_section(raw_output: Any) -> dict[str, Any]:
    """grove.yml ``output``: what the project's jobs print as progress and as readings, in templates the base
    compiles (work order WP15). Nothing declared is an empty section."""
    if raw_output is None:
        return {}
    from grove.runtime.patterns import normalise_output

    return normalise_output(raw_output, where="grove.yml output")


def _validate_baseline_section(raw_baseline: Any) -> dict[str, Any]:
    if raw_baseline is None:
        return {}
    from grove.runtime.baseline import validate_baseline_config

    return validate_baseline_config(raw_baseline)


def _validate_optional_run_durations(run_raw: Mapping[str, Any]) -> tuple[Any, Any]:
    agent_idle_raw = run_raw.get("agent_idle_timeout")
    if agent_idle_raw is not None:
        if isinstance(agent_idle_raw, bool):
            raise ValueError(f"grove.yml run.agent_idle_timeout must be a duration or 0, got {agent_idle_raw!r}")
        if not (isinstance(agent_idle_raw, (int, float)) and float(agent_idle_raw) == 0.0):
            parse_duration_seconds(agent_idle_raw)

    patrol_raw = run_raw.get("patrol_interval")
    if patrol_raw is not None:
        if isinstance(patrol_raw, bool):
            raise ValueError(f"grove.yml run.patrol_interval must be a positive duration, got {patrol_raw!r}")
        try:
            patrol_sec = parse_duration_seconds(patrol_raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid grove.yml run.patrol_interval {patrol_raw!r}: {exc}") from exc
        if patrol_sec > float(MAX_WAIT_SECONDS):
            raise ValueError(
                f"grove.yml run.patrol_interval must be <= {MAX_WAIT_SECONDS}s (20m), got {patrol_raw!r}"
            )
    return agent_idle_raw, patrol_raw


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

    cleaned_resources = _validate_resources_section(run_raw.get("resources") or {})
    cleaned_workspace = _validate_workspace_section(run_raw.get("workspace") or {})
    cleaned_budget = _validate_budget_section(run_raw.get("budget") or {})
    cleaned_baseline = _validate_baseline_section(run_raw.get("baseline"))
    cleaned_dataset: dict[str, Any] = {}
    if run_raw.get("dataset") is not None:
        from grove.runtime._dataset_schema import parse_dataset_config

        parse_dataset_config(run_raw["dataset"])
        cleaned_dataset = copy.deepcopy(dict(run_raw["dataset"]))

    agent_idle_raw, patrol_raw = _validate_optional_run_durations(run_raw)

    inputs_raw = raw.get("inputs") or {}
    if not isinstance(inputs_raw, Mapping):
        raise ValueError("grove.yml 'inputs' section must be a mapping")

    # What the jobs print, declared (work order WP15); a template that cannot be read is refused here
    cleaned_output = _validate_output_section(raw.get("output"))

    return ProjectConfig(
        project_dir=resolved_proj,
        method_ref=method_ref.strip(),
        max_parallel=max_parallel,
        seed=seed_raw,
        resources=MappingProxyType(cleaned_resources),
        workspace=MappingProxyType(cleaned_workspace),
        budget=MappingProxyType(cleaned_budget),
        dataset=MappingProxyType(cleaned_dataset),
        baseline=MappingProxyType(cleaned_baseline),
        agent_idle_timeout=agent_idle_raw,
        patrol_interval=patrol_raw,
        raw_inputs=MappingProxyType(copy.deepcopy(dict(inputs_raw))),
        output=MappingProxyType(cleaned_output),
        max_parallel_explicit="max_parallel" in run_raw,
    )


__all__ = [
    "ProjectConfig",
    "load_project_config",
    "render_env_templates",
]
