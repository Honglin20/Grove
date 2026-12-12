"""EvoTrias: Lineage-aware evolutionary program search for Grove (Spec v3.1)."""

from __future__ import annotations

from . import flow, lineage, meta, notes, plateau, selection
from .flow import Evotrias

__all__ = [
    "Evotrias",
    "flow",
    "lineage",
    "meta",
    "notes",
    "plateau",
    "selection",
]
