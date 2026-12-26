"""Shared helpers for BlockFit scripts (executed inside candidate or baseline worktrees)."""

from __future__ import annotations

import ast
import hashlib
import importlib
import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any


def ensure_cwd_on_path() -> Path:
    cwd = Path.cwd().resolve()
    if str(cwd) not in sys.path:
        sys.path.insert(0, str(cwd))
    return cwd


def emit_json(payload: Mapping[str, Any], out_file: Path | None = None) -> None:
    text = json.dumps(dict(payload), ensure_ascii=False, indent=2, default=str)
    if out_file is not None:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(text, encoding="utf-8")
    grove_out = os.environ.get("GROVE_OUTPUT_JSON")
    if grove_out:
        p = Path(grove_out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    print(json.dumps(dict(payload), ensure_ascii=False, default=str), flush=True)


def load_adapter() -> Any:
    ensure_cwd_on_path()
    importlib.invalidate_caches()
    return importlib.import_module("blockfit_harness.adapter")


def load_ablations_module() -> Any | None:
    ensure_cwd_on_path()
    importlib.invalidate_caches()
    try:
        return importlib.import_module("blockfit_harness.ablations")
    except ImportError:
        return None


def list_ablations(abl_mod: Any | None) -> list[dict[str, str]]:
    if abl_mod is None:
        return []
    raw: Any = None
    if hasattr(abl_mod, "list_ablations") and callable(abl_mod.list_ablations):
        raw = abl_mod.list_ablations()
    elif hasattr(abl_mod, "ABLATIONS"):
        raw = abl_mod.ABLATIONS
    out: list[dict[str, str]] = []
    if isinstance(raw, Mapping):
        for k, v in raw.items():
            cat = v.get("category", "token_mixer") if isinstance(v, Mapping) else "token_mixer"
            out.append({"name": str(k), "category": str(cat)})
    elif isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        for item in raw:
            if isinstance(item, str):
                out.append({"name": item, "category": "token_mixer"})
            elif isinstance(item, Mapping) and item.get("name"):
                out.append({"name": str(item["name"]), "category": str(item.get("category") or "token_mixer")})
    return out


def apply_ablation(model: Any, name: str) -> Any:
    abl_mod = load_ablations_module()
    if abl_mod is None:
        raise RuntimeError("blockfit_harness.ablations is not available")
    if hasattr(abl_mod, "apply_ablation") and callable(abl_mod.apply_ablation):
        res = abl_mod.apply_ablation(model, name)
        return model if res is None else res
    table = getattr(abl_mod, "ABLATIONS", None)
    if isinstance(table, Mapping) and name in table:
        entry = table[name]
        fn = entry["fn"] if isinstance(entry, Mapping) else entry
        res = fn(model)
        return model if res is None else res
    raise KeyError(f"Unknown ablation: {name!r}")


def parse_block_target(block_target: str) -> tuple[str, str]:
    if "::" not in block_target:
        raise ValueError(f"block_target must have format 'path.py::ClassName', got {block_target!r}")
    rel_path, cls_name = block_target.split("::", 1)
    return rel_path.strip().replace("\\", "/"), cls_name.strip()


def resolve_block_class(block_target: str, worktree: Path | None = None) -> type:
    root = (worktree or ensure_cwd_on_path()).resolve()
    rel_path, cls_name = parse_block_target(block_target)
    mod_name = rel_path[:-3].replace("/", ".") if rel_path.endswith(".py") else rel_path.replace("/", ".")
    try:
        mod = importlib.import_module(mod_name)
        if hasattr(mod, cls_name):
            return getattr(mod, cls_name)
    except Exception:
        pass
    file_path = (root / rel_path).resolve()
    if not file_path.is_file():
        raise FileNotFoundError(f"Block target file not found: {file_path}")
    spec = importlib.util.spec_from_file_location(f"_blockfit_target_{cls_name}", file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load spec from {file_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not hasattr(mod, cls_name):
        raise AttributeError(f"Class {cls_name!r} not found in {file_path}")
    return getattr(mod, cls_name)


def find_block_instances(model: Any, block_target: str) -> list[tuple[str, Any]]:
    rel_path, cls_name = parse_block_target(block_target)
    del rel_path
    try:
        block_cls = resolve_block_class(block_target)
    except Exception:
        block_cls = None
    found: list[tuple[str, Any]] = []
    for name, mod in model.named_modules():
        if not name:
            continue
        if (block_cls is not None and isinstance(mod, block_cls)) or mod.__class__.__name__ == cls_name:
            found.append((name, mod))
    # Exclude nested sub-instances if a block contains helper modules of same name
    roots: list[tuple[str, Any]] = []
    prefixes: list[str] = []
    for name, mod in found:
        if any(name.startswith(p + ".") for p in prefixes):
            continue
        roots.append((name, mod))
        prefixes.append(name)
    return roots


def external_fingerprint(model: Any, block_target: str) -> str:
    """Hash of everything OUTSIDE the target block instances (including the count and names of block slots)."""
    blocks = find_block_instances(model, block_target)
    block_prefixes = [name for name, _ in blocks]
    records: list[str] = [f"blocks={block_prefixes}"]
    for name, mod in model.named_modules():
        if any(name == p or name.startswith(p + ".") for p in block_prefixes):
            continue
        records.append(f"mod:{name}:{mod.__class__.__qualname__}")
    for name, param in model.named_parameters():
        if any(name.startswith(p + ".") for p in block_prefixes):
            continue
        records.append(f"param:{name}:{tuple(param.shape)}:{param.dtype}:{param.requires_grad}")
    for name, buf in model.named_buffers():
        if any(name.startswith(p + ".") for p in block_prefixes):
            continue
        records.append(f"buf:{name}:{tuple(buf.shape)}:{buf.dtype}")
    return hashlib.sha256("\n".join(records).encode("utf-8")).hexdigest()[:24]


def tensor_shapes(obj: Any) -> Any:
    import torch

    if isinstance(obj, torch.Tensor):
        return {"shape": list(obj.shape), "dtype": str(obj.dtype)}
    if isinstance(obj, (list, tuple)):
        return [tensor_shapes(x) for x in obj]
    if isinstance(obj, Mapping):
        return {str(k): tensor_shapes(v) for k, v in obj.items()}
    return str(type(obj).__name__)


def forward_model(adapter: Any, model: Any, example: Any) -> Any:
    if hasattr(adapter, "forward_example") and callable(adapter.forward_example):
        return adapter.forward_example(model, example)
    if isinstance(example, Mapping):
        return model(**example)
    if isinstance(example, tuple):
        return model(*example)
    return model(example)


def capture_first_block_io(adapter: Any, model: Any, block_target: str, device: Any = None) -> dict[str, Any]:
    import torch

    blocks = find_block_instances(model, block_target)
    if not blocks:
        raise RuntimeError(f"No instance of {block_target!r} found in model")
    bname, block = blocks[0]
    example = adapter.example_input()
    if device is not None:
        model = model.to(device)
        example = move_to_device(example, device)
    captured: dict[str, Any] = {}

    def hook(_mod: Any, args: tuple[Any, ...], kwargs: dict[str, Any], output: Any) -> None:
        if "args" not in captured:
            captured["args"] = detach_clone(args)
            captured["kwargs"] = detach_clone(kwargs)
            captured["output"] = detach_clone(output)

    handle = block.register_forward_hook(hook, with_kwargs=True)
    try:
        was_training = model.training
        model.eval()
        with torch.no_grad():
            model_out = forward_model(adapter, model, example)
        if was_training:
            model.train()
    finally:
        handle.remove()
    if "args" not in captured:
        raise RuntimeError(f"Block {bname!r} was never called during forward pass on example_input()")
    captured["block_name"] = bname
    captured["block"] = block
    captured["block_count"] = len(blocks)
    captured["model_out_shape"] = tensor_shapes(model_out)
    captured["in_shape"] = tensor_shapes({"args": captured["args"], "kwargs": captured["kwargs"]})
    captured["out_shape"] = tensor_shapes(captured["output"])
    return captured


def move_to_device(obj: Any, device: Any) -> Any:
    import torch

    if isinstance(obj, torch.Tensor):
        return obj.to(device)
    if isinstance(obj, tuple):
        return tuple(move_to_device(x, device) for x in obj)
    if isinstance(obj, list):
        return [move_to_device(x, device) for x in obj]
    if isinstance(obj, Mapping):
        return {k: move_to_device(v, device) for k, v in obj.items()}
    return obj


def detach_clone(obj: Any) -> Any:
    import torch

    if isinstance(obj, torch.Tensor):
        return obj.detach().clone()
    if isinstance(obj, tuple):
        return tuple(detach_clone(x) for x in obj)
    if isinstance(obj, list):
        return [detach_clone(x) for x in obj]
    if isinstance(obj, Mapping):
        return {k: detach_clone(v) for k, v in obj.items()}
    return obj


_TRACKED_FN_ATTRS = ("softmax", "layer_norm", "gelu", "relu", "fft", "ifft", "rfft", "irfft", "nonzero")


def _record_ast_signature(block: Any, sig_parts: list[str], op_counts: dict[str, int]) -> None:
    """Append normalized AST dump and functional op counts so functional-only edits get distinct hashes."""
    try:
        import inspect
        import textwrap

        src = textwrap.dedent(inspect.getsource(block.__class__))
        tree = ast.parse(src)
        sig_parts.append(f"ast:{ast.dump(tree, include_attributes=False)}")
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in _TRACKED_FN_ATTRS:
                key = f"fn:{node.attr}"
                op_counts[key] = op_counts.get(key, 0) + 1
    except Exception:
        pass


def block_stats_and_signature(block: Any, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> dict[str, Any]:
    """Count block parameters, approximate MACs via hooks, collect op types & widths, and hash structure."""
    import torch
    import torch.nn as nn

    params = sum(p.numel() for p in block.parameters())
    macs = 0
    widths: list[int] = []
    op_counts: dict[str, int] = {}
    sig_parts: list[str] = []
    hooks = []

    def make_hook(m_name: str, mod: nn.Module) -> Callable[..., None]:
        def _h(_m: nn.Module, inp: tuple[Any, ...], out: Any) -> None:
            nonlocal macs
            cls = mod.__class__.__name__
            op_counts[cls] = op_counts.get(cls, 0) + 1
            sig_parts.append(f"{m_name}:{cls}:{tensor_shapes(inp)}->{tensor_shapes(out)}")
            if isinstance(mod, nn.Linear) and isinstance(out, torch.Tensor):
                widths.extend([int(mod.in_features), int(mod.out_features)])
                elems = out.numel() // max(1, mod.out_features)
                macs += elems * mod.in_features * mod.out_features
            elif isinstance(mod, (nn.Conv1d, nn.Conv2d)) and isinstance(out, torch.Tensor):
                widths.extend([int(mod.in_channels), int(mod.out_channels)])
                k_elems = 1
                for k in mod.kernel_size:
                    k_elems *= int(k)
                macs += out.numel() * (mod.in_channels // max(1, mod.groups)) * k_elems

        return _h

    for m_name, mod in block.named_modules():
        if m_name and len(list(mod.children())) == 0:
            hooks.append(mod.register_forward_hook(make_hook(m_name, mod)))
    sig_parts.extend(f"p:{p_name}:{list(p.shape)}" for p_name, p in block.named_parameters())
    sig_parts.extend(f"b:{b_name}:{list(b.shape)}" for b_name, b in block.named_buffers())

    was_training = block.training
    block.eval()
    try:
        with torch.no_grad():
            block(*args, **dict(kwargs))
    finally:
        for h in hooks:
            h.remove()
        if was_training:
            block.train()

    _record_ast_signature(block, sig_parts, op_counts)
    graph_hash = hashlib.sha256("\n".join(sig_parts).encode("utf-8")).hexdigest()[:20]
    return {
        "params": int(params),
        "macs": int(macs),
        "widths": sorted(set(widths)),
        "op_counts": op_counts,
        "graph_hash": graph_hash,
    }


def _inspect_exported_onnx(onnx_path: Path) -> tuple[dict[str, int], str]:
    onnx_ops: dict[str, int] = {}
    try:
        import onnx

        model_proto = onnx.load(str(onnx_path))
        for node in model_proto.graph.node:
            onnx_ops[node.op_type] = onnx_ops.get(node.op_type, 0) + 1
        canon = [
            *(f"{n.op_type}:{list(n.input)}->{list(n.output)}" for n in model_proto.graph.node),
            *(f"init:{list(init.dims)}:{init.data_type}" for init in model_proto.graph.initializer),
        ]
        return onnx_ops, hashlib.sha256("\n".join(canon).encode("utf-8")).hexdigest()[:20]
    except Exception:
        return onnx_ops, ""


def _export_wrapper_to_onnx(wrapper: Any, tensor_inputs: list[Any], onnx_path: Path) -> tuple[bool, str]:
    import torch

    in_names = [f"in_{i}" for i in range(len(tensor_inputs))]
    try:
        try:
            torch.onnx.export(
                wrapper,
                tuple(tensor_inputs),
                str(onnx_path),
                input_names=in_names,
                opset_version=17,
                do_constant_folding=True,
                dynamo=False,
            )
        except TypeError:
            torch.onnx.export(
                wrapper,
                tuple(tensor_inputs),
                str(onnx_path),
                input_names=in_names,
                opset_version=17,
                do_constant_folding=True,
            )
        return onnx_path.is_file(), ""
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def export_single_block(block: Any, args: tuple[Any, ...], kwargs: Mapping[str, Any], item_dir: Path) -> dict[str, Any]:
    """Export one block instance to item_dir/block.onnx (plus block_input.pt and block_meta.json)."""
    import copy

    import torch
    import torch.nn as nn

    item_dir.mkdir(parents=True, exist_ok=True)
    block_cpu = copy.deepcopy(block).cpu().eval()
    args_cpu = move_to_device(detach_clone(args), "cpu")
    kwargs_cpu = move_to_device(detach_clone(kwargs), "cpu")

    input_pt = item_dir / "block_input.pt"
    torch.save({"args": args_cpu, "kwargs": kwargs_cpu}, input_pt)
    stats = block_stats_and_signature(block_cpu, args_cpu, kwargs_cpu)

    tensor_inputs: list[torch.Tensor] = []
    arg_template: list[Any] = []
    for a in args_cpu:
        if isinstance(a, torch.Tensor):
            arg_template.append(("tensor", len(tensor_inputs)))
            tensor_inputs.append(a)
        else:
            arg_template.append(("const", a))
    kw_template: dict[str, Any] = {}
    for k, v in kwargs_cpu.items():
        if isinstance(v, torch.Tensor):
            kw_template[k] = ("tensor", len(tensor_inputs))
            tensor_inputs.append(v)
        else:
            kw_template[k] = ("const", v)

    class _BlockWrapper(nn.Module):
        def __init__(self, inner: nn.Module) -> None:
            super().__init__()
            self.inner = inner

        def forward(self, *t_ins: torch.Tensor) -> Any:
            r_args = [t_ins[v] if tag == "tensor" else v for tag, v in arg_template]
            r_kwargs = {k: (t_ins[v] if tag == "tensor" else v) for k, (tag, v) in kw_template.items()}
            out = self.inner(*r_args, **r_kwargs)
            if isinstance(out, (tuple, list)):
                tensors = [x for x in out if isinstance(x, torch.Tensor)]
                return tuple(tensors) if len(tensors) > 1 else tensors[0]
            return out

    onnx_path = item_dir / "block.onnx"
    onnx_ops: dict[str, int] = {}
    onnx_exported = False
    onnx_error = ""
    if tensor_inputs:
        onnx_exported, onnx_error = _export_wrapper_to_onnx(_BlockWrapper(block_cpu).eval(), tensor_inputs, onnx_path)
    if onnx_exported:
        onnx_ops, onnx_hash = _inspect_exported_onnx(onnx_path)
        if onnx_hash:
            stats["onnx_graph_hash"] = onnx_hash

    merged_ops = {**stats["op_counts"], **onnx_ops}
    meta = {
        "onnx": str(onnx_path) if onnx_exported else "",
        "onnx_exported": onnx_exported,
        "onnx_error": onnx_error,
        "input_pt": str(input_pt),
        "params": stats["params"],
        "macs": stats["macs"],
        "widths": stats["widths"],
        "op_counts": merged_ops,
        "onnx_ops": onnx_ops,
        "graph_hash": stats.get("onnx_graph_hash") or stats["graph_hash"],
        "in_shape": tensor_shapes({"args": args_cpu, "kwargs": kwargs_cpu}),
    }
    (item_dir / "block_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def load_callable(spec: str, base_dir: Path | None = None) -> Callable[..., Any]:
    """Load `path/to/file.py::fn_name`."""
    if "::" not in spec:
        raise ValueError(f"Callable spec must be 'file.py::fn', got {spec!r}")
    file_part, fn_name = spec.split("::", 1)
    p = Path(file_part)
    if not p.is_absolute():
        p = ((base_dir or Path.cwd()) / p).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"Callable file not found: {p}")
    mod_spec = importlib.util.spec_from_file_location(f"_blockfit_dyn_{p.stem}_{fn_name}", p)
    if mod_spec is None or mod_spec.loader is None:
        raise ImportError(f"Cannot import {p}")
    mod = importlib.util.module_from_spec(mod_spec)
    if str(p.parent) not in sys.path:
        sys.path.insert(0, str(p.parent))
    mod_spec.loader.exec_module(mod)
    fn = getattr(mod, fn_name.strip(), None)
    if not callable(fn):
        raise AttributeError(f"{fn_name!r} in {p} is not callable")
    return fn


def _is_ignored_git_artifact(rel: str) -> bool:
    parts = rel.split("/")
    if any(p in {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"} for p in parts):
        return True
    return rel.startswith(".grove") or rel.endswith((".pyc", ".pyo", ".pyd"))


def _git_changed_files(worktree: Path, base_commit: str) -> list[str] | None:
    try:
        proc = subprocess.run(
            ["git", "diff", "--name-only", base_commit],
            cwd=str(worktree),
            capture_output=True,
            text=True,
            check=True,
        )
    except Exception:
        return None
    changed = [ln.strip().replace("\\", "/") for ln in proc.stdout.splitlines() if ln.strip()]
    try:
        untracked = subprocess.run(
            ["git", "ls-files", "--others", "--exclude-standard"],
            cwd=str(worktree),
            capture_output=True,
            text=True,
            check=True,
        )
        for ln in untracked.stdout.splitlines():
            u = ln.strip().replace("\\", "/")
            if u and not u.startswith(".grove"):
                changed.append(u)
    except Exception:
        pass
    return changed


def check_git_scope(worktree: Path, base_commit: str, block_target: str) -> tuple[bool, str]:
    """Verify git diff touches only the block target class (+ helpers in that file) or blockfit_blocks/."""
    if not base_commit:
        return True, ""
    rel_path, cls_name = parse_block_target(block_target)
    changed = _git_changed_files(worktree, base_commit)
    if changed is None:
        return True, ""

    err_msg = "Scope check failed: edits outside the allowed block scope are forbidden."
    for f in changed:
        if _is_ignored_git_artifact(f) or f == rel_path or f.startswith("blockfit_blocks/"):
            continue
        return False, err_msg

    if rel_path in changed:
        try:
            old_src = subprocess.run(
                ["git", "show", f"{base_commit}:{rel_path}"],
                cwd=str(worktree),
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            new_src = (worktree / rel_path).read_text(encoding="utf-8")
            old_defs = _top_level_defs(old_src)
            new_defs = _top_level_defs(new_src)
            for name, dump in old_defs.items():
                if name != cls_name and (name not in new_defs or new_defs[name] != dump):
                    return False, err_msg
        except Exception:
            return False, err_msg
    return True, ""


def _top_level_defs(src: str) -> dict[str, str]:
    tree = ast.parse(src)
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            out[node.name] = ast.dump(node, include_attributes=False)
        elif isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if names:
                out["assign:" + ",".join(names)] = ast.dump(node, include_attributes=False)
    return out


def compute_batch_loss(adapter: Any, model: Any, batch: Any, device: Any) -> Any:
    """Compute scalar loss via adapter.loss_fn(model, batch, device), with 2-arg fallback for (x, y) tuples."""
    import inspect

    fn = adapter.loss_fn
    try:
        sig = inspect.signature(fn)
        params = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if len(params) >= 3 or has_varargs:
            return fn(model, batch, device)
    except (TypeError, ValueError):
        return fn(model, batch, device)
    b = move_to_device(batch, device)
    if isinstance(b, (tuple, list)) and len(b) >= 2:
        pred = model(b[0])
        return fn(pred, b[1])
    raise TypeError("adapter.loss_fn must accept (model, batch, device)")


def unpack_optimizer(opt_ret: Any) -> tuple[Any, Any | None]:
    if isinstance(opt_ret, tuple) and len(opt_ret) == 2:
        return opt_ret[0], opt_ret[1]
    return opt_ret, None
