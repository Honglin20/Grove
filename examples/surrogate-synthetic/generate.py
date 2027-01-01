"""Regenerate the example's cases and labels with the toy simulator (takes about a minute)."""

from __future__ import annotations

import csv
import random
from pathlib import Path

from sim.simulator import ALGORITHMS, simulate

ROOT = Path(__file__).resolve().parent
ACTIONS = {"rr": [1.0], "maxci": [1.0], "pf": [0.5, 1.0, 1.5]}
SEEDS = (0, 1)


def main() -> None:
    rng = random.Random(7)
    cases = [
        {
            "case": f"c{i:03d}",
            "snr_db": round(rng.uniform(-2, 20), 2),
            "load": round(rng.uniform(0.3, 1.0), 2),
            "doppler": round(rng.uniform(3, 120), 1),
            "n_ue": rng.randint(4, 12),
        }
        for i in range(40)
    ]
    split = {c["case"]: ("train" if i < 28 else "valid" if i < 34 else "test") for i, c in enumerate(cases)}
    rows = []
    for case in cases:
        for algo in ALGORITHMS:
            for alpha in ACTIONS[algo]:
                for seed in SEEDS:
                    out = simulate(case, algo, alpha, seed)
                    rows.append(
                        {
                            "split": split[case["case"]],
                            "case": case["case"],
                            "algorithm": algo,
                            "alpha": alpha,
                            "seed": seed,
                            **out,
                        }
                    )
    fields_c = list(cases[0])
    fields_l = ["split", "case", "algorithm", "alpha", "seed", "tput", "jain"]
    for folder, keep in (("data", {"train"}), ("holdout", {"valid", "test"})):
        (ROOT / folder).mkdir(exist_ok=True)
        with open(ROOT / folder / "cases.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fields_c)
            writer.writeheader()
            writer.writerows(c for c in cases if split[c["case"]] in keep)
        with open(ROOT / folder / "labels.csv", "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fields_l, extrasaction="ignore")
            writer.writeheader()
            for r in rows:
                if r["split"] in keep:
                    writer.writerow({**r, "tput": f"{r['tput']:.6f}", "jain": f"{r['jain']:.6f}"})


if __name__ == "__main__":
    main()
