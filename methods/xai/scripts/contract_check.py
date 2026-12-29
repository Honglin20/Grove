"""Validate and normalize Stage-0 ``contract.json`` produced by ``scout`` for XAI."""

from __future__ import annotations

import argparse
import json
import math
import os
import posixpath
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_VALID_DIRECTIONS = frozenset({"min", "max"})
_VALID_SCALES = frozenset({"auto", "linear_nmse", "db", "generic"})


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _emit_output(payload: Mapping[str, Any], out_arg: str) -> None:
    text = json.dumps(dict(payload), ensure_ascii=False, indent=2)
    targets: list[Path] = []
    seen: set[str] = set()
    for raw_target in (out_arg, os.environ.get("OUTPUT_JSON", ""), os.environ.get("GROVE_OUTPUT_JSON", "")):
        cleaned = (raw_target or "").strip()
        if not cleaned:
            continue
        resolved = str(Path(cleaned).resolve())
        if resolved not in seen:
            seen.add(resolved)
            targets.append(Path(cleaned))
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _is_grove_internal(rel_path: str) -> bool:
    first = rel_path.split("/", 1)[0]
    return first in {".grove", ".grove_pyshim", ".git"}


def _normalize_single_rel_path(
    raw_item: Any,
    field: str,
    project_dir: Path,
    errors: list[str],
) -> str | None:
    if not isinstance(raw_item, str) or not raw_item.strip():
        errors.append(f"{field} entries must be non-empty relative path strings, got {raw_item!r}.")
        return None
    cleaned = raw_item.strip().replace("\\", "/")
    candidate = Path(cleaned)
    if candidate.is_absolute():
        try:
            rel = candidate.resolve().relative_to(project_dir).as_posix()
        except ValueError:
            errors.append(f"{field} entry '{raw_item}' resolves outside project_dir '{project_dir}'.")
            return None
    else:
        rel = posixpath.normpath(cleaned).lstrip("/")
    if rel in {"", "."}:
        errors.append(f"{field} entry '{raw_item}' is too broad; list specific files or subdirectories.")
        return None
    if rel == ".." or rel.startswith("../"):
        errors.append(f"{field} entry '{raw_item}' must stay inside project_dir without '..' traversal.")
        return None
    resolved = (project_dir / rel).resolve()
    if resolved != project_dir and project_dir not in resolved.parents:
        errors.append(f"{field} entry '{raw_item}' escapes project_dir via symlink.")
        return None
    return rel.rstrip("/")


def _normalize_path_list(
    raw_val: Any,
    field: str,
    project_dir: Path,
    errors: list[str],
    *,
    forbid_grove: bool,
) -> list[str]:
    if raw_val is None:
        return []
    if not isinstance(raw_val, list):
        errors.append(f"{field} must be a list of relative paths inside project_dir.")
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_val:
        rel = _normalize_single_rel_path(item, field, project_dir, errors)
        if rel is None:
            continue
        if _is_grove_internal(rel):
            if forbid_grove:
                errors.append(f"{field} must never include '.grove' or git metadata path '{rel}'.")
            continue
        if rel not in seen:
            seen.add(rel)
            out.append(rel)
    return out


def _paths_overlap(path_a: str, path_b: str) -> bool:
    return path_a == path_b or path_a.startswith(f"{path_b}/") or path_b.startswith(f"{path_a}/")


def _check_path_disjointness(
    editable: list[str],
    fixed: list[str],
    hidden: list[str],
    errors: list[str],
) -> None:
    for ep in editable:
        errors.extend(
            f"editable_paths entry '{ep}' overlaps protected fixed_paths entry '{fp}'."
            for fp in fixed
            if _paths_overlap(ep, fp)
        )
        errors.extend(
            f"editable_paths entry '{ep}' overlaps sealed hidden_test_paths entry '{hp}'."
            for hp in hidden
            if _paths_overlap(ep, hp)
        )


