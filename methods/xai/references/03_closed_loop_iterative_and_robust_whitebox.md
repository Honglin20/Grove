# 03 · Closed-Loop Iterative, Cavity-EP, OAMP & Robust Nonlinear White-Box Solvers

> [!IMPORTANT]
> **[ANTI-ANCHORING RULE — DIAGNOSTIC LENS ONLY, NEVER A CLOSED MENU]**
> These closed-loop, robust, and nonlinear analytical frameworks illustrate *how* iterative uncertainty propagation beats one-shot feedforward neural networks—**they are NEVER a closed boundary on what you may construct**! Always derive iterative updates from your repository's actual forward signal equations on `train`, and freely explore ADMM, Gauss–Newton / Levenberg–Marquardt, Kalman / RTS smoothing, variational Bayes, belief propagation, or domain-specific physical fixed-point solvers via first principles and `WebSearch`.

## 1. Breaking the Feedforward Neural Ceiling via Closed-Loop Physics

Every standard CNN (`DeepRx`), ResNet, U-Net, or Transformer (`M000`) is a **fixed-depth feedforward open-loop map**. On sparse-pilot grids, colored interference, heavy-tailed noise, or nonlinear distortion, feedforward networks leave massive accuracy on the table because:
1. Pilots occupy only **5%–15%** of resource elements; the remaining **85%–95%** carry structured signals whose posterior expectations act as **dense virtual pilots** once bootstrapped!
2. Feedforward networks rarely propagate **element-wise posterior channel uncertainty $\sigma_{h,f,t}^2$** and **extrinsic cavity variance $v_{f,t}^{\text{cav}}$**, whereas closed-loop analytical solvers reach the Bayes fixed point in **2–5 damped iterations**.

---

## 2. Iterative Data-Aided Soft Virtual Pilots (`JCEDD` / Closed-Loop EM)

### 2.1 Exact Two-Way Uncertainty-Propagated Loop
Consider observation grid $y_{f,t} = h_{f,t} x_{f,t} + n_{f,t}$ with $n_{f,t} \sim \mathcal{CN}(0, \sigma^2)$, pilot positions $\mathcal{P}$ (where $x_{f,t} = p_{f,t}$ is deterministic known, so $\bar{x}_{f,t} = p_{f,t}$ and $V_{x,f,t} = 0$), and data positions $\mathcal{D}$ ($x_{f,t} \in \mathcal{S}$ or structured prior).

At iteration $t = 1, \dots, T_{\text{iter}}$ ($T_{\text{iter}} \in \{2, 3, 4\}$):

#### Step A: Channel-Uncertainty-Aware Soft Symbol Posterior (E-Step)
Given current channel estimate $\hat{h}_{f,t}^{(t-1)}$ and **posterior channel estimation variance** $\sigma_{h,f,t}^{2,(t-1)}$ (computed from the diagonal of the channel LMMSE/Slepian inverse in `02`!):
1. Write $y_{f,t} = \hat{h}_{f,t} x_{f,t} + \underbrace{(h_{f,t} - \hat{h}_{f,t}) x_{f,t} + n_{f,t}}_{\text{effective noise } \tilde{n}_{f,t}}$.
   The exact **effective noise variance** incorporates channel uncertainty:
   $$\sigma_{\text{eff},f,t}^2 = \hat{\sigma}^2 + \sigma_{h,f,t}^2 \, \mathbb{E}[|x_{f,t}|^2] \quad (\text{with } \mathbb{E}[|x|^2] = 1 \text{ for unit-power QAM})$$
2. Unbiased post-MMSE / matched-filter symbol observation and effective symbol error variance:
   $$r_{f,t} = \frac{\hat{h}_{f,t}^* \, y_{f,t}}{|\hat{h}_{f,t}|^2 + 10^{-12}}, \qquad \tau_{f,t}^2 = \frac{\sigma_{\text{eff},f,t}^2}{|\hat{h}_{f,t}|^2 + 10^{-12}}$$
   *(Or for multi-antenna $\mathbf{y}_{f,t} = \mathbf{h}_{f,t} x_{f,t} + \mathbf{n}_{f,t}$ with noise/interference covariance $\mathbf{R}_{uu,f,t} = \mathbf{\Sigma}_n + \mathbf{\Sigma}_{h,f,t}$: $\mu_{f,t} = \hat{\mathbf{h}}_{f,t}^H \mathbf{R}_{uu,f,t}^{-1} \hat{\mathbf{h}}_{f,t}$, $r_{f,t} = \mu_{f,t}^{-1} \hat{\mathbf{h}}_{f,t}^H \mathbf{R}_{uu,f,t}^{-1} \mathbf{y}_{f,t}$, and $\tau_{f,t}^2 = \mu_{f,t}^{-1}$.)*
