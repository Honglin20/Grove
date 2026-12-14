"""Processes Grove starts: one flag shared by every call site.

Grove runs in processes that may have no console. The job wrapper and the dashboard daemon are
started detached, and how a host starts the MCP server is not Grove's choice. A console program
started from such a process gets a console of its own, and on Windows that is a visible window
(a Windows Terminal window wherever that is the default terminal): one per evaluator script.
``CREATE_NO_WINDOW`` gives the child a console without a window. The value is the Win32 constant;
it is spelled out here so that importing this module costs nothing on the hook path.
"""

from __future__ import annotations

import sys
from typing import Final

NO_WINDOW: Final[int] = 0x0800_0000 if sys.platform == "win32" else 0

__all__ = ["NO_WINDOW"]