def _normalize_cmd_argv(raw_cmd: Any, field: str, errors: list[str]) -> list[str]:
    if not isinstance(raw_cmd, list) or not raw_cmd:
        errors.append(f"{field} must be a non-empty list[str] of command arguments.")
        return []
    norm: list[str] = []
    for idx, tok in enumerate(raw_cmd):
        if not isinstance(tok, str) or not tok.strip():
            errors.append(f"{field}[{idx}] must be a non-empty string, got {tok!r}.")
        else:
            norm.append(tok.strip())
    return norm


def _normalize_split_eval_cmds(raw_splits: Any, errors: list[str]) -> dict[str, list[str]]:
    if raw_splits is None:
        return {}
    if not isinstance(raw_splits, Mapping):
        errors.append("split_eval_cmds must be a dict mapping {'train', 'valid', 'test'} to list[str] commands.")
        return {}
    out: dict[str, list[str]] = {}
    key_map = {"train": "train", "valid": "valid", "val": "valid", "test": "test"}
    for raw_k, raw_v in raw_splits.items():
        k_clean = str(raw_k).strip().lower()
        canon = key_map.get(k_clean)
        if canon is None:
            errors.append(
                f"split_eval_cmds key {raw_k!r} is invalid; allowed keys are 'train', 'valid', 'test'."
            )
            continue
        if raw_v is None or raw_v == []:
            continue
        argv = _normalize_cmd_argv(raw_v, f"split_eval_cmds.{canon}", errors)
        if argv:
            out[canon] = argv
    return out


def _normalize_eval_cmds(
    raw_eval_cmd: Any,
    raw_split_cmds: Any,
    errors: list[str],
) -> tuple[list[str], dict[str, list[str]]]:
    split_cmds = _normalize_split_eval_cmds(raw_split_cmds, errors)
    if (raw_eval_cmd is None or raw_eval_cmd == []) and split_cmds:
        fallback = split_cmds.get("valid") or split_cmds.get("test") or next(iter(split_cmds.values()))
        return list(fallback), split_cmds
    eval_cmd = _normalize_cmd_argv(raw_eval_cmd, "eval_cmd", errors)
    return eval_cmd, split_cmds


def _normalize_metric_fields(raw: Mapping[str, Any], errors: list[str]) -> tuple[str, str, str]:
    raw_pm = raw.get("primary_metric")
    if raw_pm is None:
        primary_metric = "nmse"
    elif isinstance(raw_pm, str) and raw_pm.strip():
        primary_metric = raw_pm.strip()
    else:
        errors.append("primary_metric must be a non-empty string.")
        primary_metric = "nmse"

    raw_dir = raw.get("primary_direction")
    if raw_dir is None or (isinstance(raw_dir, str) and not raw_dir.strip()):
        primary_direction = "min"
    elif isinstance(raw_dir, str) and raw_dir.strip() in _VALID_DIRECTIONS:
        primary_direction = raw_dir.strip()
    else:
        errors.append("primary_direction must be 'min' or 'max'.")
        primary_direction = "min"

    raw_scale = raw.get("metric_scale")
    if raw_scale is None or (isinstance(raw_scale, str) and not raw_scale.strip()):
        metric_scale = "auto"
    elif isinstance(raw_scale, str) and raw_scale.strip() in _VALID_SCALES:
        metric_scale = raw_scale.strip()
    else:
        errors.append("metric_scale must be one of 'auto', 'linear_nmse', 'db', or 'generic'.")
        metric_scale = "auto"

    return primary_metric, primary_direction, metric_scale