3. Evaluate exact discrete-constellation (or continuous Bayesian) posterior mean $\bar{x}_{f,t}$ and posterior variance $V_{x,f,t}$ on $\mathcal{D}$:
   $$\bar{x}_{f,t} = \eta_{\text{MMSE}}(r_{f,t}; \tau_{f,t}^2), \qquad V_{x,f,t} = \text{Var}(x_{f,t} \mid r_{f,t}; \tau_{f,t}^2)$$

#### Step B: Reliability-Weighted Full-Grid Virtual-Pilot Channel Re-Estimation (M-Step)
Expand $y_{f,t} = h_{f,t} \bar{x}_{f,t} + \underbrace{h_{f,t}(x_{f,t} - \bar{x}_{f,t}) + n_{f,t}}_{\xi_{f,t}}$ across **ALL** resource elements $(f,t) \in \mathcal{P} \cup \mathcal{D}$!
- Observe that $\text{Var}(\xi_{f,t} \mid \hat{h}_{f,t}) = \hat{\sigma}^2 + \left(|\hat{h}_{f,t}|^2 + \sigma_{h,f,t}^2\right) V_{x,f,t}$.
- For a linear/subspace channel model $\mathbf{h} = \mathbf{\Psi}\boldsymbol{\theta}$ (2D Slepian, KLT, or full-grid prior $\mathbf{C}_h$), the **exact precision weight** and pseudo-observation at every grid element $(f,t)$ are:
  $$w_{f,t}^{\text{vp}} = \frac{|\bar{x}_{f,t}|^2 + \delta_{\mathcal{P}}(f,t)\cdot 0}{\hat{\sigma}^2 + \left(|\hat{h}_{f,t}|^2 + \sigma_{h,f,t}^2\right) V_{x,f,t}}, \qquad \tilde{z}_{f,t} = \frac{\bar{x}_{f,t}^* \, y_{f,t}}{\hat{\sigma}^2 + \left(|\hat{h}_{f,t}|^2 + \sigma_{h,f,t}^2\right) V_{x,f,t}}$$
  - On true pilots $(f,t) \in \mathcal{P}$: $V_{x,f,t} = 0, |\bar{x}_{f,t}|^2 = |p_{f,t}|^2 \implies w_{f,t}^{\text{vp}} = |p_{f,t}|^2 / \hat{\sigma}^2$ (100% pilot reliability).
  - On confident data REs ($V_{x,f,t} \to 0$): $(f,t)$ acts as a **full-strength virtual pilot**!
  - On uncertain cell-edge / deep-fade REs ($V_{x,f,t} \approx 1, \bar{x}_{f,t} \approx 0$): $w_{f,t}^{\text{vp}} \to 0$ (gracefully ignored — zero error propagation!).
- Solve the full-grid weighted subspace system (with damping $\beta \in [0.6, 0.85]$ to prevent positive-feedback lock-in):
  $$\hat{\boldsymbol{\theta}}_{\text{new}} = \left(\mathbf{\Psi}^H \text{diag}(\mathbf{w}^{\text{vp}}) \mathbf{\Psi} + \mathbf{\Lambda}_\theta^{-1}\right)^{-1} \mathbf{\Psi}^H \tilde{\mathbf{z}}, \qquad \hat{\mathbf{h}}^{(t)} = \beta \mathbf{\Psi}\hat{\boldsymbol{\theta}}_{\text{new}} + (1 - \beta)\hat{\mathbf{h}}^{(t-1)}$$

---

## 3. Damped Expectation Propagation (`EP` / `INA-EP`) & Divergence-Free `OAMP`

When solving coupled linear-nonlinear systems $\mathbf{y} = \mathbf{H}\mathbf{x} + \mathbf{n}$ (MIMO spatial multiplexing, inter-carrier Doppler ICI banded matrix $\mathbf{H}$, or delay-Doppler OTFS/ISI equalization), naive MMSE + soft demapping suffers **self-feedback bias** because symbol $x_i$'s own prior was already used in the linear step.

