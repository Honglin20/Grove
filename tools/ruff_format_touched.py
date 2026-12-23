"""``ruff format`` check for the lines a change touched, in files that were not formatted before.

Some files in the repository do not come out of ``ruff format`` unchanged, and reformatting a whole file
alongside an unrelated change buries that change in noise. This answers the narrower question a change can
keep to: are the lines it added or changed in ``ruff format``?

usage: ``python tools/ruff_format_touched.py <file> [<file> ...]`` from the repository root
Exit code 0 when no changed line is reformatted by ruff, 1 otherwise.

For each file: the lines ``git diff -U0 HEAD`` reports as added (every line of an untracked file) are
compared with the lines ``ruff format`` would rewrite. The lines in both are printed.
"""

from __future__ import annotations

import difflib
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def added_lines(repo: Path, rel: str) -> set[int] | None:
    """1-based line numbers of the new file that the diff adds; ``None`` when the file is new (every line)."""
    tracked = subprocess.run(["git", "cat-file", "-e", f"HEAD:{rel}"], check=False, cwd=repo, capture_output=True)
    if tracked.returncode != 0:
        return None
    diff = subprocess.run(
        ["git", "diff", "-U0", "HEAD", "--", rel],
        check=False,
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout
    added: set[int] = set()
    for match in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", diff, flags=re.M):
        start, count = int(match.group(1)), int(match.group(2) or "1")
        added.update(range(start, start + count))
    return added


def reformatted_lines(repo: Path, rel: str) -> set[int]:
    """1-based line numbers of the working file that ``ruff format`` would change."""
    path = repo / rel
    current = path.read_text(encoding="utf-8").splitlines()
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / path.name
        copy.write_bytes(path.read_bytes())
        subprocess.run(
            [sys.executable, "-m", "ruff", "format", "--config", str(repo / "pyproject.toml"), str(copy)],
            check=False,
            capture_output=True,
        )
        formatted = copy.read_text(encoding="utf-8").splitlines()
    touched: set[int] = set()
    for tag, i1, i2, _j1, _j2 in difflib.SequenceMatcher(None, current, formatted, autojunk=False).get_opcodes():
        if tag != "equal":
            touched.update(range(i1 + 1, i2 + 1))
    return touched


def main(argv: list[str]) -> int:
    repo = Path.cwd()
    bad = 0
    for arg in argv:
        rel = arg.replace("\\", "/")
        mine = added_lines(repo, rel)
        touched = reformatted_lines(repo, rel)
        new_file = mine is None
        hit = touched if new_file else mine & touched
        total = len((repo / rel).read_text(encoding="utf-8").splitlines())
        state = "new file" if new_file else f"{len(mine)} changed"
        if hit:
            bad += 1
            shown = ", ".join(str(n) for n in sorted(hit)[:12])
            print(f"FAIL {rel} ({state} lines): {len(hit)} of them not in ruff format -> lines {shown}")
        else:
            print(f"ok   {rel} ({state} of {total}; {len(touched)} lines already unformatted left alone)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
