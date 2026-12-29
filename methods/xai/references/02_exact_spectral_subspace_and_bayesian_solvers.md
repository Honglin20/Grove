# 02 · Exact Spectral, Subspace, Kronecker & Bayesian White-Box Solvers

> [!IMPORTANT]
> **[ANTI-ANCHORING RULE — DIAGNOSTIC LENS ONLY, NEVER A CLOSED MENU]**
> The linear, spectral, subspace, and mixture-Bayesian building blocks below are **open mathematical primitives, NOT a closed catalog of allowed methods**! Always test whether your repository's `train` tensors actually exhibit bandlimited delay-Doppler support, Kronecker separability, or multi-modal Gaussian clusters before adopting them—and freely invent task-specific bases (wavelets, spherical harmonics, Hankel/Vandermonde/Prony/ESPRIT super-resolution, PDE Green's functions, spline/RKHS operators via `WebSearch` + first principles) whenever data physics demands it!

## 1. Why Exact `complex128` / `float64` Solvers Beat Iterative Hardware Approximations

Embedded baseband chips rely on 2-term Neumann series, diagonal approximations, or 2-step Conjugate Gradient in `float16`, hitting severe condition-number error floors whenever $\kappa(\mathbf{C}_h / \sigma^2) > 10^3$ (high SNR or oversampled bandlimited grids).

In **XAI**, accuracy (`NMSE`) is the primary scientific objective and modern CPUs/GPUs solve batched $64\times 64$ to $512\times 512$ Hermitian linear systems via exact **Cholesky / Eigendecomposition / SVD** (`torch.linalg.cholesky_ex`, `torch.linalg.solve`, `torch.linalg.eigh`, `torch.linalg.svd`) in milliseconds:
- **Always upcast Gram matrices, covariances, and inversions to `torch.complex128` (or `torch.float64`)**, apply explicit Hermitian symmetrization $\mathbf{H} \leftarrow \frac{1}{2}(\mathbf{H} + \mathbf{H}^H)$, and cast back to the model's output dtype only at the final return statement.

---

## 2. Noise-Debiased Empirical Covariance + Oracle Approximating Shrinkage (OAS) + Exact LMMSE

### 2.1 Mathematical Formulation
Suppose on `train` (or across subbands/antennas/frames within a sample) we observe $N$ zero-mean vectors $\mathbf{z}_n = \mathbf{h}_n + \mathbf{w}_n \in \mathbb{C}^P$ with sample covariance $\hat{\mathbf{S}} = \frac{1}{N}\sum_{n=1}^N \mathbf{z}_n \mathbf{z}_n^H$ and known/estimated noise covariance $\mathbf{\Sigma}_w = \sigma_w^2 \mathbf{I}_P$.

1. **Oracle Approximating Shrinkage (OAS, Chen, Wiesel, Eldar & Hero, *IEEE TSP 2010*)**:
   Finite-$N$ sample eigenvalues spread artificially (Marchenko–Pastur distortion). Shrinking toward isotropic target $\mathbf{F} = \frac{\text{tr}(\hat{\mathbf{S}})}{P}\mathbf{I}_P$:
   - For **real Gaussian** $\mathbf{z}_n \in \mathbb{R}^P$:
     $$\hat{\rho}_{\text{OAS}}^{\mathbb{R}} = \min\!\left(1, \; \frac{(1 - 2/P)\,\text{tr}(\hat{\mathbf{S}}^2) + \text{tr}^2(\hat{\mathbf{S}})}{(N + 1 - 2/P)\left[\text{tr}(\hat{\mathbf{S}}^2) - \frac{\text{tr}^2(\hat{\mathbf{S}})}{P}\right]}\right)$$
   - For **circularly-symmetric complex Gaussian** $\mathbf{z}_n \in \mathbb{C}^P$ (double real degrees of freedom):
     $$\hat{\rho}_{\text{OAS}}^{\mathbb{C}} = \min\!\left(1, \; \frac{(1 - 1/P)\,\text{tr}(\hat{\mathbf{S}}^2) + \text{tr}^2(\hat{\mathbf{S}})}{(N + 1 - 1/P)\left[\text{tr}(\hat{\mathbf{S}}^2) - \frac{\text{tr}^2(\hat{\mathbf{S}})}{P}\right]}\right)$$
   $$\hat{\mathbf{S}}_{\text{OAS}} = (1 - \hat{\rho}_{\text{OAS}})\,\hat{\mathbf{S}} + \hat{\rho}_{\text{OAS}} \frac{\text{tr}(\hat{\mathbf{S}})}{P}\mathbf{I}_P$$

