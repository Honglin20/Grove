"""Optional two-neuron ReLU reference with fixed example weights."""

import numpy as np


def predict(x):
    hidden = np.maximum(x[:, None] * np.array([1.0, -1.0]) - 0.4, 0)
    return hidden @ np.array([1.0, -1.0])
