"""Pure checks shared by the event handler and the isolated Git runner."""

import math
from pathlib import PurePosixPath


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value, key):
    require(isinstance(value, str) and value.strip(), f"Missing {key}")
    return value.strip()


def path(value):
    name = text(value, "directory or file")
    parts = name.split("/")
    require(
        name == value
        and all(
            p and p not in (".", "..") and p.casefold() not in (".git", ".grove") and not p.endswith((" ", "."))
            for p in parts
        )
        and not any(c in name for c in ("\\", ":", "\x00", "\r", "\n")),
        "Use canonical repository-relative POSIX paths",
    )
    return name


def inside(name, parent):
    return name == parent or name.startswith(parent + "/")


def overlap(left, right):
    return inside(left.casefold(), right.casefold()) or inside(right.casefold(), left.casefold())


def is_research_contract(cfg):
    if cfg.get("check_cmd") or cfg.get("probe_cmd"):
        return False
    ev = [str(x) for x in (cfg.get("evaluator") or ())]
    return "{output_dir}" in ev


def effective_cfg(ctx):
    return ctx.state.get("effective_cfg") or ctx.inputs


def validate_config(cfg):
    path(cfg["module_root"])
    unified = is_research_contract(cfg)
    for item in cfg["fixed_paths"]:
        clean = path(item)
        if not unified:
            require(not inside(cfg["module_root"].casefold(), clean.casefold()), "Model root is frozen")
        else:
            require(clean.casefold() != cfg["module_root"].casefold(), "Model root is frozen")
    for key in ("max_nodes", "max_children", "max_rounds", "max_depth"):
        require(cfg[key] > 0, f"{key} must be positive")
    for key in ("max_retries", "max_params", "max_latency_ms"):
        require(cfg[key] >= 0, f"{key} cannot be negative")
    require(cfg["max_nodes"] >= 2, "Allow room for at least one executor")
    if cfg.get("mode") == "research":
        require(cfg["max_branches"] > 0 and cfg["train_top_k"] > 0, "max_branches and train_top_k must be positive")
        require(cfg["max_nodes"] >= 3, "Allow room for coordinator, manager and executor")
        if not unified:
            require(cfg["train_cmd"], "Research requires train_cmd for full evaluation")
    if unified:
        ev = cfg.get("evaluator") or ()
        require(
            bool(ev) and all(isinstance(a, str) and a for a in ev) and list(ev).count("{output_dir}") == 1,
            "Unified evaluator requires exactly one {output_dir} argument",
        )
        return
    text(cfg["goal"], "goal")
    for key in ("check_cmd", "probe_cmd", "train_cmd"):
        require(
            (cfg[key] or key == "train_cmd") and all(isinstance(arg, str) and arg for arg in cfg[key]),
            f"Invalid argv for {key}",
        )
    require(
        text(cfg["primary_metric"], "primary_metric") != text(cfg["secondary_metric"], "secondary_metric"),
        "Choose two distinct metrics",
    )


def children(cfg, node, items, remaining):
    require(
        isinstance(items, list) and 0 < len(items) <= min(remaining, cfg["max_children"]),
        "Empty plan or fan-out/node budget exceeded",
    )
    plan = []
    for child in items:
        require(isinstance(child, dict), "Expected a child object")
        role = child.get("role")
        scope = path(child.get("scope"))
        require(inside(scope, node["scope"]), "Scope escapes parent")
        require(role in ("manager", "executor"), "Expected manager or executor")
        if role == "manager":
            require(
                scope != node["scope"] and node["depth"] + 1 < cfg["max_depth"],
                "Manager must descend and leave room for execution",
            )
        require(not any(overlap(scope, item["scope"]) for item in plan), "Sibling scopes overlap")
        require(not any(inside(scope.casefold(), p.casefold()) for p in cfg["fixed_paths"]), "Scope is frozen")
        plan.append({"role": role, "scope": scope, "objective": text(child.get("objective"), "objective")})
    return plan


def chain(scope):
    here = PurePosixPath(scope)
    return [str(p / "CONTEXT.md") for p in [*reversed(here.parents), here]]


def numeric(data, name):
    value = data.get(name)
    require(type(value) in (int, float) and math.isfinite(value), f"Missing or invalid metric {name}")
    return value


def gate(cfg, probe, *, screen=True):
    for key in ("params", "latency_ms"):
        limit = cfg["max_" + key]
        if key in probe or limit:
            value = numeric(probe, key)
            require(value >= 0, f"Negative {key}")
            if limit and value > limit:
                return f"{key} {value} exceeds {limit}"
    score = numeric(probe, "proxy_score")
    if screen and score < cfg["proxy_threshold"]:
        return f"proxy_score {score} below threshold"
    return None


def objective(cfg, probe, training, source):
    # Fix the primary metric once. A missing value can never silently change the scoring rule.
    primary = numeric(training if cfg["train_cmd"] else probe, source)
    return [primary, numeric({**probe, **training}, cfg["secondary_metric"])]


def rank(cfg, scores):
    return tuple(
        v if cfg[k + "_direction"] == "max" else -v for k, v in zip(("primary", "secondary"), scores, strict=True)
    )


def admit(cfg, state, point):
    """Keep existing equal points. Older, now dominated versions remain in history."""

    def dominates(a, b):
        return all(x >= y for x, y in zip(rank(cfg, a["scores"]), rank(cfg, b["scores"]), strict=True))

    front = state["front"]
    if any(dominates(other, point) for other in front):
        return False
    state["front"] = [other for other in front if not dominates(point, other)] + [point]
    return True
