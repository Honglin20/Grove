"""Deterministic White-Box Purity Gate, AST Structural Novelty Scanner & 7-Axis Operator Profiler for XAI."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

OPERATOR_AXES: tuple[str, ...] = (
    "spectral_basis",
    "subspace_svd",
    "cov_shrinkage",
    "bayesian_mixture",
    "iterative_loop",
    "robust_stat",
    "analytic_nonlinear",
)

_MAX_SHINGLES = 220

_BLACKBOX_NN_CLASSES = frozenset(
    {
        "Linear",
        "LazyLinear",
        "Bilinear",
        "Conv1d",
        "Conv2d",
        "Conv3d",
        "LazyConv1d",
        "LazyConv2d",
        "LazyConv3d",
        "ConvTranspose1d",
        "ConvTranspose2d",
        "ConvTranspose3d",
        "LazyConvTranspose1d",
        "LazyConvTranspose2d",
        "LazyConvTranspose3d",
        "MultiheadAttention",
        "Transformer",
        "TransformerEncoder",
        "TransformerEncoderLayer",
        "TransformerDecoder",
        "TransformerDecoderLayer",
        "LSTM",
        "LSTMCell",
        "GRU",
        "GRUCell",
        "RNN",
        "RNNCell",
        "RNNBase",
        "Embedding",
        "EmbeddingBag",
    }
)

_BLACKBOX_F_FUNCS = frozenset(
    {
        "linear",
        "bilinear",
        "conv1d",
        "conv2d",
        "conv3d",
        "conv_transpose1d",
        "conv_transpose2d",
        "conv_transpose3d",
        "scaled_dot_product_attention",
        "multi_head_attention_forward",
        "embedding",
        "embedding_bag",
    }
)

_BLACKBOX_SKLEARN_CLASSES = frozenset({"MLPRegressor", "MLPClassifier", "BernoulliRBM"})
_FORBIDDEN_MODULES = ("sklearn.neural_network", "safetensors", "onnxruntime")
_WEIGHT_SUFFIXES = (".pt", ".pth", ".ckpt", ".safetensors", ".onnx")

_TENSOR_SHAPE_FACTORIES = frozenset(
    {"zeros", "ones", "randn", "rand", "empty", "full", "eye"}
)

_AXIS_CALL_TOKENS: dict[str, frozenset[str]] = {
    "spectral_basis": frozenset(
        {
            "fft",
            "ifft",
            "rfft",
            "irfft",
            "fft2",
            "ifft2",
            "rfft2",
            "irfft2",
            "fftn",
            "ifftn",
            "rfftn",
            "irfftn",
            "hfft",
            "ihfft",
            "fftshift",
            "ifftshift",
            "dct",
            "idct",
            "dctn",
            "idctn",
            "dpss",
            "slepian",
            "chebyshev",
            "chebval",
            "bessel",
            "i0",
            "jv",
            "sinc",
            "hann",
            "hann_window",
            "hamming",
            "hamming_window",
            "kaiser",
            "kaiser_window",
        }
    ),
    "subspace_svd": frozenset(
        {
            "svd",
            "svdvals",
            "svd_lowrank",
            "pca_lowrank",
            "eigh",
            "eig",
            "eigvals",
            "eigvalsh",
            "cholesky",
            "cholesky_ex",
            "qr",
            "pinv",
            "lstsq",
            "lowrank",
            "subspace",
            "klt",
        }
    ),
    "cov_shrinkage": frozenset(
        {
            "cov",
            "solve",
            "cholesky_solve",
            "solve_triangular",
            "lu_solve",
            "inv",
            "oas",
            "ledoit",
            "shrink",
            "shrinkage",
            "lmmse",
            "mmse",
            "wiener",
            "irc",
            "whiten",
            "whitening",
            "kron",
            "toeplitz",
            "solve_toeplitz",
        }
    ),
    "bayesian_mixture": frozenset(
        {
            "gmm",
            "logsumexp",
            "softmax",
            "log_softmax",
            "posterior",
            "prior",
            "responsibility",
            "mahalanobis",
            "mixture",
            "kernel",
        }
    ),
    "iterative_loop": frozenset(
        {
            "cavity",
            "damping",
            "ep",
            "oamp",
            "admm",
            "ista",
            "fista",
            "virtual_pilot",
            "pic",
            "sic",
            "jcedd",
        }
    ),
    "robust_stat": frozenset(
        {
            "irls",
            "huber",
            "student",
            "median",
            "nanmedian",
            "quantile",
            "nanquantile",
            "mad",
            "clip",
            "clamp",
            "outlier",
            "cauchy",
        }
    ),
    "analytic_nonlinear": frozenset(
        {
            "tanh",
            "atanh",
            "erf",
            "erfc",
            "bussgang",
            "constellation",
            "qam",
            "qpsk",
            "bpsk",
            "demap",
            "llr",
            "phase",
            "angle",
            "exp",
        }
    ),
}

_KNOWN_MATH_OPS: frozenset[str] = frozenset(
    set().union(*_AXIS_CALL_TOKENS.values())
    | {
        "einsum",
        "matmul",
        "bmm",
        "mm",
        "mv",
        "dot",
        "vdot",
        "inner",
        "outer",
        "tensordot",
        "conj",
        "real",
        "imag",
        "abs",
        "norm",
        "log",
        "log10",
        "log2",
        "sqrt",
        "rsqrt",
        "sin",
        "cos",
        "atan2",
        "sigmoid",
        "mean",
        "var",
        "std",
        "sum",
        "prod",
        "amax",
        "amin",
        "max",
        "min",
        "argmax",
        "argmin",
        "topk",
        "sort",
        "argsort",
        "where",
        "diag",
        "diagonal",
        "trace",
        "triu",
        "tril",
        " eye",
        "eye",
        "transpose",
        "permute",
        "reshape",
        "view",
        "cat",
        "stack",
        "convolve",
        "correlate",
        "fftconvolve",
    }
)

_FLUFF_PREFIX_RE = re.compile(r"^(?:复现|基于|继承|修改|微调|优化|改进)\s*[CM0-9]+\s*[:：·\-—]*\s*", re.IGNORECASE)
_CAMEL_RE = re.compile(r"([a-z0-9])([A-Z])")


def _is_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _clean_tag(raw: Any, fallback: str = "白盒算子探索", max_len: int = 24) -> str:
    txt = str(raw or "").strip().replace("\n", " ")
    txt = _FLUFF_PREFIX_RE.sub("", txt).strip()
    return (txt or fallback)[:max_len]


def _emit_output(payload: Mapping[str, Any], out_arg: str) -> None:
    text = json.dumps(dict(payload), ensure_ascii=False, indent=2)
    targets: list[Path] = []
    seen: set[str] = set()
    for raw_target in (out_arg, os.environ.get("OUTPUT_JSON", ""), os.environ.get("GROVE_OUTPUT_JSON", "")):
        cleaned = (raw_target or "").strip()
        if not cleaned:
            continue
        resolved = str(Path(cleaned).resolve())
        if resolved not in seen:
            seen.add(resolved)
            targets.append(Path(cleaned))
    for path in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _norm_rel(raw: str) -> str:
    s = raw.strip().replace("\\", "/").lstrip("/")
    while s.startswith("./"):
        s = s[2:].lstrip("/")
    return "" if s == "." else s.rstrip("/")


def _is_ignored_path(rel: str, extra_ignored: frozenset[str]) -> bool:
    if not rel or rel in extra_ignored:
        return True
    parts = rel.split("/")
    if parts[0] in {".grove", ".grove_pyshim", ".git"}:
        return True
    if any(p in {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"} for p in parts):
        return True
    return rel.endswith((".pyc", ".pyo", ".pyd"))


def _matches_prefix(rel_path: str, prefixes: Sequence[str]) -> bool:
    for raw_p in prefixes:
        p = _norm_rel(raw_p)
        if p and (rel_path == p or rel_path.startswith(f"{p}/")):
            return True
    return False


def _run_git_lines(worktree: Path, args: Sequence[str]) -> list[str] | None:
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotePath=false", *args],
            cwd=str(worktree),
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [ln for ln in proc.stdout.splitlines() if ln.strip()]


def _git_verify_commit(worktree: Path, ref: str) -> str:
    if not ref:
        return ""
    lines = _run_git_lines(worktree, ("rev-parse", "--verify", f"{ref}^{{commit}}"))
    return lines[0].strip() if lines else ""


def _infer_grove_root_commit(worktree: Path) -> str:
    posix = worktree.as_posix()
    marker = "/.grove/wt/"
    if marker not in posix:
        return ""
    tail = posix.split(marker, 1)[1]
    run_id = tail.split("/", 1)[0].strip()
    if not run_id:
        return ""
    return _git_verify_commit(worktree, f"refs/grove/{run_id}/root")


def _git_status_and_untracked(worktree: Path, extra_ignored: frozenset[str]) -> tuple[list[str], list[str]]:
    status_lines = _run_git_lines(worktree, ("status", "--porcelain", "-uall")) or []
    dirty: list[str] = []
    untracked: list[str] = []
    for line in status_lines:
        if len(line) < 4:
            continue
        code = line[:2]
        raw = line[3:].strip()
        if " -> " in raw:
            raw = raw.split(" -> ", 1)[1].strip()
        rel = _norm_rel(raw.strip('"'))
        if _is_ignored_path(rel, extra_ignored):
            continue
        dirty.append(rel)
        if code == "??":
            untracked.append(rel)
    head_diff = _run_git_lines(worktree, ("diff", "--name-only", "HEAD")) or []
    for raw in head_diff:
        rel = _norm_rel(raw)
        if not _is_ignored_path(rel, extra_ignored) and rel not in dirty:
            dirty.append(rel)
    return dirty, untracked


def _git_diff_against(
    worktree: Path,
    commit_ref: str,
    untracked: Sequence[str],
    extra_ignored: frozenset[str],
) -> list[str]:
    diff_lines = _run_git_lines(worktree, ("diff", "--name-only", commit_ref)) or []
    out = {_norm_rel(ln) for ln in diff_lines} | set(untracked)
    return sorted(f for f in out if not _is_ignored_path(f, extra_ignored))


def _check_git_scope(
    worktree: Path,
    spec: Mapping[str, Any],
    editable_paths: list[str],
    fixed_paths: list[str],
    hidden_test_paths: list[str],
    extra_ignored: frozenset[str],
    errors: list[str],
    warnings: list[str],
    *,
    strict_gate: bool = False,
) -> tuple[bool, list[str], str]:
    inside_wt = _run_git_lines(worktree, ("rev-parse", "--is-inside-work-tree")) is not None
    is_git = (worktree / ".git").exists() and inside_wt
    if not is_git:
        return False, [], ""

    dirty_head, untracked = _git_status_and_untracked(worktree, extra_ignored)
    base_sha = _git_verify_commit(worktree, str(spec.get("base_commit") or "").strip()) or _infer_grove_root_commit(
        worktree
    )
    parent_sha = _git_verify_commit(worktree, str(spec.get("parent_commit") or "").strip())

    changed_base = _git_diff_against(worktree, base_sha, untracked, extra_ignored) if base_sha else dirty_head
    changed_parent = _git_diff_against(worktree, parent_sha, untracked, extra_ignored) if parent_sha else dirty_head
    all_changed = sorted(set(dirty_head) | set(changed_base) | set(changed_parent))
    soft_sink = errors if strict_gate else warnings

    for rel in all_changed:
        if _matches_prefix(rel, fixed_paths):
            errors.append(f"SCOPE_VIOLATION_FIXED_PATH: Candidate modified protected fixed path '{rel}'.")
        elif _matches_prefix(rel, hidden_test_paths):
            errors.append(f"SCOPE_VIOLATION_HIDDEN_TEST: Candidate modified test data path '{rel}'.")
        elif editable_paths and not _matches_prefix(rel, editable_paths):
            soft_sink.append(
                f"ADVISORY_OUTSIDE_EDITABLE: Modified helper path '{rel}' outside primary {editable_paths}."
            )

    py_check_pool = changed_base
    if not base_sha and not py_check_pool:
        prev_head = _git_verify_commit(worktree, "HEAD~1")
        if prev_head:
            py_check_pool = _git_diff_against(worktree, prev_head, untracked, extra_ignored)

    has_py_mod = any(f.endswith(".py") and (worktree / f).is_file() for f in py_check_pool)
    if not has_py_mod:
        soft_sink.append("ADVISORY_NO_GIT_DIFF_DETECTED: No Python diff vs baseline ref detected in git status.")

    eff_parent_ref = parent_sha or "HEAD"
    if not parent_sha and not any(f.endswith(".py") for f in dirty_head):
        head_msg = _run_git_lines(worktree, ("log", "-1", "--format=%s", "HEAD")) or []
        prev_sha = _git_verify_commit(worktree, "HEAD^1")
        if prev_sha and head_msg and head_msg[0].startswith("grove task snapshot"):
            eff_parent_ref = prev_sha

    return True, all_changed, eff_parent_ref


def _collect_target_py_files(
    worktree: Path,
    editable_paths: list[str],
    fixed_paths: list[str],
    hidden_test_paths: list[str],
    all_changed: Sequence[str],
    extra_ignored: frozenset[str],
) -> list[str]:
    found: set[str] = set()
    for rel in all_changed:
        if (
            rel.endswith(".py")
            and not _is_ignored_path(rel, extra_ignored)
            and not _matches_prefix(rel, fixed_paths)
            and not _matches_prefix(rel, hidden_test_paths)
            and (worktree / rel).is_file()
        ):
            found.add(rel)

    if editable_paths:
        for raw_ep in editable_paths:
            ep = _norm_rel(raw_ep)
            target = worktree / ep
            if target.is_file() and target.suffix == ".py":
                found.add(ep)
            elif target.is_dir():
                for py_file in target.rglob("*.py"):
                    rel = py_file.relative_to(worktree).as_posix()
                    if (
                        not _is_ignored_path(rel, extra_ignored)
                        and not _matches_prefix(rel, fixed_paths)
                        and not _matches_prefix(rel, hidden_test_paths)
                    ):
                        found.add(rel)
    elif not found:
        for py_file in worktree.rglob("*.py"):
            rel = py_file.relative_to(worktree).as_posix()
            if (
                not _is_ignored_path(rel, extra_ignored)
                and not _matches_prefix(rel, fixed_paths)
                and not _matches_prefix(rel, hidden_test_paths)
            ):
                found.add(rel)
    return sorted(found)


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first))
                ids.add(id(first.value))
    return ids


def _dotted_name(node: ast.AST) -> str:
    parts: list[str] = []
    cur = node
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        return ".".join(reversed(parts))
    return ""


def _resolve_dotted(raw_dotted: str, aliases: Mapping[str, str]) -> str:
    if not raw_dotted:
        return ""
    parts = raw_dotted.split(".")
    head = aliases.get(parts[0], parts[0])
    return ".".join([head, *parts[1:]])


def _collect_imports_and_check_modules(
    tree: ast.Module,
    rel_path: str,
    errors: list[str],
) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                as_name = item.asname or item.name.split(".")[0]
                aliases[as_name] = item.name if item.asname else item.name.split(".")[0]
                if any(item.name == m or item.name.startswith(f"{m}.") for m in _FORBIDDEN_MODULES):
                    errors.append(
                        f"BLACKBOX_IMPORT_FORBIDDEN ({rel_path}:{node.lineno}): Importing '{item.name}' is forbidden."
                    )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if any(mod == m or mod.startswith(f"{m}.") for m in _FORBIDDEN_MODULES):
                errors.append(
                    f"BLACKBOX_IMPORT_FORBIDDEN ({rel_path}:{node.lineno}): Importing from '{mod}' is forbidden."
                )
            for item in node.names:
                if item.name == "*":
                    continue
                full = f"{mod}.{item.name}" if mod else item.name
                aliases[item.asname or item.name] = full
                if item.name in _BLACKBOX_SKLEARN_CLASSES:
                    errors.append(
                        f"BLACKBOX_LAYER_FORBIDDEN ({rel_path}:{node.lineno}): "
                        f"'{item.name}' is a black-box neural model."
                    )
    return aliases


def _check_resolved_symbol(resolved: str, raw: str, loc: str, errors: list[str]) -> None:
    last = resolved.rsplit(".", 1)[-1]
    prefix = resolved.rsplit(".", 1)[0] if "." in resolved else ""

    if last in _BLACKBOX_NN_CLASSES and (prefix in {"nn", "torch.nn"} or resolved.startswith("torch.nn.")):
        errors.append(
            f"BLACKBOX_LAYER_FORBIDDEN ({loc}): Neural layer '{raw}' ('{resolved}') is strictly forbidden."
        )
        return

    if last in _BLACKBOX_F_FUNCS and (
        prefix in {"F", "functional", "nn.functional", "torch.nn.functional"}
        or resolved.startswith("torch.nn.functional.")
    ):
        errors.append(
            f"BLACKBOX_FUNCTIONAL_FORBIDDEN ({loc}): Neural functional op '{raw}' ('{resolved}') is forbidden."
        )
        return

    if last in _BLACKBOX_SKLEARN_CLASSES or resolved.startswith("sklearn.neural_network."):
        errors.append(f"BLACKBOX_MODEL_FORBIDDEN ({loc}): '{raw}' ('{resolved}') is forbidden.")
        return

    if resolved in {
        "torch.load",
        "torch.jit.load",
        "torch.export.load",
        "onnx.load",
    } or resolved.startswith(("safetensors.", "onnxruntime.")):
        errors.append(f"CHECKPOINT_LOAD_FORBIDDEN ({loc}): Loading external model weights via '{raw}' is forbidden.")
        return

    if last == "load_state_dict":
        errors.append(f"CHECKPOINT_LOAD_FORBIDDEN ({loc}): Calling 'load_state_dict' is forbidden in pure white-box.")


def _collect_int_constants(tree: ast.Module) -> dict[str, int]:
    consts: dict[str, int] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            val = _eval_static_int(node.value, consts)
            if val is not None and val > 0:
                consts[node.targets[0].id] = val
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            n_args = len(node.args.args)
            n_defs = len(node.args.defaults)
            for arg, d_val in zip(node.args.args[n_args - n_defs :], node.args.defaults, strict=False):
                iv = _eval_static_int(d_val, consts)
                if iv is not None and iv > 0 and arg.arg not in consts:
                    consts[arg.arg] = iv
    return consts


def _eval_static_int(node: ast.AST, consts: Mapping[str, int]) -> int | None:
    if isinstance(node, ast.Constant) and not isinstance(node.value, bool) and isinstance(node.value, int):
        return int(node.value)
    if isinstance(node, ast.Name) and node.id in consts:
        return consts[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.FloorDiv)):
        lv = _eval_static_int(node.left, consts)
        rv = _eval_static_int(node.right, consts)
        if lv is not None and rv is not None:
            if isinstance(node.op, ast.Add):
                return lv + rv
            if isinstance(node.op, ast.Sub):
                return lv - rv
            if isinstance(node.op, ast.Mult):
                return lv * rv
            if rv != 0:
                return lv // rv
    return None


def _literal_seq_shape(node: ast.AST) -> tuple[int, tuple[int, ...]] | None:
    is_num_const = (
        isinstance(node, ast.Constant)
        and not isinstance(node.value, bool)
        and isinstance(node.value, (int, float, complex))
    )
    if is_num_const:
        return 1, ()
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        return _literal_seq_shape(node.operand)
    if isinstance(node, (ast.List, ast.Tuple)):
        if not node.elts:
            return 0, (0,)
        sub = [_literal_seq_shape(e) for e in node.elts]
        if all(s is not None for s in sub):
            first_shape = sub[0][1]  # type: ignore[index]
            total = sum(s[0] for s in sub if s is not None)
            return total, (len(node.elts), *first_shape)
    return None


def _extract_dims_from_args(args: Sequence[ast.AST], consts: Mapping[str, int]) -> tuple[int, ...] | None:
    if not args:
        return None
    if len(args) == 1 and isinstance(args[0], (ast.Tuple, ast.List)):
        dims = [_eval_static_int(e, consts) for e in args[0].elts]
    else:
        dims = [_eval_static_int(a, consts) for a in args]
    if all(d is not None and d > 0 for d in dims):
        return tuple(int(d) for d in dims if d is not None)
    return None


def _infer_parameter_shape(call_node: ast.Call, consts: Mapping[str, int]) -> tuple[int, tuple[int, ...] | None]:
    arg = call_node.args[0] if call_node.args else None
    if arg is None:
        for kw in call_node.keywords:
            if kw.arg == "data":
                arg = kw.value
                break
    if arg is None:
        return 1, ()

    lit = _literal_seq_shape(arg)
    if lit is not None:
        return max(1, lit[0]), lit[1]

    if isinstance(arg, ast.Call):
        fn_raw = _dotted_name(arg.func)
        fn_last = fn_raw.rsplit(".", 1)[-1]
        if fn_last in {"tensor", "as_tensor", "array", "asarray"} and arg.args:
            inner = _literal_seq_shape(arg.args[0])
            if inner is not None:
                return max(1, inner[0]), inner[1]
        if fn_last in _TENSOR_SHAPE_FACTORIES:
            dim_args: Sequence[ast.AST] = arg.args[:1] if fn_last == "full" else arg.args
            if not dim_args:
                for kw in arg.keywords:
                    if kw.arg in {"size", "shape"}:
                        dim_args = [kw.value]
                        break
            dims = _extract_dims_from_args(dim_args, consts)
            if dims is not None:
                if fn_last == "eye" and len(dims) == 1:
                    dims = (dims[0], dims[0])
                return math.prod(dims), dims
    return 1, None


def _is_nn_parameter_call(resolved: str, raw: str) -> bool:
    return resolved in {"nn.Parameter", "torch.nn.Parameter", "torch.nn.parameter.Parameter"} or (
        raw == "Parameter" and resolved.endswith(".Parameter")
    )


def _audit_single_file_purity(
    tree: ast.Module,
    rel_path: str,
    max_wb_params: int,
    errors: list[str],
    warnings: list[str],
) -> int:
    doc_ids = _docstring_node_ids(tree)
    aliases = _collect_imports_and_check_modules(tree, rel_path, errors)
    int_consts = _collect_int_constants(tree)
    param_count = 0

    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 1)
        loc = f"{rel_path}:{lineno}"

        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            cleaned_s = node.value.strip().lower().split("?", 1)[0]
            if cleaned_s.endswith(_WEIGHT_SUFFIXES):
                warnings.append(
                    f"ADVISORY_WEIGHT_PATH_LITERAL ({loc}): String '{node.value}' ends with checkpoint suffix."
                )

        if isinstance(node, ast.Call):
            raw_fn = _dotted_name(node.func)
            res_fn = _resolve_dotted(raw_fn, aliases)
            if raw_fn == "getattr" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                attr_name = str(node.args[1].value)
                base_name = _resolve_dotted(_dotted_name(node.args[0]), aliases)
                _check_resolved_symbol(f"{base_name}.{attr_name}".strip("."), attr_name, loc, errors)
            elif _is_nn_parameter_call(res_fn, raw_fn):
                numel, shape = _infer_parameter_shape(node, int_consts)
                param_count += numel
                if shape is not None and len(shape) >= 2 and numel > max(256, max_wb_params * 4):
                    errors.append(
                        f"BLACKBOX_DENSE_PARAMETER_MATRIX ({loc}): nn.Parameter wraps dense matrix "
                        f"shape={shape} (numel={numel}). Use explicit white-box math instead!"
                    )
                elif numel > max_wb_params:
                    warnings.append(
                        f"ADVISORY_PARAM_COUNT ({loc}): nn.Parameter numel={numel} > {max_wb_params}."
                    )
            elif raw_fn:
                _check_resolved_symbol(res_fn, raw_fn, loc, errors)
        elif isinstance(node, (ast.Attribute, ast.Name)):
            raw_sym = _dotted_name(node)
            if raw_sym:
                res_sym = _resolve_dotted(raw_sym, aliases)
                if res_sym.rsplit(".", 1)[-1] in (_BLACKBOX_NN_CLASSES | _BLACKBOX_SKLEARN_CLASSES):
                    _check_resolved_symbol(res_sym, raw_sym, loc, errors)

    return param_count


def _canonical_math_token(name: str) -> str:
    low = name.lower()
    if low in _KNOWN_MATH_OPS:
        return low
    stripped = low.rstrip("123dn")
    if stripped in {"fft", "ifft", "rfft", "irfft", "dct", "idct"}:
        return stripped
    return ""


def _const_node_label(val: Any) -> str:
    if isinstance(val, bool):
        return "BOOL"
    if isinstance(val, (int, float, complex)):
        return "NUM"
    if isinstance(val, (str, bytes)):
        return "STR"
    return "CONST"


def _is_signed_numeric_unary(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and not isinstance(node.operand.value, bool)
        and isinstance(node.operand.value, (int, float, complex))
    )


def _op_node_label(node: ast.AST) -> str:
    if isinstance(node, ast.UnaryOp):
        return "NUM" if _is_signed_numeric_unary(node) else f"Unary:{type(node.op).__name__}"
    if isinstance(node, ast.BinOp):
        return f"Bin:{type(node.op).__name__}"
    if isinstance(node, ast.AugAssign):
        return f"Aug:{type(node.op).__name__}"
    if isinstance(node, ast.BoolOp):
        return f"BoolOp:{type(node.op).__name__}"
    if isinstance(node, ast.Compare):
        ops = ",".join(type(op).__name__ for op in node.ops)
        return f"Cmp:{ops}"
    return ""


def _node_label(node: ast.AST, call_func_ids: set[int]) -> str:
    if isinstance(node, ast.Constant):
        return _const_node_label(node.value)
    op_lbl = _op_node_label(node)
    if op_lbl:
        return op_lbl
    if isinstance(node, ast.Attribute):
        m_tok = _canonical_math_token(node.attr)
        return f"AttrOp:{m_tok}" if m_tok else "Attr"
    if isinstance(node, ast.Name):
        if id(node) in call_func_ids:
            m_tok = _canonical_math_token(node.id)
            return f"CallOp:{m_tok}" if m_tok else "CallFn"
        return "Var"
    return "Arg" if isinstance(node, ast.arg) else type(node).__name__


_SKIP_AST_WRAPPER_TYPES = (
    ast.Load,
    ast.Store,
    ast.Del,
    ast.operator,
    ast.unaryop,
    ast.boolop,
    ast.cmpop,
)


def _iter_meaningful_children(node: ast.AST, doc_ids: set[int]) -> list[ast.AST]:
    if _is_signed_numeric_unary(node):
        return []
    return [
        child
        for child in ast.iter_child_nodes(node)
        if id(child) not in doc_ids and not isinstance(child, (ast.Import, ast.ImportFrom, *_SKIP_AST_WRAPPER_TYPES))
    ]


def _visit_shingle_subtree(
    cur: ast.AST,
    doc_ids: set[int],
    call_func_ids: set[int],
    raw_shingles: set[str],
) -> int:
    count = 1
    p_lbl = _node_label(cur, call_func_ids)
    children = _iter_meaningful_children(cur, doc_ids)
    child_lbls = [_node_label(c, call_func_ids) for c in children]
    for idx in range(len(child_lbls) - 1):
        raw_shingles.add(f"{p_lbl}[{child_lbls[idx]},{child_lbls[idx + 1]}]")
    for c_node, c_lbl in zip(children, child_lbls, strict=True):
        g_children = _iter_meaningful_children(c_node, doc_ids)
        if not g_children:
            raw_shingles.add(f"{p_lbl}>{c_lbl}>_")
        for g_node in g_children:
            g_lbl = _node_label(g_node, call_func_ids)
            raw_shingles.add(f"{p_lbl}>{c_lbl}>{g_lbl}")
        count += _visit_shingle_subtree(c_node, doc_ids, call_func_ids, raw_shingles)
    return count


def _extract_shingles_and_node_count(trees: Sequence[ast.Module]) -> tuple[list[str], int]:
    raw_shingles: set[str] = set()
    total_nodes = 0

    for tree in trees:
        doc_ids = _docstring_node_ids(tree)
        call_func_ids = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        for stmt in _iter_meaningful_children(tree, doc_ids):
            total_nodes += _visit_shingle_subtree(stmt, doc_ids, call_func_ids, raw_shingles)

    if len(raw_shingles) <= _MAX_SHINGLES:
        return sorted(raw_shingles), max(1, total_nodes)

    ranked = sorted(
        raw_shingles,
        key=lambda s: hashlib.blake2s(s.encode("utf-8"), digest_size=8).hexdigest(),
    )
    return sorted(ranked[:_MAX_SHINGLES]), max(1, total_nodes)


def _jaccard(set_a: set[str], seq_b: Sequence[Any]) -> float:
    set_b = {str(x) for x in seq_b if str(x)}
    if not set_a and not set_b:
        return 1.0
    if not set_a or not set_b:
        return 0.0
    union_n = len(set_a | set_b)
    return len(set_a & set_b) / union_n if union_n else 0.0


def _max_similarity(shingles: Sequence[str], pool: Any) -> tuple[bool, float]:
    if not isinstance(pool, list):
        return False, 0.0
    valid_refs = [ref for ref in pool if isinstance(ref, list) and len(ref) > 0]
    if not valid_refs:
        return False, 0.0
    s_set = set(shingles)
    return True, max(_jaccard(s_set, ref) for ref in valid_refs)


def _strip_docstrings_ast_dump(src: str) -> str:
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return src.strip()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                node.body = node.body[1:] or [ast.Pass()]
    return ast.dump(tree, include_attributes=False)


def _has_effective_code_change_vs_parent(
    worktree: Path,
    parent_ref: str,
    target_py_files: Sequence[str],
) -> bool:
    if not parent_ref:
        return True
    for rel in target_py_files:
        cur_path = worktree / rel
        if not cur_path.is_file():
            continue
        cur_src = cur_path.read_text(encoding="utf-8", errors="replace")
        try:
            proc = subprocess.run(
                ["git", "-c", "core.quotePath=false", "show", f"{parent_ref}:{rel}"],
                cwd=str(worktree),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return True
        if proc.returncode != 0:
            return True
        if _strip_docstrings_ast_dump(cur_src) != _strip_docstrings_ast_dump(proc.stdout):
            return True
    return False


def _split_identifier_tokens(name: str) -> list[str]:
    de_camel = _CAMEL_RE.sub(r"\1_\2", name).lower()
    raw_parts = [p for p in re.split(r"[^a-z0-9]+", de_camel) if p]
    tokens: list[str] = list(raw_parts)
    for part in raw_parts:
        stripped = part.rstrip("123dn")
        if stripped in {"fft", "ifft", "rfft", "irfft", "dct", "idct"} and stripped not in tokens:
            tokens.append(stripped)
    return tokens


def _loop_has_refinement_math(loop_node: ast.For | ast.While) -> bool:
    has_assign = False
    has_math = False
    for sub in ast.walk(loop_node):
        if sub is loop_node:
            continue
        if isinstance(sub, (ast.Assign, ast.AugAssign)):
            has_assign = True
        if isinstance(sub, (ast.BinOp, ast.Call)):
            has_math = True
        if has_assign and has_math:
            return True
    return False


def _extract_operator_profile(trees: Sequence[ast.Module]) -> dict[str, float]:
    weights: dict[str, float] = dict.fromkeys(OPERATOR_AXES, 0.0)
    seen_ident_hits: set[tuple[str, str]] = set()

    for tree in trees:
        doc_ids = _docstring_node_ids(tree)
        for node in ast.walk(tree):
            if id(node) in doc_ids:
                continue
            if isinstance(node, (ast.For, ast.While)) and _loop_has_refinement_math(node):
                weights["iterative_loop"] += 1.5
            elif isinstance(node, ast.Call):
                fn_name = _dotted_name(node.func).rsplit(".", 1)[-1]
                tokens = set(_split_identifier_tokens(fn_name)) | ({fn_name.lower()} if fn_name else set())
                for axis in OPERATOR_AXES:
                    if tokens & _AXIS_CALL_TOKENS[axis]:
                        weights[axis] += 1.0
            elif isinstance(node, (ast.FunctionDef, ast.Name, ast.arg)):
                ident = (
                    node.name
                    if isinstance(node, ast.FunctionDef)
                    else (node.id if isinstance(node, ast.Name) else node.arg)
                )
                tokens = set(_split_identifier_tokens(ident))
                if "virtual" in tokens and "pilot" in tokens:
                    tokens.add("virtual_pilot")
                for axis in OPERATOR_AXES:
                    for tok in tokens & _AXIS_CALL_TOKENS[axis]:
                        key = (axis, tok)
                        if key not in seen_ident_hits:
                            seen_ident_hits.add(key)
                            weights[axis] += 0.45

    return {
        axis: (round(weights[axis] / (weights[axis] + 1.5), 4) if weights[axis] > 0.0 else 0.0)
        for axis in OPERATOR_AXES
    }


def _is_json_primitive(val: Any) -> bool:
    return val is None or isinstance(val, (str, bool)) or _is_num(val)


def _normalize_pc_mapping(raw_pc: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for k, v in raw_pc.items():
        name = str(k).strip()
        if not name:
            continue
        if isinstance(v, Mapping):
            entry: dict[str, Any] = {"name": name}
            for sk, sv in v.items():
                if _is_json_primitive(sv):
                    entry[str(sk)] = sv
            out.append(entry)
        elif _is_json_primitive(v):
            out.append({"name": name, "value": v})
        elif isinstance(v, list) and all(_is_num(x) for x in v):
            out.append({"name": name, "value": [float(x) for x in v]})
        else:
            out.append({"name": name, "value": str(v)})
    return out


def _normalize_pc_list(raw_pc: Sequence[Any], errors: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_pc):
        if isinstance(item, Mapping):
            name = str(item.get("name") or f"const_{idx + 1}").strip()
            clean_item: dict[str, Any] = {"name": name}
            for sk, sv in item.items():
                if str(sk) != "name" and _is_json_primitive(sv):
                    clean_item[str(sk)] = sv
            out.append(clean_item)
        elif isinstance(item, str) and item.strip():
            out.append({"name": item.strip()})
        elif _is_num(item):
            out.append({"name": f"const_{idx + 1}", "value": float(item)})
        else:
            errors.append(f"PROPOSAL_INVALID: physical_constants[{idx}] must be an object or scalar.")
    return out


def _normalize_physical_constants(raw_pc: Any, errors: list[str]) -> list[dict[str, Any]]:
    if raw_pc is None:
        return []
    if isinstance(raw_pc, Mapping):
        return _normalize_pc_mapping(raw_pc)
    if isinstance(raw_pc, list):
        return _normalize_pc_list(raw_pc, errors)
    errors.append("PROPOSAL_INVALID: 'physical_constants' in proposal.json must be an object or list.")
    return []


def _count_declared_constants(constants: Sequence[Mapping[str, Any]]) -> int:
    return sum(
        max(1, len(item["value"])) if isinstance(item.get("value"), list) else 1
        for item in constants
    )


CHECKLIST_KEYS: tuple[str, ...] = (
    "pure_whitebox",
    "not_micro_tweak",
    "residual_targeted",
    "escaped_plateau",
    "train_only_calibrated",
)


def _normalize_checklist(raw_cl: Any, warnings: list[str]) -> dict[str, bool]:
    if not isinstance(raw_cl, Mapping):
        warnings.append("CHECKLIST_ADVISORY: proposal.json omitted 'checklist'; defaulting to critic audit.")
        return dict.fromkeys(CHECKLIST_KEYS, True)
    out: dict[str, bool] = {}
    for k in CHECKLIST_KEYS:
        val = raw_cl.get(k, True)
        passed = bool(val) if isinstance(val, bool) else str(val).strip().lower() not in {"false", "0", "no"}
        out[k] = passed
        if not passed:
            warnings.append(f"CHECKLIST_SELF_FLAG: Agent marked checklist item '{k}' as False.")
    return out


def _validate_proposal(
    proposal_path: Path,
    cand_id: str,
    warnings: list[str],
) -> tuple[str, str, str, list[dict[str, Any]], dict[str, bool]]:
    default_cl = dict.fromkeys(CHECKLIST_KEYS, True)
    if not proposal_path.is_file():
        warnings.append(f"PROPOSAL_ADVISORY: Missing proposal.json at '{proposal_path}'; using defaults.")
        return _clean_tag("", fallback=cand_id), "whitebox", "(auto-extracted pure white-box)", [], default_cl

    try:
        loaded = json.loads(proposal_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        warnings.append(f"PROPOSAL_ADVISORY: Malformed proposal.json ({exc}); using defaults.")
        return _clean_tag("", fallback=cand_id), "whitebox", "(auto-extracted pure white-box)", [], default_cl

    if not isinstance(loaded, Mapping):
        warnings.append("PROPOSAL_ADVISORY: proposal.json root is not an object; using defaults.")
        return _clean_tag("", fallback=cand_id), "whitebox", "(auto-extracted pure white-box)", [], default_cl

    eq_summary = str(loaded.get("equation_summary") or loaded.get("mechanism_rationale") or "").strip()
    if not eq_summary:
        warnings.append("PROPOSAL_ADVISORY: 'equation_summary' omitted in proposal.json.")
        eq_summary = "(pure white-box formulation — see derivation.md & source)"

    raw_tag = str(loaded.get("change_tag") or loaded.get("title") or "").strip()
    change_tag = _clean_tag(raw_tag, fallback=cand_id)
    paradigm_family = (str(loaded.get("paradigm_family") or "whitebox").strip() or "whitebox")[:48]
    phys_consts = _normalize_physical_constants(loaded.get("physical_constants"), warnings)
    checklist = _normalize_checklist(loaded.get("checklist"), warnings)
    return change_tag, paradigm_family, eq_summary[:500], phys_consts, checklist


def _extra_ignored_worktree_relpaths(worktree: Path, paths: Sequence[str]) -> frozenset[str]:
    rels: set[str] = set()
    for raw in paths:
        cleaned = (raw or "").strip()
        if not cleaned:
            continue
        try:
            rel = Path(cleaned).resolve().relative_to(worktree).as_posix()
            rels.add(_norm_rel(rel))
        except ValueError:
            continue
    return frozenset(rels)


def _check_novelty_and_taboo(
    *,
    mode: str,
    min_leap_novelty: float,
    shingles: Sequence[str],
    spec: Mapping[str, Any],
    is_git: bool,
    worktree: Path,
    eff_parent_ref: str,
    target_py_files: Sequence[str],
    sink: list[str],
    checklist: dict[str, bool],
) -> tuple[float, float, float]:
    has_refs, max_ref_sim = _max_similarity(shingles, spec.get("reference_shingles"))
    has_taboo, max_taboo_sim = _max_similarity(shingles, spec.get("taboo_shingles"))
    ast_novelty = round(1.0 - max_ref_sim, 4) if has_refs else 1.0

    if mode in ("genesis", "paradigm_leap") and has_refs and ast_novelty < min_leap_novelty:
        checklist["not_micro_tweak"] = False
        sink.append(
            f"CHECKLIST_MICRO_TWEAK_SUSPECTED: AST novelty {ast_novelty:.2f} < {min_leap_novelty:.2f} in {mode} mode."
        )

    taboo_sim_cap = 1.0 - min_leap_novelty * 0.85
    if has_taboo and max_taboo_sim > taboo_sim_cap:
        checklist["escaped_plateau"] = False
        sink.append(
            f"CHECKLIST_PLATEAU_OVERLAP: Candidate AST resembles a retired local-optimum framework "
            f"(similarity {max_taboo_sim:.2f})."
        )

    if (
        mode not in ("genesis", "paradigm_leap")
        and has_refs
        and max_ref_sim > 0.995
        and is_git
        and not _has_effective_code_change_vs_parent(worktree, eff_parent_ref, target_py_files)
    ):
        checklist["not_micro_tweak"] = False
        sink.append("CHECKLIST_NO_STRUCTURAL_CHANGE: Near-identical AST (>99.5%) to parent.")

    return ast_novelty, round(max_ref_sim, 4), round(max_taboo_sim, 4)


def run_candidate_gate(worktree: Path, proposal_path: Path, spec: Mapping[str, Any], out_arg: str) -> dict[str, Any]:
    """Execute white-box purity check (hard) + anti-micro-tweak checklist & novelty profiling (advisory by default)."""
    errors: list[str] = []
    warnings: list[str] = []
    cand_id = str(spec.get("cand_id") or "C000")
    mode = str(spec.get("mode") or "genesis")
    strict_gate = bool(spec.get("strict_gate", False))
    editable_paths = [str(p) for p in (spec.get("editable_paths") or ()) if str(p).strip()]
    fixed_paths = [str(p) for p in (spec.get("fixed_paths") or ()) if str(p).strip()]
    hidden_test_paths = [str(p) for p in (spec.get("hidden_test_paths") or ()) if str(p).strip()]
    max_wb_params = max(0, int(spec.get("max_whitebox_params") if spec.get("max_whitebox_params") is not None else 64))
    min_leap_nov = float(spec.get("min_leap_novelty") if spec.get("min_leap_novelty") is not None else 0.32)

    extra_ignored = _extra_ignored_worktree_relpaths(
        worktree,
        (str(proposal_path), out_arg, os.environ.get("OUTPUT_JSON", ""), os.environ.get("GROVE_OUTPUT_JSON", "")),
    )

    is_git, all_changed, eff_parent_ref = _check_git_scope(
        worktree,
        spec,
        editable_paths,
        fixed_paths,
        hidden_test_paths,
        extra_ignored,
        errors,
        warnings,
        strict_gate=strict_gate,
    )
    target_py_files = _collect_target_py_files(
        worktree, editable_paths, fixed_paths, hidden_test_paths, all_changed, extra_ignored
    )
    if not target_py_files:
        errors.append("NO_TARGET_PYTHON_FILES: Found zero candidate Python (.py) files in repository.")

    change_tag, paradigm_family, eq_summary, phys_consts, checklist = _validate_proposal(
        proposal_path, cand_id, warnings
    )

    purity_error_start = len(errors)
    parsed_trees: list[ast.Module] = []
    nn_param_count = 0
    for rel in target_py_files:
        fpath = worktree / rel
        try:
            src = fpath.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
        except UnicodeDecodeError as exc:
            errors.append(f"ENCODING_ERROR ({rel}): File is not valid UTF-8: {exc}")
            continue
        except SyntaxError as exc:
            errors.append(f"SYNTAX_ERROR ({rel}:{exc.lineno or 1}): {exc.msg}")
            continue
        parsed_trees.append(tree)
        nn_param_count += _audit_single_file_purity(tree, rel, max_wb_params, errors, warnings)

    n_white_params = nn_param_count + _count_declared_constants(phys_consts)
    if n_white_params > max_wb_params:
        (errors if strict_gate else warnings).append(
            f"ADVISORY_PARAM_BUDGET: Total declared constants ({n_white_params}) > soft guide ({max_wb_params})."
        )
    is_pure_whitebox = bool(parsed_trees) and (len(errors) == purity_error_start)
    checklist["pure_whitebox"] = is_pure_whitebox

    shingles, ast_nodes = _extract_shingles_and_node_count(parsed_trees) if parsed_trees else ([], 0)
    nov_sink = errors if strict_gate else warnings
    if parsed_trees:
        ast_novelty, max_ref_sim, max_taboo_sim = _check_novelty_and_taboo(
            mode=mode,
            min_leap_novelty=min_leap_nov,
            shingles=shingles,
            spec=spec,
            is_git=is_git,
            worktree=worktree,
            eff_parent_ref=eff_parent_ref,
            target_py_files=target_py_files,
            sink=nov_sink,
            checklist=checklist,
        )
        op_profile = _extract_operator_profile(parsed_trees)
    else:
        ast_novelty, max_ref_sim, max_taboo_sim = 0.0, 0.0, 0.0
        op_profile = dict.fromkeys(OPERATOR_AXES, 0.0)

    checklist_passed = sum(1 for v in checklist.values() if v)
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "checklist": checklist,
        "checklist_passed": checklist_passed,
        "checklist_total": len(CHECKLIST_KEYS),
        "cand_id": cand_id,
        "mode": mode,
        "is_pure_whitebox": is_pure_whitebox,
        "n_white_params": n_white_params,
        "ast_nodes": ast_nodes,
        "ast_novelty": ast_novelty,
        "max_ref_sim": max_ref_sim,
        "max_taboo_sim": max_taboo_sim,
        "ast_shingles": shingles,
        "operator_profile": op_profile,
        "change_tag": change_tag,
        "paradigm_family": paradigm_family,
        "equation_summary": eq_summary,
        "physical_constants": phys_consts,
        "audited_files": target_py_files,
    }


def _load_spec(raw_spec: str) -> tuple[dict[str, Any], str]:
    spath = Path(raw_spec)
    if spath.is_file():
        try:
            loaded = json.loads(spath.read_text(encoding="utf-8"))
        except ValueError as exc:
            return {}, f"Invalid JSON in gate spec file '{spath}': {exc}"
        return (dict(loaded) if isinstance(loaded, Mapping) else {}), (
            "" if isinstance(loaded, Mapping) else "Gate spec root must be a JSON object."
        )
    if raw_spec.lstrip().startswith("{"):
        try:
            loaded = json.loads(raw_spec)
        except ValueError as exc:
            return {}, f"Invalid inline gate spec JSON: {exc}"
        return (dict(loaded) if isinstance(loaded, Mapping) else {}), (
            "" if isinstance(loaded, Mapping) else "Gate spec root must be a JSON object."
        )
    return {}, f"Missing gate spec file at '{spath}'."


def main() -> int:
    ap = argparse.ArgumentParser(description="XAI Pure White-Box & AST Structural Novelty Gate.")
    ap.add_argument("--worktree", required=True, help="Path to candidate worktree")
    ap.add_argument("--proposal", required=True, help="Path to candidate proposal.json")
    ap.add_argument("--spec", required=True, help="Path to gate_spec.json")
    ap.add_argument("--out", default="", help="Path to output gate result JSON")
    args = ap.parse_args()

    spec, spec_err = _load_spec(args.spec)
    wt = Path(args.worktree).resolve()
    if spec_err or not wt.is_dir():
        err_msg = spec_err or f"Candidate worktree directory does not exist: {wt}"
        _emit_output(
            {
                "ok": False,
                "errors": [err_msg],
                "is_pure_whitebox": False,
                "n_white_params": 0,
                "ast_nodes": 0,
                "ast_novelty": 0.0,
                "ast_shingles": [],
                "operator_profile": dict.fromkeys(OPERATOR_AXES, 0.0),
                "change_tag": "gate_error",
                "paradigm_family": "whitebox",
                "equation_summary": "",
                "physical_constants": [],
            },
            args.out,
        )
        return 0

    result = run_candidate_gate(wt, Path(args.proposal), spec, args.out)
    _emit_output(result, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
