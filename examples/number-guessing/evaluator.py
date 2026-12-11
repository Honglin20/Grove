"""Example evaluator for the evotrias method.

The candidate program defines ``guess()`` and returns an integer in [1, 100000].
Grove runs this file as a script task:

    python evaluator.py --artifact <candidate file> --out <result json>

Exit code 0 means the candidate is valid. The result JSON carries ``fitness`` (higher is better) and ``metrics``.
An invalid candidate gets exit code 1, ``fitness: null`` and an ``error`` message.
"""

import argparse
import importlib.util
import json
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
    try:
        spec = importlib.util.spec_from_file_location("candidate", args.artifact)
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
