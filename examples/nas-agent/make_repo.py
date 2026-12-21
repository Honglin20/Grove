"""Create a standalone Git repository copy of the TinyNet ``nas_agent`` example.

usage: python make_repo.py <target_dir>

``nas_agent`` edits multi-file architectures in isolated Git worktrees (``.grove/wt/``), so the
example must run in a standalone Git repository rather than inside a subdirectory of Grove's own
checkout. This helper copies ``src/``, ``scripts/``, ``data/``, and ``grove.yml`` to ``<target_dir>``,
keeps ``data/`` untracked (mounted into each worktree via ``run.workspace.mounts``), and makes the
initial baseline commit.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

TRACKED_FILES: tuple[str, ...] = (
    "src/tinynet/__init__.py",
    "src/tinynet/blocks.py",
    "src/tinynet/model.py",
    "scripts/probe.py",
    "scripts/train.py",
)
MOUNTED_FILES: tuple[str, ...] = ("data/dataset.json",)


def make_repo(target: Path, *, interpreter: str | None = None) -> Path:
    here = Path(__file__).resolve().parent
    target = Path(target).resolve()
    if target.exists() and any(target.iterdir()):
        raise SystemExit(f"{target} already exists and is not empty; give a new or empty directory")
    target.mkdir(parents=True, exist_ok=True)

    for rel in (*TRACKED_FILES, *MOUNTED_FILES):
        src = here / rel
        if src.is_file():
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    (target / ".gitignore").write_text("/data/\n__pycache__/\n*.pyc\n", encoding="utf-8")
    cfg_text = (here / "grove.yml").read_text(encoding="utf-8")
    if interpreter:
        py = interpreter.replace("\\", "/")
        cfg_text = cfg_text.replace('"$GROVE_PYTHON"', f'"{py}"')
    (target / "grove.yml").write_text(cfg_text, encoding="utf-8")

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "grove-example",
        "GIT_AUTHOR_EMAIL": "grove-example@localhost",
        "GIT_COMMITTER_NAME": "grove-example",
        "GIT_COMMITTER_EMAIL": "grove-example@localhost",
    }
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "baseline: initial TinyNet architecture")):
        done = subprocess.run(["git", *args], cwd=str(target), env=env, capture_output=True, text=True)
        if done.returncode != 0:
            raise SystemExit(f"git {' '.join(args)} failed in {target}:\n{done.stderr.strip()}")
    return target


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    made = make_repo(Path(sys.argv[1]))
    print(f"repository ready: {made}")
    print("next: cd there, then start your host and run `/grove`")
