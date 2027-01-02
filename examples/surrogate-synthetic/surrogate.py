"""Starting surrogate: the training mean of each (algorithm, alpha). It ignores the case entirely."""

from __future__ import annotations

import csv
from collections import defaultdict
from pathlib import Path

_DATA = Path(__file__).resolve().parent / "data" / "labels.csv"


def _means() -> dict:
    sums: dict = defaultdict(lambda: [0.0, 0.0, 0])
    with open(_DATA, newline="", encoding="utf-8") as handle:
        for r in csv.DictReader(handle):
            acc = sums[(r["algorithm"], float(r["alpha"]))]
            acc[0] += float(r["tput"])
            acc[1] += float(r["jain"])
            acc[2] += 1
    return {k: (t / n, j / n) for k, (t, j, n) in sums.items()}


def predict(rows: list[dict]) -> list[dict]:
    means = _means()
    out = []
    for r in rows:
        tput, jain = means.get((r["algorithm"], float(r["alpha"])), (0.0, 0.0))
        out.append({"tput": tput, "jain": jain})
    return out
