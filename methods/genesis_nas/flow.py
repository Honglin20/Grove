"""Recursive decomposition within one Grove run. Only measured whole models advance the version."""

import json
import math
import subprocess
from pathlib import Path

from grove.api import (
    Attention,
    Finish,
    Method,
    Note,
    Resumed,
    Started,
    Task,
    TaskFailed,
    get_baseline,
    resolve_metric,
    set_baseline,
    thaw_json_value,
)

from . import orders, research
from .contracts import (
    admit,
    chain,
    children,
    effective_cfg,
    gate,
    inside,
    is_research_contract,
    objective,
    rank,
    require,
    text,
    validate_config,
)
from .panels import publish

_PREPARE_ARGV = ("$GROVE_PYTHON", "-m", "grove.runtime._experiment_runner", "prepare")
# What the unchanged model measured is called on every chart of the run
_BASELINE_LABEL = "基线：未改动的代码"


def _make_prepare_task(ctx):
    req = {
        k: thaw_json_value(ctx.inputs[k])
        for k in ("research", "spec", "baseline_dir", "evaluator", "profiles", "fixed_paths")
        if k in ctx.inputs
    }
    if not req.get("fixed_paths"):
        ev = [str(x) for x in (req.get("evaluator") or ())]
        script_tok = next((t for t in ev if t.endswith(".py") and not t.startswith(("$", "-"))), "evaluator.py")
        req["fixed_paths"] = [script_tok]
    return Task(
        kind="script",
        name="prepare",
        title="校验研究协议与基线证据",
        workdir={"from": "HEAD"},
        argv=list(_PREPARE_ARGV),
        env={"GROVE_EXPERIMENT_REQUEST": json.dumps(req, ensure_ascii=False)},
    )


def _hydrate_unified_cfg(ctx, data):
    cfg = thaw_json_value(ctx.inputs)
    spec = data["spec"]
    directions = spec["directions"]
    pri_keys = list(spec["metrics_schema"]["properties"]["primary"]["properties"])
    aux_keys = [
        k for k in spec["metrics_schema"]["properties"]["auxiliary"]["properties"] if k in directions
    ]
    p_m = pri_keys[0]
    p_d = str(directions[p_m])
    if len(pri_keys) >= 2:
        s_m, s_d = pri_keys[1], str(directions[pri_keys[1]])
    elif aux_keys:
        s_m, s_d = aux_keys[0], str(directions[aux_keys[0]])
    else:
        s_m, s_d = ("params", "min") if p_m != "params" else ("latency_ms", "min")
    cfg["primary_metric"] = p_m
    cfg["primary_direction"] = p_d
    cfg["secondary_metric"] = s_m
    cfg["secondary_direction"] = s_d

    limits = data.get("limits") or {}
    if not str(cfg.get("goal") or "").strip():
        title = str(limits.get("title") or "").strip()
        body = str(data.get("research_body") or "").strip()
        cfg["goal"] = f"{title}\n\n{body}".strip() or "Optimize modular model architecture under research.md"
    lim_prop = limits.get("max_proposals")
    if isinstance(lim_prop, int) and lim_prop > 0:
        cfg["max_rounds"] = lim_prop

    mod_root = cfg["module_root"]
    cfg["fixed_paths"] = [
        p for p in cfg.get("fixed_paths", ()) if not inside(mod_root.casefold(), str(p).casefold())
    ]
    eval_res = cfg.get("eval_resources") or {}
    if eval_res and not cfg.get("probe_resources"):
        cfg["probe_resources"] = dict(eval_res)
    if eval_res and not cfg.get("train_resources"):
        cfg["train_resources"] = dict(eval_res)
    profiles = cfg.get("profiles") or {}
    if not cfg.get("train_cmd") and (cfg.get("mode") == "research" or "full" in profiles):
        cfg["train_cmd"] = ["__unified_train__"]
    return cfg


def _outcome(ctx, node, status, reason):
    s = ctx.state
    cfg = effective_cfg(ctx)
    if node.get("experiment"):
        return research.complete(ctx, node, status, reason)
    node.update(stage=status, outcome=reason)
    research.record(ctx, node)
    ctx.headline(f"Round {s['round']} · {status} · {reason}", notify=True)
    if cfg.get("mode") == "research":
        return research.begin(ctx)
    if s["round"] >= cfg["max_rounds"]:
        if not s["front"]:
            return [Finish("completed", "No feasible measured network. Retain the original model.")]
        best = max(s["front"], key=lambda p: rank(cfg, p["scores"]))
        s["best"] = best["id"]
        return [
            Finish(
                "completed",
                f"Recommended {best['id']} {best['scores']}. Pareto: " + ", ".join(p["id"] for p in s["front"]),
                task_id=best["task"],
            )
        ]
    s.update(allocated=0, round=s["round"] + 1)
    root = orders.node(s, "manager", cfg["module_root"], cfg["goal"])
    return [orders.agent(ctx, root, "plan")]


