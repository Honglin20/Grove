"""Candidate pre-training check: scope & external fingerprint lock, I/O shape, smoke steps, export, and HW rules."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Any


def _load_common() -> Any:
    name = "_blockfit_common"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / "_bf_common.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


common = _load_common()
domain_check = common.load_sibling_script("domain_check")
export_block = common.load_sibling_script("export_block")


def _eval_hw_rules(rules_path: str, exp_meta: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Returns (hard_failures, soft_lint_warnings)."""
    if not rules_path or not Path(rules_path).is_file():
        return [], []
    try:
        data = json.loads(Path(rules_path).read_text(encoding="utf-8"))
        rules = data.get("rules") or []
    except Exception:
        return [], []

    widths = [int(w) for w in (exp_meta.get("widths") or [])]
    op_map = {str(k).lower(): int(v) for k, v in (exp_meta.get("op_counts") or {}).items()}

    hard_fails: list[str] = []
    soft_lints: list[str] = []
    for r in rules:
        if not isinstance(r, dict) or not isinstance(r.get("check"), dict):
            continue
        chk = r["check"]
        ctype = chk.get("type")
        rid = str(r.get("id") or "rule")
        stmt = str(r.get("statement") or rid)
        msg = ""
        if ctype == "dim_multiple":
            mult = max(1, int(chk.get("value") or 1))
            bad = [w for w in widths if w > mult and (w % mult) != 0]
            if bad:
                msg = f"[{rid}] {stmt}: non-aligned widths {bad} (not multiples of {mult})"
        elif ctype == "forbid_op":
            forbidden = [str(o) for o in (chk.get("ops") or [])]
            hit = [o for o in forbidden if op_map.get(o.lower(), 0) > 0 or op_map.get(f"fn:{o.lower()}", 0) > 0]
            if hit:
                msg = f"[{rid}] {stmt}: forbidden op(s) present {hit}"
        elif ctype == "max_op_count":
            op_name = str(chk.get("op") or "")
            limit = int(chk.get("value") or 0)
            cnt = op_map.get(op_name.lower(), 0) or op_map.get(f"fn:{op_name.lower()}", 0)
            if cnt > limit:
                msg = f"[{rid}] {stmt}: op {op_name!r} count {cnt} > {limit}"
        if msg:
            (hard_fails if r.get("hard") else soft_lints).append(msg)
    return hard_fails, soft_lints


def _check_block_io(adapter: Any, model: Any, blocks: Sequence[tuple[str, Any]], block_target: str, device: Any) -> str:
    import torch

    try:
        io = common.capture_first_block_io(adapter, model, block_target, device=device)
        in_args, out_t = io["args"], io["output"]
        if (
            in_args
            and isinstance(in_args[0], torch.Tensor)
            and isinstance(out_t, torch.Tensor)
            and tuple(in_args[0].shape) != tuple(out_t.shape)
            and len(blocks) >= 2
        ):
            with torch.no_grad():
                blocks[1][1](out_t)
        return ""
    except Exception as exc:
        return f"Forward / block I/O shape check failed: {type(exc).__name__}: {exc}\n{traceback.format_exc()[-800:]}"


def _check_invariants(
    inv_specs: Sequence[Any],
    adapter: Any,
    model: Any,
    block_target: str,
    fraction: float,
    device: Any,
    base_dir: Path,
) -> str:
    if not inv_specs:
        return ""
    api = domain_check.DomainAPI(adapter, block_target, fraction, device)
    model_eval = model.to(device).eval()
    for spec in inv_specs:
        try:
            fn = common.load_callable(str(spec), base_dir=base_dir)
            if not bool(fn(model_eval, api)):
                short = f"{Path(str(spec).split('::')[0]).name}::{str(spec).split('::')[-1]}"
                return f"Hard physical invariant failed: {short}"
        except Exception as exc:
            return f"Physical invariant crashed ({spec}): {type(exc).__name__}: {exc}"
    return ""


def _has_valid_block_grads(blocks: Sequence[tuple[str, Any]]) -> bool:
    import torch

    for _, blk in blocks:
        for p in blk.parameters():
            if (
                p.requires_grad
                and p.grad is not None
                and torch.isfinite(p.grad).all()
                and p.grad.abs().sum().item() > 0
            ):
                return True
    return False


