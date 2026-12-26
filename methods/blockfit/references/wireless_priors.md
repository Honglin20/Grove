# Wireless-Communication First-Principles Priors for Block Design

Use these priors **only as hypotheses to verify** with numeric data probes in `domain_probe.py` (including at the target block's input via `api.block_inputs()`). Because BlockFit freezes everything outside the target block and preserves the block's input/output tensor shapes, implement domain transforms **inside the block** and project back to the contract shape before returning.

## 1. Multipath Delay-Domain Sparsity (OFDM Frequency Axis)
- **Physics**: $H(f_k) = \sum_{l=1}^{L} \alpha_l e^{-j 2\pi f_k \tau_l}$ with path count $L \ll N_f$ (subcarriers) and maximum excess delay within the cyclic prefix.
- **Data test**: Apply an IDFT along the subcarrier/token axis; measure the fraction of energy contained in the leading $K$ delay taps (or top-$K$ fixed tap window).
- **Block structure (`representation`)**: Precompute real/imag IDFT and DFT matrices as constant FP32 buffers (`register_buffer`, **not** `torch.fft`, so ONNX exports pure static `MatMul`), project $N_f \to K$ delay taps ($K \ll N_f$), run mixing/attention on $K$ tap tokens (cutting $O(N_f^2)$ attention and Softmax cost by $(N_f/K)^2$ while zeroing out-of-spread thermal noise), and transform $K \to N_f$ back.

## 2. Coherence-Bandwidth / Coherence-Time Local Correlation
- **Physics**: Frequency correlation decays smoothly over $\Delta f_c \approx 1 / (2\pi \tau_{\text{rms}})$; adjacent subcarriers and OFDM symbols are strongly correlated, whereas distant noisy tokens carry weaker direct coupling.
- **Data test**: Measure normalized lag-1 / lag-$m$ autocorrelation along the token axis vs. global correlation.
- **Block structure (`token_mixer`)**: Replace or augment global Softmax self-attention with multi-scale depthwise 1D/2D convolutions (e.g., kernel sizes matched to coherence bandwidth in subcarriers) or gated local-global mixing.

## 3. Array Angular Sparsity & Separable (Kronecker) Covariance
- **Physics**: Uniform linear/planar arrays ($N_a$ antennas) observe few angular clusters, so spatialDFT concentrates energy in beamspace; space-frequency covariance is often approximately separable ($R \approx R_{\text{ant}} \otimes R_{\text{freq}}$).
- **Data test**: Reshape tokens to $(N_a, N_f)$ (if composite), measure Kronecker approximation relative error or spatial DFT energy concentration.
- **Block structure (`representation` / `token_mixer`)**: Reshape flat tokens inside the block into $(N_a, N_f)$, apply axial mixing (first along antennas, then along subcarriers/delay taps) instead of joint $(N_a N_f)^2$ attention, and flatten back.

## 4. Complex Baseband Linearity & Phase Rotation Equivariance
- **Physics**: Baseband signals are complex ($z = z_{\Re} + j z_{\Im}$); complex multiplication $(W_{\Re} + j W_{\Im})(z_{\Re} + j z_{\Im})$ couples real and imaginary channels symmetrically and commutes with global phase rotation $e^{j\phi}$.
- **Data test**: Check equal variance and structured cross-covariance between I and Q channel halves at the block input.
- **Block structure (`complex`)**: Pair feature halves $(x_{\Re}, x_{\Im})$ inside linear/conv projections using shared complex weight structure (`(W_r x_r - W_i x_i, W_r x_i + W_i x_r)`), cutting parameters 2x relative to unconstrained real projections of the same complex width.

## 5. LMMSE Shrinkage & SNR / Noise-Variance Conditioning
- **Physics**: The MMSE linear estimator $W_{\text{LMMSE}} = R_H (R_H + \sigma_n^2 I)^{-1}$ adapts its shrinkage and smoothing bandwidth continuously with SNR ($1/\sigma_n^2$): strong smoothing at low SNR, near-identity pass-through at high SNR.
- **Data test**: Measure error breakdown across low/mid/high SNR bins against classical LS/LMMSE.
- **Block structure (`conditioning` / `residual`)**: Estimate per-sample token energy / high-tap noise energy inside the block and apply lightweight FiLM scale-and-gate (`gamma * h + beta`) on residual/mixing branches so smoothing strength adapts automatically across SNR regimes.