def _measured(n):
    """The finite numbers the model of ``n`` measured: its training measurement over its probe's."""
    merged = {**n.get("probe", {}), **n.get("train", {})}
    return {k: v for k, v in merged.items() if type(v) in (float, int) and math.isfinite(v)}


def _measure(ctx, n, stage, out, task_id):
    cfg = effective_cfg(ctx)
    s = ctx.state
    if n["round"] == 0 and stage == "probe":
        s["current"] = {"id": n["id"], "commit": out["commit"], "task": None}
        n.update(base=out["commit"], commit=out["commit"])
        s["contexts"] = out["contexts"]
    require(out["commit"] == n["commit"], "Wrong measurement revision")
    metrics = out["metrics"]
    require(isinstance(metrics, dict), "Expected measurement object")
    n[stage] = metrics
    if n["round"] == 0:
        # What the unchanged model measures is the baseline of the run: once its probe is in, and again once
        # its full training measurement is
        set_baseline(ctx, _BASELINE_LABEL, _measured(n), task_id=task_id)
    # The control needs a full score even when below the candidate shortlisting threshold.
    screen = n["round"] != 0 or cfg.get("mode") != "research"
    if stage == "probe":
        if "score_source" not in s:
            key = cfg["primary_metric"]
            s["score_source"] = key if cfg["train_cmd"] or key in metrics else "proxy_score"
        n["contexts"] = out["contexts"]
        blocked = gate(cfg, metrics, screen=screen)
        if blocked:
            return _outcome(ctx, n, "rejected", blocked)
        if n.get("experiment"):
            return research.complete(ctx, n, "screened", "Awaiting shortlist")
        if cfg["train_cmd"]:
            return [orders.script(ctx, n, "train")]
    elif gate(cfg, {**n["probe"], **{k: v for k, v in metrics.items() if k in ("params", "latency_ms")}}, screen=False):
        return _outcome(ctx, n, "rejected", "Training measurement violates model limits")
    n["scores"] = objective(cfg, n["probe"], n.get("train", {}), s["score_source"])
    if n.get("experiment"):
        return research.complete(ctx, n, "measured", "Full evaluation completed")
    point = {k: n[k] for k in ("id", "commit", "task", "scores")}
    if not admit(cfg, s, point):
        return _outcome(ctx, n, "rejected", "Dominated or equal to a previous model")
    s["current"] = point
    s["contexts"] = n.pop("contexts")
    return _outcome(ctx, n, "accepted", f"Pareto {point['scores']}")


def _settle(ctx, n, success, reason):
    n["stage"] = "accepted" if success else "rejected"
    if not success:
        n["error"] = reason
    if n["parent"] is None:
        if success:
            return [orders.script(ctx, n, "probe")]
        return _outcome(ctx, n, "rejected", reason)
    nodes = ctx.state["nodes"]
    parent = nodes[n["parent"]]
    batch = [nodes[key] for key in parent["children"]]
    if any(item["stage"] not in ("accepted", "rejected") for item in batch):
        return []
    rejected = [item for item in batch if item["stage"] == "rejected"]
    if rejected:
        return _retry(ctx, parent, "; ".join(f"{x['scope']}: {x['error']}" for x in rejected))
    return [orders.script(ctx, parent, "compose", batch)]


def _retry(ctx, n, reason):
    cfg = effective_cfg(ctx)
    ctx.log(f"{n['id']} {n['stage']} attempt {n['attempt']}: {reason}")
    n.setdefault("failures", []).append({"stage": n["stage"], "reason": reason, "commit": n["commit"]})
    if n["round"] == 0:
        if n["stage"] == "probe":
            ctx.state.pop("score_source", None)
        ctx.state["baseline_retry"] = n["stage"]
        return [
            Attention(f"Baseline {n['stage']} failed: {reason}. Resume after fixing environment or start a new run.")
        ]
    if n["role"] == "coordinator":
        return research.retry(ctx, n, reason)
    if n.get("sources") or n["stage"] in ("probe", "train") or n["attempt"] > cfg["max_retries"]:
        n["failed"] = True
        return _settle(ctx, n, False, reason)
    if n["role"] == "manager" and not orders.remaining(ctx, n):
        n["failed"] = True
        return _settle(ctx, n, False, f"Node budget exhausted. {reason}")
    n.update(attempt=n["attempt"] + 1, error=reason, commit=n["base"], review_base=None, question=None, findings=None)
    return [orders.agent(ctx, n, "plan" if n["role"] == "manager" else "execute")]


