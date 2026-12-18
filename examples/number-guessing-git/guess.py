"""Starting program: the evaluator imports this file and calls ``guess()``.

A candidate may change this file, ``solver/strategy.py``, or both: Grove snapshots the whole worktree.
"""

from solver.strategy import GUESS, HIGH, LOW


def guess() -> int:
    return min(HIGH, max(LOW, GUESS))
