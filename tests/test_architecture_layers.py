"""The layering of ``src/grove``, held by a test.

Who may import whom (``docs/architecture/master-plan.md`` §2.1):

1. ``grove.spec`` is the vocabulary and imports nothing else of Grove; ``grove.api``, what a method programs
   against, imports only ``spec`` (its private module ``_api_checks`` is part of it and held to the same).
   Every other part of Grove may import both.
2. ``grove.runtime`` is the engine and imports nothing from the layers above it, except through
   ``grove.runtime._wiring``: the one module that names the concrete classes of ``grove.plot``, ``grove.web``
   and ``grove.host``, and only the four it needs.
3. ``grove.host`` and ``grove.plot`` import ``runtime`` and nothing above themselves; ``grove.web`` imports
   all three.
4. The command modules (``grove.cli`` with its private modules for the commands' grammar and handlers,
   ``grove.mcp``, ``grove.doctor``, ``grove.__main__``) may import anything.
5. A private module (``_name``) is imported from inside its own package alone.
6. The imports made at the top level of a module form no cycle, whichever way one follows them.
7. The scanner is proven against each kind of violation before it is trusted with the real tree.

The rules hold for an import wherever it stands, at the top level of a module or inside a function: a lazy
import is still a dependency. Only rule 6 looks at the top level alone, since an import inside a function
takes no part in a cycle of module initialisation.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

GROVE_SRC = Path(__file__).resolve().parents[1] / "src" / "grove"

# what a person or a host session calls: a command wires the whole product together, so it may import any layer
COMMAND_MODULES: frozenset[str] = frozenset(
    {"grove.cli", "grove._cli_args", "grove._cli_handlers", "grove.mcp", "grove.doctor", "grove.__main__"}
)
ROOT_MODULES: frozenset[str] = frozenset({"grove", "grove.spec", "grove.api"})
# a private module of the root that is a part of a root module: judged as the module it belongs to
PARTS_OF: dict[str, str] = {"grove._api_checks": "grove.api", "grove._api_metrics": "grove.api"}
# what every package may import on top of itself
FOUNDATIONS: frozenset[str] = frozenset({"grove.spec", "grove.api"})
# a package -> the packages it may import beyond the foundations and itself
MAY_IMPORT: dict[str, frozenset[str]] = {
    "grove": frozenset(),  # the package's ``__init__`` stays out of everything
    "grove.spec": frozenset(),
    "grove.api": frozenset(),  # ``spec`` only, which is a foundation
    "grove.runtime": frozenset(),
    "grove.host": frozenset({"grove.runtime"}),
    "grove.plot": frozenset({"grove.runtime"}),
    "grove.web": frozenset({"grove.host", "grove.plot", "grove.runtime"}),
}
# the runtime reaches the layers above it through this module alone, and only this far
RUNTIME_WIRING: str = "grove.runtime._wiring"
RUNTIME_WIRING_MAY_IMPORT: frozenset[str] = frozenset(
    {"grove.host.hooks", "grove.host.registry", "grove.plot.validator", "grove.web.export"}
)


@dataclass(frozen=True, slots=True)
class Import:
    target: str
    lineno: int
    at_top: bool


@dataclass(frozen=True, slots=True)
class Violation:
    module: str
    lineno: int
    rule: str
    detail: str


def module_name(path: Path) -> str:
    parts = list(path.relative_to(GROVE_SRC).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(["grove", *parts])


def group_of(module: str) -> str:
    """The group the layering rules judge by: the module a private part belongs to, the package, or the module
    itself at the root of Grove."""
    if module in PARTS_OF:
        return PARTS_OF[module]
    return module if module in ROOT_MODULES else ".".join(module.split(".")[:2])


def owner_of(module: str, packages: frozenset[str]) -> str:
    """The package a module belongs to: a package's ``__init__`` belongs to itself."""
    return module if module in packages else module.rsplit(".", 1)[0]


