# 04 · In-Turn Mechanistic Probing, Constant Calibration & Pure White-Box GPU Coding Guide

> [!IMPORTANT]
> **[ANTI-ANCHORING RULE — DIAGNOSTIC LENS ONLY, NEVER A CLOSED MENU]**
> Let **empirical measurements on `train` tensors and repository code** drive every mathematical hypothesis! Never force-fit a preset formula from `references/` onto data that follows a different physical law—use the probing tools below to uncover the true forward/noise structure first, then derive from first principles or search open literature (`WebSearch`) freely.

## 1. Golden Rule of 3-Split Data Hygiene: `Train` / `Valid` / `Test` Scientific Firewall

XAI enforces a strict **3-Split (`Train` / `Valid` / `Test`)** experimental protocol where **final conclusions are judged authoritatively on the held-out `Test` set**:
- **`Train` Split (Agent Exploratory & Calibration Sandbox)**: ALL diagnostic probes, `M000` forward hooks, SVD/subspace discovery, and physical constant calibrations (`lstsq`, `L-BFGS`, `scipy.optimize`, 3-subfold CV) **MUST run strictly on `train` ONLY**!
- **`Valid` Split (Grove Objective Evolutionary Selector)**: Used automatically by Grove's read-only evaluator (`run_eval.py`) to rank candidates, trigger stagnation/leaps, and select the champion candidate—do **NOT** fit or calibrate constants on `valid`!
- **`Test` Split (`hidden_test_paths` — 100% Sealed Authoritative Judge)**: **NEVER** read, open, inspect statistics of, or evaluate on `hidden_test_paths` inside any agent turn (`scout`, `explorer`, `critic`). Grove's immutable evaluation harness measures `test` objectively so final superiority over `M000` is 100% leak-free and authoritative.
- **NEVER** modify `fixed_paths` or evaluation scripts, and clean up any temporary scratch probe scripts before calling `grove_done` so `git diff` touches ONLY `editable_paths`.

---

## 2. Probing Reference Neural Network `M000` on `train` (To Surpass It, Never Distill It!)

> **CRITICAL DISTINCTION**: Never train or fit your white-box formula to imitate $\hat{Y}_{\text{M000}}$! Fitting to $\hat{Y}_{\text{M000}}$ caps your accuracy *worse* than `M000`. Instead, fit/verify against ground-truth $Y_{\text{train}}$ while dissecting **what physical invariants `M000` discovered** AND **where `M000` fails (`r_M000 = Y_train - Y_hat_M000`)**.

### 2.1 Three Fast `train`-Batch Probes on `M000`
*(Run inside a temporary scratch script on `train` only; NEVER import or load `M000` weights in your committed algorithm!)*

1. **Isolate `M000`'s Worst-15% Failure Slice (`r_M000 = Y_train - Y_hat_M000`)**:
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
   - Inspect `X_train[worst_idx]` vs `Y_train[worst_idx]`: Does `M000` fail at **highest SNR** (approximation/conditioning floor), **edge subcarriers/symbols** (zero-padded conv / FFT leakage), **high Doppler / large delay spread** (receptive-field saturation), or **impulsive outliers**? Solving that exact regime with exact white-box math immediately beats `M000`!

2. **SVD Effective Rank of `Y_train` & `M000` Activations**:
   - Compute singular values of reshaped frequency/time/spatial slices of `Y_train` (and noise-subtracted `X_train`):
     $$\text{Energy}(D) = \frac{\sum_{d=1}^D \sigma_d^2}{\sum_{j=1}^N \sigma_j^2}$$
   - The smallest $D$ achieving $99.99\%$ clean signal energy tells you the exact delay bandwidth $W_\tau$ and Doppler bandwidth $W_d$ for 2D DPSS/Slepian or Multi-Kronecker subspace projection (`02`)!

3. **Jacobian & Second-Order Hessian Separability Probe ($J_x, H_{ij}$)**:
   - On 8–16 `train` samples (low SNR vs high SNR), compute sensitivity $J_x = \frac{\partial \hat{Y}_{\text{M000}}}{\partial X}$ via `torch.autograd.grad` or finite perturbation $X + \epsilon \mathbf{e}_j$:
     - **Shift-invariant Toeplitz $J_x$** $\implies$ stationary Wiener filter; **boundary-asymmetric $J_x$** $\implies$ exact non-stationary boundary LMMSE (`02`) beats conv padding.
     - **$J_x$ varies strongly across samples** $\implies$ regime-adaptive `GMM-MMSE` (`01`, `02`) or sample-wise $\hat{\sigma}^2$ + `MMSE-IRC` (`03`) is essential.
     - **Large directional curvature $\|f(x+\delta) + f(x-\delta) - 2f(x)\|$** $\implies$ nonlinear constellation posterior $\eta_{\text{MMSE}}(r, \tau^2)$, Bussgang compensation, or phase de-rotation (`03`) is active!

