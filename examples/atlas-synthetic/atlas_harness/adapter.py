"""Atlas adapter for the CPU synthetic grouped regression example."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_PROJ_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJ_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJ_ROOT))

from model import POOL_DATA, RAW_TEST_DATA, SyntheticModel  # noqa: E402
from model import build_model as _build_model_impl  # noqa: E402
from train import evaluate_model, train_model  # noqa: E402


def pool_size() -> int:
    return len(POOL_DATA)


def group_ids() -> list[str]:
    return [str(r["group_id"]) for r in POOL_DATA]


def sample_hashes(which: str = "pool") -> list[str]:
    src = POOL_DATA if which == "pool" else RAW_TEST_DATA
    return [str(r["hash"]) for r in src]


def make_loader(indices: list[int], split: str, batch_size: int, seed: int) -> list[list[dict[str, Any]]]:
    rows = [POOL_DATA[i] for i in indices]
    bs = max(1, int(batch_size))
    return [rows[i : i + bs] for i in range(0, len(rows), bs)]


def build_model(variant: str = "base") -> SyntheticModel:
    return _build_model_impl(variant=variant)


def loss_fn(output: float, batch: dict[str, Any]) -> float:
    return (float(output) - float(batch["y"])) ** 2


def forward_once(model: SyntheticModel, example: list[float]) -> float:
    return model.predict(example)


def evaluate(model: SyntheticModel, loader: list[list[dict[str, Any]]]) -> dict[str, Any]:
    rows = [r for b in loader for r in b]
    if not rows:
        return {"metrics": {"val_loss": 1e9}, "breakdown": {}}
    mse = sum((model.predict(r["x"]) - r["y"]) ** 2 for r in rows) / len(rows)
    return {"metrics": {"val_loss": round(mse, 6)}, "breakdown": {"n": len(rows)}}


def optim_config() -> dict[str, Any]:
    return {"optimizer": "sgd", "lr": 0.05, "batch_size": 16, "grad_clip": 5.0}


def example_input() -> list[float]:
    return list(POOL_DATA[0]["x"])


def probe_names() -> list[str]:
    return ["base", "half_w", "double_w", "alt"]


def train_steps(
    indices: list[int],
    steps: int,
    seed: int = 42,
    eval_indices: list[int] | None = None,
    probe: str | None = None,
) -> tuple[list[float], dict[str, Any], SyntheticModel]:
    variant = probe or "base"
    model, curve = train_model(indices, steps=steps, seed=seed, variant=variant)
    ev = evaluate_model(model, eval_indices if eval_indices is not None else indices)
    return curve, ev, model


def parity_curve(indices: list[int], steps: int, seed: int = 42) -> list[float]:
    _, curve = train_model(indices, steps=steps, seed=seed, variant="base")
    return curve


def trivial_evaluate(indices: list[int]) -> dict[str, Any]:
    rows = [POOL_DATA[i] for i in indices] if indices else POOL_DATA[:32]
    mean_y = sum(r["y"] for r in rows) / len(rows)
    mse = sum((r["y"] - mean_y) ** 2 for r in rows) / len(rows)
    return {"metrics": {"val_loss": round(mse, 6)}}


def save_checkpoint(model: SyntheticModel, path: Path) -> None:
    payload = {"variant": model.variant, "weights": model.weights, "bias": model.bias}
    Path(path).write_text(json.dumps(payload), encoding="utf-8")


def load_checkpoint(model: SyntheticModel, path: Path) -> None:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    model.variant = str(data["variant"])
    model.weights = [float(x) for x in data["weights"]]
    model.bias = float(data["bias"])


def measure_latency(model: SyntheticModel) -> float:
    return round(0.05 * model.param_count(), 5)


def count_params(model: SyntheticModel) -> int:
    return model.param_count()


def graph_signature(model: SyntheticModel) -> str:
    return f"synthetic:{model.variant}:{model.param_count()}"


def residual_errors(indices: list[int]) -> list[float]:
    model, _ = train_model(indices, steps=12, seed=0)
    return [abs(model.predict(POOL_DATA[i]["x"]) - POOL_DATA[i]["y"]) for i in indices]
