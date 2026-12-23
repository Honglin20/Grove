"""Static AST architecture boundary guard for Grove v0.3.1.

Enforces first-principles isolation across all `src/grove/**/*.py`
(`src/grove/{runtime,host,plot,web}` and top-level `src/grove/*.py`):
1. Never imports `methods` or `methods.*` statically (`import` / `from`) or dynamically
   (`importlib.import_module` / `__import__` via constants, f-strings, `+`, `%`, or `.format`).
2. Contains zero hardcoded preset/competitor method names
   (`evotrias`, `prof_opt`, `nas_agent`, `mcts`, `greedy`, ...).
3. Contains zero ML/DL/optimization domain vocabulary
   (`fitness`, `epoch`, `cuda`, `nccl`, `pytorch`, `population`, ...),
   and additionally zero hardware-pool or evolution terms (`gpu`, `lineage`, `pareto`, ...) inside
   `{runtime, host}` and top-level `{mcp.py, doctor.py}`.
4. Includes mandatory negative self-tests proving the scanner catches every violation category.
"""

from __future__ import annotations

import ast
import re
import tokenize
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
GROVE_SRC = REPO_ROOT / "src" / "grove"
SUBPACKAGE_LAYERS: tuple[str, ...] = ("runtime", "host", "plot", "web")
ALL_VALID_LAYERS: frozenset[str] = frozenset((*SUBPACKAGE_LAYERS, "top_strict", "top_public"))
STRICT_TOP_LEVEL_FILES: frozenset[str] = frozenset({"mcp.py", "doctor.py"})

# Forbidden everywhere in src/grove/**/*.py
FORBIDDEN_METHOD_NAMES: frozenset[str] = frozenset(
    {
        "evotrias",
        "evoresearch",
        "genesis_nas",
        "genesisnas",
        "prof_opt",
        "profopt",
        "nas_agent",
        "nasagent",
        "mcts",
        "greedy",
        "fast_evolve",
        "fastevolve",
        "llmatic",
        "rz_nas",
        "nader",
    }
)

FORBIDDEN_DOMAIN_TERMS_ALL: frozenset[str] = frozenset(
    {
        "fitness",
        "epoch",
        "epochs",
        "train_loss",
        "val_loss",
        "val_acc",
        "learning_rate",
        "zero_cost",
        "makespan",
        "pytorch",
        "torchrun",
        "cuda",
        "nccl",
        "nvidia",
        "population",
        "crossover",
        "mutation",
        "backprop",
        "backpropagation",
        "ucb1",
        "uct",
        "hill_climb",
        "resnet",
        "cifar",
        "imagenet",
    }
)

# Forbidden specifically in src/grove/{runtime,host} and src/grove/{mcp.py,doctor.py}
# (`lineage` is one of the 13 closed chart types in grove.spec/plot/web per panel-contract.md,
#  but MUST NEVER appear in runtime, host, mcp, or doctor; likewise `gpu` must never be hardcoded)
FORBIDDEN_DOMAIN_TERMS_RUNTIME_HOST: frozenset[str] = frozenset(
    {
        "gpu",
        "gpus",
        "tpu",
        "npu",
        "lineage",
        "pareto",
        "hyperparameter",
        "neural",
        "chromosome",
        "elite",
        "offspring",
    }
)

# The one named exception (docs/architecture/master-plan.md §2.4, 2026-12-24): the base's progress parser
# reads the ``Epoch 2/5`` line that training scripts print on their own and labels what it read ``epoch 2/5``;
# it knows no method. Those two words are allowed in that one file, and nowhere else.
ALLOWED_TERMS_IN_FILE: dict[str, frozenset[str]] = {
    "src/grove/runtime/progress.py": frozenset({"epoch", "epochs"}),
}

_CAMEL_BOUNDARY_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_WORD_SPLIT_RE = re.compile(r"[^A-Za-z0-9_]+")


@dataclass(frozen=True, slots=True)
class BoundaryViolation:
    filepath: str
    lineno: int
    kind: str
    detail: str


def _extract_normalized_tokens(text: str) -> set[str]:
    """Split text into snake_case chunks AND individual camel/snake subwords for matching."""
    found: set[str] = set()
    for raw_word in _WORD_SPLIT_RE.split(text):
        if not raw_word:
            continue
        lowered = raw_word.lower().strip("_")
        if lowered:
            found.add(lowered)
        decamel = _CAMEL_BOUNDARY_RE.sub("_", raw_word).lower()
        parts = [p for p in decamel.split("_") if p]
        found.update(parts)
        for idx in range(len(parts) - 1):
            found.add(f"{parts[idx]}_{parts[idx + 1]}")
    return found


def _is_methods_module_target(mod_name: str | None) -> bool:
    if not mod_name:
        return False
    stripped = mod_name.lstrip(".")
    return stripped == "methods" or stripped.startswith("methods.")


