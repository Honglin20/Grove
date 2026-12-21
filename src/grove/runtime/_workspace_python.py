"""The Python environment of a worktree: the `sitecustomize` source that redirects imports and PEP 660
finders to it, and the `PYTHONPATH` a task inside it runs with."""


from __future__ import annotations

import os
from pathlib import Path

PYSHIM_DIRNAME = ".grove_pyshim"


def render_sitecustomize_source(*, project_dir: Path, worktree_path: Path) -> str:
    """Generate standalone ``sitecustomize.py`` redirecting ``sys.path`` and PEP 660 finders."""
    proj_abs = os.path.abspath(str(project_dir))
    proj_real = os.path.realpath(proj_abs)
    wt_abs = os.path.abspath(str(worktree_path))
    wt_real = os.path.realpath(wt_abs)
    grove_abs = os.path.join(proj_abs, ".grove")
    grove_real = os.path.join(proj_real, ".grove")
    shim_abs = os.path.join(wt_abs, PYSHIM_DIRNAME)
    shim_real = os.path.realpath(shim_abs)

    return (
        '"""Grove worktree import redirector for sys.path and PEP 660 editable finders."""\n'
        "from __future__ import annotations\n\n"
        "import importlib.machinery\n"
        "import importlib.util\n"
        "import os\n"
        "import sys\n\n"
        f"_PROJ_ROOTS = ({proj_abs!r}, {proj_real!r})\n"
        f"_GROVE_DIRS = ({grove_abs!r}, {grove_real!r})\n"
        f"_WT_ROOTS = ({wt_abs!r}, {wt_real!r})\n"
        f"_WT_TARGET = {wt_real!r}\n"
        f"_SHIM_DIRS = ({shim_abs!r}, {shim_real!r})\n"
        "_FINDER_ATTRS = (\n"
        "    'MAPPING',\n"
        "    '_mapping',\n"
        "    'mapping',\n"
        "    'NAMESPACES',\n"
        "    '_namespaces',\n"
        "    'namespaces',\n"
        "    'PATH_MAPPING',\n"
        "    'redirects',\n"
        "    'paths',\n"
        "    '_paths',\n"
        ")\n\n"
        "def _is_under(candidate: str, root: str) -> bool:\n"
        "    norm_c = os.path.normcase(os.path.normpath(candidate))\n"
        "    norm_r = os.path.normcase(os.path.normpath(root))\n"
        "    return norm_c == norm_r or norm_c.startswith(norm_r + os.sep)\n\n"
        "def _rewrite_single_path(raw: str) -> str:\n"
        "    if not isinstance(raw, str) or not raw:\n"
        "        return raw\n"
        "    for probe in (os.path.abspath(raw), os.path.realpath(raw)):\n"
        "        if any(_is_under(probe, gd) for gd in _GROVE_DIRS) or any(_is_under(probe, wd) for wd in _WT_ROOTS):\n"
        "            return raw\n"
        "        for proj in _PROJ_ROOTS:\n"
        "            if _is_under(probe, proj):\n"
        "                rel = os.path.relpath(probe, proj)\n"
        "                if rel in ('', '.'):\n"
        "                    return _WT_TARGET\n"
        "                return os.path.normpath(os.path.join(_WT_TARGET, rel))\n"
        "    return raw\n\n"
        "def _rewrite_value(val: object) -> tuple[object, bool]:\n"
        "    if isinstance(val, str):\n"
        "        updated = _rewrite_single_path(val)\n"
        "        return updated, updated != val\n"
        "    if isinstance(val, dict):\n"
        "        changed = False\n"
        "        for k, item in list(val.items()):\n"
        "            new_item, item_changed = _rewrite_value(item)\n"
        "            if item_changed:\n"
        "                val[k] = new_item\n"
        "                changed = True\n"
        "        return val, changed\n"
        "    if isinstance(val, list):\n"
        "        changed = False\n"
        "        for idx, item in enumerate(list(val)):\n"
        "            new_item, item_changed = _rewrite_value(item)\n"
        "            if item_changed:\n"
        "                val[idx] = new_item\n"
        "                changed = True\n"
        "        return val, changed\n"
        "    if isinstance(val, tuple):\n"
        "        changed = False\n"
        "        out_items = []\n"
        "        for item in val:\n"
        "            new_item, item_changed = _rewrite_value(item)\n"
        "            out_items.append(new_item)\n"
        "            changed = changed or item_changed\n"
        "        return (tuple(out_items) if changed else val), changed\n"
        "    return val, False\n\n"
        "def _apply_grove_worktree_redirect() -> None:\n"
        "    new_sys_path: list[str] = []\n"
        "    seen: set[str] = set()\n"
        "    for entry in sys.path:\n"
        "        rewritten = _rewrite_single_path(entry)\n"
        "        key = os.path.normcase(os.path.abspath(rewritten)) if rewritten else ''\n"
        "        if rewritten == '' or key not in seen:\n"
        "            if key:\n"
        "                seen.add(key)\n"
        "            new_sys_path.append(rewritten)\n"
        "    sys.path[:] = new_sys_path\n"
        "    sys.path_importer_cache.clear()\n\n"
        "    for finder in list(sys.meta_path):\n"
        "        for attr_name in _FINDER_ATTRS:\n"
        "            if hasattr(finder, attr_name):\n"
        "                try:\n"
        "                    cur = getattr(finder, attr_name)\n"
        "                    new_val, changed = _rewrite_value(cur)\n"
        "                    if changed and new_val is not cur:\n"
        "                        setattr(finder, attr_name, new_val)\n"
        "                except Exception:\n"
        "                    pass\n"
        "        cls_name = finder.__name__ if isinstance(finder, type) else type(finder).__name__\n"
        "        mod_name = getattr(finder, '__module__', '') or ''\n"
        "        if 'editable' in cls_name.lower() or 'editable' in mod_name.lower():\n"
        "            mod_obj = sys.modules.get(mod_name)\n"
        "            if mod_obj is not None:\n"
        "                for attr_name in _FINDER_ATTRS:\n"
        "                    if hasattr(mod_obj, attr_name):\n"
        "                        try:\n"
        "                            cur = getattr(mod_obj, attr_name)\n"
        "                            new_val, changed = _rewrite_value(cur)\n"
        "                            if changed and new_val is not cur:\n"
        "                                setattr(mod_obj, attr_name, new_val)\n"
        "                        except Exception:\n"
        "                            pass\n"
        "            find_spec_fn = getattr(finder, 'find_spec', None)\n"
        "            fn_globals = getattr(find_spec_fn, '__globals__', None)\n"
        "            if isinstance(fn_globals, dict):\n"
        "                for attr_name in _FINDER_ATTRS:\n"
        "                    if attr_name in fn_globals:\n"
        "                        try:\n"
        "                            new_val, changed = _rewrite_value(fn_globals[attr_name])\n"
        "                            if changed:\n"
        "                                fn_globals[attr_name] = new_val\n"
        "                        except Exception:\n"
        "                            pass\n\n"
        "_apply_grove_worktree_redirect()\n\n"
        "# Chain any pre-existing downstream sitecustomize module on sys.path\n"
        "_downstream_paths = [\n"
        "    p for p in sys.path\n"
        "    if p and os.path.abspath(p) not in _SHIM_DIRS and os.path.realpath(p) not in _SHIM_DIRS\n"
        "]\n"
        "_downstream_spec = importlib.machinery.PathFinder.find_spec('sitecustomize', _downstream_paths)\n"
        "if _downstream_spec is not None and _downstream_spec.loader is not None:\n"
        "    _downstream_mod = importlib.util.module_from_spec(_downstream_spec)\n"
        "    _downstream_spec.loader.exec_module(_downstream_mod)\n"
    )


def build_worktree_pythonpath(
    worktree_path: Path | str,
    existing_pythonpath: str = "",
    python_editable_redirect: bool = False,
) -> str:
    """Construct cross-platform ``PYTHONPATH`` prioritizing ``worktree_path`` (and optional shim)."""
    wt = Path(worktree_path).resolve()
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(entry: str) -> None:
        cleaned = entry.strip()
        if not cleaned:
            return
        norm_key = os.path.normcase(cleaned)
        if norm_key not in seen:
            seen.add(norm_key)
            ordered.append(cleaned)

    if python_editable_redirect:
        _add(str(wt / PYSHIM_DIRNAME))
    if (wt / "src").is_dir():
        _add(str(wt / "src"))
    _add(str(wt))

    if existing_pythonpath:
        for segment in existing_pythonpath.split(os.pathsep):
            _add(segment)

    return os.pathsep.join(ordered)


__all__ = [
    "PYSHIM_DIRNAME",
    "build_worktree_pythonpath",
    "render_sitecustomize_source",
]
