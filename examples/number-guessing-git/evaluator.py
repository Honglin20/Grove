"""Example evaluator for the Git worktree variant of the number-guessing example.

The candidate program defines ``guess()`` and returns an integer in [1, 100000]. Grove runs this file as a
script task inside the candidate's worktree:

    python evaluator.py --artifact <candidate file> --out <result json>

The candidate may be several files (``guess.py`` plus ``solver/``), so its directory is put on ``sys.path``
before it is imported. Exit code 0 means the candidate is valid. The result JSON carries ``fitness`` (higher
is better) and ``metrics``. An invalid candidate gets exit code 1, ``fitness: null`` and an ``error`` message.

This file is listed under ``run.workspace.protected_paths`` in ``grove.yml``: a candidate that edits it has
the edit rolled back before it is evaluated.
"""

import argparse
import importlib.util
import json
import os
import sys

SECRET = 42424
LOW, HIGH = 1, 100000


def write_result(path: str, payload: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--artifact", required=True, help="path of the candidate program")
    parser.add_argument("--out", required=True, help="where to write the result JSON")
    args = parser.parse_args()
    artifact = os.path.abspath(args.artifact)
    try:
        sys.path.insert(0, os.path.dirname(artifact))
        spec = importlib.util.spec_from_file_location("candidate", artifact)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        value = module.guess()
        if isinstance(value, bool) or not isinstance(value, int) or not LOW <= value <= HIGH:
            raise ValueError(f"guess() must return an integer in [{LOW}, {HIGH}], got {value!r}")
    except Exception as error:  # the candidate is the thing being tested; any failure is an invalid candidate
        write_result(args.out, {"fitness": None, "metrics": {}, "error": f"{type(error).__name__}: {error}"})
        print(f"invalid candidate: {type(error).__name__}: {error}", file=sys.stderr)
        return 1
    distance = abs(value - SECRET)
    write_result(args.out, {"fitness": 1.0 - distance / HIGH, "metrics": {"guess": value, "distance": distance}})
    return 0


if __name__ == "__main__":
    sys.exit(main())
