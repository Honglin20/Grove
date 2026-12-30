# 01 · Mechanistic Reverse-Engineering, Weight Dissection & Symbolic Equivalence of Neural Models

> [!IMPORTANT]
> **[ANTI-ANCHORING RULE — DIAGNOSTIC LENS ONLY, NEVER A CLOSED MENU]**
> Use these mechanistic equivalences and reverse-engineering patterns as **interpretive lenses**, never as a rigid menu restricting what you can build! XAI is **100% goal/result-oriented**: you may freely inspect `M000`'s weights and hidden activations (SVD/Fourier weight decomposition, Transformer/RNN circuit or state decompilation, causal ablation), symbolically distill or imitate `M000`'s outputs/sub-modules into explicit formulas or `if-then`/piecewise rules on `train`, or replace neural approximations with exact analytical solvers!

## 1. Core Thesis: Decompiling Neural Blocks into Explicit Operators, Formulas, or Rules

Neural networks—whether **Transformers**, **RNNs/State-Space models**, **2D ResNets (`DeepRx`) / U-Nets**, **MLPs**, or **Deep Unrolled networks**—can be converted into interpretable white-box algorithms along two complementary directions (which can be freely combined!):

1. **General Mechanistic Decompilation & Symbolic/Rule Distillation (Domain-Agnostic)**:
   - **Weight & Activation Circuit Reverse-Engineering**: Decompose weights/activations via Fourier/SVD spectra and causal frequency/subspace ablation (Nanda et al.), quantize/autoencode continuous hidden states into discrete state transitions & Python code (`MIPS`, Michaud et al.; $L^*$ automata extraction, Weiss et al.), or decompile Transformer selection/aggregation heads into minimal sequence programs (`RASP` decompilation, Huang et al.).
   - **Module-Level & End-to-End Symbolic/Rule Extraction**: Fit explicit symbolic formulas to sub-module or teacher input-output mappings on `train` (Cranmer et al.; `SymTorch` / `PySR`; symbolic metamodels, Alaa & van der Schaar), or extract `if-then` rules / decision trees / piecewise-affine `Ax + b` regions (`TREPAN`, `ECLAIRE`, ReLU-branch symbolic execution).
2. **Exact Analytical Signal-Processing & Bayesian Equivalences (Continuous / Physical Domains)**:
   - **Kunde et al. (*AISTATS 2025*)** & **Zecchin & Simeone (*IEEE TWC / TSP 2024–2025*)**: In-context Transformer / Attention equalizers and channel estimators implement empirical cross-correlation, preconditioned gradient least-squares, and hierarchical Bayesian mixture-of-LMMSE estimators.
   - **Fesl, Joham & Utschick (*IEEE TSP 2023/2024*, `GMM-MMSE`)**: Conditional Gaussian Mixture MMSE (`GMM-MMSE`) is structurally isomorphic to a single-layer Softmax Multi-Head Attention network whose heads are exact LMMSE filters gated by quadratic Gaussian log-likelihoods.
   - **Ha et al. (*2026*, `A-MMSE` Kronecker Filter)** & **Tuononen et al. (DeepRx SNR-Manifold Probing)**: DeepRx's multi-scale 2D convolutional residual blocks approximate Kronecker-factorized 2D Wiener filtering modulated along an internal low-dimensional SNR and delay/Doppler-spread manifold.
   - **Yu et al. (*2023–2025*, `CRATE` / `RF-CRATE`)**: Transformer Self-Attention + FFN blocks correspond 1-to-1 to **Multi-Subspace Gaussian Rate-Reduction Projection** followed by **Proximal Sparse / Finite-Alphabet ISTA Denoising**.

