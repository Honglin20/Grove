# `blockfit-synthetic` — Synthetic OFDM Multipath Channel Estimation

A fast CPU-runnable wireless-communication benchmark for `methods/blockfit`:

- **Task**: Estimate 32-subcarrier complex OFDM channel $H$ from noisy LS observations $Y = H + N$ across 0 / 10 / 20 dB SNR (`nmse_db`, lower is better).
- **Target block**: `model.py::ChannelTransformerBlock` (outer stem, head, and 2-layer depth are fixed; only the exported block's latency is measured via `measure_block.py`).
- **Physics × Hardware win**: Because the channel has $L = 4 \ll 32$ multipath taps, projecting tokens inside `ChannelTransformerBlock` to a truncated constant-IDFT delay subspace (or local coherence-bandwidth convolution) with 16-aligned widths simultaneously filters out-of-spread noise (improving `nmse_db` by $>1.5$ dB) and eliminates the 32-token `Softmax`/`LayerNorm` bottleneck (cutting block latency by $>35\%$).
