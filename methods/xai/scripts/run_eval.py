"""Objective 3-split (train / valid / test) evaluation harness for XAI."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

SPLIT_NAMES: tuple[str, ...] = ("train", "valid", "test")
_LINEAR_FLOOR: float = 1e-15
_KV_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_./-]*)\s*(?:=|:)\s*"
    r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|[-+]?(?:nan|inf|infinity))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)


def _is_raw_number(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float))


def _is_finite_num(val: Any) -> bool:
    return _is_raw_number(val) and math.isfinite(float(val))


def _detect_metric_scale(metric_name: str, scale_cfg: str, sample_val: float | None = None) -> str:
    if scale_cfg in ("linear_nmse", "db", "generic"):
        return scale_cfg
    lower = (metric_name or "").strip().lower()
    if lower.endswith("_db") or "db" in lower.split("_"):
        return "db"
    if sample_val is not None and _is_finite_num(sample_val) and float(sample_val) < 0.0:
        return "db"
    if any(tok in lower for tok in ("nmse", "mse", "err", "ber", "bler", "loss")) and (
        sample_val is None or (_is_finite_num(sample_val) and float(sample_val) >= 0.0)
    ):
        return "linear_nmse"
    return "generic"


def _to_db(val: float | None, scale: str) -> float | None:
    if val is None or not _is_finite_num(val):
        return None
    fv = float(val)
    if scale == "db":
        return round(fv, 6)
    if scale == "linear_nmse":
        if fv < 0.0:
            return round(fv, 6)
        return round(10.0 * math.log10(max(fv, _LINEAR_FLOOR)), 6)
    return None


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


def _base_metric_name(primary_metric: str) -> str:
    low = primary_metric.strip()
    for prefix in ("valid_", "val_", "test_", "train_", "eval_"):
        if low.lower().startswith(prefix) and len(low) > len(prefix):
            return low[len(prefix) :]
    return low


def _substitute_cmd(
    raw_cmd: Sequence[str],
    *,
    worktree: Path,
    out_dir: Path,
    out_json: Path,
    grove_python: str,
    split: str = "",
) -> list[str]:
    argv: list[str] = []
    for tok in raw_cmd:
        s = (
            str(tok)
            .replace("{worktree}", str(worktree))
            .replace("{out_dir}", str(out_dir))
            .replace("{out_json}", str(out_json))
            .replace("$OUTPUT_JSON", str(out_json))
            .replace("$GROVE_OUTPUT_JSON", str(out_json))
            .replace("$GROVE_PYTHON", grove_python)
            .replace("{grove_python}", grove_python)
        )
        if split:
            s = s.replace("{split}", split)
        argv.append(s)
    return argv


def _extract_stdout_json_objects(stdout_text: str) -> list[dict[str, Any]]:
    objs: list[dict[str, Any]] = []
    lines = [ln.strip() for ln in stdout_text.splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{") and ln.endswith("}"):
            try:
                parsed = json.loads(ln)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                objs.append(parsed)
    stripped = stdout_text.rstrip()
    if stripped.endswith("}"):
        last_brace = stripped.rfind("\n{")
        candidate = stripped[last_brace + 1 :] if last_brace != -1 else (stripped if stripped.startswith("{") else "")
        if candidate and "\n" in candidate:
            try:
                parsed = json.loads(candidate)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                objs.insert(0, parsed)
    return objs


def _flatten_numeric_dict(data: Mapping[str, Any], prefix: str = "") -> dict[str, float]:
    flat: dict[str, float] = {}
    for raw_k, val in data.items():
        key = str(raw_k).strip()
        if not key:
            continue
        full_key = f"{prefix}.{key}" if prefix else key
        if _is_raw_number(val):
            flat[full_key] = float(val)
            if prefix in {"metrics", "results", "scores"} and key not in flat:
                flat[key] = float(val)
        elif isinstance(val, Mapping):
            sub = _flatten_numeric_dict(val, full_key)
            for sk, sv in sub.items():
                if sk not in flat:
                    flat[sk] = sv
    return flat


def _harvest_run_outputs(
    out_json: Path,
    out_dir: Path,
    stdout_text: str,
) -> tuple[list[dict[str, Any]], dict[str, float]]:
    json_objs: list[dict[str, Any]] = []
    for candidate in (
        out_json,
        out_dir / "metrics.json",
        out_dir / "result.json",
        out_dir / "eval_metrics.json",
    ):
        if candidate.is_file():
            try:
                loaded = json.loads(candidate.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if isinstance(loaded, dict):
                json_objs.append(loaded)

    json_objs.extend(_extract_stdout_json_objects(stdout_text))

    merged_metrics: dict[str, float] = {}
    # Lower-priority stdout key=value first (later occurrences in stdout overwrite earlier steps)
    for match in _KV_RE.finditer(stdout_text):
        k_str, v_str = match.group(1), match.group(2)
        try:
            merged_metrics[k_str] = float(v_str)
        except ValueError:
            continue

    # Structured JSON dicts take precedence (earliest file wins over stdout JSON)
    for obj in reversed(json_objs):
        flat = _flatten_numeric_dict(obj)
        merged_metrics.update(flat)

    return json_objs, merged_metrics


def _read_split_entry(entry: Any, primary_metric: str, base_pm: str) -> float | None:
    if _is_raw_number(entry):
        return float(entry)
    if not isinstance(entry, Mapping):
        return None
    for k in (primary_metric, base_pm, "raw", "raw_metric", "metric", "value"):
        if k in entry and _is_raw_number(entry[k]):
            return float(entry[k])
    targets = {primary_metric.lower(), base_pm.lower()}
    for ek, ev in entry.items():
        if str(ek).lower() in targets and _is_raw_number(ev):
            return float(ev)
    return None


def _extract_nested_splits(
    json_objs: Sequence[Mapping[str, Any]],
    primary_metric: str,
    base_pm: str,
) -> dict[str, float]:
    found: dict[str, float] = {}
    alias_to_canon = {"train": "train", "valid": "valid", "val": "valid", "test": "test"}

    for obj in json_objs:
        splits_sub = obj.get("splits")
        if isinstance(splits_sub, Mapping):
            for raw_sp, sp_val in splits_sub.items():
                canon = alias_to_canon.get(str(raw_sp).strip().lower())
                if canon and canon not in found:
                    num = _read_split_entry(sp_val, primary_metric, base_pm)
                    if num is not None:
                        found[canon] = num
        for raw_sp, canon in alias_to_canon.items():
            if canon not in found and isinstance(obj.get(raw_sp), Mapping):
                num = _read_split_entry(obj[raw_sp], primary_metric, base_pm)
                if num is not None:
                    found[canon] = num
    return found


def _split_candidate_keys(split: str, pm: str, base_pm: str) -> tuple[str, ...]:
    names = [pm] if pm.lower() == base_pm.lower() else [pm, base_pm]
    prefixes = ("valid", "val") if split == "valid" else (split,)
    candidates: list[str] = []
    for pfx in prefixes:
        for m in names:
            candidates.extend(
                (
                    f"{pfx}_{m}",
                    f"{m}_{pfx}",
                    f"{pfx}/{m}",
                    f"{pfx}.{m}",
                    f"splits.{pfx}.{m}",
                )
            )
        candidates.extend((f"splits.{pfx}", f"splits.{pfx}.raw"))
    return tuple(dict.fromkeys(c.lower() for c in candidates))


def _lookup_case_insensitive(metrics_map: Mapping[str, float], target_keys_lower: Sequence[str]) -> float | None:
    lower_lookup: dict[str, list[float]] = {}
    for k, v in metrics_map.items():
        lower_lookup.setdefault(k.lower(), []).append(v)
    for tk in target_keys_lower:
        if tk in lower_lookup and len(lower_lookup[tk]) == 1:
            return lower_lookup[tk][0]
    return None


def _lookup_bare_primary(metrics_map: Mapping[str, float], primary_metric: str) -> tuple[str, float] | None:
    pm = primary_metric.strip()
    if pm in metrics_map:
        return pm, metrics_map[pm]
    ci_matches = [(k, v) for k, v in metrics_map.items() if k.lower() == pm.lower()]
    if len(ci_matches) == 1:
        return ci_matches[0]
    for prefix in ("val_", "valid_", "eval_"):
        pref_target = f"{prefix}{pm}".lower()
        pref_matches = [(k, v) for k, v in metrics_map.items() if k.lower() == pref_target]
        if len(pref_matches) == 1:
            return pref_matches[0]
    suffix_matches = [
        (k, v)
        for k, v in metrics_map.items()
        if k.lower().endswith(f"_{pm.lower()}") and not k.lower().startswith(("train_", "test_"))
    ]
    if len(suffix_matches) == 1:
        return suffix_matches[0]
    return None


def _resolve_split_commands(spec: Mapping[str, Any], eval_cmd: list[str]) -> dict[str, list[str]]:
    raw_splits = spec.get("split_eval_cmds")
    out: dict[str, list[str]] = {}
    key_map = {"train": "train", "valid": "valid", "val": "valid", "test": "test"}
    if isinstance(raw_splits, Mapping):
        for rk, rv in raw_splits.items():
            canon = key_map.get(str(rk).strip().lower())
            if canon and isinstance(rv, list) and rv and all(isinstance(x, str) and x.strip() for x in rv):
                out[canon] = [x.strip() for x in rv]
    has_split_placeholder = any("{split}" in tok for tok in eval_cmd)
    if has_split_placeholder:
        for sp in SPLIT_NAMES:
            if sp not in out:
                out[sp] = list(eval_cmd)
    return {sp: out[sp] for sp in SPLIT_NAMES if sp in out}


def _unlink_stale_metric_files(out_dir: Path, out_json: Path) -> None:
    for p in (out_json, out_dir / "metrics.json", out_dir / "result.json", out_dir / "eval_metrics.json"):
        p.unlink(missing_ok=True)


def _run_one_subprocess(
    argv: list[str],
    *,
    worktree: Path,
    out_json: Path,
    split_tag: str = "",
) -> tuple[int, str, str]:
    sub_env = dict(os.environ)
    # Parallel candidates share CPU cores. Keep explicit job/user thread settings.
    sub_env.setdefault("OPENBLAS_NUM_THREADS", "1")
    sub_env.setdefault("OMP_NUM_THREADS", "1")
    sub_env["OUTPUT_JSON"] = str(out_json)
    sub_env["GROVE_OUTPUT_JSON"] = str(out_json)
    sub_env["PYTHONUNBUFFERED"] = "1"
    if split_tag:
        sub_env["XAI_EVAL_SPLIT"] = split_tag
    try:
        proc = subprocess.run(
            argv,
            cwd=str(worktree),
            env=sub_env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _build_failure_payload(
    error: str,
    *,
    resolved_scale: str,
    eval_seconds: float,
    stdout_tail: str,
) -> dict[str, Any]:
    empty_sp = {sp: {"raw": None, "db": None} for sp in SPLIT_NAMES}
    return {
        "ok": False,
        "error": error,
        "raw_metric": None,
        "nmse_db": None,
        "resolved_scale": resolved_scale,
        "train_metric": None,
        "valid_metric": None,
        "test_metric": None,
        "train_db": None,
        "valid_db": None,
        "test_db": None,
        "splits": empty_sp,
        "aux_metrics": {},
        "eval_seconds": eval_seconds,
        "stdout_tail": stdout_tail[-2000:],
    }


def _collect_aux_metrics(metrics_map: Mapping[str, float], excluded_keys: set[str]) -> dict[str, float]:
    aux: dict[str, float] = {}
    excluded_low = {k.lower() for k in excluded_keys}
    for k, v in metrics_map.items():
        if len(aux) >= 16:
            break
        if k.lower() in excluded_low or k.startswith("splits."):
            continue
        if _is_finite_num(v):
            aux[k] = float(v)
    return aux


def _execute_multi_split(
    split_cmds: Mapping[str, list[str]],
    *,
    split_tag: str = "",
    worktree: Path,
    out_dir: Path,
    grove_python: str,
    primary_metric: str,
    base_pm: str,
) -> tuple[str, dict[str, float | None], dict[str, float], str]:
    split_vals: dict[str, float | None] = dict.fromkeys(SPLIT_NAMES, None)
    merged_aux: dict[str, float] = {}
    log_chunks: list[str] = []

    for sp, cmd_tmpl in split_cmds.items():
        sp_out_json = out_dir / f"{sp}_result.json"
        _unlink_stale_metric_files(out_dir, sp_out_json)
        argv = _substitute_cmd(
            cmd_tmpl,
            worktree=worktree,
            out_dir=out_dir,
            out_json=sp_out_json,
            grove_python=grove_python,
            split=sp,
        )
        rc, out_txt, err_txt = _run_one_subprocess(
            argv, worktree=worktree, out_json=sp_out_json, split_tag=split_tag or sp
        )
        combined = f"=== [split={sp}] cmd={argv} rc={rc} ===\n{out_txt}\n{err_txt}".strip()
        log_chunks.append(combined)
        if rc != 0:
            full_text = "\n\n".join(log_chunks)
            (out_dir / "eval.log").write_text(full_text + "\n", encoding="utf-8")
            snippet = (err_txt.strip() or out_txt.strip())[-500:]
            return f"Split '{sp}' eval_cmd exited with code {rc}: {snippet}", split_vals, merged_aux, full_text

        json_objs, m_map = _harvest_run_outputs(sp_out_json, out_dir, out_txt)
        if split_tag and any("test" in re.split(r"[_./]", key.lower()) for key in m_map):
            raise ValueError("Trial command returned Test data. Fix the single-split contract.")
        nested = _extract_nested_splits(json_objs, primary_metric, base_pm)
        val = nested.get(sp)
        if val is None:
            val = _lookup_case_insensitive(m_map, _split_candidate_keys(sp, primary_metric, base_pm))
        if val is None:
            bare = _lookup_bare_primary(m_map, primary_metric) or _lookup_bare_primary(m_map, base_pm)
            if bare is not None:
                val = bare[1]
        if val is None:
            (out_dir / "eval.log").write_text("\n\n".join(log_chunks) + "\n", encoding="utf-8")
            return (
                f"Primary metric '{primary_metric}' not found in '{sp}' split output (keys: {sorted(m_map)[:10]}).",
                split_vals,
                merged_aux,
                "\n".join(log_chunks),
            )
        if not math.isfinite(val):
            (out_dir / "eval.log").write_text("\n\n".join(log_chunks) + "\n", encoding="utf-8")
            return (
                f"Split '{sp}' primary metric '{primary_metric}' is non-finite ({val}).",
                split_vals,
                merged_aux,
                "\n".join(log_chunks),
            )
        split_vals[sp] = float(val)
        if not sp_out_json.is_file():
            sp_out_json.write_text(json.dumps({"split": sp, primary_metric: float(val)}, indent=2), encoding="utf-8")
        for ak, av in m_map.items():
            if _is_finite_num(av) and ak.lower() not in {primary_metric.lower(), base_pm.lower()}:
                merged_aux[f"{sp}_{ak}" if not ak.lower().startswith(f"{sp}_") else ak] = float(av)

    full_log = "\n\n".join(log_chunks)
    (out_dir / "eval.log").write_text(full_log + "\n", encoding="utf-8")
    return "", split_vals, merged_aux, full_log


def _execute_single_cmd(
    eval_cmd: list[str],
    *,
    worktree: Path,
    out_dir: Path,
    grove_python: str,
    primary_metric: str,
    base_pm: str,
) -> tuple[str, dict[str, float | None], float | None, str, dict[str, float], str]:
    split_vals: dict[str, float | None] = dict.fromkeys(SPLIT_NAMES, None)
    inner_out_json = out_dir / "eval_out.json"
    _unlink_stale_metric_files(out_dir, inner_out_json)
    argv = _substitute_cmd(
        eval_cmd,
        worktree=worktree,
        out_dir=out_dir,
        out_json=inner_out_json,
        grove_python=grove_python,
    )
    rc, out_txt, err_txt = _run_one_subprocess(argv, worktree=worktree, out_json=inner_out_json)
    full_log = f"=== cmd={argv} rc={rc} ===\n{out_txt}\n{err_txt}".strip()
    (out_dir / "eval.log").write_text(full_log + "\n", encoding="utf-8")

    if rc != 0:
        snippet = (err_txt.strip() or out_txt.strip())[-500:]
        return f"eval_cmd exited with code {rc}: {snippet}", split_vals, None, "", {}, full_log

    json_objs, m_map = _harvest_run_outputs(inner_out_json, out_dir, out_txt)
    nested = _extract_nested_splits(json_objs, primary_metric, base_pm)
    for sp in SPLIT_NAMES:
        val = nested.get(sp)
        if val is None:
            val = _lookup_case_insensitive(m_map, _split_candidate_keys(sp, primary_metric, base_pm))
        if val is not None:
            if not math.isfinite(val):
                msg = f"Split '{sp}' metric '{primary_metric}' is non-finite ({val})."
                return msg, split_vals, None, "", m_map, full_log
            split_vals[sp] = float(val)

    bare_match = _lookup_bare_primary(m_map, primary_metric)
    bare_key = ""
    bare_val: float | None = None
    if bare_match is not None:
        bare_key, bare_num = bare_match
        if not math.isfinite(bare_num):
            msg = f"Primary metric '{bare_key}' is non-finite ({bare_num})."
            return msg, split_vals, None, bare_key, m_map, full_log
        bare_val = float(bare_num)

    return "", split_vals, bare_val, bare_key, m_map, full_log


def run_evaluation(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Run candidate or baseline evaluation and return structured 3-split measurement JSON."""
    primary_metric = str(spec.get("primary_metric") or "nmse").strip() or "nmse"
    metric_scale_cfg = str(spec.get("metric_scale") or "auto").strip() or "auto"
    fallback_scale = _detect_metric_scale(primary_metric, metric_scale_cfg, None)

    worktree = Path(str(spec.get("worktree") or ".")).resolve()
    raw_out_dir = str(spec.get("out_dir") or "").strip()
    if not worktree.is_dir():
        return _build_failure_payload(
            f"Worktree directory does not exist: {worktree}",
            resolved_scale=fallback_scale,
            eval_seconds=0.0,
            stdout_tail="",
        )
    if not raw_out_dir:
        return _build_failure_payload(
            "Missing 'out_dir' in eval_spec.json.",
            resolved_scale=fallback_scale,
            eval_seconds=0.0,
            stdout_tail="",
        )

    out_dir = Path(raw_out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    eval_cmd = [str(x).strip() for x in (spec.get("eval_cmd") or ()) if str(x).strip()]
    split_cmds = _resolve_split_commands(spec, eval_cmd)
    if not eval_cmd and not split_cmds:
        return _build_failure_payload(
            "eval_spec.json must define a non-empty 'eval_cmd' or 'split_eval_cmds'.",
            resolved_scale=fallback_scale,
            eval_seconds=0.0,
            stdout_tail="",
        )

    grove_python = str(spec.get("grove_python") or "").strip() or sys.executable
    base_pm = _base_metric_name(primary_metric)
    t0 = time.monotonic()

    if split_cmds:
        err, split_vals, raw_map, full_log = _execute_multi_split(
            split_cmds,
            worktree=worktree,
            out_dir=out_dir,
            grove_python=grove_python,
            primary_metric=primary_metric,
            base_pm=base_pm,
        )
        bare_val: float | None = None
        bare_key = primary_metric
    else:
        err, split_vals, bare_val, bare_key, raw_map, full_log = _execute_single_cmd(
            eval_cmd,
            worktree=worktree,
            out_dir=out_dir,
            grove_python=grove_python,
            primary_metric=primary_metric,
            base_pm=base_pm,
        )

    eval_seconds = round(time.monotonic() - t0, 4)
    if err:
        return _build_failure_payload(
            err,
            resolved_scale=fallback_scale,
            eval_seconds=eval_seconds,
            stdout_tail=full_log,
        )

    valid_metric = split_vals["valid"] if split_vals["valid"] is not None else bare_val
    train_metric = split_vals["train"]
    test_metric = split_vals["test"]
    raw_metric = valid_metric
    if train_metric is None or valid_metric is None or test_metric is None:
        avail = sorted(raw_map)[:12]
        return _build_failure_payload(
            f"Expected train/valid/test '{primary_metric}' scores (available keys: {avail}).",
            resolved_scale=fallback_scale,
            eval_seconds=eval_seconds,
            stdout_tail=full_log,
        )

    resolved_scale = _detect_metric_scale(primary_metric, metric_scale_cfg, raw_metric)
    nmse_db = _to_db(raw_metric, resolved_scale)
    train_db = _to_db(train_metric, resolved_scale)
    valid_db = _to_db(valid_metric, resolved_scale)
    test_db = _to_db(test_metric, resolved_scale)

    excluded = {primary_metric, base_pm, bare_key}
    for sp in SPLIT_NAMES:
        excluded.update(_split_candidate_keys(sp, primary_metric, base_pm))
    aux_metrics = _collect_aux_metrics(raw_map, excluded)

    print(
        f"{primary_metric}={raw_metric:.6g}" + (f" nmse_db={nmse_db:.4f}" if nmse_db is not None else ""),
        flush=True,
    )
    return {
        "ok": True,
        "error": "",
        "raw_metric": raw_metric,
        "nmse_db": nmse_db,
        "resolved_scale": resolved_scale,
        "train_metric": train_metric,
        "valid_metric": valid_metric,
        "test_metric": test_metric,
        "train_db": train_db,
        "valid_db": valid_db,
        "test_db": test_db,
        "splits": {
            "train": {"raw": train_metric, "db": train_db},
            "valid": {"raw": valid_metric, "db": valid_db},
            "test": {"raw": test_metric, "db": test_db},
        },
        "aux_metrics": aux_metrics,
        "eval_seconds": eval_seconds,
        "stdout_tail": full_log[-2000:],
    }


def _load_spec(raw_spec: str) -> tuple[dict[str, Any], str]:
    spath = Path(raw_spec)
    if spath.is_file():
        try:
            loaded = json.loads(spath.read_text(encoding="utf-8"))
        except ValueError as exc:
            return {}, f"Invalid JSON in eval_spec.json '{spath}': {exc}"
        if isinstance(loaded, Mapping):
            return dict(loaded), ""
        return {}, "eval_spec.json root must be a JSON object."
    if raw_spec.lstrip().startswith("{"):
        try:
            loaded = json.loads(raw_spec)
        except ValueError as exc:
            return {}, f"Invalid inline eval spec JSON: {exc}"
        if isinstance(loaded, Mapping):
            return dict(loaded), ""
        return {}, "eval_spec root must be a JSON object."
    return {}, f"Missing eval_spec.json at '{spath}'."


def _git(*args: str, index: Path | None = None, patch: bytes | None = None) -> bytes:
    env = {**os.environ, "GIT_LITERAL_PATHSPECS": "1"}
    if index:
        env["GIT_INDEX_FILE"] = str(index)
    proc = subprocess.run(["git", *args], env=env, input=patch, capture_output=True, check=False)
    if proc.returncode:
        raise ValueError(proc.stderr.decode(errors="replace")[-500:])
    return proc.stdout


def _snapshot(paths: list[str]) -> str:
    """Save the editable tree without touching the agent's index or changing HEAD."""
    if not paths or any(not (Path.cwd() / rel).resolve().is_relative_to(Path.cwd()) for rel in paths):
        raise ValueError("Scout must declare project-relative editable_paths for trial snapshots")
    with tempfile.TemporaryDirectory() as tmp:
        index = Path(tmp) / "index"
        _git("read-tree", "HEAD", index=index)
        for rel in paths:
            if Path(rel).exists() or _git("ls-files", "--", rel, index=index):
                _git("add", "-A", "--", rel, index=index)
        return _git("write-tree", index=index).decode().strip()


def _restore(history: dict[str, Any], paths: list[str]) -> dict[str, Any]:
    if not history["best_trial"]:
        raise ValueError("This task has no successful trial yet")
    before = _snapshot(paths)
    best = history["rows"][history["best_trial"] - 1]["tree"]
    if before != best:
        if before != history["rows"][-1]["tree"]:
            raise ValueError("Unmeasured edits present. Save or measure them before restoring.")
        if not re.fullmatch("[a-f0-9]{40,64}", best):
            raise ValueError("Invalid snapshot")
        patch = _git("diff", "--no-ext-diff", "--binary", "--no-renames", before, best, "--", *paths)
        _git("apply", "--whitespace=nowarn", "-", patch=patch)
        if _snapshot(paths) != best:
            raise ValueError("Could not reproduce the best editable tree")
    return {"ok": True, "restored": history["best_trial"], "best": history["best"]}


def _measure_trial(spec: dict[str, Any], directory: Path) -> float:
    # Never substitute the combined evaluation command here, even if it emits a Valid key.
    metric = spec["primary_metric"]
    split = spec["trial_split"]
    key = "train" if split == "train" else "valid"
    cmd = [arg.replace("{split}", split) for arg in spec["trial_cmd"]]
    error, values, _, _ = _execute_multi_split(
        {key: cmd},
        split_tag=spec["trial_split"],
        worktree=Path.cwd(),
        out_dir=directory,
        grove_python=sys.executable,
        primary_metric=metric,
        base_pm=_base_metric_name(metric),
    )
    if error or values[key] is None:
        raise ValueError(error or "No trial metric returned")
    return values[key]


def _record_score(history: dict[str, Any], row: dict[str, Any], value: float, spec: dict[str, Any]) -> None:
    scale = history.get("scale") or _detect_metric_scale(spec["primary_metric"], spec["metric_scale"], value)
    history["scale"] = scale
    score = value if scale == "generic" else _to_db(value, scale)
    history["unit"] = "" if scale == "generic" else "dB"
    if row.get("split") == "train":
        row.update(raw=value, score=score, review=False)
        return
    prior = history["best"]
    sign = 1 if history["direction"] == "max" else -1
    gain = None if prior is None else sign * (score - prior)
    # The displayed dB value is rounded. Select the checkpoint using unrounded measurements.
    prior_raw = history["rows"][history["best_trial"] - 1]["raw"] if history["best_trial"] else None
    if prior_raw is None or sign * (value - prior_raw) > 0:
        history.update(best=score, best_trial=row["trial"])
    stagnant = gain is not None and (gain <= 0 if scale == "generic" else gain < spec["min_gain_db"])
    history["stagnant"] = history.get("stagnant", 0) + 1 if stagnant else 0
    row.update(raw=value, score=score, gain=gain, best=history["best"])
    row["review"] = history["stagnant"] >= 2 or history.get("valid_count", row["trial"]) % spec["review_every"] == 0


def _run_trial(
    args: argparse.Namespace, work: Path, task: Path, cid: str, measure: Callable[[], float] | None = None
) -> dict[str, Any]:
    spec = json.loads((work / "commons/trial_spec.json").read_text(encoding="utf-8"))
    path = work / "trials" / f"{cid}.json"
    local = task / "trials.json"
    history = json.loads(local.read_text(encoding="utf-8")) if local.is_file() else {}
    if history.get("task_id") != task.name:
        history = {
            "task_id": task.name,
            "split": spec["trial_split"],
            "metric": spec["primary_metric"],
            "direction": spec["primary_direction"],
            "best_trial": None,
            "best": None,
            "rows": [],
        }
    paths = spec["editable_paths"]
    if args.restore_best:
        return _restore(history, paths)
    split = args.split or spec["trial_split"]
    if split not in ("train", spec["trial_split"]) or split not in ("train", "valid", "train_holdout"):
        raise ValueError("Only Train and the registered validation split are allowed")
    if split == "train" and not measure:
        if not spec.get("train_cmd"):
            raise ValueError("Scout must register a Train-only command")
        spec.update(trial_cmd=spec["train_cmd"], trial_split="train")
    if not args.change.strip():
        raise ValueError("Describe the experiment with --change")
    start = time.monotonic()
    number = len(history["rows"]) + 1
    history.setdefault("train_count", 0)
    history.setdefault("valid_count", number - 1)
    history["train_count" if split == "train" else "valid_count"] += 1
    row = {
        "trial": number,
        "split": split,
        "change": args.change[:300],
        "reason": args.reason[:800],
        "tree": _snapshot(paths),
    }
    try:
        if measure:
            value = float(measure())
            if not math.isfinite(value):
                raise ValueError("Non-finite trial score")
        else:
            with tempfile.TemporaryDirectory(dir=task) as tmp:
                value = _measure_trial(spec, Path(tmp))
        if row["tree"] != _snapshot(paths):
            raise ValueError("Editable code changed during measurement")
        _record_score(history, row, value, spec)
    except Exception as exc:
        row["error"] = str(exc)[:500]
    row["seconds"] = round(time.monotonic() - start, 3)
    history["rows"].append(row)
    history["count"] = number
    payload = json.dumps(history, ensure_ascii=False, allow_nan=False)
    for dest in (local, path):
        tmp_path = dest.with_suffix(".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        tmp_path.replace(dest)
    result = {k: v for k, v in history.items() if k != "rows"}
    result.update(row, ok="error" not in row)
    if row.get("review"):
        result["advice"] = "Review remaining potential. Continue as often as justified or submit the best version."
    if json.loads((work / "commons/ledger.json").read_text(encoding="utf-8")).get("finish_requested"):
        result["advice"] = "User requested finish. Submit the best available version now."
    return result


def _trial(args: argparse.Namespace) -> dict[str, Any]:
    cid = args.trial or args.restore_best
    if not re.fullmatch(r"C[0-9]+", cid):
        raise ValueError("Invalid candidate")
    task = Path(os.environ["GROVE_TASK_DIR"])
    work = Path(os.environ["GROVE_WORK_DIR"])
    if Path.cwd() != Path(os.environ["GROVE_WORK_TREE"]).resolve() or not Path(".git").is_file():
        raise ValueError("Run via grove_watch in the assigned isolated worktree")
    assignment = f"## Your Candidate Assignment: `{cid}`"
    if assignment not in (task / "order.md").read_text(encoding="utf-8"):
        raise ValueError("Candidate does not match the current order")
    return _locked_trial(args, work, task, cid)


def _locked_trial(
    args: argparse.Namespace, work: Path, task: Path, cid: str, measure: Callable[[], float] | None = None
) -> dict[str, Any]:
    directory = work / "trials"
    directory.mkdir(exist_ok=True)
    lock = directory / f"{cid}.lock"
    with lock.open("a+b") as fd:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fd.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return _run_trial(args, work, task, cid, measure)


def _native_assignment() -> tuple[Path, Path, str] | None:
    # Grove's isolated checkout is <project>/.grove/wt/<run>/<task>.
    root = Path.cwd()
    if root.parent.parent.name != "wt" or root.parent.parent.parent.name != ".grove":
        return None
    run = root.parent.parent.parent / "runs" / root.parent.name
    work, task = run / "work", run / "tasks" / root.name
    order = task / "order.md"
    if not order.is_file() or not (work / "commons/trial_spec.json").is_file():
        return None
    match = re.search(r"^## Your Candidate Assignment: `(C[0-9]+)`", order.read_text(encoding="utf-8"), re.M)
    return (work, task, match[1]) if match else None


def native_evaluation(split: str, measure: Callable[[], float]) -> float:
    """Optional project-side hook. Call before opening the dataset in a Python entrypoint."""
    assignment = _native_assignment()
    if not assignment:
        return measure()
    work, task, cid = assignment
    if split not in ("train", "valid", "train_holdout"):
        raise ValueError("Explorer cannot evaluate Test or combined splits")
    if os.environ.get("XAI_EVAL_SPLIT") == split and os.environ.get("GROVE_TASK_DIR") == str(task):
        return measure()  # The outer runner owns the record.
    args = argparse.Namespace(restore_best=None, split=split, change=f"Native {split} evaluation", reason="")
    result = _locked_trial(args, work, task, cid, measure)
    if not result["ok"]:
        raise ValueError(result["error"])
    return result["raw"]


def main() -> int:
    ap = argparse.ArgumentParser(description="Run objective XAI 3-split evaluation.")
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--spec", help="Path to a formal three-split eval_spec.json")
    mode.add_argument("--trial", metavar="CANDIDATE")
    mode.add_argument("--restore-best", metavar="CANDIDATE")
    ap.add_argument("--split", choices=("train", "valid", "train_holdout"))
    ap.add_argument("--change", default="")
    ap.add_argument("--reason", default="")
    ap.add_argument("--out", default="", help="Path to write evaluation output JSON")
    args = ap.parse_args()

    if not args.spec:
        try:
            result = _trial(args)
        except (KeyError, OSError, ValueError) as exc:
            result = {"ok": False, "error": str(exc)}
        print(json.dumps(result, ensure_ascii=False), flush=True)
        _emit_output(result, args.out)
        return 0 if result["ok"] else 1

    if _native_assignment():
        ap.error("Explorer cannot run formal Test evaluation")
    task_dir = os.environ.get("GROVE_TASK_DIR")
    if task_dir:
        order = Path(task_dir) / "order.md"
        if order.is_file() and "## Your Candidate Assignment:" in order.read_text(encoding="utf-8"):
            ap.error("Explorer cannot run formal Test evaluation")
    spec, spec_err = _load_spec(args.spec)
    if spec_err:
        _emit_output(
            _build_failure_payload(spec_err, resolved_scale="auto", eval_seconds=0.0, stdout_tail=""),
            args.out,
        )
        return 0

    result = run_evaluation(spec)
    _emit_output(result, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
