# SimBridge Synthetic Two-Codebase Wireless Example

Self-contained CPU example demonstrating a realistic **Train-to-Sim Gap** across two white-box codebases starting from `N = 0` models:

- **Training Project (`model.py`, `train.py`)**: Trains and evaluates an OFDM channel/reliability estimator on clean, static, zero-delay float64 frames using unweighted `val_mse` (`min`). Aggressive high-frequency boost (`hf_boost`) and unclipped outputs improve `val_mse` while hurting downstream wireless performance.
- **Read-Only Wireless Simulation Project (`wireless_sim_repo/run_wireless_sim.py`)**: Evaluates the exported model across 4 wireless scenarios (`Case_Static_HighSNR`, `Case_Pedestrian_MidSNR`, `Case_Vehicular_Waterfall_EVA70`, `Case_HighDoppler_Impulse_ETU200`) incorporating 1–2 TTI feedback aging, 4-bit fixed-point clipping saturation, impulse interference, LLR temperature miscalibration, and concave EESM effective-SINR decoding gain (`sim_gain_db`, `max`).

Run in a Git-initialized copy of this directory via `/grove` (or `grove serve` for the live dashboard).
