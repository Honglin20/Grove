"""A deliberately scalar NumPy denoiser for the standalone example."""

import numpy as np


def predict(x):
    output = np.empty_like(x)
    for i, sample in enumerate(x):
        output[i] = np.sign(sample) * max(abs(sample) - 0.4, 0.0)
    return output
