"""Pure synchronous Hill-Climbing / Greedy mutation state machine (``master-plan.md`` §5.2).

One round mutates the single current global best candidate in ``max_concurrent_tasks`` different
directions at once, waits until every one of them has been evaluated, and takes the best of them as
the root of the next round. Nothing is dispatched from an anchor while that anchor's round is open.

Imports ONLY Python standard library modules and ``grove.api``. Performs zero external I/O.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from grove.api import (
    Action,
    Attention,
    ContextProtocol,
    Event,
    Finish,
    Method,
    Note,
    Resumed,
    Started,
    Task,
    TaskDone,
    TaskFailed,
)

_CAND_MENTION_RE: Final[re.Pattern[str]] = re.compile(r"\b(c\d{4,})\b")
_MAX_RECENT_ANCHOR_FAILURES: Final[int] = 32
_MAX_BRIEF_FAILURES: Final[int] = 6
_PANEL_SAMPLE_CAP: Final[int] = 900
_NODE_SAMPLE_CAP: Final[int] = 1800
_NAME_CAP: Final[int] = 40
_SUMMARY_CAP: Final[int] = 120
# The lineage's root: the code the first round starts from. It is no candidate, so it has an id of its own.
_START_ID: Final[str] = "start"

MUTATION_FOCI: Final[tuple[tuple[str, str], ...]] = (
    (
        "algorithmic_structure",
        "Core algorithmic or structural redesign: alter the primary strategy, representation, or control flow.",
    ),
    (
        "parameter_calibration",
        "Numerical constants, thresholds, weights, or step-size calibration around the current best logic.",
    ),
    (
        "local_refinement",
        "Targeted fine-grained perturbation around the highest-sensitivity bottleneck or decision boundary.",
    ),
    (
        "boundary_and_stability",
        "Edge-case guards, numerical precision, clamping, and invariant stabilization.",
    ),
    (
        "heuristic_scoring",
        "Alternative heuristic approximation, candidate ranking, pruning, or tie-breaking rule.",
    ),
    (
        "simplification_fusion",
        "Streamline redundant branches, fuse intermediate computations, and unlock cleaner local optima.",
    ),
)

_FOCUS_DESCRIPTIONS: Final[dict[str, str]] = dict(MUTATION_FOCI)

# What a focus is called on the panels. The brief keeps the English name, which an agent can quote back.
_FOCUS_LABELS: Final[dict[str, str]] = {
    "algorithmic_structure": "算法结构重构",
    "parameter_calibration": "参数校准",
    "local_refinement": "局部精修",
    "boundary_and_stability": "边界与稳定性",
    "heuristic_scoring": "启发式打分",
    "simplification_fusion": "简化融合",
    "user_note": "人工指定",
}

_OUTCOME_LABELS: Final[dict[str, str]] = {
    "accepted": "选中",
    "rejected": "落选",
    "failed": "失败",
}


def _extract_score(output_json: Mapping[str, Any], score_key: str) -> float | None:
    """Extract a finite numeric scalar for ``score_key`` (rejecting booleans, None, NaN, Inf)."""
    raw = output_json.get(score_key)
    if not isinstance(raw, bool) and isinstance(raw, (int, float)) and math.isfinite(float(raw)):
        return float(raw)
    return None


def _is_strict_improvement(score: float, best_score: float | None, direction: str) -> bool:
    """Strict monotonic Hill-Climbing acceptance: ``>`` for ``max``, ``<`` for ``min``."""
    if best_score is None:
        return True
    if direction == "min":
        return score < best_score
    return score > best_score


def _format_score(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "—"
    if value == 0.0:
        return "0"
    return f"{value:.6g}"


def _format_delta(delta: float) -> str:
    """Format signed numerical delta vs anchor with true minus U+2212 and without scientific notation."""
    if abs(delta) < 1e-12:
        return "0"
    sign = "+" if delta > 0 else "\u2212"
    mag = abs(delta)
    if mag >= 100.0:
        body = f"{mag:.2f}".rstrip("0").rstrip(".")
    elif mag >= 1.0:
        body = f"{mag:.4f}".rstrip("0").rstrip(".")
    elif mag >= 1e-4:
        body = f"{mag:.6f}".rstrip("0").rstrip(".")
    elif mag >= 1e-8:
        body = f"{mag:.8f}".rstrip("0").rstrip(".")
    else:
        body = f"{mag:.10f}".rstrip("0").rstrip(".")
    if not body or body == "0":
        return "0"
    return f"{sign}{body}"


def _clip(text: str, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else f"{clean[: limit - 1]}…"


def _start_label(inputs: Mapping[str, Any]) -> str:
    """What the first round starts from, as the lineage's root and the table's parent column name it."""
    initial = str(inputs.get("initial_program") or "").strip()
    if initial:
        return Path(initial).name
    return "HEAD" if inputs.get("use_worktree") else str(inputs.get("artifact") or "起点")


def _spine_of(cands_map: Mapping[str, Mapping[str, Any]], best_id: str | None) -> list[str]:
    """The candidates behind the best one, from the first to the best itself."""
    chain: list[str] = []
    seen: set[str] = set()
    cursor = best_id
    while cursor and cursor in cands_map and cursor not in seen:
        chain.append(cursor)
        seen.add(cursor)
        cursor = cands_map[cursor].get("parent")
    chain.reverse()
    return chain


def _spread_over(items: Sequence[Any], count: int) -> list[Any]:
    """``count`` of ``items`` taken evenly over them, the last of them always among those taken."""
    if len(items) <= count:
        return list(items)
    if count <= 1:
        return [items[-1]]
    step = (len(items) - 1) / float(count - 1)
    return [items[round(i * step)] for i in range(count - 1)] + [items[-1]]


def _kept_under_cap(
    cands_map: Mapping[str, Mapping[str, Any]], cand_ids: Sequence[str], best_id: str | None
) -> list[str]:
    """The candidates the tree keeps once there are more than the cap.

    The running ones and the best one's spine come first; what is left of the cap goes to the most recent.
    """
    cap = _NODE_SAMPLE_CAP - 1  # one node of the panel is the start
    running = [cid for cid in cand_ids if cands_map[cid]["status"] == "running"]
    if len(running) >= cap:
        kept = set(running[-cap:])
    else:
        spine = _spread_over(_spine_of(cands_map, best_id), max(1, cap - len(running)))
        must_keep = set(spine) | set(running)
        recent = [cid for cid in reversed(cand_ids) if cid not in must_keep][: max(0, cap - len(must_keep))]
        kept = must_keep | set(recent)
    return [cid for cid in cand_ids if cid in kept]


def _sampled_history(history: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """The evaluations to draw once there are more than the cap.

    The first, the last, every stride-th and every improvement stay, in their order; still too many, every step-th of
    those stays and the last evaluation replaces the final one kept.
    """
    stride = max(1, math.ceil(len(history) / _PANEL_SAMPLE_CAP))
    keep = {
        0,
        len(history) - 1,
        *(idx for idx in range(0, len(history), stride)),
        *(idx for idx, item in enumerate(history) if item.get("improved")),
    }
    ordered = sorted(keep)
    if len(ordered) > _PANEL_SAMPLE_CAP:
        step = max(1, math.ceil(len(ordered) / _PANEL_SAMPLE_CAP))
        ordered = ordered[::step]
        if (len(history) - 1) not in ordered:
            ordered[-1] = len(history) - 1
    return [history[i] for i in ordered], True


def _build_eval_argv(evaluator_template: Sequence[Any], artifact_path: str) -> list[str]:
    """Substitute ``$ARTIFACT`` with the candidate's artifact path (``$OUTPUT_JSON`` is resolved by runtime)."""
    return [str(token).replace("$ARTIFACT", artifact_path) for token in evaluator_template]