### 3.1 Element-Wise Cavity-Variance Expectation Propagation (`EP`)
Maintain Gaussian site parameters $(\boldsymbol{\gamma}^{(t)}, \boldsymbol{\Lambda}^{(t)})$ approximating the non-Gaussian prior $p(\mathbf{x}) \approx \mathcal{CN}(\mathbf{x}; (\boldsymbol{\Lambda}^{(t)})^{-1}\boldsymbol{\gamma}^{(t)}, (\boldsymbol{\Lambda}^{(t)})^{-1})$, initialized with $\boldsymbol{\gamma}^{(0)} = \mathbf{0}, \boldsymbol{\Lambda}^{(0)} = E_s^{-1}\mathbf{I}$:

1. **Exact Linear Gaussian Posterior**:
   $$\mathbf{\Sigma}^{(t)} = \left(\hat{\sigma}^{-2}\mathbf{H}^H\mathbf{H} + \text{diag}(\boldsymbol{\lambda}^{(t)})\right)^{-1}, \qquad \boldsymbol{\mu}^{(t)} = \mathbf{\Sigma}^{(t)}\left(\hat{\sigma}^{-2}\mathbf{H}^H\mathbf{y} + \boldsymbol{\gamma}^{(t)}\right)$$
   *(If $\mathbf{H}$ is banded due to Doppler ICI of bandwidth $B_{\text{ICI}} \in \{1, 2, 3\}$, $\mathbf{H}^H\mathbf{H}$ is tightly banded and solved in $\mathcal{O}(N B_{\text{ICI}}^2)$ or batched Cholesky!)*

2. **Extrinsic Cavity Distribution (Subtracting Self-Prior!)**:
   For each coordinate $i$ with marginal variance $\Sigma_{ii}^{(t)}$:
   $$v_i^{\text{cav}} = \frac{\Sigma_{ii}^{(t)}}{\max\!\left(1 - \Sigma_{ii}^{(t)} \lambda_i^{(t)}, \; \epsilon_{\text{cav}}\right)}, \qquad m_i^{\text{cav}} = v_i^{\text{cav}} \left(\frac{\mu_i^{(t)}}{\Sigma_{ii}^{(t)}} - \gamma_i^{(t)}\right)$$

3. **Exact Moment Matching & Damped Site Update**:
   Evaluate scalar Bayes denoiser $\hat{x}_i = \eta_{\text{MMSE}}(m_i^{\text{cav}}; v_i^{\text{cav}})$ and $V_i = V_{\text{MMSE}}(m_i^{\text{cav}}; v_i^{\text{cav}})$:
   $$\lambda_{i,\text{new}} = \max\!\left(\frac{1}{\max(V_i, \epsilon_v)} - \frac{1}{v_i^{\text{cav}}}, \; \lambda_{\min}\right), \qquad \gamma_{i,\text{new}} = \frac{\hat{x}_i}{\max(V_i, \epsilon_v)} - \frac{m_i^{\text{cav}}}{v_i^{\text{cav}}}$$
   *(Only update coordinates where $\lambda_{i,\text{new}} > 0$, damped by $\beta_{\text{EP}} \in [0.4, 0.7]$: $\lambda_i^{(t+1)} = \beta_{\text{EP}}\lambda_{i,\text{new}} + (1-\beta_{\text{EP}})\lambda_i^{(t)}$.)*

### 3.2 Divergence-Free Orthogonal AMP (`OAMP`, Ma & Ping *IEEE Access 2017*)
`OAMP` uses **only scalar variance state** (4 physical scalars per iteration if parameterized, or 0 parameters in pure closed form!) and guarantees asymptotic orthogonality between linear and nonlinear estimation errors for any unitarily-invariant / ill-conditioned $\mathbf{H}$:

1. **Trace-Normalized De-correlated Linear LMMSE Step**:
   $$\mathbf{W}_t = \mathbf{H}^H \left(\mathbf{H}\mathbf{H}^H + \frac{\hat{\sigma}^2}{v_t}\mathbf{I}\right)^{-1}, \qquad \hat{\mathbf{W}}_t = \frac{N}{\text{tr}(\mathbf{W}_t \mathbf{H})} \mathbf{W}_t$$
   $$\mathbf{r}_t = \hat{\mathbf{x}}_t + \hat{\mathbf{W}}_t (\mathbf{y} - \mathbf{H}\hat{\mathbf{x}}_t), \qquad \tau_t^2 = \frac{1}{N}\left[\text{tr}\!\left((\mathbf{I} - \hat{\mathbf{W}}_t\mathbf{H})(\mathbf{I} - \hat{\mathbf{W}}_t\mathbf{H})^H\right) v_t + \hat{\sigma}^2 \text{tr}(\hat{\mathbf{W}}_t \hat{\mathbf{W}}_t^H)\right]$$
