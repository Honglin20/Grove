"""Create a standalone copy of this example as a Git repository of its own.

usage: python make_repo.py <target_dir>

Grove's worktree mode needs a project that is its own repository: it adds worktrees under ``.grove/wt/`` and
commits every candidate to ``refs/grove/<run_id>/<task_id>``. So the example is copied to ``<target_dir``
(which must not exist, or be empty), ``grove.yml`` is written with the path of this interpreter in place of
``python3``, and the first commit is made. Run it from outside this repository, then start the host there:

    python make_repo.py ../../guess-repo
    cd ../../guess-repo
    grove install --host claude        # or: grove install --host cac
    # then, in Claude Code or CAC started in that directory:  /grove
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

FILES: tuple[str, ...] = ("guess.py", "evaluator.py", ".gitignore", "solver/__init__.py", "solver/strategy.py")


def make_repo(target: Path, *, interpreter: str | None = None) -> Path:
    """Copy the example to ``target`` and commit it. Returns the directory of the new repository."""
    here = Path(__file__).resolve().parent
    target = Path(target).resolve()
    if target.exists() and any(target.iterdir()):
        raise SystemExit(f"{target} already exists and is not empty; give a new or empty directory")
    target.mkdir(parents=True, exist_ok=True)
    for rel in FILES:
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(here / rel, dest)

    python = (interpreter or sys.executable).replace("\\", "/")
    config = (
        (here / "grove.yml")
        .read_text(encoding="utf-8")
        .replace('"$GROVE_PYTHON"', f'"{python}"')
        .replace('"python3"', f'"{python}"')
    )
    (target / "grove.yml").write_text(config, encoding="utf-8")

    env = {**os.environ, "GIT_AUTHOR_NAME": "grove-example", "GIT_AUTHOR_EMAIL": "grove-example@localhost",
           "GIT_COMMITTER_NAME": "grove-example", "GIT_COMMITTER_EMAIL": "grove-example@localhost"}
    for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "baseline: guess the middle of the range")):
        done = subprocess.run(
            ["git", *args], cwd=str(target), env=env, capture_output=True, text=True, check=False
        )
        if done.returncode != 0:
            raise SystemExit(f"git {' '.join(args)} failed in {target}:\n{done.stderr.strip()}")
    return target


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    made = make_repo(Path(sys.argv[1]))
    print(f"repository ready: {made}")
    print("next: cd there, run `grove install --host claude` (or `--host cac`), then `/grove` in the host")
