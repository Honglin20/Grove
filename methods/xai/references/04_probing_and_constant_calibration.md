# 04 · In-Turn Mechanistic Probing, Constant Calibration & Pure White-Box GPU Coding Guide

> [!IMPORTANT]
> **[ANTI-ANCHORING RULE — DIAGNOSTIC LENS ONLY, NEVER A CLOSED MENU]**
> Let **empirical measurements on `train` tensors and repository code** drive every mathematical hypothesis! Never force-fit a preset formula from `references/` onto data that follows a different physical law—use the probing tools below to uncover the true forward/noise structure first, then derive from first principles or search open literature (`WebSearch`) freely.

## 1. Golden Rule of 3-Split Data Hygiene: `Train` / `Valid` / `Test` Scientific Firewall

XAI enforces a strict **3-Split (`Train` / `Valid` / `Test`)** experimental protocol where **final conclusions are judged authoritatively on the held-out `Test` set**:
- **`Train` Split (Agent Exploratory & Calibration Sandbox)**: ALL diagnostic probes, `M000` forward hooks, SVD/subspace discovery, and physical constant calibrations (`lstsq`, `L-BFGS`, `scipy.optimize`, 3-subfold CV) **MUST run strictly on `train` ONLY**!
- **`Valid` Split (Grove Objective Evolutionary Selector)**: Used automatically by Grove's read-only evaluator (`run_eval.py`) to rank candidates, trigger stagnation/leaps, and select the champion candidate—do **NOT** fit or calibrate constants on `valid`!
- **`Test` Split (`hidden_test_paths` — Read-only data)**: **NEVER** read, open, inspect statistics of, or evaluate on `hidden_test_paths` inside any agent turn (`scout`, `explorer`, `critic`). Grove's immutable evaluation harness measures `test` objectively and exposes aggregate scores for diagnostics and final selection.
- **NEVER** modify `fixed_paths` or evaluation scripts, and clean up any temporary scratch probe scripts before calling `grove_done` so `git diff` touches ONLY `editable_paths`.

---

## 2. Goal-Driven Routes from `M000` & `train` Data: Weight Reverse-Engineering, Output/Module Distillation & Direct Fitting

> **GOAL-DRIVEN PRINCIPLE (ALL ROUTES ALLOWED)**: What matters is the **final metric on `Test`** and that the **delivered inference algorithm itself is white-box and human-interpretable**. During exploration on `train`, you may freely analyze `M000`'s weights, imitate/distill `M000`'s outputs or intermediate modules, fit directly to ground-truth $Y_{\text{train}}$, or combine them! *(Just never load or call `M000` weights in your committed inference code, and never fit on `valid` or `test`.)*

### 2.1 Four High-Yield Extraction & Probing Routes on `train`
*(Run inside a temporary scratch script on `train` only; delete scratch scripts before `grove_done`!)*

1. **Direct Weight & Internal-Circuit Reverse-Engineering (`M000.state_dict()`)**:
   - Load `M000` in a scratch probe and inspect its learned weights and hidden representations directly:
     - **Linear / Conv / Attention Weight SVD & Fourier Spectra**: Run SVD or 1D/2D FFT on `M000`'s convolution kernels, linear projections, and attention `W_Q^T W_K` / `W_V` matrices (cf. Nanda et al. Fourier circuit dissection). Low-rank or bandlimited weight spectra reveal exact analytical filters, subspaces, or trigonometric/harmonic identities that can be written directly in closed form!
     - **Decompilation & Discrete State / Program Extraction**: For sequence, Transformer, or recurrent architectures, cluster or quantize hidden states (cf. Michaud et al. `MIPS`, Weiss et al. $L^*$ automata extraction) or trace attention selection/aggregation patterns + causal ablations (cf. RASP-style Transformer decompilation) to recover compact executable Python logic.

