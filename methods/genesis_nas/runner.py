"""Grove script for verifiable composition and evaluation. Uses only private indexes and refs."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

if __package__:
    from .contracts import chain, inside, overlap, path, require
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from contracts import chain, inside, overlap, path, require


def git(*args, env=None, data=None):
    return subprocess.run(["git", *args], env=env, input=data, stdout=subprocess.PIPE, check=True).stdout


def revision(*args):
    return git(*args).decode().strip()


def paths(*args):
    return [item.decode() for item in git(*args).split(b"\0") if item]


def changes(base, commit):
    return paths("diff", "--no-renames", "--name-only", "-z", base, commit, "--")


def verify(base, commit, scope, frozen):
    # With rename detection off, both the removal and the addition must be authorized.
    raw = git("diff", "--raw", "--no-renames", "-z", base, commit, "--").split(b"\0")[:-1]
    require(raw, "Empty change")
    changed = []
    for entry, filename in zip(raw[::2], raw[1::2], strict=True):
        file = filename.decode()
        require(inside(path(file), scope), f"Outside {scope}: {file}")
        require(not any(overlap(file, p) for p in frozen), f"Frozen: {file}")
        require(entry.split()[1] in (b"000000", b"100644", b"100755"), f"Non-regular file: {file}")
        changed.append(file)
    return changed


def confirm_review(node):
    if node.get("review_base"):
        allowed = {node["scope"] + "/CONTEXT.md"}
        require(set(changes(node["review_base"], node["commit"])) <= allowed, "Manager altered reviewed implementation")


def compose(req):
    base = req["base"]
    parents = []
    scopes = []
    combination = req.get("combination", False)
    contract = req["scope"] + "/CONTEXT.md"
    touched = set()
    if combination:
        require(len(req["children"]) == 2, "Expected two independent experiments")
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git("read-tree", base, env=env)
        for child in req["children"]:
            scope = path(child["scope"])
            if combination:
                require(scope == req["scope"], "Combination requires whole networks")
            else:
                require(
                    inside(scope, req["scope"]) and not any(overlap(scope, s) for s in scopes), "Invalid sibling scope"
                )
            scopes.append(scope)
            confirm_review(child)
            sha = child["commit"]
            files = verify(base, sha, scope, req["fixed"])
            pathspec = []
            if combination:
                # Both reviews may document their own model. The combined review owns this contract.
                edits = {f.casefold() for f in files if f != contract}
                require(edits and touched.isdisjoint(edits), "Empty or conflicting combination")
                touched.update(edits)
                pathspec = [":(exclude,literal)" + contract]
            patch = git(
                "diff",
                "--binary",
                "--full-index",
                "--no-ext-diff",
                "--no-textconv",
                "--no-renames",
                base,
                sha,
                "--",
                *pathspec,
            )
            git("apply", "--cached", "--whitespace=nowarn", "-", env=env, data=patch)
            parents.extend(["-p", sha])
        require(parents, "No child snapshots")
        tree = git("write-tree", env=env).decode().strip()
    sha = revision("commit-tree", tree, "-p", base, *parents, "-m", "Genesis NAS module integration")
    changed = verify(base, sha, req["scope"], req["fixed"])
    ref = f"refs/grove/{os.environ['GROVE_RUN_ID']}/integrations/{os.environ['GROVE_TASK_ID']}"
    git("update-ref", ref, sha)
    return {"commit": sha, "files": changed}


def contexts(scope):
    ancestors = set(chain(scope))
    records = {}
    for name in paths("ls-files", "-z", "--", "CONTEXT.md", ":(glob)**/CONTEXT.md"):
        if name in ancestors or inside(name, scope):
            source = Path(name)
            require(source.is_file() and not source.is_symlink(), "Invalid context file")
            body = source.read_text(encoding="utf-8")
            records[name] = (
                body if len(body) <= 4096 else body[:4096] + "\n[Excerpt. Read the full contract with git show.]"
            )
    return records


def _write_node_report(req, task, head, result):
    lines = [
        f"# Genesis NAS Node `{req.get('id') or 'candidate'}` (`{req['stage']}`)",
        f"- **Scope**: `{req['scope']}`",
        f"- **Commit**: `{head}`",
        f"- **Objective**: {req.get('objective') or ''}",
    ]
    if req.get("sources"):
        lines.append(f"- **Combined Sources**: `{', '.join(str(x) for x in req['sources'])}`")
    if req.get("report"):
        lines.extend(["", "## Architectural Notes", str(req["report"])])
    lines.extend(["", "## Measured Metrics", f"```json\n{json.dumps(result, indent=2, ensure_ascii=False)}\n```"])
    (task / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _invoke_unified(req, task, artifacts):
    uni = req["unified"]
    stage = req["stage"]
    if stage == "check":
        import ast

        scope_dir = Path(req["scope"])
        py_files = sorted(p for p in scope_dir.rglob("*.py") if p.is_file() and not p.is_symlink())
        for py_f in py_files:
            ast.parse(py_f.read_text(encoding="utf-8-sig"), filename=str(py_f))
        out = task / "measurement.json"
        payload = {"ok": True, "scope": req["scope"], "checked_files": len(py_files)}
        out.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        return payload

    params = list(uni.get("parameters") or ())
    argv = []
    for arg in uni["evaluator"]:
        s_arg = str(arg)
        if s_arg == "{profile}":
            argv.extend(str(p) for p in params)
        else:
            argv.append(
                s_arg.replace("$GROVE_PYTHON", sys.executable).replace("{output_dir}", str(artifacts))
            )
    env = {
        **{k: v for k, v in os.environ.items() if k not in ("OUTPUT_JSON", "GROVE_OUTPUT_JSON")},
        "GENESIS_SCOPE": req["scope"],
        "GROVE_ARTIFACTS_DIR": str(artifacts),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    with (task / "command.json").open("w", encoding="utf-8") as trace:
        json.dump(argv, trace)
    subprocess.run(argv, env=env, check=True)
    m_path = artifacts / "metrics.json"
    require(m_path.is_file() and not m_path.is_symlink(), "Expected metrics.json inside {output_dir}")
    raw = json.loads(m_path.read_text(encoding="utf-8-sig"))
    require(isinstance(raw, dict), "Expected metrics.json object")
    pri = raw.get("primary") if isinstance(raw.get("primary"), dict) else {}
    aux = raw.get("auxiliary") if isinstance(raw.get("auxiliary"), dict) else {}
    flat = {**aux, **pri} if (pri or aux) else dict(raw)
    p_key = uni["primary_metric"]
    if "proxy_score" not in flat and isinstance(flat.get(p_key), (int, float)):
        p_val = float(flat[p_key])
        flat["proxy_score"] = p_val if uni["primary_direction"] == "max" else -p_val
    if "latency_ms" not in flat and isinstance(flat.get("latency_us"), (int, float)):
        flat["latency_ms"] = float(flat["latency_us"]) / 1000.0
    if "params" not in flat and uni.get("secondary_metric") == "params":
        flat["params"] = 0
    (task / "measurement.json").write_text(json.dumps(flat, allow_nan=False), encoding="utf-8")
    return flat


def invoke(req, task):
    artifacts = task / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    if req.get("unified"):
        return _invoke_unified(req, task, artifacts)
    out = task / "measurement.json"
    env = {
        **os.environ,
        "GENESIS_SCOPE": req["scope"],
        "OUTPUT_JSON": str(out),
        "GROVE_OUTPUT_JSON": str(out),
        "GROVE_ARTIFACTS_DIR": str(artifacts),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    argv = [
        arg.replace("$GROVE_PYTHON", sys.executable)
        .replace("$OUTPUT_JSON", str(out))
        .replace("{output_dir}", str(artifacts))
        for arg in req["argv"]
    ]
    with (task / "command.json").open("w", encoding="utf-8") as trace:
        json.dump(argv, trace)
    subprocess.run(argv, env=env, check=True)
    require(out.is_file() and not out.is_symlink(), "Expected measurement.json via $OUTPUT_JSON")
    result = json.loads(out.read_text(encoding="utf-8-sig"))
    require(isinstance(result, dict), "Expected measurement object")
    return result


def evaluate(req, task, head):
    scope = req["scope"]
    require(Path(scope).is_dir() and Path(scope).resolve().is_relative_to(Path.cwd()), f"Missing directory {scope}")
    if req["base"] != head:
        verify(req["base"], head, scope, req["fixed"])
    confirm_review(req)
    require(not git("diff", "--name-only", "HEAD", "--"), "Dirty evaluation checkout")
    result = invoke(req, task)
    require(
        revision("rev-parse", "HEAD") == head and not git("diff", "--name-only", "HEAD", "--"),
        "Evaluator changed the implementation",
    )
    require(not any(p.is_symlink() for p in (task / "artifacts").rglob("*")), "Symlink in evaluation artifacts")
    if req["stage"] in ("probe", "train"):
        _write_node_report(req, task, head, result)
    response = {"commit": head, "metrics": result}
    if req["stage"] == "probe":
        response["contexts"] = contexts(scope)
    return response


def main():
    task = Path(os.environ["GROVE_TASK_DIR"])
    target = Path(os.environ["GROVE_OUTPUT_JSON"])
    try:
        req = json.loads(os.environ.pop("GENESIS_REQUEST"))
        head = revision("rev-parse", "HEAD")
        require(req["commit"] in ("HEAD", head), "Wrong checkout")
        if req["base"] == "HEAD":
            req["base"] = head
        result = compose(req) if req["stage"] == "compose" else evaluate(req, task, head)
        target.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
    except Exception as exc:
        target.write_text(json.dumps({"error": str(exc)}), encoding="utf-8")
        raise


if __name__ == "__main__":
    main()