### Why Pure White-Box Can SURPASS `M000`
Neural networks suffer from four fundamental limitations that unconstrained pure white-box mathematics completely eliminates:
1. **No Exact Matrix Inversion**: Fixed-depth Convs and Attention approximate $(\mathbf{A} + \sigma^2 \mathbf{I})^{-1}$ via low-degree polynomial / Neumann / gradient steps, leaving an irreducible high-SNR conditioning floor. Exact `complex128` Cholesky/SVD solves $(\mathbf{A} + \sigma^2 \mathbf{I})^{-1}$ to $10^{-15}$ precision in one step.
2. **Piecewise-Linear ReLU/GELU Approximation Bias**: Neural MLPs approximate smooth transcendental functions ($e^{-|r-s|^2/\tau^2}$, $\log\det \mathbf{\Sigma}$, Bessel/Slepian kernels, $1/\sigma^2$) crudely and extrapolate poorly outside the training SNR hull.
3. **Real-Valued Channel Splitting Loss**: Many neural baselines split complex $z \in \mathbb{C}$ into $(\text{Re}\{z\}, \text{Im}\{z\})$ without strict circularly-symmetric $U(1)$ phase equivariance ($f(e^{j\theta} z) = e^{j\theta} f(z)$), wasting capacity and overfitting arbitrary global phase!
4. **Feedforward Open-Loop Ceiling**: Standard feedforward CNNs/Transformers do not run converged closed-loop Expectation Propagation (`EP`) or exact error-covariance-propagated virtual-pilot iterations (`JCEDD`).

---

## 2. Exact Block-by-Block Mathematical Equivalences

### 2.1 Linear Attention $\equiv$ Empirical Cross-Correlation + Preconditioned 1-Step Least Squares

Consider an attention layer operating over $N_p$ context tokens (e.g., pilot observations $\{(\mathbf{x}_j, y_j)\}_{j=1}^{N_p}$) and query token $\mathbf{x}_q$:

$$\text{Attn}_{\text{lin}}(\mathbf{q}_q, \mathbf{K}, \mathbf{V}) = \mathbf{W}_V \mathbf{V} \left(\frac{1}{N_p} \mathbf{K}^H \mathbf{q}_q\right) = \underbrace{\left(\frac{1}{N_p} \sum_{j=1}^{N_p} (\mathbf{W}_V \mathbf{v}_j)(\mathbf{W}_K \mathbf{k}_j)^H\right)}_{\text{Empirical Cross-Covariance } \hat{\mathbf{\Sigma}}_{vk}} \mathbf{W}_Q \mathbf{x}_q$$

As shown by Kunde et al. (AISTATS 2025) and in-context regression theory:
- When $\mathbf{k}_j = \boldsymbol{\phi}(\mathbf{x}_j)$ and $\mathbf{v}_j = y_j \boldsymbol{\phi}(\mathbf{x}_j)$ (or residual $y_j - \hat{y}_j^{(l)}$ across $L$ layers), $L$-layer stacked Linear Attention executes **$L$ steps of Preconditioned Gradient Descent** on the ridge least-squares objective $\min_{\mathbf{w}} \|\mathbf{y}_p - \mathbf{\Phi}_p \mathbf{w}\|_2^2 + \lambda \|\mathbf{w}\|_{\mathbf{P}^{-1}}^2$ with learned preconditioner $\mathbf{P} = \mathbf{W}_Q^H \mathbf{W}_K$:
  $$\mathbf{w}^{(l+1)} = \mathbf{w}^{(l)} + \frac{\eta}{N_p} \mathbf{P} \mathbf{\Phi}_p^H (\mathbf{y}_p - \mathbf{\Phi}_p \mathbf{w}^{(l)})$$
- **White-Box Upgrade**: As $L \to \infty$ with optimal step sizes, this converges slowly (at rate $\frac{\kappa - 1}{\kappa + 1}$) to the **Exact Preconditioned Ridge / LMMSE Solution**:
  $$\mathbf{w}^\star = \mathbf{P}\mathbf{\Phi}_p^H \left(\mathbf{\Phi}_p \mathbf{P} \mathbf{\Phi}_p^H + \hat{\sigma}^2 \mathbf{I}_{N_p}\right)^{-1} \mathbf{y}_p$$
  Computing $\mathbf{w}^\star$ directly via `torch.linalg.solve` with noise-debiased prior covariance $\mathbf{P} = \hat{\mathbf{C}}_h$ beats any finite-$L$ Linear Transformer!