2. **Noise Debiasing & PSD Eigenvalue Flooring**:
   Subtract observation noise covariance and project onto the Hermitian Positive Semi-Definite (PSD) cone:
   $$\hat{\mathbf{S}}_{\text{OAS}} - \mathbf{\Sigma}_w = \mathbf{U}\text{diag}(\boldsymbol{\lambda})\mathbf{U}^H \implies \hat{\mathbf{C}}_h = \mathbf{U}\,\text{diag}\!\left(\max(\boldsymbol{\lambda}, \epsilon_{\text{floor}})\right)\mathbf{U}^H$$

3. **Exact Pilot-to-Full-Grid Cholesky LMMSE & Posterior Error Variance**:
   Given noisy pilot LS estimates $\hat{\mathbf{h}}_{\text{LS},p} = \mathbf{h}_p + \mathbf{w}_p$ with diagonal pilot noise covariance $\mathbf{\Sigma}_{w,p} = \hat{\sigma}^2 \mathbf{D}_p^{-1}$:
   $$\mathbf{K} = \hat{\mathbf{C}}_{h,\text{full},p}\left(\hat{\mathbf{C}}_{h,pp} + \mathbf{\Sigma}_{w,p}\right)^{-1}, \qquad \hat{\mathbf{h}}_{\text{LMMSE}} = \bar{\mathbf{h}} + \mathbf{K}\left(\hat{\mathbf{h}}_{\text{LS},p} - \bar{\mathbf{h}}_p\right)$$
   $$\boldsymbol{\sigma}_{h,\text{post}}^2 = \text{diag}\!\left(\hat{\mathbf{C}}_{h,\text{full}} - \mathbf{K}\,\hat{\mathbf{C}}_{h,p,\text{full}}\right)$$
   *(Never discard $\boldsymbol{\sigma}_{h,\text{post}}^2$! Passing $\sigma_{h,i}^2$ into downstream equalization/soft-demapping boosts effective noise variance to $\sigma_{\text{eff},i}^2 = \hat{\sigma}^2 + \sigma_{h,i}^2 \mathbb{E}[|x|^2]$, preventing overconfident LLR/symbol errors far from pilots!)*

### 2.2 GPU-Vectorized PyTorch Implementation
```python
import torch

def oas_debiased_psd_covariance(
    Z: torch.Tensor,
    noise_var: float | torch.Tensor = 0.0,
    eig_floor: float = 1e-7,
) -> torch.Tensor:
    """
    Z: (N, P) complex or real zero-mean observations.
    Returns (P, P) noise-debiased Hermitian PSD covariance in complex128 / float64.
    """
    is_cplx = Z.is_complex()
    Z64 = Z.to(torch.complex128 if is_cplx else torch.float64)
    N, P = Z64.shape
    S = (Z64.conj().T @ Z64) / max(1, N)
    S = 0.5 * (S + S.conj().T)

    tr_S = torch.real(torch.trace(S))
    tr_S2 = torch.real(torch.sum(S * S.conj()))  # tr(S^2) for Hermitian S
    denom_core = tr_S2 - (tr_S * tr_S) / P

    if P > 1 and denom_core > 1e-18:
        c_dof = (1.0 - 1.0 / P) if is_cplx else (1.0 - 2.0 / P)
        num = c_dof * tr_S2 + tr_S * tr_S
        den = (N + c_dof) * denom_core
        rho = torch.clamp(num / den, 0.0, 1.0)
    else:
        rho = torch.tensor(1.0, dtype=torch.float64, device=Z.device)

    eye = torch.eye(P, dtype=S.dtype, device=S.device)
    S_oas = (1.0 - rho) * S + rho * (tr_S / P) * eye
    C_raw = S_oas - noise_var * eye
    C_raw = 0.5 * (C_raw + C_raw.conj().T)

    evals, evecs = torch.linalg.eigh(C_raw)
    scale_floor = eig_floor * torch.clamp(evals.max(), min=1e-12)
    evals_psd = torch.clamp(evals, min=scale_floor)
    return (evecs * evals_psd.unsqueeze(0)) @ evecs.conj().T
```