def _extract_static_expr_template(expr: ast.AST) -> str:
    """Reconstruct static string prefix/template from constants, f-strings, +, %, and .format()."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return expr.value
    if isinstance(expr, ast.JoinedStr):
        chunks: list[str] = []
        for val in expr.values:
            if isinstance(val, ast.Constant) and isinstance(val.value, str):
                chunks.append(val.value)
            else:
                chunks.append("<expr>")
        return "".join(chunks)
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Add):
        left = _extract_static_expr_template(expr.left)
        right = _extract_static_expr_template(expr.right)
        return f"{left or '<expr>'}{right or '<expr>'}"
    if isinstance(expr, ast.BinOp) and isinstance(expr.op, ast.Mod):
        return _extract_static_expr_template(expr.left)
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "format"
    ):
        return _extract_static_expr_template(expr.func.value)
    return ""


def scan_source(source: str, *, filepath: str, layer: str) -> list[BoundaryViolation]:
    """Scan Python source code for architecture boundary violations."""
    if layer not in ALL_VALID_LAYERS:
        raise ValueError(f"Unknown guarded layer: {layer!r}")

    forbidden_vocab = set(FORBIDDEN_METHOD_NAMES) | set(FORBIDDEN_DOMAIN_TERMS_ALL)
    if layer in ("runtime", "host", "top_strict"):
        forbidden_vocab |= set(FORBIDDEN_DOMAIN_TERMS_RUNTIME_HOST)

    tree = ast.parse(source, filename=filepath)
    violations: list[BoundaryViolation] = []

    def check_text(text: str, lineno: int, context: str) -> None:
        tokens = _extract_normalized_tokens(text)
        hits = sorted(tokens & (forbidden_vocab - ALLOWED_TERMS_IN_FILE.get(filepath, frozenset())))
        for hit in hits:
            kind = "forbidden_method_name" if hit in FORBIDDEN_METHOD_NAMES else "forbidden_domain_term"
            violations.append(
                BoundaryViolation(
                    filepath=filepath,
                    lineno=lineno,
                    kind=kind,
                    detail=f"{context} contains forbidden token {hit!r}",
                )
            )

    for node in ast.walk(tree):
        lineno = getattr(node, "lineno", 1)

        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_methods_module_target(alias.name):
                    violations.append(
                        BoundaryViolation(
                            filepath=filepath,
                            lineno=lineno,
                            kind="forbidden_import",
                            detail=f"Forbidden import of methods package: {alias.name!r}",
                        )
                    )
                check_text(alias.name, lineno, "import")
                if alias.asname:
                    check_text(alias.asname, lineno, "import alias")

        elif isinstance(node, ast.ImportFrom):
            if _is_methods_module_target(node.module):
                violations.append(
                    BoundaryViolation(
                        filepath=filepath,
                        lineno=lineno,
                        kind="forbidden_import",
                        detail=f"Forbidden from-import of methods package: {node.module!r}",
                    )
                )
            if node.module:
                check_text(node.module, lineno, "from-import module")
            for alias in node.names:
                if _is_methods_module_target(alias.name):
                    violations.append(
                        BoundaryViolation(
                            filepath=filepath,
                            lineno=lineno,
                            kind="forbidden_import",
                            detail=f"Forbidden import of methods symbol: {alias.name!r}",
                        )
                    )
                check_text(alias.name, lineno, "imported symbol")
                if alias.asname:
                    check_text(alias.asname, lineno, "import alias")

        elif isinstance(node, ast.Call):
            # Detect importlib.import_module(...) or __import__(...) across constants, f-strings, +, %, .format
            func_name = ""
            if isinstance(node.func, ast.Name):
                func_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                func_name = node.func.attr
            if func_name in ("import_module", "__import__") and node.args:
                template = _extract_static_expr_template(node.args[0])
                if _is_methods_module_target(template):
                    violations.append(
                        BoundaryViolation(
                            filepath=filepath,
                            lineno=lineno,
                            kind="forbidden_import",
                            detail=f"Forbidden dynamic import of methods package: {template!r}",
                        )
                    )

        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            check_text(node.name, lineno, f"definition {node.name!r}")

        elif isinstance(node, ast.arg):
            check_text(node.arg, lineno, f"parameter {node.arg!r}")

        elif isinstance(node, ast.Name):
            check_text(node.id, lineno, f"identifier {node.id!r}")

        elif isinstance(node, ast.Attribute):
            check_text(node.attr, lineno, f"attribute {node.attr!r}")

        elif isinstance(node, ast.keyword) and node.arg:
            check_text(node.arg, lineno, f"keyword argument {node.arg!r}")

        elif isinstance(node, ast.ExceptHandler) and node.name:
            check_text(node.name, lineno, f"except alias {node.name!r}")

        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            for gname in node.names:
                check_text(gname, lineno, f"scope declaration {gname!r}")

        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            check_text(node.name, lineno, f"match binding {node.name!r}")

        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            check_text(node.value, lineno, "string literal")

    # Also scan Python comments so domain leakage cannot hide in comments
    for tok in tokenize.generate_tokens(StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            check_text(tok.string, tok.start[0], "comment")

    return violations


def scan_grove_layers(grove_root: Path = GROVE_SRC, *, repo_root: Path = REPO_ROOT) -> list[BoundaryViolation]:
    """Scan all Python files under src/grove/{runtime,host,plot,web} AND top-level src/grove/*.py."""
    all_violations: list[BoundaryViolation] = []

    # 1. Top-level src/grove/*.py
    if grove_root.exists():
        for py_file in sorted(grove_root.glob("*.py")):
            # as_posix(): violation filepaths are compared against posix-style strings below
            rel = py_file.relative_to(repo_root).as_posix() if py_file.is_relative_to(repo_root) else py_file.name
            top_layer = "top_strict" if py_file.name in STRICT_TOP_LEVEL_FILES else "top_public"
            source = py_file.read_text(encoding="utf-8")
            all_violations.extend(scan_source(source, filepath=rel, layer=top_layer))

    # 2. Guarded subpackages src/grove/{runtime,host,plot,web}
    for layer in SUBPACKAGE_LAYERS:
        layer_dir = grove_root / layer
        if not layer_dir.exists():
            continue
        for py_file in sorted(layer_dir.rglob("*.py")):
            rel = py_file.relative_to(repo_root).as_posix() if py_file.is_relative_to(repo_root) else py_file.as_posix()
            source = py_file.read_text(encoding="utf-8")
            all_violations.extend(scan_source(source, filepath=rel, layer=layer))

    return all_violations


# ---------------------------------------------------------------------------
# 1. Self-Tests Proving the Scanner Detects Violations
# ---------------------------------------------------------------------------


class TestArchitectureScannerSelfProof:
    def test_catches_static_and_dynamic_methods_imports(self) -> None:
        bad_code = (
            "import methods.custom\n"
            "from methods import loader_helper\n"
            "import importlib\n"
            "name = 'demo'\n"
            "m1 = importlib.import_module('methods.demo.flow')\n"
            "m2 = importlib.import_module(f'methods.{name}.flow')\n"
            "m3 = __import__('methods.' + name)\n"
            "m4 = importlib.import_module('methods.{}.flow'.format(name))\n"
            "m5 = importlib.import_module('methods.%s.flow' % name)\n"
        )
        violations = scan_source(bad_code, filepath="src/grove/runtime/fake.py", layer="runtime")
        import_violations = [v for v in violations if v.kind == "forbidden_import"]
        assert len(import_violations) == 7

    def test_catches_hardcoded_preset_method_names(self) -> None:
        for layer in (*SUBPACKAGE_LAYERS, "top_strict", "top_public"):
            bad_code = (
                "def dispatch_special(method_id: str) -> bool:\n"
                "    if method_id in ('evotrias', 'prof_opt', 'nas_agent', 'mcts', 'greedy'):\n"
                "        return True\n"
                "    return False\n"
            )
            violations = scan_source(bad_code, filepath=f"src/grove/{layer}/fake.py", layer=layer)
            method_hits = {v.detail for v in violations if v.kind == "forbidden_method_name"}
            assert len(method_hits) >= 5

    def test_catches_ml_and_hardware_domain_terms_in_runtime_host_and_top_strict(self) -> None:
        bad_runtime = (
            "class MetricsTracker:\n"
            "    gpu_seconds: float = 0.0\n"
            "    best_fitness: float = 0.0\n"
            "    DEFAULT_ABORT = 'CUDA out of memory'\n"
            "    def update_lineage(self, epoch: int) -> None:\n"
            "        pass\n"
        )
        for strict_layer in ("runtime", "host", "top_strict"):
            violations = scan_source(bad_runtime, filepath="src/grove/mcp.py", layer=strict_layer)
            details = "\n".join(v.detail for v in violations)
            for expected_tok in ("gpu", "fitness", "cuda", "lineage", "epoch"):
                assert expected_tok in details

    def test_catches_keyword_args_fstrings_and_comments(self) -> None:
        sneaky = (
            "def configure(**kwargs: object) -> str:\n"
            "    configure(gpu=2, ucb1=1.4)\n"
            "    tag = 'run'\n"
            "    # special fallback for evotrias\n"
            "    return f'{tag}: prof_opt active'\n"
        )
        violations = scan_source(sneaky, filepath="src/grove/runtime/sneaky.py", layer="runtime")
        details = "\n".join(v.detail for v in violations)
        for expected_tok in ("gpu", "ucb1", "evotrias", "prof_opt"):
            assert expected_tok in details

    def test_allows_closed_panel_type_lineage_in_plot_and_top_public_but_forbids_domain_terms(self) -> None:
        valid_plot = "def render_lineage_svg(nodes: list[dict]) -> str:\n    return '<svg></svg>'\n"
        assert scan_source(valid_plot, filepath="src/grove/plot/charts.py", layer="plot") == []
        assert scan_source("PANEL = 'lineage'\n", filepath="src/grove/spec.py", layer="top_public") == []

        bad_plot = "def render_fitness_epoch_curve() -> str:\n    return ''\n"
        violations = scan_source(bad_plot, filepath="src/grove/plot/charts.py", layer="plot")
        assert any("fitness" in v.detail for v in violations)
        assert any("epoch" in v.detail for v in violations)

    def test_scan_grove_layers_scans_top_level_files(self, tmp_path: Path) -> None:
        fake_grove = tmp_path / "src" / "grove"
        fake_grove.mkdir(parents=True)
        (fake_grove / "mcp.py").write_text("DEFAULT_POOL = 'gpu'\n", encoding="utf-8")
        (fake_grove / "cli.py").write_text("DEFAULT_METHOD = 'evotrias'\n", encoding="utf-8")
        (fake_grove / "doctor.py").write_text(
            "import importlib\nmod = importlib.import_module(f'methods.{x}')\n",
            encoding="utf-8",
        )
        violations = scan_grove_layers(fake_grove, repo_root=tmp_path)
        files_flagged = {v.filepath for v in violations}
        assert "src/grove/mcp.py" in files_flagged
        assert "src/grove/cli.py" in files_flagged
        assert "src/grove/doctor.py" in files_flagged
        assert any(v.kind == "forbidden_import" and v.filepath == "src/grove/doctor.py" for v in violations)

    def test_clean_domain_neutral_runtime_passes_with_zero_violations(self) -> None:
        clean_runtime = (
            "from dataclasses import dataclass, field\n"
            "@dataclass\n"
            "class Accounting:\n"
            "    wall_seconds: float = 0.0\n"
            "    active_seconds: float = 0.0\n"
            "    agent_seconds: float = 0.0\n"
            "    resource_seconds: dict[str, float] = field(default_factory=dict)\n"
        )
        assert scan_source(clean_runtime, filepath="src/grove/runtime/clean.py", layer="runtime") == []

    def test_the_epoch_words_pass_in_the_progress_parser_and_nowhere_else(self) -> None:
        reads_the_line = '_RE = re.compile(r"\\bepoch\\s+(\\d+)\\s*/\\s*(\\d+)")\nepoch = _RE.search(line)\n'
        assert scan_source(reads_the_line, filepath="src/grove/runtime/progress.py", layer="runtime") == []
        for elsewhere, layer in (
            ("src/grove/runtime/jobs.py", "runtime"),
            ("src/grove/web/payload.py", "web"),
            ("src/grove/plot/charts/_progress.py", "plot"),
            ("src/grove/spec.py", "top_public"),
        ):
            violations = scan_source(reads_the_line, filepath=elsewhere, layer=layer)
            assert any("'epoch'" in v.detail for v in violations), elsewhere
        # The exception is for those two words, not for the file: anything else is flagged there as anywhere
        for word in ("cuda", "fitness", "val_acc", "gpu", "evotrias"):
            flagged = scan_source(f"VALUE = '{word}'\n", filepath="src/grove/runtime/progress.py", layer="runtime")
            assert any(word in v.detail for v in flagged), word
        assert set(ALLOWED_TERMS_IN_FILE) == {"src/grove/runtime/progress.py"}
        assert ALLOWED_TERMS_IN_FILE["src/grove/runtime/progress.py"] == {"epoch", "epochs"}


# ---------------------------------------------------------------------------
# 2. Live Repository Architecture Boundary Gate
# ---------------------------------------------------------------------------


def test_grove_layers_respect_first_principles_boundaries() -> None:
    assert (GROVE_SRC / "runtime").is_dir(), "src/grove/runtime must exist"
    top_py_files = list(GROVE_SRC.glob("*.py"))
    sub_py_files = [
        p for layer in SUBPACKAGE_LAYERS if (GROVE_SRC / layer).exists() for p in (GROVE_SRC / layer).rglob("*.py")
    ]
    assert len(top_py_files) >= 5, "Expected top-level src/grove/*.py modules to be scanned"
    assert len(sub_py_files) >= 2, "Expected runtime contract modules to be scanned"

    violations = scan_grove_layers(GROVE_SRC)
    formatted = "\n".join(f"  {v.filepath}:{v.lineno} [{v.kind}] {v.detail}" for v in violations)
    assert not violations, f"Architecture boundary violations detected:\n{formatted}"
