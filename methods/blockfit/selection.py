"""BlockFit selection: parent choice, cross-lineage references, direction validation, fallbacks, merges."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from typing import Any

from .scoring import is_num

BAD_OUTCOMES = {"failed", "violation", "rejected", "duplicate", "train_failed", "latency_failed", "abandoned"}

CHANGE_CATEGORIES = (
    "representation",  # block-internal re-representation: fixed DFT/IDFT, delay-tap crop, axial re-layout
    "token_mixer",  # attention variant, conv mixer, axial/local mixing, linear attention
    "channel_mixer",  # FFN / GLU / width / alignment
    "normalization",  # LN -> BN / DyT / RMS, placement
    "complex",  # real/imag weight sharing, complex-valued ops
    "conditioning",  # FiLM / SNR or Doppler conditioning
    "residual",  # residual / skip structure, LMMSE-style skip, reparameterization
    "merge",  # combination of two proven changes
)

FALLBACK_DIRECTIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "F1",
        "title": "Delay-domain tokens",
        "category": "representation",
        "derivation_ids": [],
        "hypothesis": "Multipath channels are a sum of few delayed paths, so along the subcarrier axis the channel "
        "is sparse in the delay domain. Inside the block, apply a fixed IDFT matmul along the token axis, keep the "
        "first K taps, mix on K tokens, then apply the DFT back. Attention cost drops with K and the sparsity prior "
        "suppresses noise.",
        "targets": {"bottleneck": "attention softmax / QK matmul", "error": "low-SNR conditions"},
        "predicted_effect": {"latency": "-30%", "acc": "+, mostly at low SNR and small delay spread"},
        "radical": False,
    },
    {
        "id": "F2",
        "title": "Local frequency mixer",
        "category": "token_mixer",
        "derivation_ids": [],
        "hypothesis": "Channel coefficients are strongly correlated within the coherence bandwidth, so most useful "
        "mixing is local along subcarriers. Replace global softmax attention by a depthwise convolution along the "
        "token axis with a kernel close to the coherence bandwidth (in subcarriers).",
        "targets": {"bottleneck": "softmax and transposes (memory bound)", "error": "noise fitting"},
        "predicted_effect": {"latency": "-40%", "acc": "about equal, better at low SNR"},
        "radical": False,
    },
    {
        "id": "F3",
        "title": "Hardware-friendly normalization",
        "category": "normalization",
        "derivation_ids": [],
        "hypothesis": "LayerNorm needs a reduction per token and is memory bound on most accelerators. Received "
        "signal power is roughly stationary per sample after AGC, so a BatchNorm (foldable at inference) or DyT keeps "
        "the scale under control without per-token reductions.",
        "targets": {"bottleneck": "LayerNorm reductions", "error": ""},
        "predicted_effect": {"latency": "-10%", "acc": "about equal"},
        "radical": False,
    },
    {
        "id": "F4",
        "title": "Complex-aware weights",
        "category": "complex",
        "derivation_ids": [],
        "hypothesis": "The signal model y = Hx + n is complex linear and invariant to a common phase rotation. "
        "Share weights between real and imaginary parts (complex linear layers) to halve parameters and respect the "
        "phase structure.",
        "targets": {"bottleneck": "QKV / FFN matmuls", "error": "generalization across phases"},
        "predicted_effect": {"latency": "-20%", "acc": "+ small"},
        "radical": False,
    },
    {
        "id": "F5",
        "title": "SNR conditioning",
        "category": "conditioning",
        "derivation_ids": [],
        "hypothesis": "The optimal linear estimator (LMMSE) changes with SNR: it shrinks more at low SNR. "
        "Estimate the noise level inside the block from the tokens and modulate features with FiLM.",
        "targets": {"bottleneck": "", "error": "low-SNR and high-SNR extremes"},
        "predicted_effect": {"latency": "+2%", "acc": "+ at the SNR extremes"},
        "radical": False,
    },
    {
        "id": "F6",
        "title": "Axial / factorized mixing",
        "category": "token_mixer",
        "derivation_ids": [],
        "hypothesis": "Antenna-frequency (or time-frequency) channels are approximately separable (Kronecker "
        "covariance). Mix along each axis separately instead of over all token pairs.",
        "targets": {"bottleneck": "attention over long token sequences", "error": ""},
        "predicted_effect": {"latency": "-30%", "acc": "about equal"},
        "radical": True,
    },
)


def validate_directions(
    raw: Any, n_needed: int, confirmed_ids: Sequence[str] = (), existing: Sequence[Mapping[str, Any]] = ()
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lightweight normalization of planner/campaign directions (no rigid enum or derivation-ID nitpicking)."""
    del confirmed_ids
    problems: list[str] = []
    items = raw.get("directions") if isinstance(raw, Mapping) else raw
    if not isinstance(items, list) or not items:
        return [], ["directions.json must contain a non-empty list `directions`"]
    seen_titles = {str(d.get("title") or "").strip().lower() for d in existing if d.get("title")}
    out: list[dict[str, Any]] = []
    for i, d in enumerate(items):
        if not isinstance(d, Mapping):
            continue
        title = str(d.get("title") or d.get("name") or "").strip()
        hyp = str(d.get("hypothesis") or d.get("description") or title).strip()
        if not title and not hyp:
            continue
        title = (title or hyp[:60])[:80]
        if title.lower() in seen_titles and len(items) > n_needed:
            continue
        seen_titles.add(title.lower())
        cat = str(d.get("category") or "token_mixer").strip() or "token_mixer"
        dids = [str(x) for x in (d.get("derivation_ids") or ()) if str(x).strip()]
        out.append(
            {
                "id": str(d.get("id") or f"D{i + 1}"),
                "title": title,
                "category": cat,
                "derivation_ids": dids,
                "hypothesis": hyp[:1500],
                "targets": dict(d.get("targets") or {}) if isinstance(d.get("targets"), Mapping) else {},
                "predicted_effect": dict(d.get("predicted_effect") or {})
                if isinstance(d.get("predicted_effect"), Mapping)
                else {},
                "radical": bool(d.get("radical", False)),
            }
        )
    if not out:
        problems.append("no usable direction entries found in directions.json")
    return out[:n_needed] if len(out) >= n_needed else out, problems