---

### 2.2 Softmax Multi-Head Attention $\equiv$ Hierarchical Bayesian Mixture-of-LMMSE (`GMM-MMSE`) & 2D Adaptive Wiener Kernel

Softmax attention plays two distinct, exact Bayesian roles depending on whether softmax acts across **tokens (resource elements)** or across **latent propagation hypotheses (heads / prototypes)**:

#### (A) Token-Axis Softmax = Adaptive-Bandwidth 2D Nadaraya–Watson / RKHS Wiener Smoother
Across resource grid indices $i = (f_i, t_i)$ and $j = (f_j, t_j)$:

$$\hat{\mathbf{h}}_i = \sum_{j \in \mathcal{P}} \frac{\exp\!\left(\text{Re}\{\mathbf{q}_i^H \mathbf{k}_j\} / \sqrt{d}\right)}{\sum_{\ell \in \mathcal{P}} \exp\!\left(\text{Re}\{\mathbf{q}_i^H \mathbf{k}_\ell\} / \sqrt{d}\right)} \mathbf{v}_j$$

With 2D frequency-time positional embeddings, the exponent decomposes into an anisotropic delay-Doppler kernel plus signal-similarity gating:

$$\frac{\text{Re}\{\mathbf{q}_i^H \mathbf{k}_j\}}{\sqrt{d}} \approx -\frac{(f_i - f_j)^2}{2 \ell_f^2(\mathbf{y})} - \frac{(t_i - t_j)^2}{2 \ell_t^2(\mathbf{y})} + \beta \, \text{Re}\!\left\{\frac{\tilde{y}_i^* \tilde{y}_j}{\hat{\sigma}^2}\right\}$$

- **Limitation of Nadaraya–Watson Softmax**: Positive convex weights ($\sum_j A_{ij} = 1, A_{ij} \ge 0$) **cannot extrapolate phase slopes** (linear phase $e^{-j2\pi \tau f}$ across frequency!) and always shrink spectral peaks toward the local mean (oversmoothing bias).
- **White-Box Upgrade**: Replace non-negative Nadaraya–Watson smoothing with **Complex Hermitian LMMSE / Slepian Subspace Projection** $\mathbf{C}_{ip}(\mathbf{C}_{pp} + \hat{\sigma}^2 \mathbf{I})^{-1}$, which has oscillatory complex sinc/Slepian weights capable of exact phase-slope coherent extrapolation!

#### (B) Hypothesis-Axis Softmax = Exact Gaussian Mixture MMSE (`GMM-MMSE`, Fesl & Utschick *IEEE TSP 2023/2024*; Zecchin & Simeone *2024/2025*)
Real wireless and physical datasets consist of heterogeneous propagation regimes $k \in \{1, \dots, K\}$ (e.g., distinct multipath delay spreads, Doppler speeds, LOS Ricean factors, or spatial angles), modeled by a complex Gaussian Mixture prior:

$$p(\mathbf{h}) = \sum_{k=1}^{K} \pi_k \, \mathcal{CN}(\mathbf{h}; \boldsymbol{\mu}_k, \mathbf{C}_k), \qquad \mathbf{y} = \mathbf{A}\mathbf{h} + \mathbf{n}, \quad \mathbf{n} \sim \mathcal{CN}(\mathbf{0}, \sigma^2 \mathbf{I})$$

By Bayes' rule and linearity of conditional expectation within each Gaussian component, the **exact global MMSE estimator** $\hat{\mathbf{h}}_{\text{MMSE}}(\mathbf{y}) = \mathbb{E}[\mathbf{h} \mid \mathbf{y}]$ has closed form:

$$\hat{\mathbf{h}}_{\text{GMM-MMSE}}(\mathbf{y}) = \sum_{k=1}^{K} \gamma_k(\mathbf{y}) \, \hat{\mathbf{h}}_{\text{LMMSE}}^{(k)}(\mathbf{y})$$

