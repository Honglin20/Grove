"""Enable ``python -m grove`` invocation."""

from __future__ import annotations

from grove.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
