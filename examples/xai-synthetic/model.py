"""Synthetic 2D OFDM/MIMO wireless receiver estimator for testing XAI pure white-box discovery."""

from __future__ import annotations

import numpy as np


class PretrainedBlackBoxLayer:
    """Simulated fixed-weight black-box neural network baseline (M000).

    Trained on moderate-SNR indoor channels; suffers high-SNR floor and OOD Doppler/SNR degradation on Test!
    """

    def __init__(self) -> None:
        rng = np.random.default_rng(1024)
        self.w1 = rng.normal(0.0, 0.18, size=(32, 32))
        self.b1 = rng.normal(0.0, 0.02, size=(32, 1))

    def __call__(self, y_obs: np.ndarray, pilot_mask: np.ndarray, x_pilot: np.ndarray, noise_var: float) -> np.ndarray:
        ls_sparse = np.where(pilot_mask > 0.5, y_obs / (x_pilot + 1e-12), 0.0)
        # Fixed 2D neural smoothing kernel trained on moderate SNR (hits high-SNR floor & OOD Doppler mismatch)
        freq_idx = np.arange(y_obs.shape[0])
        time_idx = np.arange(y_obs.shape[1])
        k_f = np.exp(-0.28 * np.abs(freq_idx[:, None] - freq_idx[None, :]))
        k_t = np.exp(-0.35 * np.abs(time_idx[:, None] - time_idx[None, :]))
        num = k_f @ (ls_sparse * pilot_mask) @ k_t
        den = (k_f @ pilot_mask @ k_t) + 0.06  # Fixed neural bias floor -> saturates at high SNR!
        h_coarse = num / den
        nl_term = 0.045 * np.tanh(self.w1 @ np.real(h_coarse) + self.b1)
        return h_coarse + nl_term


_BASELINE_NET = PretrainedBlackBoxLayer()


def estimate_channel(
    y_obs: np.ndarray,
    pilot_mask: np.ndarray,
    x_pilot: np.ndarray,
    noise_var: float,
) -> np.ndarray:
    """Estimate complex 2D time-frequency channel ``H`` of shape ``(N_f=32, N_t=8)`` from noisy received grid.

    Editable entrypoint for ``xai`` to replace with a 100% Pure White-Box mathematical algorithm!
    """
    return _BASELINE_NET(y_obs, pilot_mask, x_pilot, noise_var)
