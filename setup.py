"""Package discovery for Grove.

Everything declarative lives in ``pyproject.toml``. This file only lists the packages, because the
built-in methods sit in ``methods/`` at the repository root and are installed as
``grove.builtin_methods.<name>``: ``grove`` then finds them next to the package, with or without a
checkout of the repository. The list is read from the directory, so adding a method changes nothing here.
"""

from __future__ import annotations

from pathlib import Path

from setuptools import find_packages, setup

METHODS_DIR = Path(__file__).resolve().parent / "methods"
BUILTIN_PACKAGE = "grove.builtin_methods"
METHOD_DATA = ("*.yml", "*.md", "*.sh", "*/*.md", "*/*.sh", "*/*.json", "*/*.py")


def builtin_method_packages() -> list[str]:
    """Name every directory under ``methods/`` that carries a ``method.yml`` as a package."""
    return sorted(
        f"{BUILTIN_PACKAGE}.{child.name}"
        for child in METHODS_DIR.iterdir()
        if child.is_dir() and (child / "method.yml").is_file()
    )


# Paths must stay relative to this file: setuptools rejects absolute ones in package_dir.
setup(
    package_dir={"": "src", BUILTIN_PACKAGE: "methods"},
    packages=[*find_packages(where="src"), *builtin_method_packages()],
    package_data={
        "grove": ["py.typed", "host/templates/*", "web/static/*", "web/static/**/*"],
        **{name: list(METHOD_DATA) for name in builtin_method_packages()},
    },
    include_package_data=True,
)
