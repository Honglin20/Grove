# Hardware-Friendly Block Design Rules (FP32, Static Graph)

BlockFit measures **only the exported target block's latency** in FP32 with static shapes. Follow these rules together with the empirical `hw_rules.json` produced by `hw_analyst`:

1. **Attack the Measured Bottleneck, Not FLOPs**
   - Small wireless blocks are frequently **memory-bandwidth or layout bound** (Softmax, LayerNorm per-token reductions, multi-head QKV `Transpose`/`Reshape`, fragmented small elementwise ops) rather than MAC-bound.
   - Always check `latency.json` / `bottleneck_map.json` before choosing an edit.

2. **Constant Matrix Transforms Instead of Dynamic FFT Ops**
   - Do **not** call `torch.fft.*` inside the block if ONNX export or hardware compilers struggle with `DFT` ops.
   - Instead, precompute constant FP32 cosine/sine projection matrices in `__init__` and register them via `self.register_buffer("idft_mat", mat)`. At runtime it is a single static `torch.matmul`, fully supported by every ONNX / TensorRT / NPU / DSP backend.

3. **Channel & Head Dimension Alignment**
   - Keep internal linear, convolution, and head dimensions aligned to hardware vector multiples (typically **16** or **32**). Unaligned hidden widths (e.g., 50 or 36) waste vector lanes and trigger padding kernels.

4. **Reduce Softmax & Layout Thrashing**
   - Either compress the token count $N \to K$ inside the block before attention, replace global Softmax with ReLU/squared-ReLU linear attention or depthwise/grouped 1D convolutions, or reduce head count when per-head dimension is tiny.
   - Minimize back-and-forth `.transpose(1, 2).contiguous()` calls; fuse projections where possible.

5. **Normalization & Activation Efficiency**
   - Per-token `LayerNorm` executes two reductions per token. Consider `BatchNorm1d` (stationary after wireless AGC, foldable into adjacent linear/conv at inference), `RMSNorm`, or lightweight dynamic tanh (`DyT`), and `ReLU` / `SiLU` where `GELU` is expensive on the target hardware.

6. **Static Shapes Only**
   - Never use data-dependent indexing (`torch.nonzero`, boolean masking, variable top-$k$ Python loops). Use fixed tap counts $K$ chosen from `domain_probe.py` energy concentration measurements.

7. **Inference-Time Structural Reparameterization (Optional)**
   - Multi-branch parallel depthwise convolutions (`k=1`, `k=3`, `k=5` + identity BN) during training can provide multi-scale frequency receptivity, or keep a clean single fused conv branch if `export_block.py` exports directly from `model.eval()` (if using reparameterization, fuse automatically when `not self.training` or via an eval hook so exported ONNX runs the single fused branch!).