---

## 3. Calibrating Explicit Physical Constants on `train` (`<= max_whitebox_params`)

A pure white-box algorithm typically contains $0$ to $32$ explicit, physically meaningful scalar constants (strictly `<= max_whitebox_params`, default `64`), such as:
- Normalized Slepian passband limits $(W_\tau, W_d)$ and causal center shift $f_c$;
- Noise-variance estimator floor $\epsilon_\sigma$ and prior power-decay exponents $(\gamma_f, \gamma_t)$;
- `GMM-MMSE` cluster delay spreads $\{\tau_{\text{rms},k}\}_{k=1}^K$, Doppler widths $\{f_{d,k}\}_{k=1}^K$, and prior log-weights $\{\log \pi_k\}_{k=1}^K$;
- Closed-loop damping factors $(\beta_{\text{EP}}, \beta_{\text{vp}})$, Student-$t$ degrees of freedom $\nu$, or Bussgang polynomial coefficients $(c_3, c_5)$.

### 3.1 Variable Projection (Closed-Form Inner Ridge + Low-Dim Outer Optimization)
Never optimize linear weights with slow gradient descent when exact closed-form least squares exists (**Golub–Pereyra Variable Projection**):
1. Given outer physical constants $\boldsymbol{\alpha} \in \mathbb{R}^p$ ($p \le 10$), construct basis/feature dictionary $\mathbf{\Phi}(\boldsymbol{\alpha})$ on `train`.
2. Solve optimal linear/spectral weights $\mathbf{w}^\star(\boldsymbol{\alpha})$ in closed form in `float64`/`complex128`:
   $$\mathbf{w}^\star(\boldsymbol{\alpha}) = \left(\mathbf{\Phi}(\boldsymbol{\alpha})^H \mathbf{\Phi}(\boldsymbol{\alpha}) + \lambda \mathbf{I}\right)^{-1} \mathbf{\Phi}(\boldsymbol{\alpha})^H \mathbf{y}_{\text{train}}$$
3. Optimize the outer objective $L(\boldsymbol{\alpha}) = 10 \log_{10} \text{NMSE}_{\text{train}}(\boldsymbol{\alpha}, \mathbf{w}^\star(\boldsymbol{\alpha}))$ over $\boldsymbol{\alpha}$ using:
   - **Differentiable PyTorch `torch.optim.LBFGS`** (`line_search_fn="strong_wolfe"`, `float64`, 25–50 steps across 3–5 physical multi-starts), OR
   - **`scipy.optimize.minimize(..., method="Powell")` / `"L-BFGS-B"`** when $\boldsymbol{\alpha}$ includes discrete/non-smooth bounds.

### 3.2 Mandatory 3-Subfold Stability Audit & Physical Snapping
Before baking calibrated constants into your Python code:
1. Split `train` into **3 disjoint subfolds** $(S_1, S_2, S_3)$.
2. Check both **out-of-fold validation NMSE** and **parameter stability** across the 3 subfolds:
   ```python
   import numpy as np

   def audit_and_snap_constants(fold_estimates: list[dict[str, float]], full_est: dict[str, float]) -> dict[str, float]:
       """Snap noisy/insensitive parameters and round stable physical constants cleanly."""
       canonical = [0.0, 0.25, 0.5, 1.0 / np.sqrt(2.0), np.log(2.0), 1.0, np.sqrt(2.0), 2.0, np.pi]
       cleaned = {}
       for name, val in full_est.items():
           vals = np.array([f[name] for f in fold_estimates], dtype=np.float64)
           rel_std = float(np.std(vals) / max(abs(np.mean(vals)), 1e-8))
           # Snap to canonical mathematical constant if within 1% and fold variance > 2%
           snapped = val
           for c in canonical:
               if abs(val - c) <= 0.01 * max(abs(c), 1.0) and rel_std > 0.02:
                   snapped = float(c)
                   break
           cleaned[name] = round(float(snapped), 6)
       return cleaned
   ```
3. **Parsimony Pruning**: Any constant that improves 3-subfold out-of-fold NMSE by $< 0.01\text{ dB}$ should be fixed to its theoretical physical value ($1.0$, $0.5$, $\ln 2$, etc.) and removed from free constants, boosting your MDL parsimony rank (`scoring.mdl_score`)!

---

## 4. Writing 100% Pure White-Box GPU-Accelerated Code (Passing `cand_gate.py`)

XAI enforces strict static AST and runtime purity checks in `cand_gate.py`. Use full GPU/CPU batch vectorization while keeping zero black-box neural layers:

| Allowed & Encouraged (100% Pure White-Box) | STRICTLY FORBIDDEN (Rejected by `cand_gate.py`) |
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
