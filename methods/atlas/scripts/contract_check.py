"""Stage A contract verification script (A1–A10) for Atlas."""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


def _load_module(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _rel_diff(a: float, b: float) -> float:
    denom = max(abs(a), abs(b), 1e-8)
    return abs(a - b) / denom


def _run_latency_cmd(cmd: list[str], proj: Path) -> float | None:
    if not cmd:
        return None
    try:
        proc = subprocess.run(cmd, cwd=str(proj), capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("latency"), (int, float)):
            val = float(parsed["latency"])
            return val if math.isfinite(val) and val > 0.0 else None
        if isinstance(parsed, (int, float)) and not isinstance(parsed, bool):
            val = float(parsed)
            return val if math.isfinite(val) and val > 0.0 else None
    except json.JSONDecodeError:
        pass
    matches = re.findall(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?", text)
    for raw in reversed(matches):
        try:
            val = float(raw)
        except ValueError:
            continue
        if math.isfinite(val) and val > 0.0:
            return val
    return None


def _check_a3_isolation(adapter: Any) -> tuple[bool, str]:
    if not hasattr(adapter, "sample_hashes"):
        return False, "adapter 缺少 sample_hashes 或训练池哈希为空"
    pool_hashes = list(adapter.sample_hashes("pool") or ())
    test_hashes = list(adapter.sample_hashes("raw_test") or ())
    if not pool_hashes:
        return False, "adapter 缺少 sample_hashes 或训练池哈希为空"
    overlap = set(pool_hashes) & set(test_hashes)
    if overlap:
        return False, f"原始测试集与训练池存在 {len(overlap)} 个重复样本哈希"
    return True, f"零交集（pool={len(pool_hashes)}, raw_test={len(test_hashes)}）"


def _run_short_train(
    adapter: Any, indices: list[int], steps: int, seed: int
) -> tuple[list[float], dict[str, Any], Any]:
    if hasattr(adapter, "train_steps"):
        return adapter.train_steps(indices=indices, steps=steps, seed=seed)
    raise NotImplementedError("adapter must implement train_steps(indices, steps, seed) or runner loop")


def _check_a1_a2(adapter: Any, pool_n: int) -> tuple[list[dict[str, Any]], Any, list[int]]:
    checks: list[dict[str, Any]] = []
    model = adapter.build_model()
    ex = adapter.example_input()
    out = adapter.forward_once(model, ex) if hasattr(adapter, "forward_once") else None
    checks.append(
        {"id": "A1", "name": "导入与构建", "passed": model is not None, "detail": f"output={type(out).__name__}"}
    )
    sample_idx = list(range(min(64, pool_n)))
    loader = adapter.make_loader(sample_idx, "train", min(16, max(1, len(sample_idx))), 0)
    batch_cnt = len(list(loader))
    checks.append({"id": "A2", "name": "子集加载", "passed": batch_cnt > 0, "detail": f"batches={batch_cnt}"})
    return checks, model, sample_idx


def _check_a4_a5_a6(
    adapter: Any,
    sample_idx: list[int],
    *,
    steps: int,
    parity_max: float,
    repro_max: float,
) -> tuple[list[dict[str, Any]], list[float], list[float], float, Any]:
    checks: list[dict[str, Any]] = []
    curve1, eval1, model1 = _run_short_train(adapter, sample_idx, steps, seed=42)
    a4_ok = bool(curve1) and all(math.isfinite(x) for x in curve1) and curve1[-1] <= curve1[0] + 1e-6
    checks.append(
        {"id": "A4", "name": "短训可下降", "passed": a4_ok, "detail": f"start={curve1[0]:.5g}, end={curve1[-1]:.5g}"}
    )

    if not hasattr(adapter, "parity_curve"):
        orig_curve: list[float] = []
        max_rel = 1.0
        checks.append({"id": "A5", "name": "一致性对照", "passed": False, "detail": "adapter 缺少 parity_curve"})
    else:
        orig_curve = [float(x) for x in adapter.parity_curve(sample_idx, steps, seed=42)]
        n_p = min(len(orig_curve), len(curve1))
        if not orig_curve or n_p == 0:
            max_rel = 1.0
            checks.append({"id": "A5", "name": "一致性对照", "passed": False, "detail": "parity_curve 返回为空"})
        else:
            max_rel = max(_rel_diff(orig_curve[i], curve1[i]) for i in range(n_p))
            checks.append(
                {
                    "id": "A5",
                    "name": "一致性对照",
                    "passed": max_rel <= parity_max,
                    "detail": f"max_rel_diff={max_rel:.4f} (limit={parity_max})",
                }
            )

    curve2, _, _ = _run_short_train(adapter, sample_idx, steps, seed=42)
    repro_diff = _rel_diff(curve1[-1], curve2[-1]) if (curve1 and curve2) else 1.0
    checks.append(
        {
            "id": "A6",
            "name": "可复现",
            "passed": repro_diff <= repro_max,
            "detail": f"repro_diff={repro_diff:.5f} (limit={repro_max})",
        }
    )
    return checks, orig_curve, curve1, max_rel, (eval1, model1)


def _check_a7_checkpoint(adapter: Any, model: Any, tmp_dir: Path) -> dict[str, Any]:
    if not (hasattr(adapter, "save_checkpoint") and hasattr(adapter, "load_checkpoint")):
        return {
            "id": "A7",
            "name": "checkpoint",
            "passed": False,
            "detail": "adapter 缺少 save_checkpoint/load_checkpoint",
        }
    ckpt_path = tmp_dir / "_a7_ckpt.json"
    try:
        adapter.save_checkpoint(model, ckpt_path)
        if not ckpt_path.is_file():
            return {"id": "A7", "name": "checkpoint", "passed": False, "detail": "save_checkpoint 未写出文件"}
        m2 = adapter.build_model()
        adapter.load_checkpoint(m2, ckpt_path)
        if hasattr(adapter, "forward_once"):
            ex = adapter.example_input()
            y1 = adapter.forward_once(model, ex)
            y2 = adapter.forward_once(m2, ex)
            if (
                isinstance(y1, (int, float))
                and isinstance(y2, (int, float))
                and (
                    not (math.isfinite(float(y1)) and math.isfinite(float(y2)))
                    or _rel_diff(float(y1), float(y2)) > 1e-5
                )
            ):
                return {
                    "id": "A7",
                    "name": "checkpoint",
                    "passed": False,
                    "detail": f"恢复后输出不一致: {y1} vs {y2}",
                }
        return {"id": "A7", "name": "checkpoint", "passed": True, "detail": "save/restore ok"}
    except Exception as exc:
        return {"id": "A7", "name": "checkpoint", "passed": False, "detail": str(exc)}
    finally:
        if ckpt_path.exists():
            ckpt_path.unlink()


def _check_a8_latency(
    adapter: Any, model: Any, *, enable_latency: bool, latency_cmd: list[str], proj: Path
) -> tuple[dict[str, Any], float | None, str]:
    if not enable_latency:
        return {"id": "A8", "name": "ONNX 与时延", "passed": True, "detail": "单目标模式跳过"}, None, "none"
    cmd_lat = _run_latency_cmd(latency_cmd, proj)
    if cmd_lat is not None:
        return (
            {"id": "A8", "name": "ONNX 与时延", "passed": True, "detail": f"latency_cmd={cmd_lat:.5g}"},
            cmd_lat,
            "latency_cmd",
        )
    if hasattr(adapter, "measure_latency"):
        samples = sorted(float(adapter.measure_latency(model)) for _ in range(3))
        base_lat = samples[1]
        a8_ok = math.isfinite(base_lat) and base_lat > 0.0
        return (
            {"id": "A8", "name": "ONNX 与时延", "passed": a8_ok, "detail": f"latency={base_lat:.5g}"},
            base_lat if a8_ok else None,
            "adapter",
        )
    return (
        {
            "id": "A8",
            "name": "ONNX 与时延",
            "passed": False,
            "detail": "双目标模式缺少有效 latency_cmd 或 measure_latency",
        },
        None,
        "none",
    )


def _check_a7_to_a10(
    adapter: Any,
    model: Any,
    eval_res: dict[str, Any],
    sample_idx: list[int],
    primary_metric: str,
    enable_latency: bool,
    tmp_dir: Path,
    *,
    latency_cmd: list[str],
    proj: Path,
) -> tuple[list[dict[str, Any]], float | None, str, float | None]:
    checks: list[dict[str, Any]] = [_check_a7_checkpoint(adapter, model, tmp_dir)]
    a8_chk, base_lat, lat_source = _check_a8_latency(
        adapter, model, enable_latency=enable_latency, latency_cmd=latency_cmd, proj=proj
    )
    checks.append(a8_chk)

    metrics = (eval_res.get("metrics") if isinstance(eval_res, dict) else None) or eval_res or {}
    val = metrics.get(primary_metric) if isinstance(metrics, dict) else None
    a9_ok = isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))
    checks.append({"id": "A9", "name": "评测输出", "passed": a9_ok, "detail": f"{primary_metric}={val}"})

    triv_val: float | None = None
    if not hasattr(adapter, "trivial_evaluate"):
        checks.append({"id": "A10", "name": "平凡基线", "passed": False, "detail": "adapter 缺少 trivial_evaluate"})
    else:
        triv_res = adapter.trivial_evaluate(sample_idx)
        triv_m = (triv_res.get("metrics") if isinstance(triv_res, dict) else None) or triv_res or {}
        raw_t = triv_m.get(primary_metric) if isinstance(triv_m, dict) else None
        if isinstance(raw_t, (int, float)) and not isinstance(raw_t, bool) and math.isfinite(float(raw_t)):
            triv_val = float(raw_t)
        checks.append(
            {"id": "A10", "name": "平凡基线", "passed": triv_val is not None, "detail": f"trivial={triv_val}"}
        )
    return checks, base_lat, lat_source, triv_val


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--primary-metric", default="val_loss")
    ap.add_argument("--steps", type=int, default=20)
    ap.add_argument("--enable-latency", choices=["0", "1"], default="1")
    ap.add_argument("--latency-cmd", default="[]")
    ap.add_argument("--parity-max", type=float, default=0.15)
    ap.add_argument("--repro-max", type=float, default=0.02)
    args = ap.parse_args()

    proj = Path(args.project_dir).resolve()
    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    adapter_path = proj / "atlas_harness" / "adapter.py"
    latency_cmd = [str(x) for x in json.loads(args.latency_cmd or "[]")]

    checks: list[dict[str, Any]] = []
    orig_curve: list[float] = []
    runner_curve: list[float] = []
    max_rel = 1.0
    base_lat: float | None = None
    lat_source = "none"
    triv_val: float | None = None

    try:
        if not adapter_path.is_file():
            raise FileNotFoundError(f"Missing adapter: {adapter_path}")
        adapter = _load_module(adapter_path, "atlas_user_adapter")
        pool_n = int(adapter.pool_size())
        if pool_n <= 0:
            raise ValueError(f"pool_size() must be > 0, got {pool_n}")
        c12, model, sample_idx = _check_a1_a2(adapter, pool_n)
        checks.extend(c12)

        a3_ok, a3_msg = _check_a3_isolation(adapter)
        checks.append({"id": "A3", "name": "测试集隔离", "passed": a3_ok, "detail": a3_msg})

        c456, orig_curve, runner_curve, max_rel, (eval1, model1) = _check_a4_a5_a6(
            adapter, sample_idx, steps=max(2, args.steps), parity_max=args.parity_max, repro_max=args.repro_max
        )
        checks.extend(c456)

        c710, base_lat, lat_source, triv_val = _check_a7_to_a10(
            adapter,
            model1 or model,
            eval1,
            sample_idx,
            args.primary_metric,
            args.enable_latency == "1",
            out_path.parent,
            latency_cmd=latency_cmd,
            proj=proj,
        )
        checks.extend(c710)
    except Exception as exc:
        checks.append({"id": "A1", "name": "适配层异常", "passed": False, "detail": f"{type(exc).__name__}: {exc}"})

    passed = all(c["passed"] for c in checks) and len(checks) >= 10
    report = {
        "passed": passed,
        "passed_count": sum(1 for c in checks if c["passed"]),
        "total_checks": len(checks),
        "checks": checks,
        "parity_max_rel_diff": round(max_rel, 5),
        "parity_orig_curve": [round(x, 6) for x in orig_curve],
        "parity_runner_curve": [round(x, 6) for x in runner_curve],
        "baseline_latency": base_lat,
        "latency_source": lat_source,
        "trivial_metric": triv_val,
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"contract_check: passed={passed} ({report['passed_count']}/{report['total_checks']})")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
