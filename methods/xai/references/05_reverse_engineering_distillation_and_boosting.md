# 05 · Weight/Circuit Reverse-Engineering, Progressive Module Distillation & Residual Boosting Playbook

> [!IMPORTANT]
> **[ANTI-ANCHORING RULE — DIAGNOSTIC LENS ONLY, NEVER A CLOSED MENU]**
> This playbook is a **targeted reverse-engineering, distillation, and accuracy-boosting toolkit**, NEVER a rigid template! Only apply mechanisms justified by actual measurements on `Train` tensors and `M000` weights/activations. Above all: **`M000` is a reference springboard, NOT the accuracy ceiling** — always re-calibrate and boost directly against ground-truth `Train` targets ($Y_{\text{train}}$) so the final 100% pure white-box algorithm **surpasses `M000`**!

---

## 1. The Two-Stage Surpass Law (`M000` Is a Springboard, Never the Ceiling)

Pure black-box imitation ($\min \|\hat{Y}_{\text{WB}}(X) - \hat{Y}_{\text{M000}}(X)\|_2^2$) can at best match `M000`'s predictions—it inherits every approximation floor, finite-depth bias, and OOD generalization flaw of `M000`. Whenever your accuracy target is **higher than `M000`**, execute **Two-Stage Surpass** strictly on `Train`:

1. **Stage A · Harvest Structure from `M000` (`Weights + Intermediate Activations + Outputs`)**:
   - Reverse-engineer `M000`'s learned linear/spectral subspaces, effective shrinkage/gating curves, attention selection patterns, or piecewise regime splits so you do not miss subtle feature interactions that `M000` discovered.
2. **Stage B · Re-Anchor & Boost Directly on True `Y_train` to Beat `M000`**:
   - Replace neural approximations (e.g., finite-depth convs approximating matrix inversion, noisy ReLU kinks, channel-split complex handling) with exact `float64`/`complex128` linear algebra or smooth rational/analytic laws;
   - Refit all constants, bases, and gates **directly against true ground truth $Y_{\text{train}}$** (validated via 3-subfold `Train` CV), or anneal a hybrid objective $\lambda \|Y_{\text{train}} - \hat{Y}\|_2^2 + (1-\lambda)\|\hat{Y}_{\text{M000}} - \hat{Y}\|_2^2$ to $\lambda = 1.0$;
   - Stack explicit white-box residual boosters on the remaining error $r = Y_{\text{train}} - \hat{Y}_{\text{WB}}(X)$, targeting slices where `M000` itself fails!

---

## 2. Playbook A · Mechanistic Weight & Activation Dissection of `M000`

Run a temporary scratch script on `Train` (delete scratch scripts before `grove_done`) to dissect `M000`:

1. **Linear / Convolutional Weight SVD & Spectral Decompilation**:
   - Extract `W = state_dict[key]`. Compute SVD ($W = U \Sigma V^H$) and 1D/2D FFT power spectra of conv kernels.
   - Check singular-value decay ($\sum_{i=1}^r \sigma_i^2 / \sum_i \sigma_i^2$): often 95%–99.5% of a dense layer or conv bank reduces to a **low-rank projection**, **Toeplitz/circulant Wiener filter**, **finite-difference derivative bank**, or **bandlimited Slepian/sinc basis**.
2. **Activation Hook Probing & 1D/2D Nonlinear Curve Extraction**:
   - Attach `module.register_forward_hook(...)` across `M000` blocks on 256–1024 `Train` samples.
   - Plot/regress block output vs interpretable invariants (magnitude $|z|$, local SNR $\hat{\gamma}$, innovation residual $|y - H\hat{x}|/\sigma$, spectral energy ratio):
     - Smooth gating / denoising blocks almost always collapse onto a 1D/2D **Padé rational function**
       $$g(u) = \frac{a_0 + a_1 u + a_2 u^2}{1 + b_1 u + b_2 u^2}$$
       or an explicit **Bessel / soft-threshold / Student-$t$ shrinkage law** $w(u) = (\nu + 1) / (\nu + u^2)$!
3. **Causal Sub-Circuit Ablation & Rule Extraction (RASP / Grokking / Piecewise-ReLU Style)**:
   - Zero out or replace individual attention heads, frequency modes, or residual branches on `Train` to identify the minimal sub-circuit driving 99% of the gain.
   - For piecewise-ReLU networks or gating MLPs, cluster activation sign patterns on `Train` or fit shallow decision trees (`sklearn.tree.DecisionTreeRegressor` / `ECLAIRE`-style rules on intermediate representations) and export the learned split thresholds and leaf affine laws (`A_k x + b_k`) directly into clean Python `np.where` / `torch.where` code!

---

## 3. Playbook B · Progressive Module-by-Module White-Boxing (`is_stepping_stone: true`)

When `M000` is a deep multi-stage pipeline (`Stage_1 -> Stage_2 -> ... -> Stage_K`), replacing all $K$ stages in a single jump can cause large accuracy drops and obscure which stage lost precision. Use **Progressive Grey-to-White Module Stripping** (Cranmer / SymTorch style):

