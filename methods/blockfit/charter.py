"""The BlockFit objective charter and the generated 'current situation' block.

The charter is injected verbatim (with real numbers) at the top of EVERY work order, so that every role,
including weak models, optimizes the same objective without relying on memory of earlier conversations.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .scoring import TIER_TEXT, is_num

CHARTER_TEMPLATE = """=== BLOCKFIT OBJECTIVE CHARTER (identical in every work order; do not reinterpret it) ===
1. Goal. We are creating ONE novel, purpose-built block (`{block}`) for a wireless/communication model. The final
   block must be (a) deeply grounded in the specific business context and communication principles excavated from THIS
   codebase, (b) genuinely novel for this business logic (novelty >= {min_novelty}/5; never a generic off-the-shelf
   CV/NLP/LLM tweak), (c) fast on the target chip/hardware, and (d) more accurate than the baseline block.
2. Codebase-excavated business logic first (NO canned priors). Wireless tasks span vastly different problems, system
   stages, and signal representations. Never assume textbook templates unless the repository's code actually implements
   them. Excavate the real business background and underlying communication principles directly from the repository's
   data generation/loading, signal preprocessing, feature construction, stem/head, loss, evaluation code, and live
   tensors. Every structural design must follow an explicit chain:
   "codebase data/preprocessing clue & communication principle -> property verified numerically on live tensors ->
   novel block mechanism tailored to this business problem & target chip".
3. Accuracy. Metric `{metric}` ({dir_text}). The final answer must beat the baseline by at least {need_text}
   on the full original dataset. A less accurate block can be a stepping stone, never the final answer.
4. Latency is a guiding target, not a blind FLOPs count. Only the latency of THIS block is measured (exported alone in
   static FP32; everything outside it is fixed). Target: block latency <= {lt} (baseline {lb}).
   Attack the real on-chip operator bottleneck reported by profiling (compute, memory-bandwidth, or layout/DMA bound).
5. Fixed outside the block. Do not change the number of layers, the data pipeline, the loss, the evaluation or the
   training recipe. The block's constructor signature and input/output tensor shapes stay identical. Inside the block
   you have full creative freedom to invent internal representations, static subspace/basis projections, structured
   axis/channel couplings, regime-adaptive modulations, and chip-aligned operators, restoring the exact output shape.
6. Final deliverable: an accuracy-latency Pareto front of business-grounded novel blocks. Acceptance requires a novel,
   business-aligned block (`business_fit = true`, `novelty >= {min_novelty}`) that, trained on the full original data
   with 2 seeds, beats the baseline by the required margin and meets the block latency target. The run never stops
   before that.
7. You work unattended in a long autonomous run. Never ask questions and never wait for confirmation. When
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
    min_novelty: int = 3,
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
        min_novelty=int(min_novelty),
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
