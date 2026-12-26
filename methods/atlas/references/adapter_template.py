"""Minimal Atlas harness adapter template (``atlas_harness/adapter.py``)."""

from __future__ import annotations

from typing import Any


def pool_size() -> int:
    """Return training pool size (excluding the raw test set)."""
    raise NotImplementedError


def group_ids() -> list[str] | None:
    """Return group identifier per pool sample (same length as pool_size), or None."""
    raise NotImplementedError


def make_loader(indices: list[int], split: str, batch_size: int, seed: int) -> Any:
    """Build deterministic iterable over ``indices`` for ``split`` in {'train', 'eval'}."""
    raise NotImplementedError


def build_model() -> Any:
    """Construct model from ``model_paths`` with fixed external signature."""
    raise NotImplementedError


def loss_fn(output: Any, batch: Any) -> float:
    """Compute scalar loss matching user's original training recipe."""
    raise NotImplementedError


def evaluate(model: Any, loader: Any) -> dict[str, Any]:
    """Return ``{'metrics': {primary_metric: float, ...}, 'breakdown': {...}}``."""
    raise NotImplementedError


def optim_config() -> dict[str, Any]:
    """Return optimizer, learning rate, scheduler, batch_size, grad_clip."""
    raise NotImplementedError


def example_input() -> Any:
    """Return example input batch/tensor for forward smoke & optional latency check."""
    raise NotImplementedError
