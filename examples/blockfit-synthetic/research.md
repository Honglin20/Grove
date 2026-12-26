# Hardware Profiling Skill Reference (`blockfit-synthetic`)

- **Target hardware**: Embedded baseband NPU (FP32 vector lanes of width 16; per-token `Softmax`, `LayerNormalization`, and multi-head `Transpose` are memory/layout bound).
- **Single-block measurement tool**: Run `python measure_block.py --item-dir <exported_block_dir> --onnx <block.onnx> --out-dir <out_dir>` to measure **only the exported `ChannelTransformerBlock`** and obtain `latency_ms` plus per-operator `ops` breakdown.

*(Note: No equations, feature descriptions, or condition bins are provided here — BlockFit agents inspect `model.py`, `train.py`, and the dataset tensors autonomously.)*
