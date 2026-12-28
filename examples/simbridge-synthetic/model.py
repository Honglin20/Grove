"""Editable wireless channel & reliability estimator for the SimBridge synthetic training repo."""

from __future__ import annotations

from typing import Any


def model_config() -> dict[str, Any]:
    """Return estimator architecture & calibration hyperparameters trained/exported by ``train.py``.

    Baseline M000 uses uncalibrated high-frequency emphasis with no temporal aging damping and unbounded
    soft-output scale, optimizing clean static MSE while suffering in quantized high-Doppler waterfall simulation.
    """
    return {
        "arch": "baseline_sharp_interpolator",
        "hf_boost": 0.55,
        "temporal_damping": 0.05,
        "outlier_clip": 8.0,
        "llr_temperature": 1.85,
        "shrinkage_l2": 0.002,
    }
