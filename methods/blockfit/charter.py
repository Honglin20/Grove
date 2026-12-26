"""The BlockFit objective charter and the generated 'current situation' block.

The charter is injected verbatim (with real numbers) at the top of EVERY work order, so that every role,
including weak models, optimizes the same objective without relying on memory of earlier conversations.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .scoring import TIER_TEXT, is_num

CHARTER_TEMPLATE = """=== BLOCKFIT OBJECTIVE CHARTER (identical in every work order; do not reinterpret it) ===
1. Goal. We are designing ONE new block (`{block}`) for a wireless-communication model. The final block must be
   (a) grounded in the physics / first principles of the task, (b) fast on the target hardware, and
   (c) more accurate than the baseline block.
2. Physics first. Every change must come with a derivation chain:
   "equation or physical fact -> property you can verify in the data -> structural choice in the block".
   If you cannot write that chain, do not make the change. Generic tricks with no physical reason are not the goal.
3. Accuracy. Metric `{metric}` ({dir_text}). The final answer must beat the baseline by at least {need_text}
   on the full original dataset. A less accurate block can be a stepping stone, never the final answer.
4. Latency is a guiding target, not a gate. Only the latency of THIS block is measured (the block is exported
   alone; everything outside it is fixed). Target: block latency <= {lt} (baseline {lb}).
   A block that misses the target is kept and improved, but every step must move closer to the target:
   lower latency without losing accuracy, or higher accuracy without adding latency.
5. Hardware first. Read the profiling breakdown and attack the real bottleneck (the op that takes the time, and
   whether it is compute-bound or memory-bound). Do not just cut FLOPs.
6. Fixed outside the block. Do not change the number of layers, the data pipeline, the loss, the evaluation or the
   training recipe. The block's input and output tensor shapes stay exactly the same. Inside the block you may change
   anything: token layout or token count (restore the shape at the output), internal width, fixed transforms
   (DFT/IDFT as a constant matmul), real/imag handling, conditioning, normalization, mixing operators.
7. Final deliverable: an accuracy-latency Pareto front. Acceptance: a block that, trained on the full original data
   with 2 seeds, beats the baseline by the required margin and meets the block latency target. The run never stops
   before that.
8. You work unattended in a long autonomous run. Never ask questions and never wait for confirmation. When
   information is missing, make the most reasonable decision under this charter, write your assumptions into your
   deliverables, and call grove_done.
=== END OF CHARTER ==="""


def _fmt(x: Any, unit: str = "", digits: int = 4) -> str:
    if not is_num(x):
        return "not measured yet"
    return f"{float(x):.{digits}g}{unit}"


def charter_text(
    block: str,
    metric: str,
    direction: str,
    need: float | None,
    acc_gain_mode: str,
    acc_gain: float,
    l_target: float | None,
    l_base: float | None,
) -> str:
    dir_text = "lower is better" if direction == "min" else "higher is better"
    if acc_gain_mode == "rel":
        need_text = f"{acc_gain * 100:g}% of the baseline value"
        if is_num(need):
            need_text += f" (= {float(need):.4g} in metric units)"
    else:
        need_text = f"{float(acc_gain):.4g} (metric units)"
    return CHARTER_TEMPLATE.format(
        block=block,
        metric=metric,
        dir_text=dir_text,
        need_text=need_text,
        lt=_fmt(l_target, " ms"),
        lb=_fmt(l_base, " ms"),
    )


def ops_text(ops: Sequence[Mapping[str, Any]], top: int = 6) -> str:
    rows = []
    for op in list(ops or ())[:top]:
        share = op.get("share")
        bound = op.get("bound") or ""
        name = op.get("op") or op.get("name") or op.get("op_type") or "?"
        part = f"{name} {float(share) * 100:.0f}%" if is_num(share) else str(name)
        if bound:
            part += f" ({bound})"
        rows.append(part)
    return ", ".join(rows) if rows else "no op breakdown available"


def bottleneck_diff(child_ops: Sequence[Mapping[str, Any]], parent_ops: Sequence[Mapping[str, Any]]) -> str:
    def share_map(ops: Sequence[Mapping[str, Any]]) -> dict[str, float]:
        out: dict[str, float] = {}
        for op in ops or ():
            name = str(op.get("op") or op.get("name") or op.get("op_type") or "?")
            if is_num(op.get("share")):
                out[name] = out.get(name, 0.0) + float(op["share"])
        return out

    c, p = share_map(child_ops), share_map(parent_ops)
    if not c or not p:
        return ""
    keys = sorted(set(c) | set(p), key=lambda k: -max(c.get(k, 0.0), p.get(k, 0.0)))[:6]
    return ", ".join(f"{k} {p.get(k, 0.0) * 100:.0f}%->{c.get(k, 0.0) * 100:.0f}%" for k in keys)


def situation_text(lines: Sequence[str]) -> str:
    body = "\n".join(f"- {ln}" for ln in lines if ln)
    return f"=== CURRENT SITUATION (computed by code from measured numbers) ===\n{body}\n=== END OF SITUATION ==="


def tier_text(t: str) -> str:
    return TIER_TEXT.get(t, TIER_TEXT["?"])
