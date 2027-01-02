"""A toy downlink system-level simulator standing in for a slow production one.

Per TTI, every UE sees a fading SINR around its case's mean; the scheduler picks
one UE per resource block; throughput follows a truncated Shannon mapping with a
BLER penalty. Outputs per run: mean cell throughput (Mbps) and Jain fairness.
``--sleep`` emulates the wall time of a real simulator.

    python sim/simulator.py --case c000 --algorithm pf --alpha 1.0 --seed 0 \
        --cases data/cases.csv --out out.json
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import time

ALGORITHMS = ("rr", "pf", "maxci")
TTIS = 200
RBS = 8


def simulate(case: dict, algorithm: str, alpha: float, seed: int) -> dict:
    rng = random.Random(f"{case['case']}|{seed}")
    n_ue = int(case["n_ue"])
    snr = float(case["snr_db"])
    load = float(case["load"])
    doppler = float(case["doppler"])
    # Per-UE large-scale offsets depend only on the case and seed, not on the algorithm.
    offsets = [rng.gauss(0, 6) for _ in range(n_ue)]
    active = [rng.random() < load for _ in range(n_ue)]
    if not any(active):
        active[0] = True
    rho = math.exp(-doppler / 60)  # fading correlation between TTIs
    fade = [[rng.gauss(0, 1) for _ in range(RBS)] for _ in range(n_ue)]
    avg = [1e-3] * n_ue
    served = [0.0] * n_ue
    rr_ptr = 0
    noise_rng = random.Random(f"{case['case']}|{seed}|{algorithm}|{alpha}")
    for _ in range(TTIS):
        for u in range(n_ue):
            for b in range(RBS):
                fade[u][b] = rho * fade[u][b] + math.sqrt(1 - rho * rho) * rng.gauss(0, 1)
        got = [0.0] * n_ue
        for b in range(RBS):
            cands = [u for u in range(n_ue) if active[u]]
            sinr_db = {u: snr + offsets[u] + 4 * fade[u][b] for u in cands}
            rate = {u: min(6.0, math.log2(1 + 10 ** (sinr_db[u] / 10))) for u in cands}
            if algorithm == "rr":
                u = cands[rr_ptr % len(cands)]
                rr_ptr += 1
            elif algorithm == "maxci":
                u = max(cands, key=lambda k: rate[k])
            else:
                u = max(cands, key=lambda k: rate[k] / avg[k] ** alpha)
            # Outdated CQI under mobility costs a BLER penalty.
            bler = min(0.9, 0.02 + doppler / 400 + 0.1 * noise_rng.random())
            got[u] += rate[u] * (1 - bler) * 0.18  # Mbps per RB
        for u in range(n_ue):
            avg[u] = 0.95 * avg[u] + 0.05 * got[u]
            served[u] += got[u]
    tput = [served[u] / TTIS for u in range(n_ue) if active[u]]
    jain = sum(tput) ** 2 / (len(tput) * sum(t * t for t in tput)) if any(tput) else 0.0
    return {"tput": sum(tput), "jain": jain}


def load_cases(path: str) -> dict[str, dict]:
    with open(path, newline="", encoding="utf-8") as handle:
        return {row["case"]: row for row in csv.DictReader(handle)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", required=True)
    parser.add_argument("--algorithm", choices=ALGORITHMS, required=True)
    parser.add_argument("--alpha", type=float, default=1.0)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--cases", default="data/cases.csv")
    parser.add_argument("--sleep", type=float, default=0.0)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    result = simulate(load_cases(args.cases)[args.case], args.algorithm, args.alpha, args.seed)
    time.sleep(args.sleep)
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(
            {"case": args.case, "algorithm": args.algorithm, "alpha": args.alpha, "seed": args.seed, **result}, handle
        )


if __name__ == "__main__":
    main()
