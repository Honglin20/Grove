"""Official and private scoring for surrogate candidates.

Official (the method's only script file, run in the candidate snapshot):
    score.py --config '<json>' -- <evaluator argv ...>
The project evaluator writes a predictions CSV to $SURROGATE_PREDICTIONS (also
substituted for ``{predictions}`` in its argv) inside a transient temporary
directory that is deleted immediately after scoring so holdout ground-truth
labels never persist on disk. This process never trusts the candidate: it runs
the protected evaluator, scores the CSV and writes metrics to $GROVE_OUTPUT_JSON.

Private trials (Explorers, same definitions as the official score):
    score.py --predictions preds.csv --targets y [--unit-keys seed]
             [--weights '{"global_spearman": 1}'] [--target-better '{"loss": "min"}'] [--out m.json]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("_surrogate_metrics", Path(__file__).resolve().parents[1] / "metrics.py")
metrics = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(metrics)


def _write(path: str | None, payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    if path:
        Path(path).write_text(text, encoding="utf-8")
    else:
        print(text)


def _clean(value):
    """JSON cannot carry NaN; undefined metrics become null."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, float) and value != value:
        return None
    return value


def _score(path: str, cfg: dict) -> dict:
    rows = metrics.read_rows(path)
    if not rows:
        raise ValueError(f"No prediction rows in {path}")
    return metrics.score_rows(
        rows,
        targets=cfg["targets"],
        target_better=cfg.get("target_better") or {},
        unit_keys=cfg.get("unit_keys") or (),
        weights=cfg.get("weights") or None,
        tie_rel=float(cfg.get("tie_rel") or 0.0),
    )


def _official(cfg: dict, argv: list[str]) -> int:
    out = os.environ.get("GROVE_OUTPUT_JSON")
    with tempfile.TemporaryDirectory(prefix="surrogate-eval-") as scratch:
        scratch_dir = Path(scratch)
        predictions = scratch_dir / "predictions.csv"
        command = [a.replace("{predictions}", str(predictions)).replace("{output_dir}", str(scratch_dir)) for a in argv]
        env = {**os.environ, "SURROGATE_PREDICTIONS": str(predictions)}
        started = time.monotonic()
        code = subprocess.call(command, env=env)
        seconds = time.monotonic() - started
        if code != 0:
            _write(out, {"error": f"evaluator exited with {code}"})
            print(f"evaluator exited with {code}", file=sys.stderr)
            return 1
        if not predictions.is_file():
            _write(out, {"error": "evaluator wrote no predictions CSV"})
            print("missing predictions", file=sys.stderr)
            return 1
        try:
            splits = _score(str(predictions), cfg)
        except (ValueError, KeyError) as error:
            _write(out, {"error": str(error)})
            print(f"scoring failed: {error}", file=sys.stderr)
            return 1
    select = cfg.get("select_split") or "valid"
    report = cfg.get("report_split") or ""
    if select not in splits:
        if set(splits) == {"all"}:
            select = "all"
        else:
            _write(out, {"error": f"split {select!r} missing; got {sorted(splits)}"})
            print(f"split {select!r} missing", file=sys.stderr)
            return 1
    payload = {
        "score": splits[select]["score"],
        "select_split": select,
        "report_split": report if report in splits else None,
        "report_score": splits[report]["score"] if report in splits else None,
        "evaluator_seconds": seconds,
        "splits": _clean(splits),
    }
    _write(out, payload)
    print(f"{select}_score={splits[select]['score']:.6g}")
    return 0


def main() -> int:
    if "--" in sys.argv:
        cut = sys.argv.index("--")
        own, evaluator = sys.argv[1:cut], sys.argv[cut + 1 :]
    else:
        own, evaluator = sys.argv[1:], []
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", help="JSON scoring config (official mode)")
    parser.add_argument("--predictions", help="Score an existing predictions CSV (trial mode)")
    parser.add_argument("--targets", default="", help="Comma-separated target names")
    parser.add_argument("--unit-keys", default="", help="Comma-separated extra unit columns to average over")
    parser.add_argument("--weights", default="", help="JSON metric weights for the composite score")
    parser.add_argument("--target-better", default="", help='JSON like {"loss": "min"}; default max')
    parser.add_argument("--tie-rel", type=float, default=0.0)
    parser.add_argument("--out", default="", help="Write JSON here instead of stdout")
    args = parser.parse_args(own)
    if args.config:
        if not evaluator:
            parser.error("official mode needs the evaluator argv after --")
        return _official(json.loads(args.config), evaluator)
    if not args.predictions:
        parser.error("give --predictions for a trial or --config with an evaluator")
    cfg = {
        "targets": [t for t in args.targets.split(",") if t],
        "unit_keys": [k for k in args.unit_keys.split(",") if k],
        "weights": json.loads(args.weights) if args.weights else None,
        "target_better": json.loads(args.target_better) if args.target_better else {},
        "tie_rel": args.tie_rel,
    }
    _write(args.out or None, _clean(_score(args.predictions, cfg)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
