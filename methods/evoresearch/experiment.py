"""Run as a separate Grove script. Only this trusted runner produces formal measurements."""

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

if __package__:
    from .measurements import aggregate, check_spec, digest, require, validate
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from measurements import aggregate, check_spec, digest, require, validate

_UNITS = {
    alias: seconds
    for names, seconds in (
        ("ms msec", 0.001),
        ("s sec second seconds", 1),
        ("m min minute minutes", 60),
        ("h hr hour hours", 3600),
        ("d day days", 86400),
        ("w week weeks", 604800),
        ("M month months", 30.44 * 86400),
        ("y year years", 365.25 * 86400),
    )
    for alias in names.split()
}


def _walltime(text):
    if re.fullmatch(r"\d+(\.\d+)?", text):
        total = float(text)
    else:
        total = 0
        while text:
            m = re.match(r"(\d+(?:\.\d+)?|\.\d+)\s*([a-zA-Z]+)\s*", text)
            require(m and m[2] in _UNITS, "Invalid max_walltime")
            total += float(m[1]) * _UNITS[m[2]]
            text = text[m.end() :]
    require(math.isfinite(total) and total >= 0.001, "Invalid max_walltime")
    return total


def limits(markdown):
    """Pi task headers contain a flat set of scalar limits."""
    parts = re.split(r"(?m)^---[ \t]*$", markdown, maxsplit=2)
    require(len(parts) == 3 and not parts[0].strip() and parts[2].strip(), "Missing task front matter or body")
    cfg = {
        "max_concurrent_workers": 8,
        "max_proposals": None,
        "max_parallel_evaluations": None,
        "max_walltime": None,
        "evaluation_timeout_seconds": None,
    }
    seen = set()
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
            cfg[key] = _walltime(val)
        elif key == "evaluation_timeout_seconds":
            timeout = float(val)
            require(math.isfinite(timeout) and timeout > 0, "Invalid evaluation timeout")
            cfg[key] = timeout
        else:
            require(val.isdecimal() and int(val) > 0, f"Expected positive integer for {key}")
            cfg[key] = int(val)
    cfg["max_parallel_evaluations"] = cfg["max_parallel_evaluations"] or cfg["max_concurrent_workers"]
    return cfg


def git(*args):
    return subprocess.check_output(["git", *args], text=True, encoding="utf-8").strip()


def local(name):
    p = Path(name)
    require(
        name
        and not p.is_absolute()
        and ".." not in p.parts
        and p.parts
        and p.resolve().is_relative_to(Path.cwd())
        and not p.is_symlink()
        and p.exists(),
        f"Missing or unsafe project path: {name}",
    )
    return p


def load(path):
    require(not path.is_symlink() and path.is_file(), f"Missing or linked file {path}")
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2), encoding="utf-8")


def _compare_baseline(result, expected, directions):
    # Only arithmetic means permit floating-point roundoff. Observations retain JSON type and order.
    for group in ("primary", "auxiliary"):
        for key, value in result[group].items():
            reference = expected[group][key]
            matches = (
                math.isclose(value, reference, rel_tol=1e-12)
                if key in directions
                else digest(value) == digest(reference)
            )
            require(matches, f"Baseline does not match its measurements at {group}.{key}")


def _synthesize_configured_baseline(run_base, spec, task):
    from grove.api import resolve_metric

    metrics_raw = run_base.get("metrics") if isinstance(run_base, dict) else None
    require(isinstance(metrics_raw, dict) and bool(metrics_raw), "Configured run.baseline has no metrics")
    props = spec["metrics_schema"]["properties"]
    groups = {"primary": {}, "auxiliary": {}}
    for group in ("primary", "auxiliary"):
        for key in props[group]["properties"]:
            resolved = resolve_metric(metrics_raw, str(key))
            if resolved is not None:
                groups[group][str(key)] = resolved.value
    run_metrics = {"primary": groups["primary"], "auxiliary": groups["auxiliary"]}
    validate(run_metrics, spec["metrics_schema"], "baseline")
    result = {"selected_runs": [1], "primary": groups["primary"], "auxiliary": groups["auxiliary"]}
    validate(result, spec["result_schema"], "baseline")
    bdir = task / "baseline"
    r1 = bdir / "run-1"
    r1.mkdir(parents=True, exist_ok=True)
    save(bdir / "result.json", result)
    save(r1 / "metrics.json", run_metrics)
    return result