def _plan(ctx, n, d):
    cfg = effective_cfg(ctx)
    action = d["action"]
    if action == "reject":
        return _settle(ctx, n, False, text(d.get("reason"), "reason"))
    if action == "investigate":
        require(not n.get("question"), "One investigation per attempt")
        n["question"] = text(d.get("question"), "question")
        return [orders.agent(ctx, n, "investigate")]
    require(action == "delegate", "Expected delegate, investigate or reject")
    s = ctx.state
    plan = children(cfg, n, d.get("children"), orders.remaining(ctx, n))
    batch = [orders.node(s, parent=n, **item) for item in plan]
    n.update(stage="waiting", children=[item["id"] for item in batch])
    return [orders.agent(ctx, item, "plan" if item["role"] == "manager" else "execute") for item in batch]


def _agent(ctx, n, event):
    d = event.json("decision.json")
    require(
        isinstance(d, dict) and type(d.get("dispatch")) is int and d["dispatch"] == event.task.dispatch,
        "Invalid decision.json or obsolete dispatch",
    )
    if n["role"] == "coordinator":
        return research.coordinate(ctx, n, d)
    if n["stage"] == "plan":
        return _plan(ctx, n, d)
    if n["stage"] == "investigate":
        n["findings"] = text(d.get("findings"), "findings")
        return [orders.agent(ctx, n, "plan")]
    info = event.commit
    if n["stage"] == "execute":
        report = text(d.get("report"), "report")
        if d["action"] == "blocked":
            return _settle(ctx, n, False, report)
        require(
            d["action"] == "submit" and info and info.base_commit == n["base"], "Expected an implementation snapshot"
        )
        n.update(commit=info.head_commit, task=event.task.id, report=report, files=list(info.changed_files))
        return [orders.script(ctx, n, "check")]
    return _review(ctx, n, d, event)


def _review(ctx, n, d, event):
    info = event.commit
    reason = text(d.get("reason"), "reason")
    if d["action"] == "reject":
        return _settle(ctx, n, False, reason)
    if d["action"] == "revise":
        if n.get("sources"):
            return _settle(ctx, n, False, reason)
        return _retry(ctx, n, reason)
    require(
        d["action"] == "accept" and info and info.base_commit == n["commit"],
        "Expected acceptance on integrated revision",
    )
    require(set(info.changed_files) <= {n["scope"] + "/CONTEXT.md"}, "Manager can only update the local contract")
    n.update(task=event.task.id, review_base=n["commit"], commit=info.head_commit, report=reason)
    return _settle(ctx, n, True, reason)


def _task(ctx, n, event):
    if isinstance(event, TaskFailed):
        return _retry(ctx, n, str(event.output_json.get("error") or event.error))
    if event.task.role:
        return _agent(ctx, n, event)
    out = thaw_json_value(event.output_json)
    if n["stage"] == "compose":
        n.update(commit=text(out["commit"], "integration version"), files=out["files"])
        return [orders.script(ctx, n, "check")]
    if n["stage"] == "check":
        require(out["commit"] == n["commit"], "Wrong checked revision")
        n["check"] = out["metrics"]
        require(n["check"].get("ok") is True, "Local check failed: " + json.dumps(n["check"])[:800])
        if n["role"] == "executor":
            return _settle(ctx, n, True, n["report"])
        return [orders.agent(ctx, n, "review")]
    return _measure(ctx, n, n["stage"], out, event.task.id)


def _inspect_project_checkout(project_dir: Path, scope: str) -> tuple[str, dict[str, str]]:
    head = "HEAD"
    if (project_dir / ".git").exists():
        try:
            head = subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=project_dir,
                text=True,
                encoding="utf-8",
            ).strip()
        except Exception:
            head = "HEAD"
    ancestors = set(chain(scope))
    records: dict[str, str] = {}
    if project_dir.is_dir():
        for candidate in sorted(project_dir.rglob("CONTEXT.md")):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            rel = candidate.relative_to(project_dir).as_posix()
            if rel in ancestors or inside(rel, scope):
                body = candidate.read_text(encoding="utf-8")
                records[rel] = (
                    body if len(body) <= 4096 else body[:4096] + "\n[Excerpt. Read the full contract with git show.]"
                )
    return head, records