2. **Divergence-Free Nonlinear Orthogonalization**:
   With posterior mean $\mathbf{u}_{t+1} = \eta_{\text{MMSE}}(\mathbf{r}_t; \tau_t^2)$ and average posterior variance $\bar{V}_{t+1} = \frac{1}{N}\sum_{i=1}^N V_{\text{MMSE}}(r_{t,i}; \tau_t^2)$ (since complex Wirtinger divergence satisfies $\langle \eta' \rangle = \bar{V}_{t+1} / \tau_t^2$!):
   $$\alpha_t = \frac{\tau_t^2}{\max(\tau_t^2 - \bar{V}_{t+1}, \, 10^{-12})}, \qquad \hat{\mathbf{x}}_{t+1} = \alpha_t \left(\mathbf{u}_{t+1} - \frac{\bar{V}_{t+1}}{\tau_t^2}\mathbf{r}_t\right), \qquad v_{t+1} = \max\!\left(\frac{\tau_t^2 \bar{V}_{t+1}}{\tau_t^2 - \bar{V}_{t+1}}, \, 10^{-10}\right)$$

---

## 4. Subband `MMSE-IRC` Whitening & Heavy-Tailed Student-$t$ `IRLS`

### 4.1 Subband / Subcarrier `MMSE-IRC` (Interference Rejection Combining)
When multi-antenna or multi-channel observations $\mathbf{y}_{f,t} \in \mathbb{C}^{N_r}$ experience spatially/spectrally colored interference + noise $\mathbf{u}_{f,t} \sim \mathcal{CN}(\mathbf{0}, \mathbf{R}_{uu}(b))$ within resource block / subband $b$:
1. Compute pilot residuals $\hat{\mathbf{u}}_{f,t} = \mathbf{y}_{f,t} - \hat{\mathbf{h}}_{f,t} p_{f,t}$ across all pilots in subband $b$ (and high-confidence virtual pilots in pass 2!).
2. Apply **OAS Shrinkage** (`02`) between local subband sample covariance $\hat{\mathbf{R}}_{uu}^{\text{sub}}(b)$ and wideband diagonal/average covariance $\bar{\mathbf{R}}_{uu}$:
   $$\hat{\mathbf{R}}_{uu}(b) = (1 - \rho_{\text{IRC}})\,\hat{\mathbf{R}}_{uu}^{\text{sub}}(b) + \rho_{\text{IRC}}\,\bar{\mathbf{R}}_{uu}$$
3. Whiten both observations and channel vectors via Cholesky factor $\mathbf{L}_b \mathbf{L}_b^H = \hat{\mathbf{R}}_{uu}(b)$:
   $$\tilde{\mathbf{y}}_{f,t} = \mathbf{L}_b^{-1} \mathbf{y}_{f,t}, \qquad \tilde{\mathbf{h}}_{f,t} = \mathbf{L}_b^{-1} \hat{\mathbf{h}}_{f,t}$$
   Downstream MRC/MMSE/EP in the whitened space automatically achieves exact **MMSE-IRC** with unit white noise $\tilde{\mathbf{u}}_{f,t} \sim \mathcal{CN}(\mathbf{0}, \mathbf{I}_{N_r})$!

### 4.2 Complex Student-$t$ `IRLS` & Huber Robust M-Estimation
When noise contains impulsive spikes, quantization clipping, or burst interference, replace Gaussian likelihood $\mathcal{CN}(0, \sigma^2)$ with a **Circularly-Symmetric Complex Student-$t$ Distribution** of degrees of freedom $\nu \in [2.0, 8.0]$ (scale mixture of Gaussians $n_i \mid \omega_i \sim \mathcal{CN}(0, \sigma^2 / \omega_i), \; \omega_i \sim \text{Gamma}(\nu/2, \nu/2)$).

In 2–4 EM / `IRLS` steps, update element-wise precision weights in closed form:

$$e_i^{(t)} = y_i - [\mathbf{\Psi}\hat{\boldsymbol{\theta}}^{(t)}]_i, \qquad \hat{\sigma}_{\text{MAD}}^2 = \left(\frac{\text{median}_i |e_i^{(t)}|}{\sqrt{\ln 2}}\right)^2$$

$$w_i^{(t+1)} = \frac{\nu + 2}{\nu + 2 \, |e_i^{(t)}|^2 / \max(\hat{\sigma}_{\text{MAD}}^2, 10^{-12})}$$

*(Note: For a 1D real Student-$t$, weight is $\frac{\nu + 1}{\nu + e_i^2/\sigma^2}$; for a 2-DoF complex circularly-symmetric residual $e_i \in \mathbb{C}$ where $\mathbb{E}[|n_i|^2] = \sigma^2$ implies real/imag variance $\sigma^2/2$, the exact conditional Gamma expectation is $\mathbb{E}[\omega_i \mid e_i] = \frac{\nu/2 + 1}{\nu/2 + |e_i|^2/\sigma^2} = \frac{\nu + 2}{\nu + 2|e_i|^2/\sigma^2}$ or parameterized cleanly as $\frac{1 + c_0}{1 + c_0 |e_i|^2/\hat{\sigma}_{\text{MAD}}^2}$!)*
- Notice $\text{median}|z| / \sqrt{\ln 2}$ is the **exact consistent scale estimator for complex circularly-symmetric Rayleigh amplitude $|z|$** (unlike real Gaussian $1.4826\,\text{MAD}$!).

---

## 5. Bussgang Nonlinear Distortion Compensation & Decision-Directed CPE Tracking

### 5.1 Bussgang Decomposition for Hardware / PA Compression
By **Bussgang's Theorem**, any memoryless nonlinear distortion $z = g(u)$ applied to an approximately Gaussian signal $u$ (such as an OFDM time-domain waveform or spatial beam) decomposes exactly into a **complex linear gain $\alpha_{\text{B}}$ plus uncorrelated distortion noise $d$**:

$$g(u) = \alpha_{\text{B}} u + d, \qquad \alpha_{\text{B}} = \frac{\mathbb{E}[u^* g(u)]}{\mathbb{E}[|u|^2]}, \qquad \mathbb{E}[u^* d] = 0, \qquad \sigma_d^2 = \mathbb{E}[|g(u)|^2] - |\alpha_{\text{B}}|^2 \mathbb{E}[|u|^2]$$

- **White-Box Compensation**:
  1. Account for attenuation $\alpha_{\text{B}}$ and additive in-band distortion variance $\sigma_d^2$ inside post-FFT SINR ($\sigma_{\text{total}}^2 = \sigma_n^2 + \sigma_d^2$).
  2. **Iterative Distortion Cancellation (IDC)**: Reconstruct time-domain clean estimate $\hat{u}^{(t)} = \text{IFFT}(\hat{X}^{(t)})$, pass through a lightweight odd-order analytical polynomial $g_{\text{poly}}(u) = u + c_3 u|u|^2 + c_5 u|u|^4$ (only 2 complex / 4 real constants calibrated on `train`!), and subtract the nonlinear distortion term $\text{FFT}\!\left(g_{\text{poly}}(\hat{u}^{(t)}) - \alpha_{\text{B}}\hat{u}^{(t)}\right)$ in frequency domain!

### 5.2 Decision-Directed Common Phase Error (CPE) & Wiener Phase-Noise Tracking
Oscillator phase noise rotates OFDM symbol $t$ by common phase $\phi_t$ across all subcarriers ($y_{f,t} \approx e^{j\phi_t} h_{f,t} x_{f,t} + n_{f,t}$), while high-SNR neural networks use attention across $f$ to implicitly strip $\phi_t$.
- **Exact White-Box Symbol-Wise ML / Wiener CPE Tracker**:
  $$\xi_t = \sum_{f=0}^{N_f - 1} \frac{y_{f,t} \, \hat{h}_{f,t}^* \, \bar{x}_{f,t}^*}{\hat{\sigma}^2 + |\hat{h}_{f,t}|^2 V_{x,f,t}}, \qquad e^{j\hat{\phi}_t} = \frac{\tilde{\xi}_t}{|\tilde{\xi}_t| + 10^{-12}}$$
  where $\tilde{\boldsymbol{\xi}} = \mathbf{W}_{\text{phase}} \boldsymbol{\xi}$ applies a 1D temporal Wiener smoother across $t \in \{0, \dots, N_t-1\}$ to exploit Brownian phase-walk correlation before unit-circle projection!
