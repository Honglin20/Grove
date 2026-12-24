"""One event stream, one Researcher and independent asynchronous Worker loops."""

from grove.api import (
    Attention,
    Finish,
    Method,
    Note,
    Resumed,
    Started,
    TaskFailed,
    prepare_baseline,
    set_baseline,
)

from . import prompts, worker
from .measurements import check_spec, require
from .panels import publish

# The name of what was measured of the starting code before the run, on every chart of the run
_BASELINE_LABEL = "基线：起始代码"


def _plain(value):
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    if hasattr(value, "items"):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _prepare(ctx):
    return prompts.script(ctx, "prepare", _plain(ctx.inputs), "HEAD")


def _active(s):
    return sum(w["stage"] not in worker.TERMINAL for w in s["workers"].values())


def _admission(ctx):
    s = ctx.state
    cfg = s["limits"]
    total = cfg["max_proposals"]
    deadline = cfg["max_walltime"]
    count = cfg["max_concurrent_workers"]
    remaining = total - len(s["workers"]) if total is not None else None
    if remaining == 0 or (deadline is not None and ctx.wall_seconds >= deadline):
        return 0, True
    slots = count - _active(s) if count is not None else remaining
    if remaining is not None:
        slots = min(slots, remaining)
    return slots, False


def _notify_explorer(ctx, event):
    s = ctx.state
    s["explorers"] -= 1
    try:
        if isinstance(event, TaskFailed):
            raise ValueError(str(event.error))
        result = worker.receipt(event, "evidence.json")
        answer = worker.text(result.get("findings"), "findings")
    except ValueError as exc:
        answer = f"Investigation failed: {exc}"
    worker.notice(s, question=event.task.meta["question"], evidence=answer)
    s["wake"] = True


def _proposal(ctx, item, path):
    slots, closed = _admission(ctx)
    require(not closed, "Proposal budget exhausted")
    require(slots != 0, "Worker capacity full")
    return worker.launch(ctx, item, path, item.get("reviewer_background") or ctx.state["handoff"])


def _requests(ctx, event, items):
    s = ctx.state
    tasks = []
    for i, item in enumerate(items):
        try:
            require(isinstance(item, dict), "Invalid action object")
            if item["action"] == "launch_worker":
                tasks.append(_proposal(ctx, item, str(event.task.dir / "decision.json")))
            elif item["action"] == "explore":
                question = worker.text(item["question"], "question")
                tasks.append(prompts.explorer(ctx, question))
                s["explorers"] += 1
            else:
                raise ValueError("Expected launch_worker or explore")
        except (ValueError, TypeError, KeyError) as exc:
            worker.notice(s, rejected=i, reason=str(exc))
            s["wake"] = True
    return tasks


def _finish(s, d):
    require(not _active(s) and not s["explorers"], "Wait for all outstanding work")
    require(not s["inbox"], "Read the new messages before finishing")
    recommendation = d["recommend"]
    chosen = s["workers"].get(recommendation)
    require(
        recommendation == "baseline" or (chosen and chosen["stage"] == "completed"),
        "Recommend baseline or a completed Worker",
    )
    summary = worker.text(d["summary"], "final research summary")
    s["recommended"] = recommendation
    return Finish("completed", f"{recommendation} · {summary}", task_id=chosen["code_task"] if chosen else None)


def _research(ctx, event):
    s = ctx.state
    if not s["researching"] or event.task.meta["turn"] != s["research_turn"]:
        ctx.log(f"Ignored stale Researcher event {event.task.id}")
        return []
    s["researching"] = False
    try:
        if isinstance(event, TaskFailed):
            raise ValueError(str(event.error))
        d = worker.receipt(event, "decision.json")
        handoff = worker.text(event.summary, "Researcher handoff in grove_done summary")
        actions = d.get("actions", [])
        mode = d.get("mode", "propose")
        require(
            isinstance(actions, list) and mode in ("wait", "finish", "propose", "refresh", "attention"),
            "Invalid Researcher response",
        )
        require(bool(actions) == (mode == "propose"), "Only propose accepts a non-empty action list")
        require(mode != "wait" or _active(s) or s["explorers"] or s["wake"], "Nothing to wait for")
        s["handoff"] = handoff
        s["inbox"] = [msg for msg in s["inbox"] if msg["seq"] > event.task.meta["through"]]
        if mode == "finish":
            return [_finish(s, d)]
        if mode == "attention":
            s["wake"] = True
            return [Attention(worker.text(d.get("message"), "conflict"))]
        if mode == "refresh":
            s["wake"] = True
        requests = _requests(ctx, event, actions)
        s["invalid"] = 0
        return requests
    except (ValueError, TypeError, KeyError) as exc:
        s["invalid"] += 1
        worker.notice(s, research_error=str(exc))
        s["wake"] = True
        if s["invalid"] >= 2 or isinstance(event, TaskFailed):
            return [Attention(f"Researcher: {exc}")]
        return []


def _on_task(ctx, event):
    s = ctx.state
    name = event.task.name
    if name == "prepare":
        if isinstance(event, TaskFailed):
            return [
                Attention(
                    f"Baseline validation failed: {event.output_json.get('error') or event.error}. "
                    "For changed task files start a new run."
                )
            ]
        data = _plain(event.output_json)
        check_spec(data["spec"])
        s.update(data, archive=str(event.task.dir), wake=True)
        # What was measured of the starting code before the run is what every proposal is read against
        set_baseline(ctx, _BASELINE_LABEL, prepare_baseline(data), task_id=event.task.id)
        return []
    if name == "investigate":
        _notify_explorer(ctx, event)
        return []
    if name == "research":
        return _research(ctx, event)
    before = s["message_seq"]
    tasks = worker.advance(ctx, event)
    if s["message_seq"] != before:
        s["wake"] = True
    return tasks


class EvoResearch(Method):
    def on_event(self, ctx, event):
        s = ctx.state
        if isinstance(event, Started):
            s.update(
                workers={},
                queue=[],
                explorers=0,
                inbox=[],
                message_seq=0,
                researching=False,
                research_turn=0,
                handoff="",
                invalid=0,
                wake=False,
            )
            if ctx.inputs["guidance"]:
                worker.notice(s, user=ctx.inputs["guidance"])
            return [_prepare(ctx)]
        tasks = []
        if isinstance(event, Note):
            worker.notice(s, user=event.text)
            s["wake"] = True
        elif isinstance(event, Resumed):
            if "root" not in s:
                if any(t.name == "prepare" and t.status in ("ready", "running") for t in ctx.tasks.list()):
                    return []
                return [_prepare(ctx)]
            # Existing agent orders are re-dispatched by Grove. Only retry a blocked decision.
            s["invalid"] = 0
        else:
            tasks = _on_task(ctx, event)
        if tasks and isinstance(tasks[0], (Finish, Attention)):
            if "root" in s:
                publish(ctx)
            return tasks
        if "root" not in s:
            return []
        tasks.extend(worker.refill(ctx))
        if s["wake"] and not s["researching"]:
            s["research_turn"] += 1
            tasks.append(prompts.researcher(ctx, *_admission(ctx)))
            s.update(wake=False, researching=True)
        publish(ctx)
        return tasks