def _normalize_wb_baseline(raw_wb: Any, primary_metric: str, errors: list[str]) -> dict[str, Any]:
    if raw_wb is None:
        return {}
    if not isinstance(raw_wb, Mapping):
        errors.append("wb_baseline must be a dict/object when provided.")
        return {}
    out: dict[str, Any] = {}
    if raw_wb.get("name") is not None:
        out["name"] = str(raw_wb["name"]).strip() or "Classical WB"
    metric_val: float | None = None
    for key in ("raw_metric", "valid_metric", "metric", primary_metric):
        if key in raw_wb and raw_wb[key] is not None:
            if not _is_num(raw_wb[key]):
                errors.append(f"wb_baseline.{key} must be a finite number.")
            elif metric_val is None:
                metric_val = float(raw_wb[key])
    if metric_val is not None:
        out["raw_metric"] = metric_val
    for k, v in raw_wb.items():
        ks = str(k)
        if ks not in out and (v is None or isinstance(v, (str, bool)) or _is_num(v)):
            out[ks] = float(v) if _is_num(v) and not isinstance(v, int) else v
    return out


def _normalize_optional_scalars(
    raw: Mapping[str, Any],
    errors: list[str],
) -> tuple[float | None, int | None, str]:
    raw_bm = raw.get("baseline_metric")
    baseline_metric: float | None = None
    if raw_bm is not None:
        if _is_num(raw_bm):
            baseline_metric = float(raw_bm)
        else:
            errors.append("baseline_metric must be a finite float or null.")

    raw_bnp = raw.get("baseline_neural_params")
    baseline_neural_params: int | None = None
    if raw_bnp is not None:
        is_valid_int = (
            not isinstance(raw_bnp, bool)
            and isinstance(raw_bnp, (int, float))
            and math.isfinite(float(raw_bnp))
            and float(raw_bnp) >= 0
            and float(raw_bnp).is_integer()
        )
        if is_valid_int:
            baseline_neural_params = int(raw_bnp)
        else:
            errors.append("baseline_neural_params must be a non-negative integer or null.")

    raw_ps = raw.get("problem_summary")
    if raw_ps is None:
        problem_summary = ""
    elif isinstance(raw_ps, str):
        problem_summary = raw_ps.strip()
    else:
        errors.append("problem_summary must be a string.")
        problem_summary = ""

    return baseline_metric, baseline_neural_params, problem_summary


def _normalize_single_direction(idx: int, item: Any, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(item, Mapping):
        errors.append(f"seed_directions[{idx}] must be an object/dict.")
        return None
    title = item.get("title")
    if not isinstance(title, str) or not title.strip():
        errors.append(f"seed_directions[{idx}].title must be a non-empty string.")
        return None
    clean_title = title.strip()

    raw_short = item.get("short")
    if raw_short is not None and not isinstance(raw_short, str):
        errors.append(f"seed_directions[{idx}].short must be a string.")
        short = clean_title[:12]
    else:
        short = raw_short.strip() if isinstance(raw_short, str) and raw_short.strip() else clean_title[:12]

    raw_fam = item.get("family")
    if raw_fam is not None and not isinstance(raw_fam, str):
        errors.append(f"seed_directions[{idx}].family must be a string.")
        family = "analytical_signal_processing"
    else:
        family = raw_fam.strip() if isinstance(raw_fam, str) and raw_fam.strip() else "analytical_signal_processing"

    raw_hyp = item.get("hypothesis")
    if not isinstance(raw_hyp, str) or not raw_hyp.strip():
        errors.append(f"seed_directions[{idx}].hypothesis must be a non-empty string.")
        hypothesis = ""
    else:
        hypothesis = raw_hyp.strip()

    raw_refs = item.get("inspired_refs")
    refs: list[str] = []
    if raw_refs is None:
        refs = []
    elif isinstance(raw_refs, str):
        refs = [raw_refs.strip()] if raw_refs.strip() else []
    elif isinstance(raw_refs, list) and all(isinstance(r, str) for r in raw_refs):
        refs = [r.strip() for r in raw_refs if r.strip()]
    else:
        errors.append(f"seed_directions[{idx}].inspired_refs must be a list[str].")

    out: dict[str, Any] = {
        "title": clean_title,
        "short": short,
        "family": family,
        "hypothesis": hypothesis,
        "inspired_refs": refs,
    }
    epist = item.get("epistemology")
    if isinstance(epist, str) and epist.strip() in {"first_principles", "open_literature"}:
        out["epistemology"] = epist.strip()
    return out


def _normalize_seed_directions(raw_dirs: Any, errors: list[str]) -> list[dict[str, Any]]:
    if raw_dirs is None:
        return []
    if not isinstance(raw_dirs, list):
        errors.append("seed_directions must be a list of direction dicts.")
        return []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_dirs):
        norm = _normalize_single_direction(idx, item, errors)
        if norm is not None:
            out.append(norm)
    return out


