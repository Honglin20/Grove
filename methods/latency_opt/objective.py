"""Comparable measurements, decision history and the unconstrained research frontier."""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import Decimal
from itertools import groupby
from typing import Any


def read_metrics(inputs: Mapping[str, Any], output: Mapping[str, Any]) -> dict[str, float]:
    values = {}
    for key, field in (("accuracy", "accuracy_metric"), ("latency", "latency_metric")):
        name = inputs[field]
        value = output.get(name)
        if type(value) not in (float, int) or not math.isfinite(value) or (key == "latency" and value <= 0):
            raise ValueError(f"Invalid {name!r} in output.json: {value!r}")
        values[key] = float(value)
    return values


def meets_quality(state: dict, row: dict, stage: str) -> bool:
    value = row[stage]["accuracy"]
    base = state["candidates"]["M000"][stage]["accuracy"]
    return value <= base if state["direction"] == "min" else value >= base


def frontier(state: dict, incoming: dict) -> list[str]:
    """Formal scores are immutable. Dominated points can never return to the front."""
    rows = [state["candidates"][cid] for cid in state["front"]]
    rows.append(incoming)
    sign = 1 if state["direction"] == "max" else -1
    best = -math.inf
    ids = []
    for _, group in groupby(sorted(rows, key=_latency), key=_latency):
        tied = list(group)
        quality = max(sign * r["formal"]["accuracy"] for r in tied)
        if quality > best:
            ids.extend(r["id"] for r in tied if sign * r["formal"]["accuracy"] == quality)
            best = quality
    return ids


def _latency(row: dict) -> float:
    return row["formal"]["latency"]


def record(state: dict, row: dict, stage: str, reading: dict, reduction: float) -> None:
    """Screen on the first run. Compare the slower of two timings on both sides."""
    row[stage] = reading
    cid = row["id"]
    if stage == "formal":
        state["front"] = frontier(state, row)
        if not meets_quality(state, row, stage):
            row["status"] = "below"
        elif state["best"] and reading["latency"] >= state["best"]["latency"]:
            row["status"] = "measured"
        else:
            row["status"] = "confirm"
            state["queue"].insert(0, cid)
            return
    elif not meets_quality(state, row, stage):
        row["status"] = "below"
    else:
        latency = max(row["formal"]["latency"], reading["latency"])
        row.update(status="verified", latency=latency)
        if cid == "M000":
            # Preserve inclusive decimal targets such as 10 ms minus 80% = 2 ms.
            state["target"] = float(Decimal(str(latency)) * (1 - Decimal(str(reduction)))) if reduction else None
        if not state["best"] or latency < state["best"]["latency"]:
            state["best"] = {"id": cid, "latency": latency}
            if state["target"] is not None and latency <= state["target"]:
                state["closing"] = "target"
    checkpoint(state, row)


def checkpoint(state: dict, row: dict) -> None:
    """Record decisions in completion order, including unchanged champions."""
    state["history"].append({"candidate": row["id"], **state["best"]})
