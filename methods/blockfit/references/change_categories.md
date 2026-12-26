# BlockFit Typed Change Categories

Every search direction (`directions.json`) and candidate (`hypothesis.json`) must declare exactly one primary `category` from the list below:

| Category | Scope Inside the Block | Typical Wireless × Hardware Realizations |
|---|---|---|
| `representation` | Block-internal domain transform or token re-layout (restoring contract shape at block exit) | Constant-matrix IDFT/DFT + delay-tap crop ($N_f \to K \to N_f$), spatial beamspace DFT projection, axial $(N_a, N_f)$ reshape |
| `token_mixer` | Operator mixing information across tokens | Depthwise/multi-scale frequency conv, axial mixer, compressed-token attention, ReLU linear attention, reduced-head attention |
| `channel_mixer` | Feature/channel mixing sub-block (FFN replacement) | Aligned-width MLP, gated linear unit (GLU), depthwise-separable conv FFN, bottlenecked or slimmed FFN |
| `normalization` | Normalization and activation primitives/placement | `LayerNorm` -> `BatchNorm1d` / `RMSNorm` / `DyT`, pre-norm simplification, `GELU` -> `ReLU`/`SiLU` |
| `complex` | Complex baseband algebraic structure | Real/imag weight-shared complex linear/conv layers, modulus-phase gating, phase-equivariant projections |
| `conditioning` | Regime-adaptive modulation computed from block inputs | Token-energy / high-tap noise-floor estimation driving lightweight FiLM scale/gate across SNR or delay-spread regimes |
| `residual` | Intra-block skip topology or structural reparameterization | LMMSE-inspired shrinkage skip, learned residual scaling (LayerScale), eval-fused multi-branch conv reparameterization |
| `merge` | Orthogonal combination of two proven forward-stepping candidates | Porting a proven `normalization` or `conditioning` gain onto a proven `representation` or `token_mixer` parent |
