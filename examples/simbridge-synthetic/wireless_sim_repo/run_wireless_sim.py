"""Read-only downstream multi-scenario wireless link simulator for examples/simbridge-synthetic.

Reveals three concrete white-box mechanisms absent from ``train.py``:
1. 4-bit fixed-point receiver quantization / clipping saturation around +/-2.5;
2. 1-to-2 TTI feedback channel aging under Pedestrian/Vehicular/High-Doppler scenarios (penalizing high hf_boost
   without temporal_damping);
3. Concave EESM effective-SINR to LDPC decoding throughput/dB gain mapping + LLR temperature calibration penalty
   (saturated in Static_HighSNR, decisive in Vehicular_Waterfall_EVA70 and HighDoppler_Impulse_ETU200).
"""

from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path
from typing import Any

SCENARIOS: tuple[dict[str, Any], ...] = (
    {
        "name": "Case_Static_HighSNR",
        "snr_db": 24.0,
        "aging_rho": 0.998,
        "impulse_prob": 0.0,
        "weight": 0.20,
        "saturated": True,
    },
    {
        "name": "Case_Pedestrian_MidSNR",
        "snr_db": 11.0,
        "aging_rho": 0.96,
        "impulse_prob": 0.02,
        "weight": 0.25,
        "saturated": False,
    },
    {
        "name": "Case_Vehicular_Waterfall_EVA70",
        "snr_db": 6.5,
        "aging_rho": 0.84,
        "impulse_prob": 0.06,
        "weight": 0.30,
        "saturated": False,
    },
    {
        "name": "Case_HighDoppler_Impulse_ETU200",
        "snr_db": 4.5,
        "aging_rho": 0.72,
        "impulse_prob": 0.12,
        "weight": 0.25,
        "saturated": False,
    },
)


def _quantize_4bit(val: float, full_scale: float = 2.5) -> float:
    clipped = max(-full_scale, min(full_scale, val))
    step = full_scale / 7.0
    return round(clipped / step) * step


def _simulate_case(weights: dict[str, Any], sc: dict[str, Any]) -> float:
    rng = random.Random(4242 + sum(ord(c) for c in str(sc["name"])))
    taps = list(weights.get("taps") or [1.0, 1.0, 1.0, 1.0])
    hf_boost = float(weights.get("hf_boost", 0.5))
    damping = float(weights.get("temporal_damping", 0.05))
    clip_v = float(weights.get("outlier_clip", 8.0))
    temp = float(weights.get("llr_temperature", 1.8))

    noise_std = 10.0 ** (-float(sc["snr_db"]) / 20.0)
    rho = float(sc["aging_rho"])
    imp_p = float(sc["impulse_prob"])
    beta = 1.6

    eesm_sum = 0.0
    n_blocks = 60
    for _ in range(n_blocks):
        exp_acc = 0.0
        for k in range(4):
            h_prev = rng.gauss(0.0, 1.0)
            innov = math.sqrt(max(0.0, 1.0 - rho**2)) * rng.gauss(0.0, 1.0)
            # High subbands age faster under Doppler
            rho_k = rho * (0.90 if k >= 2 else 1.0)
            h_now = rho_k * h_prev + innov
            noise = rng.gauss(0.0, noise_std)
            if rng.random() < imp_p:
                noise += rng.choice((-1.0, 1.0)) * 2.6

            y_delayed = h_prev + noise
            gain_k = float(taps[k % len(taps)]) * (
                1.0 + (0.25 * hf_boost - 0.35 * damping) if k >= 2 else (1.0 - 0.05 * damping)
            )
            pre_q = max(-clip_v, min(clip_v, gain_k * y_delayed))
            est_q = _quantize_4bit(pre_q, full_scale=2.5)
            # Overflow penalty if model did not bound extreme impulses before 4-bit ADC/LLR quantizer
            overflow_pen = 0.35 * max(0.0, abs(pre_q) - 2.5) ** 2
            mse_k = (est_q - h_now) ** 2 + overflow_pen
            # LLR overconfidence / miscalibration penalty on LDPC soft decoding (ideal temp ~ 1.0)
            cal_pen = 1.0 + 0.55 * (temp - 1.0) ** 2
            sinr_k = min(18.0, 1.0 / max(1e-4, mse_k * cal_pen + noise_std**2 * 0.25))
            exp_acc += math.exp(-sinr_k / beta)

        sinr_eff = -beta * math.log(max(1e-12, exp_acc / 4.0))
        block_db = 6.0 - 0.02 * max(0.0, 5.0 - sinr_eff) if sc["saturated"] else 10.0 * math.log10(max(0.15, sinr_eff))
        eesm_sum += block_db

    return round(eesm_sum / float(n_blocks), 4)


BUILTIN_WHITEBOX_WEIGHTS: dict[str, Any] = {
    "taps": [0.92, 0.90, 0.86, 0.84],
    "hf_boost": 0.15,
    "temporal_damping": 0.20,
    "outlier_clip": 4.2,
    "llr_temperature": 1.55,
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-dir", type=Path, default=None)
    ap.add_argument("--builtin-whitebox", action="store_true")
    ap.add_argument("--sim-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument(
        "--cases", default="", help="Optional comma-separated sentinel scenario subset for Stage-1 fast sim"
    )
    args = ap.parse_args()

    if args.builtin_whitebox:
        weights = dict(BUILTIN_WHITEBOX_WEIGHTS)
        wb_name = "内置 LMMSE 传统白盒基线"
    else:
        if args.model_dir is None:
            ap.error("--model-dir is required unless --builtin-whitebox is passed")
        art_file = args.model_dir / "model_artifact.json"
        if not art_file.is_file():
            art_file = args.model_dir / "artifact" / "model_artifact.json"
        payload = json.loads(art_file.read_text(encoding="utf-8"))
        weights = payload.get("weights") or {}
        wb_name = str(payload.get("arch") or "candidate")

    wanted = {c.strip() for c in str(args.cases or "").split(",") if c.strip()}
    selected = [sc for sc in SCENARIOS if not wanted or str(sc["name"]) in wanted] or list(SCENARIOS)
    w_sum = sum(float(sc["weight"]) for sc in selected) or 1.0

    cases: dict[str, float] = {}
    weighted_total = 0.0
    for idx, sc in enumerate(selected, start=1):
        print(f"case {idx}/{len(selected)}: {sc['name']}")
        c_val = _simulate_case(weights, sc)
        cases[str(sc["name"])] = c_val
        weighted_total += (float(sc["weight"]) / w_sum) * c_val

    sim_gain_db = round(weighted_total, 4)
    print(f"sim_gain_db={sim_gain_db}")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    out_payload: dict[str, Any] = {"sim_gain_db": sim_gain_db, "cases": cases}
    if args.builtin_whitebox:
        out_payload["name"] = wb_name
    (args.out_dir / "sim_metrics.json").write_text(json.dumps(out_payload, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