def fallback_directions(n: int, used_titles: Sequence[str] = (), radical_first: bool = False) -> list[dict[str, Any]]:
    pool = [dict(d) for d in FALLBACK_DIRECTIONS if d["title"] not in set(used_titles)]
    if not pool:
        pool = [dict(d) for d in FALLBACK_DIRECTIONS]
    if radical_first:
        pool.sort(key=lambda d: not d.get("radical"))
    out = []
    for i in range(n):
        d = dict(pool[i % len(pool)])
        if i >= len(pool):
            d["title"] = f"{d['title']} (variant {i // len(pool) + 1})"
        out.append(d)
    return out


def temperature(n_evaluated: int) -> float:
    return max(0.3, 1.5 / (1.0 + n_evaluated / 10.0))


def choose_parent(
    options: Sequence[tuple[str, float]],
    n_evaluated: int,
    rng: random.Random,
) -> str:
    """Softmax over -d with annealing temperature. ``options`` are (id, d_adjusted)."""
    if not options:
        return "base"
    t = temperature(n_evaluated)
    best = min(d for _, d in options)
    weights = [math.exp(-(d - best) / t) for _, d in options]
    total = sum(weights)
    r = rng.random() * total
    acc = 0.0
    for (oid, _), w in zip(options, weights, strict=True):
        acc += w
        if r <= acc:
            return oid
    return options[-1][0]


def find_merge_pair(cands: Mapping[str, Mapping[str, Any]], merged: Sequence[Sequence[str]]) -> tuple[str, str] | None:
    done = {tuple(sorted(p)) for p in merged}
    good = [
        c
        for c in cands.values()
        if is_num(c.get("gain2"))
        and float(c["gain2"]) > 0
        and c.get("step") == "forward"
        and c.get("category") != "merge"
        and c.get("outcome") not in BAD_OUTCOMES
    ]
    best: tuple[float, tuple[str, str]] | None = None
    for i, a in enumerate(good):
        for b in good[i + 1 :]:
            if a.get("lineage") == b.get("lineage") or a.get("category") == b.get("category"):
                continue
            key = tuple(sorted((str(a["id"]), str(b["id"]))))
            if key in done:
                continue
            score = float(a["gain2"]) + float(b["gain2"])
            pair = (
                (str(a["id"]), str(b["id"])) if float(a["gain2"]) >= float(b["gain2"]) else (str(b["id"]), str(a["id"]))
            )
            if best is None or score > best[0]:
                best = (score, pair)
    return best[1] if best else None