where:
1. **Expert Head $k$** is the exact regime-specific LMMSE estimator:
   $$\hat{\mathbf{h}}_{\text{LMMSE}}^{(k)}(\mathbf{y}) = \boldsymbol{\mu}_k + \mathbf{C}_k \mathbf{A}^H \mathbf{\Sigma}_{y,k}^{-1} (\mathbf{y} - \mathbf{A}\boldsymbol{\mu}_k), \qquad \mathbf{\Sigma}_{y,k} = \mathbf{A}\mathbf{C}_k\mathbf{A}^H + \sigma^2 \mathbf{I}$$
2. **Softmax Gating Responsibility $\gamma_k(\mathbf{y}) = p(k \mid \mathbf{y})$** is the exact posterior probability of regime $k$:
   $$\gamma_k(\mathbf{y}) = \frac{\exp(\ell_k(\mathbf{y}))}{\sum_{m=1}^{K} \exp(\ell_m(\mathbf{y}))}, \qquad \ell_k(\mathbf{y}) = \log \pi_k - \log\det(\mathbf{\Sigma}_{y,k}) - (\mathbf{y} - \mathbf{A}\boldsymbol{\mu}_k)^H \mathbf{\Sigma}_{y,k}^{-1} (\mathbf{y} - \mathbf{A}\boldsymbol{\mu}_k)$$
   *(Note: For real-valued Gaussian $\mathcal{N}$, multiply the log-det and quadratic terms by $\frac{1}{2}$; for circularly-symmetric complex Gaussian $\mathcal{CN}$, there is NO $\frac{1}{2}$ factor! Matching exact complex vs real Gaussian log-likelihood scaling prevents temperature miscalibration!)*

---

### 2.3 DeepRx 2D Dilated Depthwise-Separable ResBlocks $\equiv$ Multi-Kronecker `A-MMSE` + SNR-Manifold Gain Control

In DeepRx-style CNN receivers (Honkala et al. *IEEE TWC 2021*; Tuononen et al.; Ha et al. *2026*):
1. **Dilated $3\times 3$ Convolutions** with exponentially growing dilations $(1, 2, 4, 6)$ expand the 2D receptive field over $(N_f, N_t)$ to approximate the inverse of the 2D frequency-time covariance $(\mathbf{R}_{f} \otimes \mathbf{R}_{t} + \sigma^2 \mathbf{I})^{-1}$.
   - **White-Box Upgrade (`A-MMSE` / Multi-Kronecker)**: Zero-padded 2D convolutions corrupt boundary subcarriers and boundary OFDM symbols! Direct **Kronecker / Multi-Kronecker LMMSE** ($\mathbf{W}_f \otimes \mathbf{W}_t$ or Van Loan–Pitsianis sum $\sum_{k=1}^r \mathbf{R}_f^{(k)} \otimes \mathbf{R}_t^{(k)}$, see `02`) uses the exact non-stationary boundary rows of $(\mathbf{C}_h + \hat{\sigma}^2 \mathbf{I})^{-1}$, completely eliminating CNN zero-padding edge error.
2. **Residual Skip Connections + Channel Gating (SNR Manifold)**:
   - Probing internal DeepRx channels reveals a 1D/2D manifold encoding `(post-equalization SINR, delay spread, Doppler spread)`.
   - In spectral coordinates $\mathbf{U}^H \mathbf{y}$, a residual connection $\mathbf{y} + \mathbf{F}(\mathbf{y})$ implements spectral Wiener shrinkage:
     $$g_m(\hat{\sigma}^2) = \frac{\lambda_m}{\lambda_m + \hat{\sigma}^2} = 1 - \frac{\hat{\sigma}^2}{\lambda_m + \hat{\sigma}^2}$$
     At high SNR ($\hat{\sigma}^2 \to 0$), $g_m \to 1$ (identity skip path dominates); at low SNR ($\hat{\sigma}^2 \gg \lambda_m$), $g_m \to \lambda_m / \hat{\sigma}^2$ (low-rank subspace filter dominates).

