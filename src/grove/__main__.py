"""Enable ``python -m grove`` invocation."""

from __future__ import annotations

if __name__ == "__main__":
    # Hooks run this file by absolute path with isolated Python. Support a
    # checkout as well as a wheel, without putting the session cwd on sys.path.
    if not __package__:
        import sys
        from pathlib import Path

        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from grove.cli import main

    raise SystemExit(main())