2. **Module-Level & Black-Box Symbolic Distillation / Output Imitation (`train` Only)**:
   - Record `(input, activation/output)` pairs of `M000` (either end-to-end $\hat{Y}_{\text{M000}}$ or individual low-dimensional sub-modules/scoring heads/calibration blocks, cf. Cranmer et al. / SymTorch / PySR / symbolic metamodels):
     - Search or fit explicit mathematical expressions (rational functions, polynomials, exponentials, `logsumexp`, trigonometric/Bessel bases, analytical kernels) to approximate `M000` sub-modules or overall behavior, then plug the explicit formula back into the pipeline and test downstream metric gain!
     - **Hybrid Teacher + Ground-Truth Objective on `train`**: When $Y_{\text{train}}$ is noisy or `M000` denoises effectively, fit interpretable formula parameters $\boldsymbol{\alpha}$ on `train` via $(1 - \lambda)\|f_{\boldsymbol{\alpha}}(X) - Y_{\text{train}}\|_2^2 + \lambda \|f_{\boldsymbol{\alpha}}(X) - \hat{Y}_{\text{M000}}\|_2^2$ (tuning or annealing $\lambda \in [0, 1]$ so the interpretable formula absorbs `M000`'s inductive bias and can still surpass `M000` on clean targets!).

3. **Piecewise-Affine & Rule / Decision-Tree Extraction**:
   - When `M000` implements regime switching, thresholding, or piecewise-linear ReLU gating (cf. `TREPAN`, `ECLAIRE`, or ReLU activation-branch symbolic execution):
     - Extract explicit `if-then` threshold rules, shallow decision trees over interpretable summary statistics (e.g., instantaneous SNR, spectral flatness, outlier kurtosis), or exact piecewise-affine / regime-gated analytical solvers.

4. **Residual & Failure-Slice Probing to Surpass `M000` (`r_M000 = Y_train - Y_hat_M000`)**:
   ```python
   # On a representative train subset (e.g. B = 512..2048 samples):
   err_m000 = (Y_train - Y_hat_m000).abs().square().flatten(1).sum(1)
   pow_true = Y_train.abs().square().flatten(1).sum(1).clamp_min(1e-15)
   nmse_m000_per_sample = err_m000 / pow_true

   k15 = max(1, int(0.15 * len(nmse_m000_per_sample)))
   worst_idx = torch.topk(nmse_m000_per_sample, k15).indices
   worst_share = (err_m000[worst_idx].sum() / err_m000.sum()).item()
   print(f"M000 overall train NMSE: {(err_m000.sum()/pow_true.sum()):.6e}, worst-15% causes {worst_share:.1%} of total error")
   ```
   - Inspect `X_train[worst_idx]` vs `Y_train[worst_idx]`, SVD effective rank of `Y_train` & `M000` activations, and input-output Jacobian/Hessian sensitivity $J_x = \frac{\partial \hat{Y}_{\text{M000}}}{\partial X}$ to pinpoint where `M000` hits an approximation floor (high SNR conditioning, boundary padding, open-loop bottleneck, or heavy-tail outliers) and surpass it with exact analytical math!

---

## 3. Calibrating Explicit Constants, Symbolic Coefficients & Thresholds on `train`

An interpretable white-box algorithm expresses its fitted quantities as explicit, named scalar constants, symbolic coefficients, or rule thresholds (respecting `max_whitebox_params` when `> 0`), such as:
- Subspace/Slepian passband limits $(W_\tau, W_d)$, noise floors $\epsilon_\sigma$, or `GMM-MMSE` physical cluster scales;
- Symbolically distilled formula coefficients, rational/polynomial/basis weights, or piecewise decision thresholds;
- Closed-loop damping factors $(\beta_{\text{EP}}, \beta_{\text{vp}})$ or robust Student-$t$ degrees of freedom $\nu$.

### 3.1 Variable Projection (Closed-Form Inner Ridge + Low-Dim Outer Optimization)
Prefer exact closed-form least squares for linear coefficients (**Golub–Pereyra Variable Projection**):
1. Given outer nonlinear/structural parameters $\boldsymbol{\alpha}$, construct interpretable basis/feature dictionary $\mathbf{\Phi}(\boldsymbol{\alpha})$ on `train`.
2. Solve optimal linear coefficients $\mathbf{w}^\star(\boldsymbol{\alpha})$ in closed form in `float64`/`complex128` against $Y_{\text{train}}$ (or hybrid target $(1-\lambda)Y_{\text{train}} + \lambda \hat{Y}_{\text{M000}}$):
   $$\mathbf{w}^\star(\boldsymbol{\alpha}) = \left(\mathbf{\Phi}(\boldsymbol{\alpha})^H \mathbf{\Phi}(\boldsymbol{\alpha}) + \gamma \mathbf{I}\right)^{-1} \mathbf{\Phi}(\boldsymbol{\alpha})^H \mathbf{y}_{\text{target}}$$
3. Optimize outer parameters $\boldsymbol{\alpha}$ via differentiable PyTorch `torch.optim.LBFGS` (`float64`, multi-start) or `scipy.optimize.minimize(..., method="Powell" / "L-BFGS-B")`.

### 3.2 3-Subfold `train` Generalization Check
Before baking fitted constants/coefficients into your Python code:
1. Split `train` into **3 disjoint subfolds** $(S_1, S_2, S_3)$ and verify out-of-fold NMSE so your formula or distilled rule generalizes cleanly without overfitting `train` noise.
2. Drop terms or thresholds that hurt 3-subfold out-of-fold accuracy, keeping whichever interpretable formulation achieves the best out-of-fold metric!

---

## 4. Writing 100% Pure White-Box GPU-Accelerated Code

The independent verifier checks equations, code and calibration provenance. Use full GPU/CPU batch vectorization while keeping zero black-box neural layers:

| Allowed & Encouraged (100% Pure White-Box) | STRICTLY FORBIDDEN |
| :--- | :--- |
| • `torch`, `torch.linalg` (`solve`, `cholesky_ex`, `eigh`, `svd`, `lstsq`, `pinv`, `qr`) | • `nn.Linear`, `nn.Bilinear`, `nn.LazyLinear`, `F.linear` with learned dense matrices |
| • `torch.fft` (`fft`, `ifft`, `fft2`, `ifft2`, `rfft`, `irfft`) | • `nn.Conv1d/2d/3d`, `nn.ConvTranspose*`, `F.conv2d` with black-box learned filter banks |
| • `torch.special` (`i0`, `i0e`, `bessel_j0`, `erf`, `erfc`, `entr`), `torch.logsumexp`, `torch.softmax` | • `nn.MultiheadAttention`, `nn.Transformer*`, `F.scaled_dot_product_attention` with learned projections |
| • `numpy`, `scipy.linalg`, `scipy.signal` (`dpss`, `dct`), `scipy.special` | • `nn.LSTM`, `nn.GRU`, `nn.RNN`, `nn.Embedding`, `nn.LayerNorm`, `nn.BatchNorm*` |
| • Named explicit scalar physical constants (`TAU_MAX_NORM = 0.0825`, tuple of $\le 64$ physical scalars) | • Large hardcoded literal arrays / serialized weight blobs / `nn.Parameter` weight tensors |
| • Analytical closed-form / iterative loops (`for it in range(3): ...`) with vectorized batch ops | • `torch.load(...)`, `.pt`/`.pth`/`.ckpt`/`.safetensors`/`.onnx`/`pickle` loading weights at inference |
| • Thin `torch.nn.Module` shell with **zero** child neural modules when required by the repo's evaluator interface | • Calling or importing `M000` reference neural network predictions at inference |

### Interface & Checkpoint Compatibility Tip
When replacing a neural model class inside `editable_paths`:
1. Inspect how the immutable evaluation script instantiates and invokes the model (e.g., `model = ReceiverModel(**cfg).to(device)`, optional `model.load_state_dict(...)`, `out = model(batch)`).
2. Keep the **exact class name, `__init__` signature, device/dtype handling, and output tensor shape/dtype** expected by the evaluator!
3. If the immutable evaluation script unconditionally calls `model.load_state_dict(torch.load(ckpt_path))` before `model(x)`, override `load_state_dict(self, state_dict, strict=True)` on your pure white-box class as a **no-op returning `torch.nn.modules.module._IncompatibleKeys([], [])`** (never storing or using any tensor from `state_dict`!) so the immutable harness runs cleanly while executing 100% pure white-box mathematics!
4. Always run a fast smoke check on 1–2 `train` batches verifying output shape, dtype, absence of `NaN`/`Inf`, and batch latency before calling `grove_done`.