def imports_of(module: str, source: str, packages: frozenset[str]) -> list[Import]:
    """What a module imports, as dotted names; a relative import is resolved against the module."""
    found: list[Import] = []
    here = module.split(".") if module in packages else module.split(".")[:-1]

    def walk(node: ast.AST, inside_function: bool) -> None:
        inside_function = inside_function or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        if isinstance(node, ast.Import):
            found.extend(Import(alias.name, node.lineno, not inside_function) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = node.module.split(".") if node.module else []
            if names and node.level:
                names = [*here[: len(here) - (node.level - 1)], *names]
            found.extend(
                Import(".".join([*names, alias.name]), node.lineno, not inside_function) for alias in node.names
            )
        for child in ast.iter_child_nodes(node):
            walk(child, inside_function)

    walk(ast.parse(source), False)
    return found


def resolve(target: str, known: frozenset[str]) -> str | None:
    """The module an import names: that module where it is one, else the module the name was taken from."""
    parts = target.split(".")
    for cut in range(len(parts), 0, -1):
        if ".".join(parts[:cut]) in known:
            return ".".join(parts[:cut])
    return None


def scan(sources: dict[str, str], packages: frozenset[str] = frozenset()) -> list[Violation]:
    """Every import of every module against the rules. ``sources`` maps dotted module names to their code."""
    known = frozenset(sources)
    violations: list[Violation] = []
    top_level: dict[str, list[tuple[str, int]]] = {}

    for module, source in sorted(sources.items()):
        edges: list[tuple[str, int]] = []
        for item in imports_of(module, source, packages):
            if not item.target.startswith("grove"):
                continue
            target = resolve(item.target, known)
            if target is None:
                continue
            if item.at_top and target != module:
                edges.append((target, item.lineno))
            if module in COMMAND_MODULES or target == module:
                continue
            home = group_of(module)
            if module == RUNTIME_WIRING:
                allowed = RUNTIME_WIRING_MAY_IMPORT | FOUNDATIONS | {home}
            else:
                allowed = MAY_IMPORT.get(home, frozenset()) | FOUNDATIONS | {home}
            says = f" imports `{target}` (line {item.lineno})"
            if group_of(target) not in allowed and target not in allowed:
                violations.append(Violation(module, item.lineno, "layer", f"`{module}`{says}: above its layer"))
            private = target.rsplit(".", 1)[-1].startswith("_")
            if private and owner_of(target, packages) != owner_of(module, packages):
                violations.append(Violation(module, item.lineno, "private", f"`{module}`{says}: a private module"))
        top_level[module] = edges

    # rule 6: no cycle among the imports made at the top level
    state: dict[str, int] = {}
    stack: list[str] = []

    def visit(module: str) -> None:
        state[module] = 1
        stack.append(module)
        for target, lineno in top_level.get(module, []):
            if state.get(target) == 1:
                cycle = [*stack[stack.index(target) :], target]
                violations.append(Violation(module, lineno, "cycle", " -> ".join(cycle)))
            elif target not in state:
                visit(target)
        stack.pop()
        state[module] = 2

    for module in sorted(top_level):
        if module not in state:
            visit(module)
    return violations


def grove_sources() -> tuple[dict[str, str], frozenset[str]]:
    paths = sorted(GROVE_SRC.rglob("*.py"))
    return (
        {module_name(path): path.read_text(encoding="utf-8") for path in paths},
        frozenset(module_name(path) for path in paths if path.name == "__init__.py"),
    )


def rules_of(
    sources: dict[str, str], packages: frozenset[str] = frozenset()
) -> list[tuple[str, str, str]]:
    violations = scan(sources, packages)
    return sorted((violation.module, violation.rule, violation.detail) for violation in violations)


class TestLayeringScannerSelfProof:
    def test_catches_a_layer_importing_upwards(self) -> None:
        sources = {"grove.spec": "", "grove.runtime.run": "from grove.plot import charts\n", "grove.plot.charts": ""}
        assert [(m, r) for m, r, _ in rules_of(sources)] == [("grove.runtime.run", "layer")]

    def test_catches_plot_importing_web_and_host_importing_plot(self) -> None:
        sources = {
            "grove.plot.charts": "from grove.web.archive import page_css\n",
            "grove.web.archive": "",
            "grove.host.base": "import grove.plot.tokens\n",
            "grove.plot.tokens": "",
        }
        assert [(m, r) for m, r, _ in rules_of(sources)] == [
            ("grove.host.base", "layer"),
            ("grove.plot.charts", "layer"),
        ]

    def test_catches_a_private_module_imported_from_another_package(self) -> None:
        sources = {"grove.web.files": "from grove.runtime._proc import NO_WINDOW\n", "grove.runtime._proc": ""}
        assert [(m, r) for m, r, _ in rules_of(sources)] == [("grove.web.files", "private")]

    def test_a_package_may_import_its_own_private_modules(self) -> None:
        sources = {
            "grove.runtime": "from grove.runtime._atomic import replace_file\n",
            "grove.runtime._atomic": "",
            "grove.runtime.store": "from grove.runtime._atomic import replace_file\n",
        }
        assert rules_of(sources, packages=frozenset({"grove.runtime"})) == []

    def test_catches_a_cycle_of_top_level_imports(self) -> None:
        sources = {
            "grove.runtime.a": "import grove.runtime.b\n",
            "grove.runtime.b": "import grove.runtime.c\n",
            "grove.runtime.c": "import grove.runtime.a\n",
        }
        assert [(m, r) for m, r, _ in rules_of(sources)] == [("grove.runtime.c", "cycle")]

    def test_a_command_module_and_the_wiring_may_import_upwards(self) -> None:
        sources = {
            "grove.cli": "from grove.web.server import run_server\n",
            "grove.web.server": "",
            "grove.runtime._wiring": (
                "from grove.plot.validator import PanelValidator\n\n\n"
                "def f():\n    from grove.host.hooks import clear_hook_bindings\n"
            ),
            "grove.plot.validator": "",
            "grove.host.hooks": "",
        }
        assert rules_of(sources) == []

    def test_the_wiring_reaches_no_further_than_it_may(self) -> None:
        sources = {"grove.runtime._wiring": "from grove.plot.charts import render_panel\n", "grove.plot.charts": ""}
        assert [(m, r) for m, r, _ in rules_of(sources)] == [("grove.runtime._wiring", "layer")]

    def test_a_lazy_import_is_still_a_dependency(self) -> None:
        sources = {
            "grove.runtime.run": "def f():\n    from grove.web.export import WebExporter\n",
            "grove.web.export": "",
        }
        assert [(m, r) for m, r, _ in rules_of(sources)] == [("grove.runtime.run", "layer")]

    def test_the_engine_may_use_what_a_method_programs_against(self) -> None:
        sources = {"grove.api": "", "grove.runtime.run": "from grove.api import Task\n"}
        assert rules_of(sources) == []

    def test_a_relative_import_is_resolved(self) -> None:
        sources = {"grove.web.files": "", "grove.web.archive": "from .files import open_db_readonly\n"}
        assert rules_of(sources) == []


def test_grove_imports_only_downwards_and_without_cycles() -> None:
    sources, packages = grove_sources()
    violations = scan(sources, packages)
    assert violations == [], "\n".join(f"{v.module}:{v.lineno} [{v.rule}] {v.detail}" for v in violations)


def test_every_python_file_of_the_package_is_known_to_the_scanner() -> None:
    sources, packages = grove_sources()
    assert "grove" in packages
    assert {"grove.runtime", "grove.host", "grove.plot", "grove.web"} <= packages
    assert RUNTIME_WIRING in sources
    assert not any(name.startswith("grove.plot.export") for name in sources), "the exporter lives in grove.web"