def _try_adopt_configured_baseline(ctx, baseline):
    pre = get_baseline(ctx)
    if pre is None:
        return None
    cfg = effective_cfg(ctx)
    s = ctx.state
    pre_metrics = dict(pre["values"])
    for key in (cfg["primary_metric"], cfg["secondary_metric"], "params", "latency_ms", "proxy_score"):
        if key and key not in pre_metrics:
            found = resolve_metric(pre["values"], key)
            if found is not None:
                pre_metrics[key] = float(found.value)
    p_key = cfg["primary_metric"]
    s_key = cfg["secondary_metric"]
    has_primary = (p_key in pre_metrics) or (not cfg["train_cmd"] and "proxy_score" in pre_metrics)
    if not (has_primary and s_key in pre_metrics):
        return None
    head, ctx_records = _inspect_project_checkout(Path(ctx.paths.project_dir), cfg["module_root"])
    baseline.update(base=head, commit=head, probe=dict(pre_metrics))
    if cfg["train_cmd"] and p_key in pre_metrics:
        baseline["train"] = {p_key: pre_metrics[p_key]}
    s["score_source"] = p_key if (cfg["train_cmd"] or p_key in pre_metrics) else "proxy_score"
    baseline["scores"] = objective(cfg, baseline["probe"], baseline.get("train", {}), s["score_source"])
    point = {k: baseline[k] for k in ("id", "commit", "task", "scores")}
    admit(cfg, s, point)
    s["current"] = point
    s["contexts"] = ctx_records
    return _outcome(ctx, baseline, "accepted", f"Pareto {point['scores']}")


def _on_prepare(ctx, event):
    s = ctx.state
    s["preparing"] = False
    if isinstance(event, TaskFailed):
        err = event.output_json.get("error") or str(event.error)
        return [Attention(f"Baseline prepare failed: {err}. Resume after fixing environment or start a new run.")]
    data = thaw_json_value(event.output_json)
    s["research_ctx"] = data
    cfg = _hydrate_unified_cfg(ctx, data)
    s["effective_cfg"] = cfg
    baseline = orders.node(s, "baseline", cfg["module_root"], cfg["goal"])
    baseline["task"] = None
    s["baseline"] = baseline["id"]
    adopted = _try_adopt_configured_baseline(ctx, baseline)
    if adopted is not None:
        return adopted
    return [orders.script(ctx, baseline, "probe")]


def _on_started(ctx):
    s = ctx.state
    try:
        validate_config(ctx.inputs)
    except ValueError as exc:
        return [Finish("invalid_config", str(exc))]
    rmode = is_research_contract(ctx.inputs)
    s.update(
        research_mode=rmode,
        preparing=rmode,
        research_ctx=None,
        effective_cfg=None,
        round=0,
        allocated=0,
        nodes={},
        front=[],
        history=[],
        notes=[],
        contexts={},
        current={"commit": "HEAD"},
    )
    if rmode:
        return [_make_prepare_task(ctx)]
    baseline = orders.node(s, "baseline", ctx.inputs["module_root"], ctx.inputs["goal"])
    baseline["task"] = None
    s["baseline"] = baseline["id"]
    adopted = _try_adopt_configured_baseline(ctx, baseline)
    if adopted is not None:
        return adopted
    return [orders.script(ctx, baseline, "probe")]


def _advance(ctx, event):
    s = ctx.state
    if isinstance(event, Started):
        return _on_started(ctx)
    if isinstance(event, Note):
        s["notes"].append(event.text)
        return []
    if isinstance(event, Resumed):
        if s.get("research_mode") and s.get("research_ctx") is None and not s.get("preparing"):
            s["preparing"] = True
            return [_make_prepare_task(ctx)]
        stage = s.pop("baseline_retry", None)
        return [orders.script(ctx, s["nodes"][s["baseline"]], stage)] if stage else []
    if event.task.name == "prepare":
        return _on_prepare(ctx, event)
    meta = event.task.meta
    n = s["nodes"][meta["node"]]
    if n["step"] != meta["step"] or n["stage"] != event.task.name:
        ctx.log(f"Ignored stale task {event.task.id}")
        return []
    n.setdefault("evidence", []).append({"task": event.task.id, "stage": n["stage"], "dir": str(event.task.dir)})
    try:
        return _task(ctx, n, event)
    except (KeyError, ValueError, TypeError) as exc:
        return _retry(ctx, n, str(exc))


class GenesisNAS(Method):
    def on_event(self, ctx, event):
        actions = _advance(ctx, event)
        if "nodes" in ctx.state and not ctx.state.get("preparing") and ctx.state["nodes"]:
            publish(ctx)
        return actions