def _run_smoke_training(adapter: Any, block_target: str, fraction: float, device: Any) -> str:
    import torch

    try:
        tr, _ = adapter.make_loaders(fraction, 0)
        m_train = adapter.build_model().float().to(device)
        m_train.train()
        opt, sched = common.unpack_optimizer(adapter.make_optimizer(m_train, 1.0, 20))
        t_blocks = common.find_block_instances(m_train, block_target)
        has_grad = False
        for step_idx, batch in enumerate(tr):
            if step_idx >= 15:
                break
            opt.zero_grad(set_to_none=True)
            loss = common.compute_batch_loss(adapter, m_train, batch, device)
            if not torch.isfinite(loss).all():
                return f"Training diverged (NaN/Inf loss) at smoke step {step_idx + 1}"
            loss.backward()
            if step_idx == 0:
                has_grad = _has_valid_block_grads(t_blocks)
            opt.step()
            if sched is not None and hasattr(sched, "step"):
                sched.step()
        if not has_grad:
            return "Block parameters received zero or non-finite gradients on backward pass."
        return ""
    except Exception as exc:
        return f"Smoke training crashed: {type(exc).__name__}: {exc}\n{traceback.format_exc()[-800:]}"


def _fail(msg: str, *, violation: bool = False, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "violation": violation, "message": msg, **extra}


def _load_and_verify_scope(
    args: argparse.Namespace, worktree: Path
) -> tuple[Any, Any, Any, dict[str, Any] | None]:
    scope_ok, scope_msg = common.check_git_scope(worktree, args.base_commit, args.block_target)
    if not scope_ok:
        return None, None, None, _fail(scope_msg, violation=True)

    try:
        adapter = common.load_adapter()
        device = common.resolve_device(adapter)
        model = adapter.build_model().float()
    except Exception as exc:
        return None, None, None, _fail(
            f"Model build failed: {type(exc).__name__}: {exc}\n{traceback.format_exc()[-800:]}"
        )

    blocks = common.find_block_instances(model, args.block_target)
    if not blocks:
        return None, None, None, _fail("Scope check failed: target block instances are missing.", violation=True)
    if args.fingerprint and common.external_fingerprint(model, args.block_target) != args.fingerprint:
        return (
            None,
            None,
            None,
            _fail("Scope check failed: modules or layer count outside the target block were altered.", violation=True),
        )

    io_err = _check_block_io(adapter, model, blocks, args.block_target, device)
    if io_err:
        return None, None, None, _fail(io_err)
    return adapter, model, device, None


def _check_candidate(args: argparse.Namespace, out_dir: Path) -> dict[str, Any]:
    worktree = Path.cwd().resolve()
    adapter, model, device, scope_err = _load_and_verify_scope(args, worktree)
    if scope_err is not None:
        return scope_err

    try:
        exp_res = export_block.export_items(args.block_target, out_dir, item_name="cand", all_ablations=False)
    except Exception as exc:
        return _fail(f"Single-block export failed: {type(exc).__name__}: {exc}\n{traceback.format_exc()[-600:]}")

    stats = {"params": exp_res.get("params"), "macs": exp_res.get("macs")}
    gh = str(exp_res.get("graph_hash") or "")
    if gh and gh in set(json.loads(args.known_hashes or "[]")):
        return _fail(
            "Exported block graph is identical to an already-evaluated candidate; make a distinct structural change.",
            duplicate=True,
            graph_hash=gh,
            **stats,
        )

    hard_hw, soft_lint = _eval_hw_rules(args.hw_rules, exp_res)
    if hard_hw:
        return _fail("Hard hardware rule failed: " + "; ".join(hard_hw), lint=soft_lint, **stats)

    base_dir = Path(args.domain_dir).resolve() if args.domain_dir else worktree
    inv_err = _check_invariants(
        json.loads(args.invariants or "[]"), adapter, model, args.block_target, args.fraction, device, base_dir
    )
    if inv_err:
        return _fail(inv_err, **stats)

    smoke_err = _run_smoke_training(adapter, args.block_target, args.fraction, device)
    if smoke_err:
        return _fail(smoke_err)

    return {
        "ok": True,
        "violation": False,
        "export_dir": exp_res["export_dir"],
        "onnx_exported": exp_res.get("onnx_exported", False),
        "graph_hash": gh,
        "lint": soft_lint,
        **stats,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--block-target", required=True)
    ap.add_argument("--base-commit", default="")
    ap.add_argument("--fingerprint", default="")
    ap.add_argument("--hw-rules", default="")
    ap.add_argument("--invariants", default="[]")
    ap.add_argument("--domain-dir", default="")
    ap.add_argument("--known-hashes", default="[]")
    ap.add_argument("--fraction", type=float, default=0.1)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    result = _check_candidate(args, out_dir)
    common.emit_json(result, out_dir / "cand_check.json")


if __name__ == "__main__":
    main()
