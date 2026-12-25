"""Trusted domain-neutral experiment runner (``prepare``, ``evaluate``, ``archive``).

Invoked as a separate Grove script task:
``$GROVE_PYTHON -m grove.runtime._experiment_runner <prepare|evaluate|archive>``
with JSON request configuration passed in ``GROVE_EXPERIMENT_REQUEST``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from grove.runtime._measurements import (
    aggregate_runs,
    check_research_spec,
    compute_noise_std,
    digest_json,
    require,
    validate_measurement,
)

_UNITS: dict[str, float] = {
    alias: seconds
    for names, seconds in (
        ("ms msec", 0.001),
        ("s sec second seconds", 1.0),
        ("m min minute minutes", 60.0),
        ("h hr hour hours", 3600.0),
        ("d day days", 86400.0),
        ("w week weeks", 604800.0),
        ("M month months", 30.44 * 86400.0),
        ("y year years", 365.25 * 86400.0),
    )
    for alias in names.split()
}


def parse_walltime(text: str) -> float:
    if re.fullmatch(r"\d+(\.\d+)?", text):
        total = float(text)
    else:
        total = 0.0
        rem = text
        while rem:
            m = re.match(r"(\d+(?:\.\d+)?|\.\d+)\s*([a-zA-Z]+)\s*", rem)
            require(m is not None and m[2] in _UNITS, "Invalid max_walltime")
            assert m is not None
            total += float(m[1]) * _UNITS[m[2]]
            rem = rem[m.end() :]
    require(math.isfinite(total) and total >= 0.001, "Invalid max_walltime")
    return total


def parse_research_markdown(markdown: str) -> tuple[dict[str, Any], str]:
    """Parse ``research.md`` YAML frontmatter (strictly 7 standard keys) and return ``(limits, body)``."""
    parts = re.split(r"(?m)^---[ \t]*$", markdown, maxsplit=2)
    require(len(parts) == 3 and not parts[0].strip() and bool(parts[2].strip()), "Missing task front matter or body")
    cfg: dict[str, Any] = {
        "max_concurrent_workers": 8,
        "max_proposals": None,
        "max_parallel_evaluations": None,
        "max_walltime": None,
        "evaluation_timeout_seconds": None,
    }
    seen: set[str] = set()
    for line in parts[1].splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, sep, val = line.partition(":")
        key = key.strip()
        require(sep and key not in seen and key in (*cfg, "title", "base_branch"), f"Unexpected or duplicate key {key}")
        seen.add(key)
        val = re.split(r"\s+#", val, maxsplit=1)[0].strip().strip("\"'")
        if key in ("title", "base_branch"):
            cfg[key] = val
        elif val.lower() in ("", "null", "~"):
            cfg[key] = None
        elif key == "max_walltime":
            cfg[key] = parse_walltime(val)
        elif key == "evaluation_timeout_seconds":
            timeout = float(val)
            require(math.isfinite(timeout) and timeout > 0, "Invalid evaluation timeout")
            cfg[key] = timeout
        else:
            require(val.isdecimal() and int(val) > 0, f"Expected positive integer for {key}")
            cfg[key] = int(val)
    cfg["max_parallel_evaluations"] = cfg["max_parallel_evaluations"] or cfg["max_concurrent_workers"]
    return cfg, parts[2].strip()


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8").strip()


def _local_path(name: str) -> Path:
    p = Path(name)
    require(
        bool(name)
        and not p.is_absolute()
        and ".." not in p.parts
        and bool(p.parts)
        and p.resolve().is_relative_to(Path.cwd())
        and not p.is_symlink()
        and p.exists(),
        f"Missing or unsafe project path: {name}",
    )
    return p


def _load_json(path: Path) -> Any:
    require(not path.is_symlink() and path.is_file(), f"Missing or linked file {path}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _save_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")


def _compare_baseline(result: Mapping[str, Any], expected: Mapping[str, Any], directions: Mapping[str, str]) -> None:
    for group in ("primary", "auxiliary"):
        for key, value in result[group].items():
            reference = expected[group][key]
            matches = (
                math.isclose(float(value), float(reference), rel_tol=1e-12)
                if key in directions
                else digest_json(value) == digest_json(reference)
            )
            require(matches, f"Baseline does not match its measurements at {group}.{key}")


def _list_output_files(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    files: list[str] = []
    for item in sorted(directory.rglob("*")):
        if item.is_file() and not item.is_symlink():
            rel = item.relative_to(directory).as_posix()
            if rel != "execution.log":
                files.append(rel)
    return files


def _synthesize_configured_baseline(run_base: Mapping[str, Any], spec: Mapping[str, Any], task: Path) -> Path:
    """Build ``task/baseline/{result.json,run-1/metrics.json}`` from ``<run_dir>/baseline.json``."""
    from grove.api import resolve_metric

    metrics_raw = run_base.get("metrics")
    require(isinstance(metrics_raw, Mapping) and bool(metrics_raw), "Configured run.baseline has no metrics")
    assert isinstance(metrics_raw, Mapping)
    props = spec["metrics_schema"]["properties"]
    groups: dict[str, dict[str, Any]] = {"primary": {}, "auxiliary": {}}
    for group in ("primary", "auxiliary"):
        for key in props[group]["properties"]:
            resolved = resolve_metric(metrics_raw, str(key))
            if resolved is not None:
                groups[group][str(key)] = resolved.value
    run_metrics = {"primary": groups["primary"], "auxiliary": groups["auxiliary"]}
    validate_measurement(run_metrics, spec["metrics_schema"], "baseline")
    result = {"selected_runs": [1], "primary": groups["primary"], "auxiliary": groups["auxiliary"]}
    validate_measurement(result, spec["result_schema"], "baseline")
    bdir = task / "baseline"
    r1 = bdir / "run-1"
    r1.mkdir(parents=True, exist_ok=True)
    _save_json(bdir / "result.json", result)
    _save_json(r1 / "metrics.json", run_metrics)
    return r1


def _load_or_synthesize_baseline(
    base_name: str,
    spec: Mapping[str, Any],
    task: Path,
) -> tuple[dict[str, Any], dict[str, float], Path, Path | None]:
    candidate = Path(base_name)
    run_base_path = task.parent.parent / "baseline.json"
    if not candidate.exists() and run_base_path.is_file():
        copied_run = _synthesize_configured_baseline(_load_json(run_base_path), spec, task)
        result = _load_json(task / "baseline" / "result.json")
        noise_std = {str(k): 0.0 for k in spec["directions"]}
        return result, noise_std, copied_run, None

    baseline = _local_path(base_name)
    require(not any(p.is_symlink() for p in baseline.rglob("*")), "Symlink in baseline evidence")
    expected = _load_json(baseline / "result.json")
    validate_measurement(expected, spec["result_schema"], "baseline")
    runs: list[dict[str, Any]] = []
    last_run_dir = baseline
    for n in expected["selected_runs"]:
        require(type(n) is int, "Expected integer baseline run number")
        directory = _local_path(str(baseline / f"run-{n}"))
        runs.append({"number": n, "metrics": _load_json(directory / "metrics.json")})
        last_run_dir = directory
    result = aggregate_runs(spec, runs)
    _compare_baseline(result, expected, spec["directions"])
    noise_std = compute_noise_std(spec, runs)
    shutil.copytree(baseline, task / "baseline", symlinks=True, dirs_exist_ok=True)
    return result, noise_std, task / "baseline" / last_run_dir.name, baseline


def run_prepare(cfg: Mapping[str, Any], task: Path) -> dict[str, Any]:
    research = _local_path(str(cfg.get("research") or "research.md"))
    spec_path = _local_path(str(cfg.get("spec") or "research_spec.json"))
    settings, body = parse_research_markdown(research.read_text(encoding="utf-8-sig"))
    spec = _load_json(spec_path)
    check_research_spec(spec)
    base_name = str(cfg.get("baseline_dir") or settings.get("base_branch") or "baseline")
    result, noise_std, copied_last_run, tracked_baseline = _load_or_synthesize_baseline(base_name, spec, task)

    argv = list(cfg.get("evaluator") or [])
    require(
        bool(argv) and all(isinstance(a, str) and a for a in argv) and argv.count("{output_dir}") == 1,
        "evaluator needs one {output_dir} argument",
    )
    profiles = cfg.get("profiles") or {}
    require(isinstance(profiles, Mapping), "profiles must be an object")
    require(argv.count("{profile}") == int(bool(profiles)), "Use exactly one {profile} with profiles")
    for name, opts in profiles.items():
        require(bool(name) and isinstance(opts, list) and all(isinstance(a, str) for a in opts), "Invalid profile")

    fixed_raw = list(cfg.get("fixed_paths") or [])
    require(bool(fixed_raw), "Freeze the evaluation code via fixed_paths")
    tracked_paths: list[Path] = [research, spec_path]
    if tracked_baseline is not None:
        tracked_paths.append(tracked_baseline)
    tracked_paths.extend(_local_path(str(x)) for x in fixed_raw)
    fixed = [p.as_posix() for p in tracked_paths]
    root = _git("rev-parse", "HEAD")
    for path in fixed:
        _git("rev-parse", "--verify", f"{root}:{path}")

    shutil.copyfile(research, task / "research.md")
    shutil.copyfile(spec_path, task / "research_spec.json")
    return {
        "root": root,
        "limits": settings,
        "research_body": body,
        "spec": spec,
        "baseline": result,
        "baseline_std": noise_std,
        "baseline_run_dir": str(copied_last_run.resolve()),
        "baseline_files": _list_output_files(copied_last_run),
        "fixed": fixed,
        # What the spec declared of the jobs' output, if anything: the runtime keeps it as the run's patterns.json
        "output": spec.get("output") or {},
    }


def unmounted_dirty_status(wt_path: Path, porcelain_text: str) -> str:
    """Filter official Grove-attached worktree mount links out of ``git status --porcelain``."""
    from grove.runtime._workspace_links import is_link_or_junction

    meta_file = wt_path.parent / ".meta" / f"{wt_path.name}.json"
    recorded_mounts: set[str] = set()
    if meta_file.is_file():
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
            if isinstance(data, Mapping):
                recorded_mounts = {str(m).strip("/") for m in (data.get("mounts") or ()) if str(m).strip("/")}
        except Exception:
            recorded_mounts = set()
    kept: list[str] = []
    for line in porcelain_text.splitlines():
        if not line.strip():
            continue
        if line.startswith("?? "):
            rel = line[3:].strip().strip('"').rstrip("/")
            if rel in recorded_mounts and is_link_or_junction(wt_path / Path(*rel.split("/"))):
                continue
        kept.append(line)
    return "\n".join(kept)


def verify_tree(root: str, commit: str, fixed: list[str]) -> None:
    require(_git("rev-parse", "HEAD") == commit, "Unexpected implementation revision")
    if fixed:
        require(
            not _git("--literal-pathspecs", "diff", "--name-only", root, "HEAD", "--", *fixed),
            "Frozen files differ from the baseline",
        )
    dirty = unmounted_dirty_status(Path.cwd(), _git("status", "--porcelain", "--untracked-files=all"))
    require(not dirty, f"Changes outside the output directory: {dirty[:1500]}")


def _stream_evaluator(
    argv: list[str], env: dict[str, str], log_path: Path, *, creationflags: int = 0
) -> int:
    with (
        log_path.open("wb") as log,
        subprocess.Popen(
            argv,
            env=env,
            creationflags=creationflags,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        ) as proc,
    ):
        assert proc.stdout is not None
        fd = proc.stdout.fileno()
        try:
            while True:
                chunk = os.read(fd, 4096)
                if not chunk:
                    break
                log.write(chunk)
                log.flush()
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
        except BaseException:
            if proc.poll() is None:
                proc.kill()
            raise
        return proc.wait()


def run_evaluate(cfg: Mapping[str, Any], task: Path) -> dict[str, Any]:
    from grove.runtime import NO_WINDOW

    number = int(cfg.get("number", 1))
    out = task / f"run-{number}"
    out.mkdir(parents=True, exist_ok=True)
    params = list(cfg.get("parameters") or [])
    argv: list[str] = []
    for arg in cfg["argv"]:
        s_arg = str(arg)
        if s_arg == "{profile}":
            argv.extend(str(p) for p in params)
        else:
            argv.append(str(out) if s_arg == "{output_dir}" else s_arg.replace("$GROVE_PYTHON", sys.executable))

    actual_commit = _git("rev-parse", "HEAD")
    expected_commit = str(cfg.get("commit") or actual_commit)
    fixed = [str(x) for x in (cfg.get("fixed") or [])]
    root = str(cfg["root"])

    _save_json(task / "execution.json", {**cfg, "commit": expected_commit, "command": argv})
    verify_tree(root, expected_commit, fixed)
    env = {k: v for k, v in os.environ.items() if k not in ("GROVE_OUTPUT_JSON", "OUTPUT_JSON")}
    returncode = _stream_evaluator(argv, env, out / "execution.log", creationflags=NO_WINDOW)
    verify_tree(root, expected_commit, fixed)
    require(returncode == 0, f"Evaluator exit {returncode}, see {out}/execution.log")
    require(not out.is_symlink() and not any(p.is_symlink() for p in out.rglob("*")), "Symlink in outputs")

    metrics = _load_json(out / "metrics.json")
    spec_obj = _load_json(_local_path(str(cfg.get("spec") or "research_spec.json")))
    validate_measurement(metrics, spec_obj["metrics_schema"])
    return {
        "commit": expected_commit,
        "number": number,
        "out_dir": str(out),
        "metrics": metrics,
        "measurement": json.dumps(metrics, allow_nan=False),
        "produced_files": _list_output_files(out),
    }


def _extract_report_text(cfg: Mapping[str, Any]) -> str:
    if isinstance(cfg.get("report_text"), str) and str(cfg["report_text"]).strip():
        report = str(cfg["report_text"]).strip()
    elif cfg.get("decision"):
        doc = _load_json(Path(str(cfg["decision"])))
        raw = doc.get("report") or doc.get("structural_attribution") or doc.get("summary") or ""
        report = str(raw).strip()
    else:
        report = ""
    require(bool(report), "Archive report text is empty")
    if cfg.get("report_digest"):
        actual = hashlib.sha256(report.encode("utf-8")).hexdigest()
        require(actual == str(cfg["report_digest"]), "Report changed after submission")
    return report


def run_archive(cfg: Mapping[str, Any], task: Path) -> dict[str, Any]:
    report = _extract_report_text(cfg)
    status = str(cfg.get("status") or "completed")
    if status == "completed" and cfg.get("runs"):
        runs: list[dict[str, Any]] = []
        for number, directory, expected_digest in cfg["runs"]:
            metrics = _load_json(Path(str(directory)) / f"run-{int(number)}" / "metrics.json")
            if expected_digest:
                require(digest_json(metrics) == str(expected_digest), f"Evidence changed for run {number}")
            runs.append({"number": int(number), "metrics": metrics})
        spec_path = (
            Path(str(cfg["spec_path"]))
            if cfg.get("spec_path")
            else _local_path(str(cfg.get("spec") or "research_spec.json"))
        )
        result = aggregate_runs(_load_json(spec_path), runs)
        if cfg.get("result_digest"):
            require(digest_json(result) == str(cfg["result_digest"]), "Evidence changed after measurement")
        _save_json(task / "result.json", result)
    report_file = task / "report.md"
    report_file.write_text(report + "\n", encoding="utf-8")
    return {"status": status, "report_path": str(report_file)}


def main() -> None:
    task = Path(os.environ["GROVE_TASK_DIR"])
    target = Path(os.environ["GROVE_OUTPUT_JSON"])
    cmd = sys.argv[1]
    try:
        cfg = json.loads(os.environ.pop("GROVE_EXPERIMENT_REQUEST"))
        handlers = {"prepare": run_prepare, "evaluate": run_evaluate, "archive": run_archive}
        result = handlers[cmd](cfg, task)
        _save_json(target, result)
        if cmd == "prepare":
            print(f"[prepare] verified spec & baseline root={str(result.get('root', ''))[:8]}", flush=True)
        elif cmd == "archive":
            print(f"[archive] status={result.get('status')} report={result.get('report_path')}", flush=True)
    except Exception as exc:
        _save_json(target, {"error": str(exc)})
        raise


if __name__ == "__main__":
    main()