def prepare(cfg, task):
    research = local(cfg["research"])
    spec_path = local(cfg["spec"])
    settings = limits(research.read_text(encoding="utf-8-sig"))
    spec = load(spec_path)
    check_spec(spec)
    base_name = cfg["baseline_dir"] or settings.get("base_branch", "") or "baseline"
    run_base_file = task.parent.parent / "baseline.json"
    tracked_baseline = None
    if not Path(base_name).exists() and run_base_file.is_file():
        result = _synthesize_configured_baseline(load(run_base_file), spec, task)
    else:
        baseline = local(cfg["baseline_dir"] or settings.get("base_branch", ""))
        require(not any(p.is_symlink() for p in baseline.rglob("*")), "Symlink in baseline evidence")
        expected = load(baseline / "result.json")
        validate(expected, spec["result_schema"], "baseline")
        runs = []
        for n in expected["selected_runs"]:
            require(type(n) is int, "Expected integer baseline run number")
            directory = local(str(baseline / f"run-{n}"))
            runs.append({"number": n, "metrics": load(directory / "metrics.json")})
        result = aggregate(spec, runs)
        _compare_baseline(result, expected, spec["directions"])
        shutil.copytree(baseline, task / "baseline", symlinks=True)
        tracked_baseline = baseline
    argv = cfg["evaluator"]
    require(
        argv and all(isinstance(a, str) and a for a in argv) and argv.count("{output_dir}") == 1,
        "evaluator needs one {output_dir} argument",
    )
    require(argv.count("{profile}") == int(bool(cfg["profiles"])), "Use exactly one {profile} with profiles")
    for name, opts in cfg["profiles"].items():
        require(name and isinstance(opts, list) and all(isinstance(a, str) for a in opts), "Invalid profile")
    require(cfg["fixed_paths"], "Freeze the evaluation code via fixed_paths")
    tracked = [
        research,
        spec_path,
        *([tracked_baseline] if tracked_baseline is not None else []),
        *map(local, cfg["fixed_paths"]),
    ]
    fixed = [p.as_posix() for p in tracked]
    root = git("rev-parse", "HEAD")
    for path in fixed:
        git("rev-parse", "--verify", f"{root}:{path}")
    shutil.copyfile(research, task / "research.md")
    shutil.copyfile(spec_path, task / "research_spec.json")
    return {"root": root, "limits": settings, "spec": spec, "baseline": result, "fixed": fixed}


def verify_tree(root, commit, fixed):
    require(git("rev-parse", "HEAD") == commit, "Unexpected implementation revision")
    require(
        not git("--literal-pathspecs", "diff", "--name-only", root, "HEAD", "--", *fixed),
        "Frozen files differ from the baseline",
    )
    dirty = git("status", "--porcelain", "--untracked-files=all")
    require(not dirty, f"Changes outside the run directory: {dirty[:1500]}")


def _stream_child(argv, env, log_path):
    with (
        log_path.open("wb") as log,
        subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc,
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


def evaluate(cfg, task):
    out = task / f"run-{cfg['number']}"
    out.mkdir()
    argv = []
    for arg in cfg["argv"]:
        if arg == "{profile}":
            argv.extend(cfg["parameters"])
        else:
            argv.append(str(out) if arg == "{output_dir}" else arg.replace("$GROVE_PYTHON", sys.executable))
    save(task / "execution.json", {**cfg, "command": argv})
    verify_tree(cfg["root"], cfg["commit"], cfg["fixed"])
    env = {k: v for k, v in os.environ.items() if k not in ("GROVE_OUTPUT_JSON", "OUTPUT_JSON")}
    returncode = _stream_child(argv, env, out / "execution.log")
    verify_tree(cfg["root"], cfg["commit"], cfg["fixed"])
    require(returncode == 0, f"Evaluator exit {returncode}, see {out}/execution.log")
    require(not out.is_symlink() and not any(p.is_symlink() for p in out.rglob("*")), "Symlink in outputs")
    metrics = load(out / "metrics.json")
    validate(metrics, load(local(cfg["spec"]))["metrics_schema"])
    return {"commit": cfg["commit"], "number": cfg["number"], "measurement": json.dumps(metrics, allow_nan=False)}


def archive(cfg, task):
    """Re-open evidence before delivery. Changes after measurement invalidate the result."""
    raw_report = cfg.get("report_text")
    report = (
        raw_report.strip()
        if isinstance(raw_report, str) and raw_report.strip()
        else load(Path(cfg["decision"]))["report"].strip()
    )
    require(hashlib.sha256(report.encode()).hexdigest() == cfg["report_digest"], "Report changed after submission")
    if cfg["status"] == "completed":
        runs = []
        for number, directory, expected in cfg["runs"]:
            metrics = load(Path(directory) / f"run-{number}" / "metrics.json")
            require(digest(metrics) == expected, f"Evidence changed for run {number}")
            runs.append({"number": number, "metrics": metrics})
        result = aggregate(load(local(cfg["spec"])), runs)
        require(digest(result) == cfg["result_digest"], "Evidence changed after measurement")
        save(task / "result.json", result)
    (task / "report.md").write_text(report, encoding="utf-8")
    return {"status": cfg["status"]}


def main():
    task = Path(os.environ["GROVE_TASK_DIR"])
    target = Path(os.environ["GROVE_OUTPUT_JSON"])
    cmd = sys.argv[1]
    try:
        cfg = json.loads(os.environ.pop("EVORESEARCH_REQUEST"))
        result = {"prepare": prepare, "evaluate": evaluate, "archive": archive}[cmd](cfg, task)
        save(target, result)
        if cmd == "prepare":
            print(f"[prepare] verified spec & baseline root={str(result.get('root', ''))[:8]}", flush=True)
        elif cmd == "archive":
            print(f"[archive] status={result.get('status')}", flush=True)
    except Exception as exc:
        save(target, {"error": str(exc)})
        raise


if __name__ == "__main__":
    main()
