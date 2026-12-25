# Atlas Synthetic CPU Regression Example

Pure Python standard-library grouped regression benchmark with latent regime drift (`high_freq` vs `smooth`), input energy variation, and noise scale variation.

- `model.py`: synthetic dataset (`POOL_DATA` 360 samples / 60 groups + isolated `RAW_TEST_DATA` 60 samples / 10 groups) and model variants.
- `train.py` / `eval.py`: minimal training and full evaluation scripts.
- `atlas_harness/adapter.py`: complete Atlas adapter implementing A1–A10 contract.
- `compute_axes.py`: 4 candidate split axes spanning `meta`, `input_stat`, and `difficulty`.