---

## 3. Van Loan–Pitsianis Multi-Kronecker Covariance Decomposition

For a 2D frequency-time (or space-frequency) grid of size $N_f \times N_t$, a full $(N_f N_t) \times (N_f N_t)$ covariance has $N_f^2 N_t^2$ parameters, whereas a naive rank-1 separable Kronecker model $\mathbf{R}_f \otimes \mathbf{R}_t$ fails whenever distinct multipath clusters have coupled delay-Doppler profiles (e.g., an indoor slow cluster + a vehicular high-Doppler cluster).

**Van Loan & Pitsianis (1993) Multi-Kronecker SVD** decomposes any covariance $\mathbf{R} \in \mathbb{C}^{(N_f N_t)\times(N_f N_t)}$ into the optimal $r$-term Kronecker sum in Frobenius norm:

$$\mathbf{R} \approx \mathbf{R}^{(r)} = \sum_{k=1}^{r} \sigma_k \, \mathbf{R}_f^{(k)} \otimes \mathbf{R}_t^{(k)}$$

### Vectorized PyTorch Decomposition & Fast Kronecker Filtering
```python
def multi_kronecker_decompose(R: torch.Tensor, Nf: int, Nt: int, rank: int = 2) -> torch.Tensor:
    """
    Project full (Nf*Nt, Nf*Nt) covariance R onto its optimal rank-r Van Loan-Pitsianis Kronecker sum.
    Dramatically denoises empirical covariance while preserving coupled delay-Doppler clusters (rank=2..4).
    """
    R64 = R.to(torch.complex128 if R.is_complex() else torch.float64)
    # Block-rearrange (Nf, Nt, Nf, Nt) -> (Nf, Nf, Nt, Nt) -> (Nf^2, Nt^2)
    R_perm = R64.reshape(Nf, Nt, Nf, Nt).permute(0, 2, 1, 3).reshape(Nf * Nf, Nt * Nt)
    U, S, Vh = torch.linalg.svd(R_perm, full_matrices=False)

    R_rec = torch.zeros_like(R64)
    for k in range(min(rank, S.numel())):
        Rf_k = U[:, k].reshape(Nf, Nf)
        Rt_k = Vh[k, :].conj().reshape(Nt, Nt)  # conj reverses V^H back to factor B
        R_rec = R_rec + S[k] * torch.kron(Rf_k, Rt_k)

    R_rec = 0.5 * (R_rec + R_rec.conj().T)
    evals, evecs = torch.linalg.eigh(R_rec)
    evals = torch.clamp(evals, min=1e-7 * evals.max().clamp_min(1e-12))
    return (evecs * evals.unsqueeze(0)) @ evecs.conj().T
```

**Fast $\mathcal{O}(N_f^3 + N_t^3)$ Full-Grid Separable `A-MMSE` Solve (when $r=1$ on full grid)**:
If $\mathbf{C}_h = \mathbf{C}_f \otimes \mathbf{C}_t$ with eigendecompositions $\mathbf{C}_f = \mathbf{U}_f \text{diag}(\boldsymbol{\alpha}) \mathbf{U}_f^H$ and $\mathbf{C}_t = \mathbf{U}_t \text{diag}(\boldsymbol{\beta}) \mathbf{U}_t^H$, then for per-sample noise variance $\hat{\sigma}_b^2$ on batch $b$, the exact $(N_f N_t)\times(N_f N_t)$ LMMSE filter requires **zero large matrix inversion**:

$$\hat{\mathbf{H}}_b = \mathbf{U}_f \left[ \frac{\boldsymbol{\alpha}\boldsymbol{\beta}^T}{\boldsymbol{\alpha}\boldsymbol{\beta}^T + \hat{\sigma}_b^2} \odot \left(\mathbf{U}_f^H \mathbf{Y}_b \mathbf{U}_t^*\right) \right] \mathbf{U}_t^T$$

