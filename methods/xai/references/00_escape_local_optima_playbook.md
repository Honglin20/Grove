# 00 · Symptom-to-Paradigm Escape Playbook (Breaking White-Box Local Optima)

> [!IMPORTANT]
> **[ANTI-ANCHORING RULE — DIAGNOSTIC LENS ONLY, NEVER A CLOSED MENU]**
> 1. The files in `references/` are **ONLY an open diagnostic methodology and mathematical lens catalog—NEVER a closed list of allowed algorithms**!
> 2. **Code & `train` Tensor Physics Come First**: Always inspect the repository's actual forward signal flow, tensor dimensions, and empirical `train` residuals **BEFORE** consulting any external formula. If measured `train` data contradicts a textbook assumption (e.g., non-OFDM layout, non-stationary interference, task-specific forward operator), **discard the textbook template immediately** and derive from first principles!
> 3. **Go Beyond `references/`**: Actively combine first-principles mathematical derivation with open `WebSearch` (inverse problems, harmonic analysis, statistical estimation, physics-informed solvers) to invent domain-native algorithms **not listed anywhere in `references/`**.
> 4. **3-Split Scientific Firewall (`Train / Valid / Test`)**: Run all exploratory probes and constant calibrations **ONLY on `train`** (`valid` is reserved for Grove's objective evolutionary selection; `test` / `hidden_test_paths` is **100% sealed** as the authoritative final verdict!).

## 0. Six First-Principles Diagnostic Questions (Ask Data Before Picking Any Method!)

Before naming any algorithm, run a 5-second Python probe on `train` to answer six fundamental mathematical questions:
1. **Forward-Operator Linearity & Superposition**: Is the true mapping $X \mapsto Y$ linear, bilinear ($Y \approx H X$), rational ($Y \approx X / H$), or nonlinear? What is the exact forward equation implied by the repository's data generator or physics?
2. **Stationarity vs Boundary / Regime Shift**: Are second-order correlations shift-invariant (Toeplitz/circulant), boundary-asymmetric, or switching across discrete propagation regimes across samples?
3. **Intrinsic Subspace Dimensionality & Singular-Value Decay**: How rapidly do singular values decay along each tensor axis of `Y_train`? Where does clean signal energy separate from noise?
4. **Noise & Residual Distribution Law**: Are residuals white circularly-symmetric Gaussian, spatially/spectrally colored, heavy-tailed/impulsive ($\kappa > 4$), or amplitude/phase-dependent?
5. **Open-Loop vs Closed-Loop Identifiability**: Do unobserved coordinates carry structural constraints (finite alphabet, sparsity, constant modulus, rank-1 phase drift, PDE/physical conservation) that turn initial estimates into dense virtual observations?
6. **`M000` Neural Sensitivity (`J_x`, `H_ij`) & Worst-15% Slice**: Where does `M000` allocate degrees of freedom, and on which 15% of `train` samples does `M000` suffer its largest error?

---

## 1. First Principles: Why Single-Framework Tuning Always Plateaus

Every parametric signal-processing family $\mathcal{F} = \{f_\theta : \theta \in \Theta\}$ has an irreducible **structural approximation floor**:

$$\text{NMSE}(f_\theta) = \underbrace{\frac{\mathbb{E}\|Y - \mathbb{E}[Y \mid X]\|_2^2}{\mathbb{E}\|Y\|_2^2}}_{\text{Bayes Fundamental Floor}} + \underbrace{\inf_{f \in \mathcal{F}} \frac{\mathbb{E}\|\mathbb{E}[Y \mid X] - f(X)\|_2^2}{\mathbb{E}\|Y\|_2^2}}_{\text{Structural Paradigm Bias } \mathcal{B}(\mathcal{F})} + \underbrace{\mathcal{E}_{\text{est}}(\theta)}_{\text{Constant Calibration Gap}}$$

Once an algorithm has undergone 1–2 calibration/refinement steps (`deepen`), $\mathcal{E}_{\text{est}}(\theta) \approx 0$. Any remaining gap against the reference neural network `M000`—or any plateau across consecutive evaluations—is dominated by **Structural Paradigm Bias $\mathcal{B}(\mathcal{F})$**:
- Nudging a regularization scalar $\lambda \in [0.05, 0.08]$, changing window size $5 \to 7$, or tweaking damping $0.6 \to 0.65$ **cannot change $\mathcal{B}(\mathcal{F})$**.
- Only switching to an **orthogonal mathematical operator family** (whether derived from first principles, excavated via `WebSearch`, or adapted from diagnostic lenses across XAI's 7 operator axes) collapses $\mathcal{B}(\mathcal{F})$ by 0.5–5.0+ dB.

---

## 2. Open Symptom-to-Paradigm Escape Matrix (Examples & Launchpads, Not Limits!)

Before writing code in `genesis`, `paradigm_leap`, or `critic`, run a 5-second residual diagnostic strictly on `train` (never on `valid` or `hidden_test_paths`!) and map the dominant symptom to a fresh mathematical paradigm (or `WebSearch` for specialized solvers matching that exact symptom):

| Observed Residual Symptom on `train` | Mathematical Root Cause | STRICTLY FORBIDDEN Micro-Tweaks | Orthogonal White-Box Paradigm Escape |
| :--- | :--- | :--- | :--- |
| **1. High-SNR Saturation Floor**<br>Error curve flattens at high SNR ($\text{SNR} > 15\text{ dB}$); `M000` keeps improving while white-box hits an asymptote. | **Approximation / Truncation Bias**: Rank truncation too aggressive; single stationary covariance prior; diagonal/Neumann/CG matrix-inverse approximation; or unmodeled inter-carrier interference (ICI). | Nudging scalar ridge $\lambda$; adding 1–2 extra FIR taps; tweaking fixed truncation threshold. | **Exact Full-Precision Solvers (`02`, `03`)**:<br>• Replace approximate inverse with `complex128` **Exact Cholesky / SVD LMMSE** using **Noise-Debiased OAS Covariance**.<br>• Upgrade stationary prior to **Multi-Cluster `GMM-MMSE`** (`bayesian_mixture`).<br>• Model off-diagonal Doppler ICI via **Banded Subspace / Cavity-EP** (`iterative_loop`). |
| **2. Boundary / Edge Ripple & Slow Spectral Decay**<br>U-shaped error across subcarriers $f \in \{0, N_f-1\}$ or boundary symbols $t \in \{0, N_t-1\}$; slow $1/k$ energy decay in 2D FFT. | **Dirichlet Sinc Leakage & Gibbs Phenomenon**: Non-integer multipath delays ($\tau \notin \mathbb{Z}\Delta\tau$) and fractional Doppler shifts break DFT periodicity, leaking energy across all FFT bins as $\frac{\sin(\pi N \delta)}{\sin(\pi \delta)}$. | Tweaking Hann/Hamming/Tukey window roll-off; zero-padding FFT size $N \to 2N$; ad-hoc edge padding heuristics. | **Optimal Bandlimited Subspaces (`02` · `spectral_basis`)**:<br>• Project directly onto **2D Discrete Prolate Spheroidal Sequences (DPSS / Slepian Basis)** (Zemen & Mecklenbräuker), suppressing leakage by 15–25 dB.<br>• Or use **2D DCT-II / Chebyshev** even-symmetric bases ($\mathcal{O}(1/k^2)$ decay) or **Noise-Debiased Data-Driven KLT** (`subspace_svd`). |
| **3. Multi-Modal / Regime-Switching Errors**<br>Sample-level NMSE histogram on `train` is bimodal or wide (e.g., LOS vs NLOS, low vs high delay spread, static vs high-mobility). | **Jensen's Single-Prior Averaging Penalty**: A single global covariance matrix $\bar{\mathbf{C}}_h = \sum_k \pi_k \mathbf{C}_k$ blurs narrowband/static samples and under-fits wideband/fast samples. | Re-fitting one global kernel bandwidth or single scalar SNR multiplier. | **Hierarchical Bayesian Mixture (`01`, `02` · `bayesian_mixture`)**:<br>• **Exact `GMM-MMSE`** (Fesl & Utschick): Softmax log-likelihood responsibilities $\gamma_k(\mathbf{y})$ over $K$ regime covariances.<br>• **SNR & Coherence-Manifold Bank**: Analytically estimate instantaneous $(\hat{\sigma}^2, \hat{\tau}_{\text{rms}}, \hat{f}_d)$ per sample to synthesize exact sample-specific Wiener kernels. |
| **4. Pilot-Scarcity & Open-Loop Floor**<br>Error at data REs far from pilots is $3\times$–$10\times$ higher than at pilot REs; fast channel fading varies faster than pilot spacing. | **Open-Loop Information Bottleneck**: Pilot-only estimators discard 85%–95% of the received grid energy, ignoring finite-constellation / structural priors on data symbols. | Changing 2D spline/bilinear interpolation weights between sparse pilots. | **Closed-Loop Virtual Pilots (`03` · `iterative_loop`)**:<br>• **Iterative Data-Aided `JCEDD` / EM**: Compute soft symbol posterior mean $\bar{x}_{f,t}$ and variance $V_{x,f,t}$, turning ALL grid REs into reliability-weighted virtual pilots $(\sigma^2 + |\hat{h}|^2 V_x)^{-1}$ while propagating $\sigma_{\text{eff}}^2 = \sigma^2 + \sigma_h^2 \mathbb{E}[\|x\|^2]$.<br>• **Damped Expectation Propagation (`EP`)** or **Divergence-Free `OAMP`**. |
| **5. Spatial / Inter-Stream / Adjacent-Subcarrier Colored Residuals**<br>Off-diagonal entries of empirical residual covariance $\hat{\mathbf{R}}_{ee} = \frac{1}{N}\sum \mathbf{e}\mathbf{e}^H$ are large ($\|\text{offdiag}(\hat{\mathbf{R}}_{ee})\|_F / \|\hat{\mathbf{R}}_{ee}\|_F > 0.2$). | **White-Noise Mis-Specification**: Assuming $\mathbf{R}_{uu} = \sigma^2 \mathbf{I}$ (MRC / scalar-noise LMMSE) fails under co-channel interference, multi-stream crosstalk, or correlated hardware/ICI distortion. | Scaling scalar noise variance $\hat{\sigma}^2 \leftarrow \alpha \hat{\sigma}^2$. | **Colored Whitening & Multi-Kronecker Solvers (`02`, `03` · `cov_shrinkage`)**:<br>• **Subband/Subcarrier `MMSE-IRC`**: Whiten observations by $\hat{\mathbf{R}}_{uu}^{-1/2}$ estimated from pilot residuals with OAS shrinkage.<br>• **Van Loan–Pitsianis Multi-Kronecker Sum** $\mathbf{R} = \sum_{k=1}^r \sigma_k \mathbf{R}_f^{(k)} \otimes \mathbf{R}_t^{(k)}$. |
| **6. Heavy-Tailed / Impulsive / Clipping Outliers**<br>Residual kurtosis $\kappa > 4.5$; worst 5% of REs or frames contribute $>35\%$ of total MSE (ADC clipping, quantization, burst interference). | **Gaussian $\ell_2$ Fragility**: Quadratic loss gives unbounded linear influence $\psi(e) = e$ to corrupted REs, distorting global subspace/channel projections. | Post-hoc hard-clipping of the final output tensor. | **Robust M-Estimation & Student-$t$ Precision (`03` · `robust_stat`)**:<br>• **Student-$t$ `IRLS`** inside the subspace/LMMSE Gram matrix with latent weights $w_i = \frac{\nu + 2}{\nu + \|e_i\|^2 / \hat{\sigma}^2}$.<br>• **Complex Huber / Cauchy Weighted Projection** down-weighting corrupted pilots/REs before inversion. |
| **7. Amplitude Compression, Phase Drift (CPE), or Finite-Alphabet Loss**<br>Complex scatter of $Y_{\text{train}}$ vs $\hat{Y}$ shows radial gain droop at high $\|Y\|$, common phase rotation across $t$, or unexploited discrete QAM clustering. | **Linearity Ceiling**: Linear filters cannot invert PA saturation (AM/AM, AM/PM), track symbol-wise phase noise $\phi_t$, or execute Bayes-optimal discrete-alphabet denoising. | Increasing linear filter rank or dimension. | **Analytical Nonlinear Physics (`01`, `03` · `analytic_nonlinear`)**:<br>• **Bussgang Distortion Inversion** & odd-order memoryless/Volterra polynomial basis ($z\|z\|^{2p}$).<br>• **Decision-Directed CPE Phase Tracker** $\hat{\phi}_t = \arg\sum_f y_{f,t}^* \hat{h}_{f,t}\bar{x}_{f,t}$.<br>• **Exact Log-Sum-Exp Constellation Posterior Denoiser** $\eta_{\text{MMSE}}(r, \tau^2)$. |

---

## 3. Fast 10-Second `train`-Only Residual Forensics Template

Run an inline probe on `train` batches to quantify which of the 7 regimes dominates the gap between your white-box candidate and `M000`:

```python
import torch

@torch.no_grad()
def diagnose_train_residuals(y_true: torch.Tensor, y_wb: torch.Tensor, y_m000: torch.Tensor | None = None) -> dict:
    """
    y_true, y_wb: complex or real tensors of shape (B, ..., Nf, Nt) on TRAIN split ONLY.
    Returns objective symptoms mapping directly to the Escape Matrix.
    """
    # Convert real/imag last-dim or pair-channel tensors to complex128 if appropriate
    err = (y_true - y_wb).to(torch.complex128 if y_true.is_complex() else torch.float64)
    sig_pow = y_true.abs().square().to(torch.float64)
    err_pow = err.abs().square()

    total_nmse = (err_pow.sum() / sig_pow.sum().clamp_min(1e-15)).item()
    per_sample_nmse = err_pow.flatten(1).sum(1) / sig_pow.flatten(1).sum(1).clamp_min(1e-15)

    # 1. Edge-vs-center spectral leakage indicator (along last two grid axes Nf, Nt)
    if err_pow.ndim >= 3 and err_pow.shape[-2] >= 8:
        nf = err_pow.shape[-2]
        edge_f = torch.cat([err_pow[..., :2, :], err_pow[..., -2:, :]], dim=-2).mean().item()
        mid_f = err_pow[..., nf // 4 : 3 * nf // 4, :].mean().item()
        edge_ripple_ratio = edge_f / max(mid_f, 1e-15)
    else:
        edge_ripple_ratio = 1.0

    # 2. Heavy-tail / outlier share (fraction of total squared error caused by worst 5% samples)
    k5 = max(1, int(0.05 * per_sample_nmse.numel()))
    top5_share = (torch.topk(err_pow.flatten(1).sum(1), k5).values.sum() / err_pow.sum().clamp_min(1e-15)).item()
    std_e = err_pow.mean().sqrt().clamp_min(1e-15)
    kurtosis = ((err.abs() / std_e).pow(4).mean()).item()

    # 3. Colored coupling ratio across feature/spatial/subcarrier slices
    flat_e = err.reshape(err.shape[0], -1)
    d = min(64, flat_e.shape[1])
    cov_e = (flat_e[:, :d].conj().T @ flat_e[:, :d]) / max(1, flat_e.shape[0])
    diag_e = torch.diag(torch.diag(cov_e))
    colored_ratio = (torch.linalg.norm(cov_e - diag_e) / torch.linalg.norm(cov_e).clamp_min(1e-15)).item()

    report = {
        "train_nmse": total_nmse,
        "train_nmse_db": 10.0 * torch.log10(torch.tensor(max(total_nmse, 1e-15))).item(),
        "edge_ripple_ratio": round(edge_ripple_ratio, 3),       # > 1.35 => Jump to 2D DPSS/Slepian or DCT/KLT!
        "top5_outlier_share": round(top5_share, 3),             # > 0.25 => Jump to Student-t IRLS or GMM-MMSE!
        "residual_kurtosis": round(kurtosis, 3),                # > 4.0  => Non-Gaussian / impulsive / multi-regime!
        "colored_coupling_ratio": round(colored_ratio, 3),      # > 0.20 => Jump to MMSE-IRC / Full or Multi-Kronecker!
        "p90_over_median_nmse": round(
            (torch.quantile(per_sample_nmse, 0.90) / torch.quantile(per_sample_nmse, 0.50).clamp_min(1e-15)).item(), 3
        ),                                                      # > 3.5  => Jump to multi-cluster GMM-MMSE!
    }
    if y_m000 is not None:
        m0_err = (y_true - y_m000).abs().square().to(torch.float64)
        m0_sample = m0_err.flatten(1).sum(1) / sig_pow.flatten(1).sum(1).clamp_min(1e-15)
        # Samples where M000 beats white-box most strongly reveal missing physical mechanism!
        gap_ratio = per_sample_nmse / m0_sample.clamp_min(1e-15)
        report["median_wb_over_m000"] = round(torch.median(gap_ratio).item(), 3)
        report["p90_wb_over_m000"] = round(torch.quantile(gap_ratio, 0.90).item(), 3)
    return report
```

---

## 4. True Mechanism Unification (`synthesis`) vs Forbidden Output Averaging

When dispatched in `synthesis` mode between Anchor `A` and Orthogonal Partner `B`:
- **STRICTLY FORBIDDEN**: `y_hat = w * model_A(x) + (1.0 - w) * model_B(x)` (or frequency-bin linear blending of two independent black-box-like pipelines). Convex combinations only interpolate variance; they **never** fix phase errors, never sharpen subspaces, and bloat AST complexity for marginal $<0.05\text{ dB}$ gain.
- **TRUE MATHEMATICAL UNIFICATION** composes the *internal physical operators* of `A` and `B` into a single coherent probabilistic solver:
  1. **Optimal Basis $\circ$ Bayesian Mixture**: Project raw observations onto Partner `A`'s leakage-free **2D DPSS / Slepian subspace** $\mathbf{z} = \mathbf{\Psi}^H \mathbf{y}$, then evaluate Partner `B`'s **Multi-Cluster `GMM-MMSE` responsibilities and exact Cholesky posteriors** directly in the low-dimensional Slepian coordinate space ($\dim D \ll N_f N_t$, both faster and vastly better conditioned!).
  2. **IRC Colored Whitening $\circ$ Closed-Loop Virtual Pilots**: Use Partner `A`'s **OAS-shrunk `MMSE-IRC` residual covariance** $\hat{\mathbf{R}}_{uu}^{-1/2}$ to whiten spatial/inter-carrier interference first, then run Partner `B`'s **Data-Aided Soft Virtual Pilot `JCEDD` / Cavity-`EP` loop** in the whitened domain with exact post-whitening SINR variances.
  3. **Robust Student-$t$ Weights $\circ$ Exact Kronecker/Subspace Solve**: Inject Partner `A`'s **IRLS outlier precision matrix** $\mathbf{W}^{(t)} = \text{diag}(w_i^{(t)})$ directly into Partner `B`'s **Weighted Subspace / Kronecker Gram Equation** $(\mathbf{\Psi}^H \mathbf{W}^{(t)} \mathbf{\Psi} + \hat{\sigma}^2 \mathbf{\Lambda}^{-1})\hat{\boldsymbol{\theta}} = \mathbf{\Psi}^H \mathbf{W}^{(t)} \mathbf{y}$.
  4. **Bussgang / CPE Nonlinear Front-End $\circ$ Joint Delay-Doppler Wiener Back-End**: Alternate symbol-by-symbol **CPE phase de-rotation & Bussgang nonlinear de-compression** with **full-grid Kronecker / KLT LMMSE filtering** inside a 3-iteration coordinate-ascent EM loop.

---

## 5. Clean-Slate `paradigm_leap` Protocol (`ast_novelty >= min_leap_novelty`)

When dispatched in `paradigm_leap` mode:
1. Your Git worktree is checked out from clean `M000` `HEAD` so old plateaued code does not anchor your design.
2. Read the `avoid_ids` list in your brief: **do not re-implement the same basis + same solver + same one-shot pipeline** with renamed variables—`cand_gate.py` computes normalized AST structural distance against `avoid_ids` and rejects disguised clones (`ast_novelty < min_leap_novelty`).
3. Switch **at least two primary operator axes** simultaneously (e.g., from `cov_shrinkage` one-shot FFT Wiener $\to$ `spectral_basis` 2D Slepian projection + `iterative_loop` closed-loop soft virtual pilots + `robust_stat` Student-$t$ IRLS).
