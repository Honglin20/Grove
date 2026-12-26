# BlockFit Structural Degrees of Freedom (Category Tags)

Every search direction (`directions.json`) and candidate (`hypothesis.json`) declares a primary `category` tag (or coins a more specific domain-grounded tag when none of the structural axes below captures the mechanism).

**No canned domain priors**: BlockFit intentionally gives **zero pre-packaged wireless recipes**. Wireless problems vary widely across system stages, air interfaces, hardware impairments, and signal representations. Every mechanism must be derived directly from **what this repository's data pipeline, preprocessing, tensor axes, loss, and live tensors reveal**, combined with the target chip's measured operator bottlenecks.

| Category Tag | Structural Degree of Freedom Inside the Block | Required Grounding Principle |
|---|---|---|
| `representation` | Block-internal basis/subspace projection or multi-axis tensor re-layout (restoring exact contract shape at block exit) | Derive the internal coordinate/basis/axis factorization directly from structure verified in the data pipeline and `api.block_inputs()` |
| `token_mixer` | Operator coupling or routing information across sequence/spatial/structural positions | Match the interaction topology and receptive structure to the empirically verified coupling pattern of the problem while removing slow generic operators |
| `channel_mixer` | Feature/channel transformation sub-block | Align internal transformation structure and widths with feature-group semantics discovered in `stem` and hardware vector alignment rules |
| `normalization` | Scaling, centering, and nonlinearity primitives/placement | Match signal amplitude/power statistics established by the codebase's preprocessing while eliminating memory-bound per-position reductions |
| `complex` | Algebraic coupling, symmetry, or equivariance across paired/grouped feature channels | Respect exact algebraic relationships (e.g., paired components, phase/sign/permutation symmetries, physical conservation laws) encoded in the signal pipeline |
| `conditioning` | Operating-regime-adaptive gating or modulation computed from block inputs | Adapt internal processing across the real operating regimes / impairment levels uncovered in the dataset and loss formulation |
| `residual` | Intra-block skip topology, shrinkage/filtering pathways, or eval-time structural fusion | Reflect the signal-vs-impairment estimation structure of the business problem and fuse cleanly at inference |
| `merge` | Orthogonal combination of two proven forward-stepping candidates | Combine two empirically verified, business-grounded mechanisms without re-introducing hardware bottlenecks |