def validate_and_normalize_contract(raw: Mapping[str, Any], project_dir: Path) -> tuple[list[str], dict[str, Any]]:
    """Validate raw ``contract.json`` mapping and return ``(errors, normalized_contract)``."""
    errors: list[str] = []
    eval_cmd, split_eval_cmds = _normalize_eval_cmds(raw.get("eval_cmd"), raw.get("split_eval_cmds"), errors)
    primary_metric, primary_direction, metric_scale = _normalize_metric_fields(raw, errors)

    editable_paths = _normalize_path_list(
        raw.get("editable_paths"), "editable_paths", project_dir, errors, forbid_grove=True
    )
    fixed_paths = _normalize_path_list(
        raw.get("fixed_paths"), "fixed_paths", project_dir, errors, forbid_grove=False
    )
    hidden_test_paths = _normalize_path_list(
        raw.get("hidden_test_paths"), "hidden_test_paths", project_dir, errors, forbid_grove=False
    )
    _check_path_disjointness(editable_paths, fixed_paths, hidden_test_paths, errors)

    baseline_metric, baseline_neural_params, problem_summary = _normalize_optional_scalars(raw, errors)
    wb_baseline = _normalize_wb_baseline(raw.get("wb_baseline"), primary_metric, errors)
    seed_directions = _normalize_seed_directions(raw.get("seed_directions"), errors)

    normalized: dict[str, Any] = {
        "eval_cmd": eval_cmd,
        "split_eval_cmds": split_eval_cmds,
        "primary_metric": primary_metric,
        "primary_direction": primary_direction,
        "metric_scale": metric_scale,
        "editable_paths": editable_paths,
        "fixed_paths": fixed_paths,
        "hidden_test_paths": hidden_test_paths,
        "baseline_metric": baseline_metric,
        "baseline_neural_params": baseline_neural_params,
        "wb_baseline": wb_baseline,
        "problem_summary": problem_summary,
        "seed_directions": seed_directions,
    }
    return errors, normalized


def main() -> int:
    ap = argparse.ArgumentParser(description="Validate and normalize Stage-0 XAI contract.json.")
    ap.add_argument("--contract", "--contract-json", dest="contract", required=True, help="Path to contract.json")
    ap.add_argument("--project-dir", required=True, help="Path to target project root directory")
    ap.add_argument("--out", default="", help="Path to write validated contract output JSON")
    args = ap.parse_args()

    proj_dir = Path(args.project_dir).resolve()
    if not proj_dir.is_dir():
        _emit_output(
            {"ok": False, "errors": [f"project_dir does not exist or is not a directory: {proj_dir}"], "contract": {}},
            args.out,
        )
        return 0

    cpath = Path(args.contract)
    if not cpath.is_file():
        _emit_output(
            {"ok": False, "errors": [f"Missing contract.json at '{cpath}'."], "contract": {}},
            args.out,
        )
        return 0

    try:
        loaded = json.loads(cpath.read_text(encoding="utf-8"))
    except ValueError as exc:
        _emit_output(
            {"ok": False, "errors": [f"Malformed JSON in contract.json: {exc}"], "contract": {}},
            args.out,
        )
        return 0

    if not isinstance(loaded, Mapping):
        _emit_output(
            {"ok": False, "errors": ["contract.json root must be a JSON object/dict."], "contract": {}},
            args.out,
        )
        return 0

    errors, normalized = validate_and_normalize_contract(loaded, proj_dir)
    _emit_output({"ok": len(errors) == 0, "errors": errors, "contract": normalized}, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