1. **Step 1 (Verified Stepping Stone)**:
   - Record `(Z_{k-1}, Z_k)` pairs on `Train` for one stage (e.g., `Stage_1` or the bottleneck module).
   - Distill/decompile that stage into pure explicit white-box math, plug it back into the pipeline, and verify end-to-end `Valid` NMSE via `run_eval.py --trial` holds steady or improves!
   - Submit with `"is_stepping_stone": true`, `"remaining_blackbox": "<exact remaining black-box modules>"`, and `checklist.pure_whitebox = false` in `proposal.json`.
2. **Step 2..K (Child `deepen` Steps to 100% Pure White-Box)**:
   - Child tasks inherit the stepping-stone Git worktree and strip the remaining black-box stages one by one, finishing with **zero neural layers and zero `M000` checkpoint imports (`pure_whitebox: true`)**, then jointly fine-tuning the explicit white-box stages directly against $Y_{\text{train}}$!
   - *Remember*: Stepping stones provide safe intermediate altitude, while **only `100% pure_whitebox` candidates** can enter the champion leaderboard or win final `Test` delivery.

---

## 4. Playbook C · Expressive Structured White-Box Function Families

Do not artificially restrict white-box code to 2-parameter toy formulas when the data warrants richer transparent structure. All of the following are **100% verifiable pure white-box** when calibrated strictly on `Train` and documented in `derivation.md`:

- **Explicit Subspace, KLT & Shrinkage-Wiener Operators**:
  - `Train`-estimated empirical covariance $\hat{R} = (1 - \alpha)\hat{R}_{\text{train}} + \alpha \operatorname{tr}(\hat{R}_{\text{train}})/d \cdot I$ (or Kronecker-sum $\sum_{m=1}^M A_m \otimes B_m$) and top-$r$ SVD/KLT orthogonal bases $\Psi \in \mathbb{C}^{d \times r}$.
  - Document structured bases/matrices cleanly in `physical_constants` using `"shape"` and `"count"` (effective tunable degrees of freedom, e.g. `{"name": "psi_klt_basis", "shape": [32, 8], "count": 2, "meaning": "Top-8 Train delay KLT basis with shrinkage alpha"}`).
  - *(Boundary: Never dump raw black-box multi-layer MLP weights into NumPy arrays without mathematical reduction—every matrix/basis must have an explicit statistical, spectral, or geometric meaning!)*
- **1D / 2D Spline, Chebyshev & Generalized Additive Models (`GAM` / KAN-Style)**:
  - Represent unknown smooth 1D/2D nonlinearities via explicit knot vectors `(knots_x, knots_y)` with linear/cubic interpolation or low-degree Chebyshev/rational polynomials fitted on `Train` (`"values": [...]`).
- **Regime-Partitioned Analytical Solvers & Explicit Rule Trees**:
  - Partition operating regimes by observable invariants (estimated SNR, pilot residual kurtosis, delay spread, boundary vs interior coordinates) and apply dedicated closed-form solvers or explicit `if-then` rules per regime.

---

## 5. Playbook D · White-Box Ensembling, Regime Gating & Multi-Stage Residual Boosting

Combining multiple complementary pure white-box algorithms is **still 100% pure white-box** and is one of the highest-return techniques to push accuracy past `M000`!

1. **Out-of-Fold (`K`-Fold) Precision-Weighted White-Box Ensembling**:
   - Given $M \ge 2$ diverse pure white-box estimators $\hat{Y}^{(1)}(X), \dots, \hat{Y}^{(M)}(X)$ (e.g., an analytical 2D LMMSE solver + a harmonic super-resolution estimator + a symbolically distilled corrector):
   - Compute **out-of-fold predictions on `Train`** (e.g., 3-fold split within `Train` so a higher-DOF estimator does not get inflated weight from `Train` memorization!) and solve for explicit scalar, per-coordinate (edge vs interior), or SNR-dependent combination weights:
     $$\hat{Y}_{\text{ens}}(X) = \sum_{m=1}^{M} W_m(\hat{\gamma}(X))\, \hat{Y}^{(m)}(X)$$
     via non-negative ridge / simplex least squares on out-of-fold `Train` errors!
2. **Multi-Stage White-Box Residual Boosting ($f_1 + f_2 + \dots$)**:
   - Start from the strongest pure white-box base estimator $\hat{Y}^{(1)} = f_1(X)$.
   - Measure its out-of-fold `Train` residual $r^{(1)} = Y_{\text{train}} - \hat{Y}^{(1)}$.
   - Diagnose the dominant structured component in $r^{(1)}$ (e.g., boundary bias, off-grid phase error, impulsive noise outliers, quadratic distortion, or cross-axis coupling) and fit a dedicated white-box residual stage $f_2(X, \hat{Y}^{(1)})$ with shrinkage factor $\eta \in (0, 1]$ calibrated on `Train` CV:
     $$\hat{Y}^{(2)}(X) = f_1(X) + \eta \, f_2\!\left(X, f_1(X)\right).$$
   - Verify via `run_eval.py --trial` that `Valid` NMSE drops monotonically before committing!