---

## 4. 2D Discrete Prolate Spheroidal Sequences (DPSS / Slepian Basis) & DCT Subspaces

### 4.1 Why Slepian / DPSS Crushes DFT Spectral Leakage by 10–25 dB
In OFDM/wireless channels, multipath delays $\tau_\ell \in [0, \tau_{\max}]$ and Doppler shifts $\nu_\ell \in [-f_{d,\max}, f_{d,\max}]$ are **continuous real numbers**, not integer multiples of $1/(N_f \Delta f)$ or $1/(N_t \Delta t)$.
- In a 2D FFT/DFT basis, a single fractional path leaks across all $N_f$ bins with slow Dirichlet decay $\mathcal{O}(1/N_f)$, causing severe boundary ringing and high truncation floors.
- **Slepian / DPSS sequences** (Slepian 1978; Zemen & Mecklenbräuker, *IEEE TWC 2005*) are the unique orthogonal vectors on a finite aperture $\{0, \dots, N-1\}$ that **maximize energy concentration inside normalized passband $[-W, W]$**:
  $$\mathbf{C}_W \mathbf{u}_d = \lambda_d \mathbf{u}_d, \qquad [\mathbf{C}_W]_{m,n} = \frac{\sin(2\pi W (m - n))}{\pi (m - n)}, \quad [\mathbf{C}_W]_{n,n} = 2W$$
- **Causal One-Sided Delay Passband $[0, W_\tau]$**: Multipath excess delays are causal ($\tau \in [0, \tau_{\max}]$) rather than symmetric $[-\tau_{\max}, \tau_{\max}]$! Shift a half-bandwidth Slepian basis ($W = \frac{1}{2}\tau_{\max}\Delta f$) to center frequency $+\frac{1}{2}W_\tau$:
  $$\psi_{f,d}[m] = e^{-j 2\pi (W_\tau / 2) m} \, u_d^{(N_f, W_\tau / 2)}[m], \qquad d = 0, \dots, D_f - 1, \quad D_f = \lceil N_f W_\tau \rceil + 2$$
  Using one-sided causal Slepian modulation **cuts the required subspace dimension $D_f$ in half** ($2\times$ higher denoising gain!) compared to symmetric $[-W_\tau, W_\tau]$!

### 4.2 Pure PyTorch Commuting-Tridiagonal DPSS Generator & 2D Slepian MMSE Solver
Directly calling `eigh` on $\mathbf{C}_W$ loses eigenvector orthogonality because top eigenvalues cluster at $1 - 10^{-15}$. Instead, **Grünbaum's commuting tridiagonal matrix $\mathbf{T}_W$** shares the exact eigenvectors of $\mathbf{C}_W$ with well-separated simple eigenvalues:

```python
import math
import torch

def dpss_basis_1d(
    N: int,
    half_bw: float,
    K_max: int | None = None,
    center_freq: float = 0.0,
    device: torch.device | None = None,
) -> tuple[torch.Tensor, torch.Tensor]:
    """
    Exact Grünbaum tridiagonal DPSS / Slepian basis in pure PyTorch float64/complex128.
    - half_bw: normalized half-bandwidth W in (0, 0.5), so passband width is 2*W.
      (For causal delay [0, W_tau], pass half_bw = W_tau / 2 and center_freq = -W_tau / 2.)
    Returns:
      basis: (N, K) complex128 (if center_freq != 0) or float64 orthonormal columns
      conc:  (K,) float64 exact spectral concentration eigenvalues lambda_d in (0, 1]
    """
    W = float(max(1e-4, min(0.499, half_bw)))
    K = min(N, K_max if K_max is not None else (int(math.ceil(2.0 * N * W)) + 3))
    n = torch.arange(N, dtype=torch.float64, device=device)

    # Grünbaum commuting tridiagonal matrix (strictly separated eigenvalues!)
    diag = ((0.5 * (N - 1) - n) ** 2) * math.cos(2.0 * math.pi * W)
    off = 0.5 * (n[:-1] + 1.0) * (N - 1.0 - n[:-1])
    T = torch.diag(diag) + torch.diag(off, 1) + torch.diag(off, -1)

    _, evecs = torch.linalg.eigh(T)
    U = torch.flip(evecs[:, -K:], dims=[1])  # Descending concentration order

    # Sign convention & exact concentration eigenvalues lambda_d = u_d^T C_W u_d
    diff = n.unsqueeze(1) - n.unsqueeze(0)
    C_W = torch.where(
        diff == 0,
        torch.full_like(diff, 2.0 * W),
        torch.sin(2.0 * math.pi * W * diff) / (math.pi * diff),
    )
    conc = torch.einsum("nk,nm,mk->k", U, C_W, U).clamp(1e-12, 1.0)

    if abs(center_freq) > 1e-12:
        phase = torch.exp(1j * 2.0 * math.pi * center_freq * n).to(torch.complex128)
        U = phase.unsqueeze(1) * U.to(torch.complex128)
    return U, conc


def slepian_2d_mmse_interpolate(
    y_pilots: torch.Tensor,
    pilot_idx: torch.Tensor,
    Psi_2d: torch.Tensor,
    prior_weights: torch.Tensor,
    sigma2: torch.Tensor,
) -> tuple[torch.Tensor, torch.Tensor]:
    """
    Exact Bayesian 2D Slepian Subspace MMSE Estimator on arbitrary pilot positions.
    - y_pilots:      (B, Np) complex noisy pilot observations
    - pilot_idx:     (Np,) long flat indices into Nf * Nt grid
    - Psi_2d:        (M, D) complex128 2D Kronecker Slepian basis kron(Psi_f, Psi_t)
    - prior_weights: (D,) float64 prior energy per Slepian mode
    - sigma2:        (B,) float64 per-sample noise variance
    Returns:
      h_hat:         (B, M) complex128 full-grid estimate
      h_post_var:    (B, M) float64 per-RE posterior channel estimation variance!
    """
    y64 = y_pilots.to(torch.complex128)
    Psi_p = Psi_2d[pilot_idx]                                  # (Np, D)
    G = Psi_p.conj().T @ Psi_p                                 # (D, D)
    rhs = y64 @ Psi_p.conj()                                   # (B, D)

    inv_prior = (1.0 / prior_weights.clamp_min(1e-12)).to(torch.float64)
    reg = sigma2.unsqueeze(-1) * inv_prior.unsqueeze(0)        # (B, D)
    A = G.unsqueeze(0) + torch.diag_embed(reg.to(G.dtype))     # (B, D, D)

    theta_hat = torch.linalg.solve(A, rhs.unsqueeze(-1)).squeeze(-1)  # (B, D)
    h_hat = theta_hat @ Psi_2d.T                                      # (B, M)

    # Exact per-RE posterior channel error variance: sigma2 * diag(Psi_2d @ A^{-1} @ Psi_2d^H)
    A_inv_PsiH = torch.linalg.solve(A, Psi_2d.conj().T.unsqueeze(0).expand(A.shape[0], -1, -1))
    h_post_var = sigma2.unsqueeze(-1) * torch.real(torch.sum(Psi_2d.T.unsqueeze(0) * A_inv_PsiH, dim=1))
    return h_hat, h_post_var.clamp_min(0.0)
```

### 4.3 Orthonormal DCT-II Basis Alternative
When signal profiles are smooth and real/complex non-oscillatory across an axis (e.g., spatial envelope, power profile, or zero-centered carrier phase), **orthonormal DCT-II** $D_{k,n} = c_k \cos\!\left(\frac{\pi (2n+1) k}{2N}\right)$ enforces zero-slope Neumann boundary symmetry, achieving $\mathcal{O}(1/k^2)$ spectral decay without FFT wrap-around jumps.

---

## 5. Multi-Component Conditionally-Gaussian (`GMM-MMSE`) Exact Estimator

Following **Fesl, Joham & Utschick (*IEEE TSP 2023/2024*)**, when observations come from a multi-regime distribution (varying delay spreads, Doppler speeds, LOS angles, or spatial clusters), construct $K$ physical regime covariances $\{\mathbf{C}_1, \dots, \mathbf{C}_K\}$ with prior weights $\{\pi_1, \dots, \pi_K\}$ ($\sum_k \pi_k = 1$).

