"""Packaging of the built-in methods: they ship inside the wheel and are found next to the package."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from grove.runtime import loader

REPO_ROOT = Path(__file__).resolve().parents[1]


def _setup_constant(name: str) -> object:
    """Return the value assigned to ``name`` at the top level of ``setup.py``, without running it."""
    tree = ast.parse((REPO_ROOT / "setup.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} is not defined in setup.py")


class TestBuiltinMethodsRoot:
    def _layouts(self, tmp_path: Path) -> tuple[Path, Path]:
        """A fake installation (no methods) and a fake repository checkout (with methods)."""
        installed = tmp_path / "site-packages" / "grove" / "runtime" / "loader.py"
        installed.parent.mkdir(parents=True)
        installed.touch()
        repo = tmp_path / "repo"
        repo_loader = repo / "src" / "grove" / "runtime" / "loader.py"
        repo_loader.parent.mkdir(parents=True)
        repo_loader.touch()
        (repo / "methods" / "greedy").mkdir(parents=True)
        (repo / "methods" / "greedy" / "method.yml").touch()
        return installed, repo_loader

    def test_checkout_resolves_the_methods_directory_of_the_repository(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _, repo_loader = self._layouts(tmp_path)
        monkeypatch.delenv("GROVE_METHODS_DIR", raising=False)
        monkeypatch.setattr(loader, "__file__", str(repo_loader))

        assert loader._builtin_methods_root() == (tmp_path / "repo" / "methods").resolve()

    def test_installation_resolves_the_methods_shipped_inside_the_package(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed, _ = self._layouts(tmp_path)
        shipped = tmp_path / "site-packages" / "grove" / "builtin_methods"
        (shipped / "greedy").mkdir(parents=True)
        (shipped / "greedy" / "method.yml").touch()
        monkeypatch.delenv("GROVE_METHODS_DIR", raising=False)
        monkeypatch.setattr(loader, "__file__", str(installed))

        assert loader._builtin_methods_root() == shipped.resolve()

    def test_installation_without_methods_names_no_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        installed, _ = self._layouts(tmp_path)
        monkeypatch.delenv("GROVE_METHODS_DIR", raising=False)
        monkeypatch.setattr(loader, "__file__", str(installed))

        assert not loader._builtin_methods_root().is_dir()

    def test_environment_override_wins_over_both(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        installed, _ = self._layouts(tmp_path)
        override = tmp_path / "elsewhere"
        override.mkdir()
        monkeypatch.setenv("GROVE_METHODS_DIR", str(override))
        monkeypatch.setattr(loader, "__file__", str(installed))

        assert loader._builtin_methods_root() == override.resolve()


class TestWheelCarriesTheMethods:
    def test_every_method_directory_becomes_a_package(self) -> None:
        builtin_package = _setup_constant("BUILTIN_PACKAGE")
        assert builtin_package == "grove.builtin_methods"
        on_disk = sorted(
            p.name for p in (REPO_ROOT / "methods").iterdir() if p.is_dir() and (p / "method.yml").is_file()
        )
        assert on_disk == [
            "atlas",
            "blockfit",
            "evoresearch",
            "evotrias",
            "genesis_nas",
            "greedy",
            "latency_opt",
            "mcts",
            "nas_agent",
            "quest",
            "simbridge",
            "surrogate",
            "xai",
        ]
        # find_packages() only picks up directories with __init__.py, so each method must be a package.
        for name in on_disk:
            assert (REPO_ROOT / "methods" / name / "__init__.py").is_file(), name

    def test_every_non_python_file_of_a_method_matches_a_shipped_pattern(self) -> None:
        """A data file or helper script in a non-package subdir not in METHOD_DATA would be missing from the wheel."""
        methods_dir = REPO_ROOT / "methods"
        method_dirs = [p for p in methods_dir.iterdir() if p.is_dir() and (p / "method.yml").is_file()]
        # setuptools matches package-data patterns inside each package, i.e. inside each method directory.
        shipped: set[Path] = set()
        for method_dir in method_dirs:
            for pattern in _setup_constant("METHOD_DATA"):
                shipped.update(method_dir.glob(pattern))
        for method_dir in method_dirs:
            for path in sorted(method_dir.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if path.suffix == ".py":
                    rel = path.relative_to(method_dir)
                    # Only skip Python modules directly inside the registered package root (or a sub-package).
                    if len(rel.parts) == 1 or (path.parent / "__init__.py").is_file():
                        continue
                assert path in shipped, f"{path.relative_to(REPO_ROOT)} is not covered by METHOD_DATA in setup.py"

    def test_manifest_lists_the_method_data_and_the_other_package_data(self) -> None:
        manifest = (REPO_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
        assert "recursive-include methods *.yml *.md *.sh *.json *.py" in manifest
        assert "recursive-include src/grove/host/templates *" in manifest
        assert "recursive-include src/grove/web/static *" in manifest
