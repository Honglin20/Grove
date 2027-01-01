"""The methods already loaded from their directories, kept while the directory does not change.

``load_method`` runs at every step of a run and the waiter runs it about once a second while background scripts
are active, and loading a method means parsing ``method.yml`` and executing the method's Python modules again:
31 ms for the smallest built-in method, 260 ms for a 6.5k-line one, each time with the run lock held. So what a
directory produced is kept under its signature, which is the path, size and modification time of every file in
the directory: while the signature is the same the kept manifest and class are returned, and a directory whose
signature changed is loaded again as before. A method instance is still made anew by every load.
"""

from __future__ import annotations

import os
import sys
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final

# How many method directories are remembered; the one used longest ago is dropped first
CACHE_LIMIT: Final[int] = 64

Signature = tuple[tuple[str, int, int], ...]


@dataclass(slots=True)
class _Entry:
    """What one method directory produced under one signature."""

    signature: Signature
    lock: threading.Lock
    pkg_name: str = ""
    manifest: dict[str, Any] | None = None
    method_cls: type | None = None


_GUARD = threading.Lock()
_ENTRIES: OrderedDict[str, _Entry] = OrderedDict()


def cache_key(method_dir: Path) -> str:
    """The key a method directory is remembered under."""
    return os.path.normcase(str(Path(method_dir).resolve()))


def directory_signature(method_dir: Path) -> Signature | None:
    """``(relative path, size, mtime_ns)`` of every file under ``method_dir``, sorted.

    ``None`` when the directory cannot be read: such a directory is never remembered.
    """
    root = Path(method_dir)
    rows: list[tuple[str, int, int]] = []
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as children:
                for child in children:
                    if child.name.startswith(".") or child.name == "__pycache__":
                        continue
                    try:
                        stat = child.stat()
                    except OSError:
                        return None
                    if child.is_dir(follow_symlinks=False):
                        pending.append(Path(child.path))
                    else:
                        rel = os.path.relpath(child.path, root).replace(os.sep, "/")
                        rows.append((rel, stat.st_size, stat.st_mtime_ns))
        except OSError:
            return None
    return tuple(sorted(rows))


def forget_package(pkg_name: str) -> None:
    """Drop ``pkg_name`` and its submodules from ``sys.modules``."""
    if not pkg_name:
        return
    prefix = f"{pkg_name}."
    for name in [key for key in sys.modules if key == pkg_name or key.startswith(prefix)]:
        sys.modules.pop(name, None)


def _copied(value: Any) -> Any:
    """A copy of a parsed manifest: its containers anew, read-only mappings read-only; its leaves shared.

    The leaves are immutable (text, numbers, ``Path``, enums), and ``copy.deepcopy`` cannot copy a
    read-only mapping, which the input schemas and environment templates of a manifest are.
    """
    if isinstance(value, MappingProxyType):
        return MappingProxyType(_copied(dict(value)))
    if isinstance(value, dict):
        return {key: _copied(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copied(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_copied(item) for item in value)
    return value


def _entry_for(key: str, signature: Signature) -> _Entry:
    """The entry of ``key`` when it was made under ``signature``; else a new empty one, in place of the old."""
    with _GUARD:
        entry = _ENTRIES.get(key)
        if entry is not None and entry.signature == signature:
            _ENTRIES.move_to_end(key)
            return entry
        entry = _Entry(signature=signature, lock=threading.Lock())
        _ENTRIES[key] = entry
        while len(_ENTRIES) > CACHE_LIMIT:
            _, oldest = _ENTRIES.popitem(last=False)
            forget_package(oldest.pkg_name)
        return entry


def load_cached(
    method_dir: Path,
    *,
    parse_manifest: Callable[[], dict[str, Any]],
    pkg_name_of: Callable[[dict[str, Any]], str] | None = None,
    load_class: Callable[[dict[str, Any]], type] | None = None,
) -> tuple[dict[str, Any], type | None]:
    """The manifest of ``method_dir`` (a copy) and, with ``load_class``, its class; parsed and loaded once
    per signature of the directory."""
    signature = directory_signature(method_dir)
    if signature is None:
        manifest = parse_manifest()
        return manifest, load_class(manifest) if load_class is not None else None
    entry = _entry_for(cache_key(method_dir), signature)
    with entry.lock:
        if entry.manifest is None:
            entry.manifest = parse_manifest()
        if load_class is not None and entry.method_cls is None:
            # The class is where the modules come from, so this is where their package name is noted
            entry.method_cls = load_class(entry.manifest)
            entry.pkg_name = pkg_name_of(entry.manifest) if pkg_name_of is not None else ""
        return _copied(entry.manifest), entry.method_cls


def clear() -> None:
    """Forget every remembered method (tests)."""
    with _GUARD:
        for entry in _ENTRIES.values():
            forget_package(entry.pkg_name)
        _ENTRIES.clear()


__all__ = ["CACHE_LIMIT", "cache_key", "clear", "directory_signature", "load_cached"]