### 5.1 Compact White-Box Construction of $\{\mathbf{C}_k\}_{k=1}^K$ (Respecting `max_whitebox_params`)
Never paste huge hardcoded weight tensors into Python source! Instead, generate $\{\mathbf{C}_k\}_{k=1}^K$ cleanly from **parametric physical propagation laws** using only $2$–$3$ calibrated physical constants per cluster (e.g., $K=6$ clusters $\times 3$ constants $= 18 \ll 64$ `max_whitebox_params`):
- **Exponential / Uniform Multipath Delay Kernel**:
  $$[\mathbf{R}_f(\tau_{\text{rms}}, \bar{\tau})]_{m,n} = \frac{e^{-j 2\pi \bar{\tau} (m-n)\Delta f}}{1 + j 2\pi \tau_{\text{rms}} (m-n)\Delta f}$$
- **Jakes / Clarke Bessel Doppler Kernel** (or Gaussian Doppler spectrum):
  $$[\mathbf{R}_t(f_d)]_{p,q} = J_0\!\left(2\pi f_d (p - q)\Delta t\right) \quad \text{or} \quad \exp\!\left(-2\pi^2 \sigma_d^2 (p - q)^2 \Delta t^2\right)$$

### 5.2 Exact Vectorized `GMM-MMSE` Inference (Complex $\mathcal{CN}$ & Real $\mathcal{N}$)
```python
def gmm_mmse_predict(
    y_obs: torch.Tensor,
    C_full_p: torch.Tensor,
    C_pp: torch.Tensor,
    log_pi: torch.Tensor,
    sigma2: torch.Tensor,
) -> torch.Tensor:
    """
    Exact Bayes-optimal GMM-MMSE estimator (Fesl & Utschick, IEEE TSP 2023/2024).
    - y_obs:    (B, Np) zero-mean complex or real pilot observations
    - C_full_p: (K, M, Np) cross-covariances for K physical clusters
    - C_pp:     (K, Np, Np) pilot auto-covariances for K physical clusters
    - log_pi:   (K,) log prior probabilities
    - sigma2:   (B,) per-sample noise variance
    Returns:
      h_mmse:   (B, M) exact posterior mean sum_k gamma_k(y) * h_hat_k(y)
    """
    is_cplx = y_obs.is_complex()
    dt = torch.complex128 if is_cplx else torch.float64
    y = y_obs.to(dt)                                           # (B, Np)
    B, Np = y.shape
    K = C_pp.shape[0]
    eye = torch.eye(Np, dtype=dt, device=y.device)

    # Sigma_{y,k,b} = C_{pp,k} + sigma2_b * I  -> shape (B, K, Np, Np)
    Sigma_y = C_pp.to(dt).unsqueeze(0) + sigma2.to(torch.float64).view(B, 1, 1, 1) * eye.view(1, 1, Np, Np)
    L, _ = torch.linalg.cholesky_ex(0.5 * (Sigma_y + Sigma_y.conj().transpose(-1, -2)))

    # Solve Sigma_y^{-1} y via Cholesky
    y_bk = y.unsqueeze(1).expand(B, K, Np).unsqueeze(-1)       # (B, K, Np, 1)
    alpha = torch.cholesky_solve(y_bk, L).squeeze(-1)          # (B, K, Np)

    # Exact Gaussian log-likelihood (Complex CN has factor 1.0; Real N has factor 0.5)
    scale = 1.0 if is_cplx else 0.5
    logdet = 2.0 * torch.sum(torch.log(torch.real(torch.diagonal(L, dim1=-2, dim2=-1)).clamp_min(1e-15)), dim=-1)
    quad = torch.real(torch.sum(y.unsqueeze(1).conj() * alpha, dim=-1))
    log_post = log_pi.to(torch.float64).unsqueeze(0) - scale * (logdet + quad)  # (B, K)

    gamma = torch.softmax(log_post, dim=-1)                    # (B, K)
    # Component LMMSE heads: h_k = C_{full,p,k} @ alpha_{b,k}
    h_heads = torch.einsum("kmp,bkp->bkm", C_full_p.to(dt), alpha)  # (B, K, M)
    return torch.einsum("bk,bkm->bm", gamma.to(dt), h_heads)
```
