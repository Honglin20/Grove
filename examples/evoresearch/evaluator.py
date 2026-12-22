"""Fixed CPU evaluator for the example project."""

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True


def main():
    from solver import predict

    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, required=True)
    out = parser.parse_args().output_dir
    out.mkdir(parents=True, exist_ok=True)
    errors = [(predict(x) - x**2) ** 2 for x in range(-2, 3)]
    metrics = {"primary": {"mse": sum(errors) / len(errors)}, "auxiliary": {}}
    (out / "metrics.json").write_text(json.dumps(metrics, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