class Greedy(Method):
    """Hill-Climbing / Greedy mutation baseline: each round proposes ``max_concurrent_tasks`` mutations of the
    current global best and the best of them, if strictly better, becomes the next round's anchor."""

    def on_event(self, ctx: ContextProtocol, event: Event) -> list[Action]:
        s = ctx.state
        if isinstance(event, Started):
            s.clear()
            s.update(
                best_cand_id=None,
                best_score=None,
                first_score=None,
                candidates={},
                cand_order=[],
                next_cand_seq=0,
                minted=0,
                completed=0,
                improvements=0,
                inserts=[],
                recent_failures_on_anchor=[],
                anchor_focus_order={},
                anchor_spawn_count={},
                eval_history=[],
                eval_seq=0,
                bare=0,
                reevaluate=None,
                round_no=0,
                round_members=[],
                rounds=[],
            )
            ctx.headline(f"Greedy 0/{ctx.inputs['max_total_tasks']} · starting hill-climbing", notify=False)
            return self._refill(ctx)

        if isinstance(event, Note):
            note_text = event.text.strip()
            if note_text:
                s["inserts"].append(note_text)
            return self._refill(ctx)

        if isinstance(event, Resumed):
            return self._refill(ctx)

        if not isinstance(event, (TaskDone, TaskFailed)):
            return self._refill(ctx)

        task_name = event.task.name
        cand_id = str(event.task.meta.get("cand") or "")
        cand = s["candidates"].get(cand_id)
        if cand is None:
            raise RuntimeError(f"Task {event.task.id!r} ({task_name}) references unknown candidate {cand_id!r}")

        if task_name in ("implement", "debug"):
            if isinstance(event, TaskFailed):
                return self._handle_attempt_failure(
                    ctx,
                    cand,
                    error_msg=f"Code delivery failed ({event.error.reason}): {event.error}",
                )
            cand["last_code_task"] = event.task.id
            if event.summary.strip():
                cand["last_summary"] = event.summary.strip()
            cand["file"] = (
                str(ctx.inputs["artifact"])
                if ctx.inputs.get("use_worktree")
                else f"{event.task.dir}/{ctx.inputs['artifact']}"
            )
            reeval_tasks = self._pop_reevaluate_tasks(ctx)
            eval_task = self._make_evaluate_task(ctx, cand)
            ctx.publish(self._build_panels(ctx))
            return [*reeval_tasks, eval_task]

        if task_name == "evaluate":
            out_json = event.output_json if isinstance(event.output_json, Mapping) else {}
            score_key = str(ctx.inputs["score_key"])
            score_val = _extract_score(out_json, score_key)

            if isinstance(event, TaskDone) and score_val is not None:
                s["bare"] = 0
                return self._handle_valid_score(ctx, cand, score_val, out_json)

            if score_key not in out_json:
                s["bare"] = int(s.get("bare", 0)) + 1
                if s["bare"] >= 5:
                    s["reevaluate"] = cand["id"]
                    s["bare"] = 0
                    ctx.publish(self._build_panels(ctx))
                    return [
                        Attention(
                            f"Evaluator output missed {score_key!r} for 5 consecutive evaluations; "
                            f"verify evaluator command and resume to re-evaluate {cand['id']}."
                        )
                    ]
            else:
                s["bare"] = 0

            raw_err = out_json.get("error")
            if isinstance(raw_err, str) and raw_err.strip():
                err_text = raw_err.strip()
            elif isinstance(event, TaskFailed):
                err_text = str(event.error)
            else:
                err_text = f"Evaluator exited 0 without finite numeric {score_key!r} in output JSON"
            return self._handle_attempt_failure(ctx, cand, error_msg=err_text)

        raise RuntimeError(f"Unexpected task name in Greedy method: {task_name!r}")

    def on_finish(self, ctx: ContextProtocol, reason: str) -> None:
        if "candidates" in ctx.state:
            ctx.publish(self._build_panels(ctx))

    # ------------------------------------------------------------------
    # Rounds: open, judge, close
    # ------------------------------------------------------------------
    def _pop_reevaluate_tasks(self, ctx: ContextProtocol) -> list[Task]:
        s = ctx.state
        cid = s.get("reevaluate")
        if not cid:
            return []
        s["reevaluate"] = None
        cand = s["candidates"].get(cid)
        if cand is not None and cand.get("status") == "running" and cand.get("last_code_task"):
            return [self._make_evaluate_task(ctx, cand)]
        return []

    def _in_flight_candidates(self, state: Mapping[str, Any]) -> list[dict[str, Any]]:
        cands = state["candidates"]
        return [cands[cid] for cid in state["cand_order"] if cands[cid]["status"] == "running"]

    def _round_open(self, state: Mapping[str, Any]) -> bool:
        """True while any member of the current round is still being implemented, debugged or evaluated."""
        cands = state["candidates"]
        return any(cid in cands and cands[cid]["status"] == "running" for cid in state["round_members"])

    def _record_eval_point(
        self,
        state: dict[str, Any],
        *,
        cand: Mapping[str, Any],
        score: float | None,
        improved: bool,
        best: float | None = None,
    ) -> None:
        state["eval_seq"] = int(state["eval_seq"]) + 1
        state["eval_history"].append(
            {
                "idx": state["eval_seq"],
                "cand": cand["id"],
                "score": score,
                "best": state["best_score"] if best is None else best,
                "improved": improved,
                "tag": cand["tag"],
            }
        )

    def _record_anchor_non_improvement(
        self,
        state: dict[str, Any],
        cand: Mapping[str, Any],
        *,
        outcome: str,
    ) -> None:
        entry = {
            "cand": cand["id"],
            "anchor": cand["parent"],
            "outcome": outcome,
            "score": cand["score"],
            "focus": cand["focus"],
            "summary": cand.get("last_summary") or "",
            "error": cand.get("last_error") or "",
        }
        history: list[dict[str, Any]] = state["recent_failures_on_anchor"]
        history.append(entry)
        if len(history) > _MAX_RECENT_ANCHOR_FAILURES:
            del history[: len(history) - _MAX_RECENT_ANCHOR_FAILURES]

    def _judge(self, ctx: ContextProtocol, scored: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
        """Close a set of scored candidates at once: the best of them wins if it strictly beats the global best."""
        s = ctx.state
        direction = str(ctx.inputs["direction"])
        winner: dict[str, Any] | None = None
        for cand in scored:
            sc = cand["score"]
            if sc is None:
                continue
            if _is_strict_improvement(float(sc), s["best_score"], direction) and (
                winner is None or _is_strict_improvement(float(sc), float(winner["score"]), direction)
            ):
                winner = cand
        best_after = float(winner["score"]) if winner is not None else s["best_score"]

        for cand in scored:
            improved = cand is winner
            cand["status"] = "done"
            cand["stage"] = "done"
            cand["outcome"] = "accepted" if improved else "rejected"
            s["completed"] = int(s["completed"]) + 1
            self._record_eval_point(s, cand=cand, score=cand["score"], improved=improved, best=best_after)
            if not improved:
                self._record_anchor_non_improvement(s, cand, outcome="rejected")

        if winner is not None:
            if s["first_score"] is None:
                s["first_score"] = float(winner["score"])
            s["best_cand_id"] = winner["id"]
            s["best_score"] = float(winner["score"])
            s["improvements"] = int(s["improvements"]) + 1
        return winner

    def _handle_valid_score(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        score_val: float,
        out_json: Mapping[str, Any],
    ) -> list[Action]:
        cand["score"] = score_val
        raw_metrics = out_json.get("metrics")
        if isinstance(raw_metrics, Mapping):
            cand["metrics"] = {
                str(k): v
                for k, v in raw_metrics.items()
                if v is None or isinstance(v, (bool, int, str)) or (isinstance(v, float) and math.isfinite(v))
            }

        if cand["tag"] == "user":
            # A user-directed candidate is not part of a round and is judged as soon as it is scored.
            winner = self._judge(ctx, [cand])
            self._emit_throttled_headline(ctx, improved=winner is not None)
        else:
            cand["status"] = "scored"
            cand["stage"] = "wait_round"
        return self._after_settlement(ctx)

    def _handle_attempt_failure(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        *,
        error_msg: str,
    ) -> list[Action]:
        s = ctx.state
        cand["last_error"] = error_msg
        self._record_eval_point(s, cand=cand, score=None, improved=False)

        max_debug = max(0, int(ctx.inputs["max_debug_attempts"]))
        if int(cand["debug_attempts"]) < max_debug:
            cand["debug_attempts"] = int(cand["debug_attempts"]) + 1
            cand["attempt"] = int(cand["attempt"]) + 1
            reeval_tasks = self._pop_reevaluate_tasks(ctx)
            dbg_task = self._make_debug_task(ctx, cand, error_msg=error_msg)
            ctx.publish(self._build_panels(ctx))
            return [*reeval_tasks, dbg_task]

        cand["status"] = "failed"
        cand["stage"] = "failed"
        cand["outcome"] = "failed"
        s["completed"] = int(s["completed"]) + 1
        self._record_anchor_non_improvement(s, cand, outcome="failed")
        if cand["tag"] == "user":
            self._emit_throttled_headline(ctx, improved=False)
        return self._after_settlement(ctx)

    def _after_settlement(self, ctx: ContextProtocol) -> list[Action]:
        """Close the round once none of its members is in flight, then refill."""
        s = ctx.state
        if s["round_members"] and not self._round_open(s):
            members = [s["candidates"][cid] for cid in s["round_members"]]
            s["round_members"] = []
            scored = [c for c in members if c["status"] == "scored"]
            winner = self._judge(ctx, scored)
            for rnd in reversed(s["rounds"]):
                if rnd["winner"] is None and not rnd.get("closed"):
                    rnd["winner"] = winner["id"] if winner is not None else ""
                    rnd["closed"] = True
                    break
            self._emit_round_headline(ctx, winner=winner, size=len(members))
        return self._refill(ctx)

    def _emit_throttled_headline(self, ctx: ContextProtocol, *, improved: bool) -> None:
        s = ctx.state
        completed = int(s["completed"])
        max_total = int(ctx.inputs["max_total_tasks"])
        best_disp = (
            f"{_format_score(s['best_score'])} ({s['best_cand_id']})" if s["best_score"] is not None else "—"
        )
        if improved:
            text = f"Greedy {completed}/{max_total} · new best {best_disp} · improvements {s['improvements']}"
            ctx.headline(text, notify=True)
        elif completed > 0 and completed % 5 == 0:
            ctx.headline(
                f"Greedy {completed}/{max_total} · best {best_disp} · improvements {s['improvements']}", notify=True
            )
        else:
            ctx.headline(f"Greedy {completed}/{max_total} · best {best_disp}", notify=False)

    def _emit_round_headline(self, ctx: ContextProtocol, *, winner: dict[str, Any] | None, size: int) -> None:
        s = ctx.state
        completed = int(s["completed"])
        max_total = int(ctx.inputs["max_total_tasks"])
        round_no = int(s["round_no"])
        if winner is not None:
            text = (
                f"Greedy {completed}/{max_total} · round {round_no}: best of {size} is {winner['id']} "
                f"({_format_score(winner['score'])}), now the anchor · improvements {s['improvements']}"
            )
            ctx.headline(text, notify=True)
            return
        best_disp = (
            f"{_format_score(s['best_score'])} ({s['best_cand_id']})" if s["best_score"] is not None else "—"
        )
        text = f"Greedy {completed}/{max_total} · round {round_no}: none of {size} beat {best_disp}"
        ctx.headline(text, notify=completed > 0 and completed % 5 == 0)

    def _refill(self, ctx: ContextProtocol) -> list[Action]:
        s = ctx.state
        inp = ctx.inputs
        max_conc = max(1, int(inp["max_concurrent_tasks"]))
        max_total = max(1, int(inp["max_total_tasks"]))

        spawned: list[Action] = [*self._pop_reevaluate_tasks(ctx)]

        # A user note does not wait for the round: it takes the first free slot.
        while s["inserts"] and len(self._in_flight_candidates(s)) < max_conc:
            user_note = str(s["inserts"].pop(0))
            spawned.append(self._mint_candidate(ctx, tag="user", user_note=user_note))

        # The next round opens only on an idle machine, so all of its members share one anchor.
        if (
            not self._round_open(s)
            and not self._in_flight_candidates(s)
            and not s["inserts"]
            and int(s["minted"]) < max_total
        ):
            spawned.extend(self._open_round(ctx))

        ctx.publish(self._build_panels(ctx))

        if not spawned and not self._in_flight_candidates(s) and not s["inserts"] and int(s["minted"]) >= max_total:
            return [Finish("budget_spent", summary=self._build_finish_summary(ctx))]
        return spawned

    def _open_round(self, ctx: ContextProtocol) -> list[Task]:
        s = ctx.state
        max_conc = max(1, int(ctx.inputs["max_concurrent_tasks"]))
        max_total = max(1, int(ctx.inputs["max_total_tasks"]))
        size = max(0, min(max_conc, max_total - int(s["minted"])))
        round_no = int(s["round_no"]) + 1
        anchor = s.get("best_cand_id")
        s["round_no"] = round_no

        tasks: list[Task] = []
        for _ in range(size):
            s["minted"] = int(s["minted"]) + 1
            tasks.append(
                self._mint_candidate(
                    ctx, tag="planned", user_note=None, round_no=round_no, anchor=anchor, round_size=size
                )
            )
        s["round_members"] = [str(task.meta["cand"]) for task in tasks]
        s["rounds"].append({"no": round_no, "anchor": anchor, "members": list(s["round_members"]), "winner": None})
        return tasks

    # ------------------------------------------------------------------
    # Candidate Minting, Focus Diversification & Task Construction
    # ------------------------------------------------------------------

    def _resolve_anchor_parent(self, state: Mapping[str, Any], user_note: str | None) -> str | None:
        if user_note:
            for mentioned in _CAND_MENTION_RE.findall(user_note):
                target = state["candidates"].get(mentioned)
                if target is not None and (target.get("last_code_task") or target.get("score") is not None):
                    return mentioned
        best_cid = state.get("best_cand_id")
        return str(best_cid) if best_cid is not None else None

    def _assign_diversified_focus(
        self,
        ctx: ContextProtocol,
        *,
        parent_id: str | None,
        tag: str,
    ) -> str:
        if tag == "user":
            return "user_note"

        s = ctx.state
        anchor_key = parent_id or "__root__"
        order_map: dict[str, list[int]] = s["anchor_focus_order"]
        count_map: dict[str, int] = s["anchor_spawn_count"]

        if anchor_key not in order_map:
            indices = list(range(len(MUTATION_FOCI)))
            ctx.rng.shuffle(indices)
            order_map[anchor_key] = indices
            count_map[anchor_key] = 0

        perm = order_map[anchor_key]
        offset = int(count_map.get(anchor_key, 0))
        active_sibling_foci = {
            c["focus"]
            for c in self._in_flight_candidates(s)
            if c["parent"] == parent_id
        }

        chosen_name = MUTATION_FOCI[perm[offset % len(perm)]][0]
        for shift in range(len(perm)):
            idx = perm[(offset + shift) % len(perm)]
            cand_focus = MUTATION_FOCI[idx][0]
            if cand_focus not in active_sibling_foci:
                chosen_name = cand_focus
                break

        count_map[anchor_key] = offset + 1
        return chosen_name

    def _mint_candidate(
        self,
        ctx: ContextProtocol,
        *,
        tag: str,
        user_note: str | None,
        round_no: int | None = None,
        anchor: str | None = None,
        round_size: int | None = None,
    ) -> Task:
        s = ctx.state
        s["next_cand_seq"] = int(s["next_cand_seq"]) + 1
        cid = f"c{int(s['next_cand_seq']):04d}"

        parent_id = self._resolve_anchor_parent(s, user_note) if tag == "user" else anchor
        parent_cand = s["candidates"].get(parent_id) if parent_id else None
        anchor_score = parent_cand["score"] if parent_cand is not None else None
        gen = (int(parent_cand["gen"]) + 1) if parent_cand is not None else 0
        focus_name = self._assign_diversified_focus(ctx, parent_id=parent_id, tag=tag)
        # A round's members sit in the round's own column; a user note sits next to what it was aimed at.
        col = int(round_no) - 1 if tag == "planned" else (int(parent_cand["col"]) + 1 if parent_cand is not None else 0)

        sibling_count = sum(
            1
            for existing_id in s["cand_order"]
            if s["candidates"][existing_id]["parent"] == parent_id
        )

        cand: dict[str, Any] = {
            "id": cid,
            "parent": parent_id,
            "anchor_score": anchor_score,
            "gen": gen,
            "col": col,
            "round": int(round_no) if tag == "planned" else None,
            "round_size": int(round_size) if round_size else None,  # the whole round, known before it is minted
            "order": sibling_count + 1,
            "tag": tag,
            "focus": focus_name,
            "user_note": user_note,
            "attempt": 1,
            "debug_attempts": 0,
            "status": "running",
            "stage": "implement",
            "outcome": "running",
            "score": None,
            "metrics": {},
            "last_code_task": None,
            "file": None,
            "last_summary": "",
            "last_error": "",
        }
        s["candidates"][cid] = cand
        s["cand_order"].append(cid)
        return self._make_implement_task(ctx, cand)

    def _workdir_spec(
        self,
        ctx: ContextProtocol,
        cand: Mapping[str, Any],
        *,
        from_last_attempt: bool,
    ) -> dict[str, Any] | None:
        if not ctx.inputs.get("use_worktree"):
            return None
        if from_last_attempt and cand.get("last_code_task"):
            prev_tid = str(cand["last_code_task"])
            return {"from": f"task:{prev_tid}", "parents": [prev_tid]}

        parent_id = cand.get("parent")
        parent_cand = ctx.state["candidates"].get(parent_id) if parent_id else None
        parent_tid = parent_cand.get("last_code_task") if parent_cand else None
        if parent_tid:
            return {"from": f"task:{parent_tid}", "parents": [str(parent_tid)]}
        return {"from": "HEAD", "parents": []}

    def _build_implement_brief(self, ctx: ContextProtocol, cand: Mapping[str, Any]) -> str:
        s = ctx.state
        inp = ctx.inputs
        score_key = str(inp["score_key"])
        direction = str(inp["direction"])
        dir_phrase = (
            "maximize (strictly higher is better)" if direction == "max" else "minimize (strictly lower is better)"
        )
        use_wt = bool(inp.get("use_worktree"))
        artifact = str(inp["artifact"])

        parent_id = cand["parent"]
        parent_cand = s["candidates"].get(parent_id) if parent_id else None
        initial_prog = str(inp.get("initial_program") or "").strip()

        lines: list[str] = [
            f"## Greedy Hill-Climbing Mutation — Candidate `{cand['id']}`",
            f"- **Optimization Goal**: {inp['goal']}",
            f"- **Objective Metric**: `{score_key}` — {dir_phrase}",
            f"- **Target Artifact**: `{artifact}`"
            f" ({'Git worktree in-place edit' if use_wt else 'write to current task directory'})",
        ]
        if cand.get("round") is not None:
            # A round's orders are written while its members are minted one by one, so the count cannot be taken
            # from the candidates that exist; a round minted before this was recorded still falls back to that.
            size = int(cand.get("round_size") or 0) or sum(
                1 for c in s["candidates"].values() if c.get("round") == cand["round"]
            )
            lines.append(
                f"- **This Round**: {cand['round']}, {size} mutations of the same anchor proposed at once; "
                "the best of them, if it beats the anchor, becomes the next anchor."
            )

        if parent_cand is not None:
            anchor_line = (
                f"- **Anchor Global Best Parent**: `{parent_id}` "
                f"(`{score_key} = {_format_score(parent_cand['score'])}`)"
            )
            lines.append(anchor_line)
            if use_wt:
                lines.append(
                    f"  - Your assigned Git worktree is already checked out from `{parent_id}`'s committed snapshot."
                )
            elif parent_cand.get("file"):
                lines.append(f"  - Read anchor code from: `{parent_cand['file']}`")
            if parent_cand.get("last_summary"):
                lines.append(f"  - Anchor change summary: {parent_cand['last_summary']}")
        else:
            lines.append("- **Anchor Baseline**: No scored candidate yet; establishing initial hill-climbing baseline.")
            if use_wt:
                lines.append("  - Modify the repository inside your assigned Git worktree checked out from `HEAD`.")
            elif initial_prog:
                resolved_init = Path(ctx.paths.project_dir) / initial_prog
                lines.append(f"  - Reference starting program `{initial_prog}` at: `{resolved_init}`")

        if cand.get("user_note"):
            lines.extend(
                [
                    "",
                    "### Priority User Note Instruction",
                    f"Execute this user-directed mutation hypothesis on top of the anchor: {cand['user_note']}",
                ]
            )
        else:
            focus_name = str(cand["focus"])
            focus_desc = _FOCUS_DESCRIPTIONS.get(focus_name, focus_name)
            lines.extend(
                [
                    "",
                    f"### Assigned Mutation Focus Angle: `{focus_name}`",
                    f"- {focus_desc}",
                ]
            )

        active_siblings = [
            sib
            for sib in self._in_flight_candidates(s)
            if sib["parent"] == parent_id and sib["id"] != cand["id"]
        ]
        if active_siblings:
            sib_desc = ", ".join(f"`{sib['id']}` (`{sib['focus']}`)" for sib in active_siblings)
            lines.append(
                f"- **Active Parallel Siblings on Same Anchor**: {sib_desc} — keep your mutation orthogonal."
            )

        # What was tried from the same starting code: on this anchor, and in the round the anchor itself won.
        base_anchors = {parent_id, parent_cand.get("parent") if parent_cand is not None else None}
        same_anchor_failures = [
            entry for entry in s["recent_failures_on_anchor"] if entry["anchor"] in base_anchors
        ][-_MAX_BRIEF_FAILURES:]
        if same_anchor_failures:
            lines.extend(
                [
                    "",
                    "### Recent Rejected / Failed Mutations on This Anchor (Do NOT Repeat)",
                ]
            )
            for entry in same_anchor_failures:
                detail_parts = [f"outcome={entry['outcome']}", f"focus={entry['focus']}"]
                if entry["score"] is not None:
                    detail_parts.append(f"{score_key}={_format_score(entry['score'])}")
                if entry["summary"]:
                    detail_parts.append(f"change={entry['summary']}")
                if entry["error"]:
                    detail_parts.append(f"error={entry['error'][:160]}")
                lines.append(f"- `{entry['cand']}` ({'; '.join(detail_parts)})")

        lines.extend(
            [
                "",
                "### Delivery Checklist",
                (
                    f"1. Edit the codebase inside your assigned worktree (`{artifact}` entry point)"
                    " without touching protected evaluator files."
                    if use_wt
                    else f"1. Write the complete runnable candidate program to `{artifact}`"
                    " inside your current task directory."
                ),
                "2. Do NOT run or modify protected black-box evaluator files to self-report scores; "
                "Grove launches objective evaluation automatically after sign-off.",
                "3. Call `grove_done` with `status=\"ok\"` and a one-line `summary` (at most 40 characters) "
                "that says what you changed and what it is meant to improve.",
            ]
        )
        return "\n".join(lines)

    def _build_debug_brief(
        self,
        ctx: ContextProtocol,
        cand: Mapping[str, Any],
        *,
        error_msg: str,
    ) -> str:
        inp = ctx.inputs
        use_wt = bool(inp.get("use_worktree"))
        artifact = str(inp["artifact"])
        max_debug = int(inp["max_debug_attempts"])

        lines: list[str] = [
            f"## Targeted Debug Repair — Candidate `{cand['id']}` (Debug Retry {cand['debug_attempts']}/{max_debug})",
            f"- **Optimization Goal**: {inp['goal']}",
            f"- **Target Artifact**: `{artifact}`",
            f"- **Intended Mutation Focus**: `{cand['focus']}`",
        ]
        if cand.get("user_note"):
            lines.append(f"- **User Note Context**: {cand['user_note']}")

        if use_wt:
            if cand.get("last_code_task"):
                lines.append(
                    f"- **Previous Snapshot**: Your worktree is checked out directly from broken attempt "
                    f"`{cand['last_code_task']}`."
                )
            else:
                lines.append(
                    "- **Previous Snapshot**: Prior attempt exited before committing code; "
                    "worktree is checked out from the anchor baseline."
                )
        else:
            if cand.get("file"):
                lines.append(f"- **Previous Failing Artifact Path**: `{cand['file']}`")
            else:
                parent_id = cand.get("parent")
                parent_cand = ctx.state["candidates"].get(parent_id) if parent_id else None
                if parent_cand and parent_cand.get("file"):
                    lines.append(f"- **Anchor Parent Artifact Path**: `{parent_cand['file']}`")
                elif inp.get("initial_program"):
                    lines.append(
                        f"- **Starting Reference Program**: "
                        f"`{Path(ctx.paths.project_dir) / str(inp['initial_program'])}`"
                    )

        lines.extend(
            [
                "",
                "### Failure Diagnostic to Fix",
                f"```text\n{error_msg}\n```",
                "",
                "### Repair Instructions",
                "1. Inspect the failing candidate code and fix the exact defect above "
                "while preserving the intended mutation direction.",
                (
                    "2. Save your repaired edits inside the assigned Git worktree."
                    if use_wt
                    else f"2. Write the complete repaired file to `{artifact}` inside your current task directory."
                ),
                "3. Call `grove_done` with `status=\"ok\"` and a one-line `summary` of the root cause and the fix.",
            ]
        )
        return "\n".join(lines)

    def _make_implement_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        cand["stage"] = "implement"
        deliverables = () if ctx.inputs.get("use_worktree") else (str(ctx.inputs["artifact"]),)
        return Task(
            kind="agent",
            name="implement",
            role="mutator",
            tag=str(cand["tag"]),
            brief=self._build_implement_brief(ctx, cand),
            deliverables=deliverables,
            workdir=self._workdir_spec(ctx, cand, from_last_attempt=False),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def _make_debug_task(
        self,
        ctx: ContextProtocol,
        cand: dict[str, Any],
        *,
        error_msg: str,
    ) -> Task:
        cand["stage"] = "debug"
        deliverables = () if ctx.inputs.get("use_worktree") else (str(ctx.inputs["artifact"]),)
        return Task(
            kind="agent",
            name="debug",
            role="mutator",
            tag=str(cand["tag"]),
            brief=self._build_debug_brief(ctx, cand, error_msg=error_msg),
            deliverables=deliverables,
            workdir=self._workdir_spec(ctx, cand, from_last_attempt=True),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def _make_evaluate_task(self, ctx: ContextProtocol, cand: dict[str, Any]) -> Task:
        cand["stage"] = "evaluate"
        cwd = f"task:{cand['last_code_task']}" if ctx.inputs.get("use_worktree") else None
        raw_res = ctx.inputs.get("eval_resources")
        resources = dict(raw_res) if isinstance(raw_res, Mapping) and len(raw_res) > 0 else None
        return Task(
            kind="script",
            name="evaluate",
            cwd=cwd,
            timeout=ctx.inputs["eval_timeout"],
            resources=resources,
            argv=_build_eval_argv(ctx.inputs["evaluator"], str(cand["file"])),
            meta={"cand": cand["id"], "attempt": cand["attempt"]},
        )

    def _build_finish_summary(self, ctx: ContextProtocol) -> str:
        s = ctx.state
        score_key = str(ctx.inputs["score_key"])
        completed = int(s["completed"])
        improvements = int(s["improvements"])
        rounds = len(s["rounds"])
        if s["best_cand_id"] is not None and s["best_score"] is not None:
            return (
                f"Greedy hill-climbing finished {rounds} rounds ({completed} candidates, "
                f"{improvements} accepted improvements): "
                f"best {s['best_cand_id']} with {score_key}={_format_score(s['best_score'])}."
            )
        return (
            f"Greedy hill-climbing finished {rounds} rounds ({completed} candidates) "
            "without a valid scored candidate."
        )

    # ------------------------------------------------------------------
    # What a candidate is called on the panels
    # ------------------------------------------------------------------

    def _focus_label(self, cand: Mapping[str, Any]) -> str:
        if cand["tag"] == "user":
            note = str(cand.get("user_note") or "").strip()
            return _clip(f"人工指定：{note}", _NAME_CAP) if note else "人工指定"
        return _FOCUS_LABELS.get(str(cand["focus"]), str(cand["focus"]))

    def _stage_text(self, ctx: ContextProtocol, cand: Mapping[str, Any]) -> str:
        stage = str(cand.get("stage") or "")
        if stage == "debug":
            return f"调试中（第 {int(cand['debug_attempts'])}/{int(ctx.inputs['max_debug_attempts'])} 次）"
        if stage == "evaluate":
            return "评测中"
        if stage == "wait_round":
            return f"已评分 {_format_score(cand['score'])}，等本轮其他候选评完"
        return "实现中"

    def _node_summary(self, ctx: ContextProtocol, cand: Mapping[str, Any]) -> str:
        """What came of the candidate in the agent's own words; its stage while there is nothing yet."""
        if cand["status"] == "failed":
            return _clip(cand.get("last_error") or "失败", _SUMMARY_CAP)
        if cand.get("last_summary"):
            return _clip(cand["last_summary"], _SUMMARY_CAP)
        return self._stage_text(ctx, cand)

    def _node_badges(self, cand: Mapping[str, Any]) -> list[str]:
        badges: list[str] = []
        if cand.get("round") is not None:
            badges.append(f"第{int(cand['round'])}轮")
        score = cand.get("score")
        if score is not None:
            badges.append(_format_score(float(score)))
            anchor_score = cand.get("anchor_score")
            if anchor_score is not None:
                badges.append(_format_delta(float(score) - float(anchor_score)))
        if cand["status"] in ("done", "failed"):
            badges.append(_OUTCOME_LABELS.get(str(cand.get("outcome")), str(cand.get("outcome"))))
        elif cand["status"] == "scored":
            badges.append("等本轮评完")
        if cand["tag"] == "user":
            badges.append("user")
        return badges

    # ------------------------------------------------------------------
    # Four Canonical Web Panels (docs/web/panel-contract.md §2–§7)
    # ------------------------------------------------------------------

    def _build_panels(self, ctx: ContextProtocol) -> list[dict[str, Any]]:
        return [
            self._panel_stats(ctx),
            self._panel_progress(ctx),
            self._panel_lineage(ctx),
            self._panel_table(ctx),
        ]

    def _panel_stats(self, ctx: ContextProtocol) -> dict[str, Any]:
        s = ctx.state
        score_key = str(ctx.inputs["score_key"])
        direction = str(ctx.inputs["direction"])
        max_total = int(ctx.inputs["max_total_tasks"])
        size = max(1, int(ctx.inputs["max_concurrent_tasks"]))
        completed = int(s["completed"])
        improvements = int(s["improvements"])
        in_flight = len(self._in_flight_candidates(s))
        failed_cnt = sum(1 for cid in s["cand_order"] if s["candidates"][cid]["outcome"] == "failed")
        round_no = int(s["round_no"])
        round_open = self._round_open(s)

        if s["best_score"] is None:
            best_val: float | str = "—"
        else:
            rounded_best = round(float(s["best_score"]), 6)
            best_val = str(rounded_best).replace("-", "\u2212") if rounded_best < 0 else rounded_best
        best_cmp = (
            f"根 {s['best_cand_id']} · 方向 {direction}"
            if s["best_cand_id"] is not None
            else f"等待首个有效评分 · 方向 {direction}"
        )
        acc_rate = f"{(100.0 * improvements / completed):.1f}%" if completed > 0 else "—"

        return {
            "id": "greedy-stats",
            "type": "stats",
            "title": "贪心爬山核心指标",
            "overline": "greedy · 概览",
            "span": 2,
            "data": {
                "items": [
                    {
                        "id": "best_score",
                        "value": best_val,
                        "caption": f"当前最优 ({score_key})",
                        "compare": best_cmp,
                        "pin": True,
                    },
                    {
                        "id": "candidate_progress",
                        "value": f"{completed}/{max_total}",
                        "caption": "候选进度",
                        "compare": (
                            f"第 {round_no} 轮进行中 · 每轮 {size} 个 · 在途 {in_flight}"
                            if round_open
                            else f"已完成 {round_no} 轮 · 每轮 {size} 个"
                        ),
                        "pin": True,
                    },
                    {
                        "id": "improvements",
                        "value": improvements,
                        "caption": "单调提升次数",
                        "compare": f"失败候选 {failed_cnt}",
                        "pin": False,
                    },
                    {
                        "id": "acceptance_rate",
                        "value": acc_rate,
                        "caption": "严格接受率",
                        "compare": f"接受 {improvements} / 完成 {completed}",
                        "pin": False,
                    },
                ]
            },
        }

    def _panel_progress(self, ctx: ContextProtocol) -> dict[str, Any]:
        s = ctx.state
        score_key = str(ctx.inputs["score_key"])
        direction = str(ctx.inputs["direction"])
        history: list[dict[str, Any]] = list(s["eval_history"])

        sampled = False
        if len(history) > _PANEL_SAMPLE_CAP:
            history, sampled = _sampled_history(history)

        attempts: list[list[float | int | None]] = [[int(item["idx"]), item["score"]] for item in history]

        best_points: list[list[float | int]] = []
        running_best: float | None = None
        for item in s["eval_history"]:
            sc = item["score"]
            if sc is not None and _is_strict_improvement(float(sc), running_best, direction):
                running_best = float(sc)
                best_points.append([int(item["idx"]), running_best])
        if best_points and s["eval_history"]:
            last_idx = int(s["eval_history"][-1]["idx"])
            if best_points[-1][0] < last_idx and running_best is not None:
                best_points.append([last_idx, running_best])

        if len(best_points) > _PANEL_SAMPLE_CAP:
            sampled = True
            b_stride = max(1, math.ceil(len(best_points) / _PANEL_SAMPLE_CAP))
            trimmed = best_points[::b_stride]
            if trimmed[-1] != best_points[-1]:
                trimmed.append(best_points[-1])
            best_points = trimmed

        x_axis: dict[str, Any] = {"label": "评测次数", "kind": "index"}
        if not best_points and attempts:
            x_axis["range"] = [0, max(2, int(attempts[-1][0]) + 1)]

        data: dict[str, Any] = {
            "x": x_axis,
            "y": {"label": score_key, "direction": direction},
            "series": [
                {
                    "id": "best",
                    "name": "当前最优阶梯",
                    "role": "primary",
                    "draw": "step",
                    "points": best_points,
                }
            ],
            "attempts": attempts,
        }
        if s["first_score"] is not None:
            data["refs"] = [{"value": float(s["first_score"]), "label": "首轮基线", "role": "dim"}]

        user_marks = [
            {
                "x": int(item["idx"]),
                "y": float(item["score"]),
                "label": f"{item['cand']}",
                "role": "good" if item.get("improved") else "amber",
            }
            for item in history
            if item.get("tag") == "user" and item.get("score") is not None
        ]
        if user_marks:
            data["marks"] = user_marks[-6:]

        caption = "阶梯主线为严格单调接受的全局最优；空心圆为单次尝试得分，底部 × 为失败尝试。"
        if sampled:
            caption += "（已抽样）"
            data["sampled"] = True  # the page says it in the legend

        return {
            "id": "greedy-progress",
            "type": "progress",
            "title": "单调最优推进曲线",
            "overline": "greedy · 进程",
            "span": 2,
            "height": 320,
            "caption": caption,
            "data": data,
        }

    def _panel_lineage(self, ctx: ContextProtocol) -> dict[str, Any]:
        s = ctx.state
        direction = str(ctx.inputs["direction"])
        cands_map: dict[str, dict[str, Any]] = s["candidates"]
        cand_ids: list[str] = list(s["cand_order"])
        best_id: str | None = s["best_cand_id"]

        sampled = len(cand_ids) > _NODE_SAMPLE_CAP
        if sampled:
            cand_ids = _kept_under_cap(cands_map, cand_ids, best_id)

        kept_lookup = set(cand_ids)
        valid_scores = [float(cands_map[cid]["score"]) for cid in cand_ids if cands_map[cid]["score"] is not None]
        lo_s = min(valid_scores) if valid_scores else 0.0
        hi_s = max(valid_scores) if valid_scores else 1.0
        span_s = hi_s - lo_s

        nodes: list[dict[str, Any]] = []
        for cid in cand_ids:
            c = cands_map[cid]
            anc = c["parent"]
            visited_anc: set[str] = {cid}
            while anc is not None and anc not in kept_lookup and anc in cands_map and anc not in visited_anc:
                visited_anc.add(anc)
                anc = cands_map[anc]["parent"]
            # The nearest ancestor that is drawn. A candidate that started before any candidate was scored, or
            # whose ancestors were all left out by sampling, hangs off the start node: the tree keeps one root.
            parent_ref = anc if (anc is not None and anc in kept_lookup) else _START_ID

            st = str(c["status"])
            node_state = st if st in ("pending", "running", "done", "failed") else "running"
            outcome = str(c.get("outcome") or "")

            sc = c["score"]
            quality: float | None
            if sc is None:
                quality = None
            elif cid == best_id:
                quality = 1.0
            elif span_s > 0.0:
                norm = ((float(sc) - lo_s) / span_s) if direction == "max" else ((hi_s - float(sc)) / span_s)
                quality = round(min(0.98, max(0.0, norm)), 4)
            else:
                quality = 0.5

            nodes.append(
                {
                    "id": cid,
                    "label": cid,
                    "name": self._focus_label(c),
                    "summary": self._node_summary(ctx, c),
                    "gen": int(c.get("col", c["gen"])) + 1,  # column 0 is the start
                    "lane": "greedy",
                    "parent": parent_ref,
                    "order": int(c["order"]),
                    "quality": quality,
                    "state": node_state,
                    # What the method made of it: the anchor it moved to, or one it left as a side leaf
                    "outcome": outcome if outcome in ("accepted", "rejected") else None,
                    "badges": self._node_badges(c),
                    "insp": [],
                    "ref": {"meta": {"cand": cid}},
                }
            )

        # The root is the code the first round set out from. No task was dispatched for it and it was never
        # scored, so there is nothing to inspect; the table's parent column names it the same way.
        start_label = _start_label(ctx.inputs)
        nodes.insert(
            0,
            {
                "id": _START_ID,
                "label": start_label,
                "name": "起点：还没改过的初始代码",
                "summary": f"{sum(1 for n in nodes if n['parent'] == _START_ID)} 个候选从这里出发 · 未评分",
                "gen": 0,
                "lane": "greedy",
                "parent": None,
                "order": 0,
                "quality": None,
                "state": "done",
                "badges": [],
                "insp": [],
                "clickable": False,
            },
        )

        caption = (
            "最左边是起点（第一轮出发时的代码）；每一列是一轮：从当时的最优同时派生几个不同角度的变异，"
            "全部评完后最优者成为下一轮的锚点（★），其余留作侧叶。"
        )
        if sampled:
            caption += "（已抽样）"

        # A column is a round; the first is the code the first round set out from
        lineage_data: dict[str, Any] = {
            "lanes": [{"id": "greedy", "label": "贪心爬山主干", "role": "primary"}],
            "best": best_id if (best_id and best_id in kept_lookup) else None,
            "nodes": nodes,
            "col_label": ["起点"]
            + [f"第 {g} 轮" for g in range(1, max((int(n["gen"]) for n in nodes), default=0) + 1)],
        }
        if sampled:
            lineage_data["sampled"] = True  # the page says it in the legend
        return {
            "id": "greedy-lineage",
            "type": "lineage",
            "title": "贪心爬山谱系树",
            "overline": "greedy · 谱系",
            "span": 2,
            "height": 420,
            "caption": caption,
            "data": lineage_data,
        }

    def _panel_table(self, ctx: ContextProtocol) -> dict[str, Any]:
        s = ctx.state
        score_key = str(ctx.inputs["score_key"])
        direction = str(ctx.inputs["direction"])
        cands_map: dict[str, dict[str, Any]] = s["candidates"]
        all_cands = [cands_map[cid] for cid in s["cand_order"]]

        scored = [c for c in all_cands if c["score"] is not None]
        running = [c for c in all_cands if c["score"] is None and c["status"] == "running"]
        unscored_failed = [c for c in all_cands if c["score"] is None and c["status"] != "running"]
        scored.sort(
            key=lambda c: (
                float(c["score"]) if direction == "min" else -float(c["score"]),
                0 if c["id"] == s["best_cand_id"] else 1,
                c["id"],
            )
        )
        ordered = [*scored, *running, *unscored_failed]

        sampled = False
        if len(ordered) > _NODE_SAMPLE_CAP:
            sampled = True
            ordered = ordered[:_NODE_SAMPLE_CAP]

        rows: list[list[str | int | float | None]] = []
        parent_of_start = _start_label(ctx.inputs)
        for c in ordered:
            parent_label = str(c["parent"]) if c["parent"] is not None else parent_of_start
            sc = c["score"]
            anc_sc = c["anchor_score"]
            delta_cell: str | None = (
                _format_delta(float(sc) - float(anc_sc)) if (sc is not None and anc_sc is not None) else None
            )
            if c["status"] in ("done", "failed"):
                outcome_cell = _OUTCOME_LABELS.get(str(c["outcome"]), str(c["outcome"]))
                note_cell = c.get("last_summary") or c.get("last_error") or ""
            else:
                outcome_cell = self._stage_text(ctx, c)
                note_cell = c.get("last_summary") or ""
            rows.append(
                [
                    int(c["round"]) if c.get("round") is not None else "人工",
                    str(c["id"]),
                    self._focus_label(c),
                    parent_label,
                    float(sc) if sc is not None else None,
                    delta_cell,
                    int(c["attempt"]),
                    outcome_cell,
                    _clip(note_cell, 60) if note_cell else "—",
                ]
            )

        caption = "按目标指标优劣排序；相对锚点 Δ 为当前候选得分减去其变异所锚定父代的得分。"
        if sampled:
            caption += "（已抽样）"

        table_data: dict[str, Any] = {
            "columns": [
                "轮次",
                "候选",
                "目的",
                "锚点父代",
                score_key,
                "相对锚点 Δ",
                "尝试",
                "结果",
                "摘要",
            ],
            "rows": rows,
            "highlight": 4,
            "direction_col": 4,
            "direction": direction,
        }
        if direction == "max":
            table_data["delta"] = 5

        return {
            "id": "greedy-table",
            "type": "table",
            "title": "贪心变异候选明细",
            "overline": "greedy · 候选表",
            "span": 2,
            "caption": caption,
            "data": table_data,
        }


__all__ = ["MUTATION_FOCI", "Greedy"]
