"""Protected evaluator. Calls the candidate's surrogate on reserved cases and writes a predictions CSV.

Candidate interface: ``surrogate.predict(rows)`` takes a list of dicts with
case features (snr_db, load, doppler, n_ue), algorithm, alpha and seed, and
returns one dict {"tput": float, "jain": float} per row.
"""

from __future__ import annotations

import argparse
import csv
import math
import os
from pathlib import Path

from surrogate import predict

ROOT = Path(__file__).resolve().parent
TARGETS = ("tput", "jain")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--predictions", default=os.environ.get("SURROGATE_PREDICTIONS", "predictions.csv"))
    args = parser.parse_args()
    with open(ROOT / "holdout" / "cases.csv", newline="", encoding="utf-8") as handle:
        cases = {r["case"]: r for r in csv.DictReader(handle)}
    with open(ROOT / "holdout" / "labels.csv", newline="", encoding="utf-8") as handle:
        labels = list(csv.DictReader(handle))
    rows = [
        {
            "case": r["case"],
            "snr_db": float(cases[r["case"]]["snr_db"]),
            "load": float(cases[r["case"]]["load"]),
            "doppler": float(cases[r["case"]]["doppler"]),
            "n_ue": int(cases[r["case"]]["n_ue"]),
            "algorithm": r["algorithm"],
            "alpha": float(r["alpha"]),
            "seed": int(r["seed"]),
        }
        for r in labels
    ]
    preds = predict(rows)
    if len(preds) != len(rows):
        raise SystemExit(f"predict returned {len(preds)} rows for {len(rows)} inputs")
    with open(args.predictions, "w", newline="", encoding="utf-8") as handle:
        fields = ["split", "case", "algorithm", "alpha", "seed"] + [
            f"{p}_{t}" for t in TARGETS for p in ("true", "pred")
        ]
        writer = csv.DictWriter(handle, fields)
        writer.writeheader()
        for label, pred in zip(labels, preds, strict=True):
            out = {k: label[k] for k in ("split", "case", "algorithm", "alpha", "seed")}
            for t in TARGETS:
                value = float(pred[t])
                if not math.isfinite(value):
                    raise SystemExit(f"non-finite prediction for {t}")
                out[f"true_{t}"], out[f"pred_{t}"] = label[t], value
            writer.writerow(out)


if __name__ == "__main__":
    main()