---

### 2.4 Pointwise $1\times 1$ ResBlocks / MLP / `RF-CRATE` FFN $\equiv$ Exact Posterior Constellation Denoiser, Bussgang Inversion & Log-Sum-Exp LLR

Pointwise $1\times 1$ convolutions and Transformer FFNs act independently at each resource element $(f, t)$ across complex/channel dimensions. Under white-box mechanistic analysis (`RF-CRATE`, Bussgang theory, OAMP):

1. **Exact Finite-Alphabet / Constellation MMSE Posterior Denoiser**:
   When a latent or transmitted symbol $x_{f,t}$ belongs to a discrete constellation $\mathcal{S} = \{s_1, \dots, s_M\}$ (e.g., BPSK, QPSK, 16-QAM, 64-QAM, 256-QAM) and the linear stage produces an unbiased post-MMSE estimate $r_{f,t} = x_{f,t} + w_{f,t}$ with effective complex error variance $\tau_{f,t}^2 = \mathbb{E}[|w_{f,t}|^2]$:

   $$w_m(r_{f,t}; \tau_{f,t}^2) = \text{softmax}_m\!\left(-\frac{|r_{f,t} - s_m|^2}{\tau_{f,t}^2} + \log p(s_m)\right)$$

   $$\eta_{\text{MMSE}}(r_{f,t}; \tau_{f,t}^2) = \mathbb{E}[x_{f,t} \mid r_{f,t}] = \sum_{m=1}^{M} s_m \, w_m(r_{f,t}; \tau_{f,t}^2)$$

   $$V_{\text{MMSE}}(r_{f,t}; \tau_{f,t}^2) = \text{Var}(x_{f,t} \mid r_{f,t}) = \sum_{m=1}^{M} |s_m|^2 \, w_m(r_{f,t}; \tau_{f,t}^2) - \left|\eta_{\text{MMSE}}(r_{f,t}; \tau_{f,t}^2)\right|^2$$

2. **Exact Bit-Level Log-Sum-Exp LLR (when target metric is BCE / GMI / LLR MSE)**:
   Instead of max-log approximation (piecewise-linear like ReLU!), the exact log-likelihood ratio for bit $b_\ell \in \{0, 1\}$ is:
   $$\text{LLR}_\ell(r_{f,t}; \tau_{f,t}^2) = \log \sum_{s \in \mathcal{S}_\ell^{(0)}} \exp\!\left(-\frac{|r_{f,t} - s|^2}{\tau_{f,t}^2}\right) - \log \sum_{s \in \mathcal{S}_\ell^{(1)}} \exp\!\left(-\frac{|r_{f,t} - s|^2}{\tau_{f,t}^2}\right)$$
   Note that `torch.logsumexp` computes this stably with zero neural weights!

3. **Continuous Sparse / Heavy-Tailed Transform-Domain Shrinkage (ISTA / Empirical Bayes)**:
   When `M000` predicts a continuous channel/waveform target and applies pointwise nonlinearities in a latent basis, the exact Bayesian counterpart for sparse/compressible delay-Doppler taps $c_m = \theta_m + w_m$ ($w_m \sim \mathcal{CN}(0, \tau_m^2)$) is **Phase-Equivariant Empirical Bayes / Complex Bessel or Soft-Threshold Shrinkage**:
   $$\hat{\theta}_m = \frac{\max\!\left(|c_m|^2 - \alpha \tau_m^2, \; 0\right)}{|c_m|^2 + \beta \tau_m^2} \, c_m$$
   Notice this preserves exact $U(1)$ complex phase equivariance ($c_m \mapsto e^{j\phi} c_m \implies \hat{\theta}_m \mapsto e^{j\phi}\hat{\theta}_m$), unlike standard real/imag split ReLU!

---

