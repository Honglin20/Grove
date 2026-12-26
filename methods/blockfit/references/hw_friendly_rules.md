# Hardware-Friendly Block Design Rules (FP32, Static Graph)

BlockFit exports and measures **only the target block's latency** in FP32 with static shapes on the target hardware/tool. Combine these general compiler/accelerator principles with the empirical `bottleneck_map.json` and `hw_rules.json` produced by `hw_analyst` from real profiling traces:

1. **Attack the Measured On-Chip Bottleneck (NPU / GPU / DSP / ASIC), Not Paper FLOPs**
   - Blocks in communication/signal-processing models are often **Vector-engine, memory-bandwidth, reduction, or DMA layout-reformat bound** (e.g., on NPUs where Cube matrix units sit idle while Vector/DMA pipelines execute `Softmax`, `LayerNorm`, fragmented elementwise chains, or multi-axis `Transpose`/`Reshape` format conversions) rather than MAC bound.
   - Always inspect `latency.json` and `bottleneck_map.json` so your novel business-grounded mechanism simultaneously removes the operators that dominate real hardware latency.

2. **Static, Compiler-Friendly Operator Realizations**
   - When implementing a mathematical transform derived from the codebase's communication principles, express it using static, hardware-native primitives (for example, precomputed constant FP32 projection buffers via `self.register_buffer(...)` + static `MatMul`/linear/conv ops that run directly on NPU Cube / Tensor engines rather than unsupported dynamic graph or unaccelerated ops).
   - Never use data-dependent dynamic shapes (`torch.nonzero`, boolean masking, variable-length Python loops).

3. **Cube / Tensor / Vector Lane Alignment**
   - Keep internal channel, projection, and group dimensions aligned to the target chip's native tile/lane multiples (typically **16** or **32** — e.g., 16×16 fractal Cube tiles on NPUs or Tensor/SIMD vector lanes — or as specified in `hw_rules.json`). Unaligned internal widths trigger implicit padding/reformat kernels.

4. **Eliminate Layout Thrashing & Redundant Reductions**
   - Minimize back-and-forth `.permute(...)` / `.transpose(...).contiguous()` memory copies inside the block (which often trigger costly format-conversion DMA ops on NPUs/DSPs); design the internal operator sequence in a layout that maps cleanly onto the chip's execution pipeline.
   - Avoid repeated per-position reductions when the signal statistics established by the codebase's preprocessing allow lighter hardware-friendly scaling/gating.

5. **Inference-Time Structural Fusion (When Applicable)**
   - If a training-time multi-branch or reparameterized structure helps optimization, ensure `eval()` mode fuses or executes the streamlined inference path so the exported static ONNX graph reflects the true minimal on-chip execution graph.