### 2.5 LayerNorm / InstanceNorm $\equiv$ Implicit Noise-Variance $\hat{\sigma}^2$ & Power Tracker

Neural networks rely on `LayerNorm` / `InstanceNorm` to stabilize activations across 30+ dB dynamic range of input SNR, losing absolute scale and forcing downstream layers to infer SNR indirectly from normalized noise texture.

**White-Box Upgrade — Explicit Subspace Null-Projection Noise-Variance Estimator**:
Given noisy pilot/grid vector $\mathbf{y}_p \in \mathbb{C}^{N_p}$ and the dominant signal subspace projector $\mathbf{\Pi}_{\mathcal{S}} = \mathbf{\Psi}_D (\mathbf{\Psi}_D^H \mathbf{\Psi}_D)^{-1} \mathbf{\Psi}_D^H$ of rank $D < N_p$ (e.g., 2D DPSS/Slepian basis capturing $>99.99\%$ of delay-Doppler signal energy):

$$\hat{\sigma}^2(\mathbf{y}_p) = \frac{\left\| (\mathbf{I}_{N_p} - \mathbf{\Pi}_{\mathcal{S}}) \mathbf{y}_p \right\|_2^2}{N_p - D}$$

- Completely unbiased when $\mathcal{S}$ spans the true delay-Doppler support!
- Feed per-sample $\hat{\sigma}^2(\mathbf{y}_p)$ (stabilized with a mild floor $\max(\hat{\sigma}^2, \epsilon_0 \|\mathbf{y}_p\|_2^2 / N_p)$) into every Wiener, `GMM-MMSE`, `MMSE-IRC`, and posterior denoiser equation.

---

## 3. Master Translation Table: Neural `M000` $\to$ Superior Pure White-Box

| Reference Neural Component in `M000` | Implicit Mathematical Role | Exact Pure White-Box Replacement | Why White-Box Wins |
| :--- | :--- | :--- | :--- |
| Stacked Linear Attention | $L$-step preconditioned GD on ridge LS | Exact `complex128` Cholesky/SVD LMMSE $(\mathbf{\Phi}\mathbf{C}\mathbf{\Phi}^H + \hat{\sigma}^2 \mathbf{I})^{-1}$ | Zero condition-number iteration floor |
| Multi-Head Softmax Attention | Approximate mixture of linear projections | Exact `GMM-MMSE` with $\log\det \mathbf{\Sigma}_{y,k}$ & quadratic Mahalanobis responsibilities | Exact Bayes-optimal regime switching |
| 2D Dilated ResNet / U-Net Convs | Finite-tap zero-padded 2D FIR Wiener filter | 2D Slepian/DPSS Subspace or Multi-Kronecker $\sum_{k=1}^r \mathbf{R}_f^{(k)} \otimes \mathbf{R}_t^{(k)}$ LMMSE | Eliminates zero-padding edge error & FFT sinc leakage |
| Real/Imag Split ReLU / GELU FFN | Piecewise-linear denoiser | Exact $U(1)$-equivariant Constellation $\eta_{\text{MMSE}}(r,\tau^2)$ / `logsumexp` / Empirical Bayes shrinkage | Exact phase equivariance + optimal posterior curvature |
| Spatial / Channel $1\times 1$ Conv | Fixed average interference combiner | Sample/Subband-adaptive OAS-shrunk `MMSE-IRC` whitening $\hat{\mathbf{R}}_{uu}^{-1/2}$ | Cancels non-stationary colored interference per frame |
| LayerNorm / Skip Gates | Heuristic scale invariance | Explicit Null-Space Noise Variance $\hat{\sigma}^2$ + exact Wiener shrinkage $\frac{\lambda_m}{\lambda_m + \hat{\sigma}^2}$ | Unbiased SNR adaptation across unseen SNR regimes |
| Fixed $L$-Layer Feedforward Stack | Open-loop pipeline | Damped Closed-Loop Soft Virtual Pilots (`JCEDD` / `EP` / `OAMP`) | Unlocks 85%–95% non-pilot grid information |
