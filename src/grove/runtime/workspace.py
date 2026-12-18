"""Non-intrusive Git worktree snapshotting, permanent commit DAG, and PEP 660 shim manager.

Implements ``WorkspaceManagerProtocol`` with zero host repository pollution:
- ``HEAD``, ``refs/heads/*``, ``.git/index``, ``.gitignore``, and ``git status`` remain untouched.
- Dirty root snapshots and task worktree snapshots commit via isolated temporary ``GIT_INDEX_FILE``s
  under private ``refs/grove/<run_id>/*`` references.
- Read-only dataset ``mounts`` and ``.grove_pyshim`` editable import shims are never committed.
- Disk worktrees prune eagerly while preserving ``refs/grove/<run_id>/*`` permanently.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from grove.runtime._atomic import replace_file
from grove.runtime._contracts import CommitSnapshot, WorkdirSpec
from grove.runtime._proc import NO_WINDOW

_INHERITED_GIT_ENV_VARS: frozenset[str] = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_PREFIX",
    }
)

_FORBIDDEN_REF_CHARS: frozenset[str] = frozenset({"/", "\\", "~", "^", ":", "?", "*", "["})
_PYSHIM_DIRNAME = ".grove_pyshim"
_WT_META_DIRNAME = ".meta"


class WorkspaceError(RuntimeError):
    """Raised when a Git worktree or snapshot operation fails."""


def _validate_ref_segment(value: str, *, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")
    cleaned = value.strip()
    if cleaned != value:
        raise ValueError(f"{field_name} cannot have leading or trailing whitespace: {value!r}")
    if (
        cleaned.startswith(("-", "."))
        or cleaned.endswith((".", ".lock"))
        or ".." in cleaned
        or "@{" in cleaned
        or any(ch in _FORBIDDEN_REF_CHARS or ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in cleaned)
    ):
        raise ValueError(f"Unsafe Git identifier for {field_name}: {value!r}")
    return cleaned


def _normalize_mount_subpath(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Mount path must be a non-empty relative path string")
    norm = raw.strip().replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    norm = norm.rstrip("/")
    if not norm or norm.startswith("/") or Path(raw.strip()).is_absolute() or (len(norm) >= 2 and norm[1] == ":"):
        raise ValueError(f"Mount path must be relative to project_dir: {raw!r}")
    parts = norm.split("/")
    for part in parts:
        if part in ("", ".", "..") or any(ord(ch) < 32 for ch in part):
            raise ValueError(f"Unsafe mount relative path: {raw!r}")
    if parts[0] in (".git", ".grove", _PYSHIM_DIRNAME):
        raise ValueError(f"Reserved directory cannot be mounted: {raw!r}")
    return norm


def _is_windows_reparse_point(path: Path) -> bool:
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(file_attrs & reparse_flag)


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or _is_windows_reparse_point(path)


def _remove_mount_link(dst: Path) -> None:
    """Safely detach a symlink or Windows directory junction without ever touching target contents."""
    if dst.is_symlink():
        dst.unlink()
        return
    if _is_windows_reparse_point(dst):
        try:
            os.rmdir(dst)
        except OSError:
            dst.unlink()


def _create_mount_link(src: Path, dst: Path) -> None:
    """Link ``src`` (in ``project_dir``) at ``dst`` (in ``worktree_path``)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    is_dir = src.is_dir()
    if os.name != "nt":
        dst.symlink_to(src, target_is_directory=is_dir)
        return

    try:
        os.symlink(src, dst, target_is_directory=is_dir)
    except OSError:
        if not is_dir:
            raise
        winapi = getattr(__import__("_winapi"), "CreateJunction", None)
        if callable(winapi):
            winapi(str(src), str(dst))
        else:
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(dst), str(src)],
                creationflags=NO_WINDOW,
                check=True,
                capture_output=True,
                text=True,
            )


def _rmdir_when_free(target: Path, *, attempts: int = 6, delay: float = 0.05) -> None:
    """Remove an emptied directory, waiting briefly for a handle another process still holds on it.

    On Windows a directory can stay unremovable for a moment after the process that used it has exited
    (an evaluator that ran there, a search indexer); the next attempt normally succeeds.
    """
    for attempt in range(attempts):
        try:
            target.rmdir()
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def _safe_rmtree_non_link(target: Path) -> None:
    """Remove a plain file or directory inside a worktree, detaching any inner links safely first."""
    if _is_link_or_junction(target):
        _remove_mount_link(target)
        return
    if not target.exists():
        return
    if target.is_file():
        target.unlink()
        return
    for root, dirs, files in os.walk(target, topdown=False, followlinks=False):
        root_p = Path(root)
        for fname in files:
            fp = root_p / fname
            if _is_link_or_junction(fp):
                _remove_mount_link(fp)
            else:
                try:
                    fp.chmod(stat.S_IWUSR | stat.S_IRUSR)
                except OSError:
                    pass
                fp.unlink(missing_ok=True)
        for dname in dirs:
            dp = root_p / dname
            if _is_link_or_junction(dp):
                _remove_mount_link(dp)
            else:
                try:
                    dp.chmod(stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
                except OSError:
                    pass
                _rmdir_when_free(dp)
    try:
        target.chmod(stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
    except OSError:
        pass
    _rmdir_when_free(target)


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        replace_file(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _render_sitecustomize_source(*, project_dir: Path, worktree_path: Path) -> str:
    """Generate standalone ``sitecustomize.py`` redirecting ``sys.path`` and PEP 660 finders."""
    proj_abs = os.path.abspath(str(project_dir))
    proj_real = os.path.realpath(proj_abs)
    wt_abs = os.path.abspath(str(worktree_path))
    wt_real = os.path.realpath(wt_abs)
    grove_abs = os.path.join(proj_abs, ".grove")
    grove_real = os.path.join(proj_real, ".grove")
    shim_abs = os.path.join(wt_abs, _PYSHIM_DIRNAME)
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
        _add(str(wt / _PYSHIM_DIRNAME))
    if (wt / "src").is_dir():
        _add(str(wt / "src"))
    _add(str(wt))

    if existing_pythonpath:
        for segment in existing_pythonpath.split(os.pathsep):
            _add(segment)

    return os.pathsep.join(ordered)


class WorkspaceManager:
    """Zero-intrusion Git worktree, read-only mount, and snapshot DAG manager."""

    def __init__(self) -> None:
        self._recorded_mounts: dict[Path, tuple[str, ...]] = {}
        self._recorded_redirect: dict[Path, bool] = {}

    # ------------------------------------------------------------------
    # Internal Git & Metadata Helpers
    # ------------------------------------------------------------------

    def _base_git_env(self, extra_env: Mapping[str, str] | None = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _INHERITED_GIT_ENV_VARS}
        env.setdefault("GIT_AUTHOR_NAME", "Grove Runtime")
        env.setdefault("GIT_AUTHOR_EMAIL", "grove@localhost")
        env.setdefault("GIT_COMMITTER_NAME", "Grove Runtime")
        env.setdefault("GIT_COMMITTER_EMAIL", "grove@localhost")
        env["GIT_TERMINAL_PROMPT"] = "0"
        if extra_env:
            env.update(extra_env)
        return env

    def _run_git(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        extra_env: Mapping[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            creationflags=NO_WINDOW,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=self._base_git_env(extra_env),
        )
        if check and proc.returncode != 0:
            cmd_str = " ".join(("git", *args))
            detail = (proc.stderr or proc.stdout).strip()
            raise WorkspaceError(f"Git command failed ({cmd_str}) in {cwd}: {detail}")
        return proc

    def _run_git_bytes(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        extra_env: Mapping[str, str] | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        proc = subprocess.run(
            ["git", "-C", str(cwd), *args],
            creationflags=NO_WINDOW,
            check=False,
            capture_output=True,
            env=self._base_git_env(extra_env),
        )
        if check and proc.returncode != 0:
            cmd_str = " ".join(("git", *args))
            detail = proc.stderr.decode("utf-8", errors="replace").strip()
            raise WorkspaceError(f"Git command failed ({cmd_str}) in {cwd}: {detail}")
        return proc

    def _resolve_git_common_dir(self, project_dir: Path) -> Path:
        proc = self._run_git(project_dir, ("rev-parse", "--git-common-dir"))
        raw = proc.stdout.strip()
        if not raw:
            raise WorkspaceError(f"Unable to determine Git common dir for {project_dir}")
        common = Path(raw)
        if not common.is_absolute():
            common = project_dir / common
        return common.resolve()

    def _resolve_git_index_path(self, repo_dir: Path) -> Path:
        proc = self._run_git(repo_dir, ("rev-parse", "--git-path", "index"))
        raw = proc.stdout.strip()
        idx_path = Path(raw)
        if not idx_path.is_absolute():
            idx_path = repo_dir / idx_path
        return idx_path

    def _discover_configured_mounts(self, project_dir: Path) -> tuple[str, ...]:
        cfg_file = project_dir / "grove.yml"
        if not cfg_file.is_file():
            return ()
        try:
            loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        except Exception:
            return ()
        if not isinstance(loaded, Mapping):
            return ()
        run_cfg = loaded.get("run")
        if not isinstance(run_cfg, Mapping):
            return ()
        ws_cfg = run_cfg.get("workspace")
        if not isinstance(ws_cfg, Mapping):
            return ()
        raw_mounts = ws_cfg.get("mounts")
        if isinstance(raw_mounts, (str, bytes)) or not isinstance(raw_mounts, Sequence):
            return ()
        result: list[str] = []
        for item in raw_mounts:
            if isinstance(item, str) and item.strip():
                try:
                    norm = _normalize_mount_subpath(item)
                except ValueError:
                    continue
                if norm not in result:
                    result.append(norm)
        return tuple(result)

    def _meta_file_path(self, project_dir: Path, run_id: str, task_id: str) -> Path:
        return project_dir / ".grove" / "wt" / run_id / _WT_META_DIRNAME / f"{task_id}.json"

    def _save_worktree_meta(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        worktree_path: Path,
        mounts: tuple[str, ...],
        python_editable_redirect: bool,
    ) -> None:
        wt_resolved = worktree_path.resolve()
        self._recorded_mounts[wt_resolved] = mounts
        self._recorded_redirect[wt_resolved] = python_editable_redirect
        meta_path = self._meta_file_path(project_dir, run_id, task_id)
        payload = json.dumps(
            {
                "mounts": list(mounts),
                "python_editable_redirect": python_editable_redirect,
            },
            indent=2,
        ).encode("utf-8")
        _atomic_write_bytes(meta_path, payload)

    def _load_worktree_meta(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        worktree_path: Path,
    ) -> tuple[tuple[str, ...], bool]:
        wt_resolved = worktree_path.resolve()
        mounts_list: list[str] = list(self._recorded_mounts.get(wt_resolved, ()))
        redirect = self._recorded_redirect.get(wt_resolved, False)

        meta_path = self._meta_file_path(project_dir, run_id, task_id)
        if meta_path.is_file():
            try:
                data = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(data, Mapping):
                    for m in data.get("mounts") or ():
                        if isinstance(m, str) and m.strip():
                            norm = _normalize_mount_subpath(m)
                            if norm not in mounts_list:
                                mounts_list.append(norm)
                    if bool(data.get("python_editable_redirect", False)):
                        redirect = True
            except Exception:
                pass
        return tuple(mounts_list), redirect

    def _attach_mounts(self, *, project_dir: Path, worktree_path: Path, mounts: Sequence[str]) -> tuple[str, ...]:
        normalized: list[str] = []
        for raw_m in mounts:
            norm = _normalize_mount_subpath(raw_m)
            if norm not in normalized:
                normalized.append(norm)

        for rel_m in normalized:
            src_target = project_dir / Path(*rel_m.split("/"))
            if not src_target.exists():
                continue
            dst_target = worktree_path / Path(*rel_m.split("/"))
            if _is_link_or_junction(dst_target):
                _remove_mount_link(dst_target)
            elif dst_target.exists():
                _safe_rmtree_non_link(dst_target)
            _create_mount_link(src_target, dst_target)

        return tuple(normalized)

    def _detach_mounts_and_shim(
        self,
        *,
        project_dir: Path,
        worktree_path: Path,
        mounts: Sequence[str],
    ) -> None:
        wt_resolved = worktree_path.resolve()
        proj_resolved = project_dir.resolve()

        # 1. Detach explicitly known mounts and clean up empty non-tracked parent dirs if needed
        for rel_m in mounts:
            dst = worktree_path / Path(*rel_m.split("/"))
            if _is_link_or_junction(dst):
                _remove_mount_link(dst)

        # 2. Defensive sweep: detach any remaining symlink/junction inside worktree pointing outside worktree
        if worktree_path.is_dir():
            for root, dirs, files in os.walk(worktree_path, topdown=True, followlinks=False):
                root_p = Path(root)
                if root_p.name == ".git":
                    dirs[:] = []
                    continue
                kept_dirs: list[str] = []
                for dname in dirs:
                    if dname == ".git":
                        continue
                    dp = root_p / dname
                    if _is_link_or_junction(dp):
                        try:
                            resolved_target = dp.resolve(strict=False)
                        except OSError:
                            resolved_target = proj_resolved
                        if not resolved_target.is_relative_to(wt_resolved):
                            _remove_mount_link(dp)
                            continue
                    kept_dirs.append(dname)
                dirs[:] = kept_dirs

                for fname in files:
                    fp = root_p / fname
                    if _is_link_or_junction(fp):
                        try:
                            resolved_target = fp.resolve(strict=False)
                        except OSError:
                            resolved_target = proj_resolved
                        if not resolved_target.is_relative_to(wt_resolved):
                            _remove_mount_link(fp)

        # 3. Remove .grove_pyshim directory if present
        shim_dir = worktree_path / _PYSHIM_DIRNAME
        if _is_link_or_junction(shim_dir) or shim_dir.exists():
            _safe_rmtree_non_link(shim_dir)

    def _write_pyshim(self, *, project_dir: Path, worktree_path: Path) -> None:
        shim_dir = worktree_path / _PYSHIM_DIRNAME
        shim_dir.mkdir(parents=True, exist_ok=True)
        code = _render_sitecustomize_source(project_dir=project_dir, worktree_path=worktree_path)
        _atomic_write_bytes(shim_dir / "sitecustomize.py", code.encode("utf-8"))

    # ------------------------------------------------------------------
    # WorkspaceManagerProtocol Implementation
    # ------------------------------------------------------------------

    def ensure_git_exclude(self, project_dir: Path, entries: Sequence[str]) -> tuple[str, ...]:
        """Idempotently append missing entries to ``<git_common_dir>/info/exclude`` without touching ``.gitignore``."""
        proj = Path(project_dir).resolve()
        common_dir = self._resolve_git_common_dir(proj)
        exclude_path = common_dir / "info" / "exclude"
        exclude_path.parent.mkdir(parents=True, exist_ok=True)

        existing_text = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
        existing_entries = {
            line.strip()
            for line in existing_text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        }

        normalized: list[str] = []
        to_append: list[str] = []
        for raw in entries:
            if not isinstance(raw, str):
                raise TypeError(f"Git exclude entry must be str, got {type(raw).__name__}")
            cleaned = raw.strip()
            if not cleaned:
                continue
            if "\n" in cleaned or "\r" in cleaned or "\x00" in cleaned:
                raise ValueError(f"Invalid characters in git exclude entry: {raw!r}")
            if cleaned not in normalized:
                normalized.append(cleaned)
            if cleaned not in existing_entries:
                existing_entries.add(cleaned)
                to_append.append(cleaned)

        if to_append:
            prefix = existing_text
            if prefix and not prefix.endswith("\n"):
                prefix += "\n"
            updated_bytes = (prefix + "\n".join(to_append) + "\n").encode("utf-8")
            _atomic_write_bytes(exclude_path, updated_bytes)

        return tuple(normalized)

    def _unignored_exclude_pathspecs(self, repo_dir: Path, rel_paths: Sequence[str]) -> list[str]:
        """``:(exclude)`` pathspecs for the paths that are on disk and neither ignored nor tracked.

        Git refuses ``git add -A -- . :(exclude)x`` when ``x`` is tracked and ignored at the same time.
        Such a path is left to the ``git rm --cached`` of the snapshot instead, which drops it from
        the temporary index either way.
        """
        specs: list[str] = []
        for rel in rel_paths:
            disk_target = repo_dir / Path(*rel.split("/"))
            if not disk_target.exists() and not _is_link_or_junction(disk_target):
                continue
            ignored = self._run_git(repo_dir, ("check-ignore", "-q", rel), check=False).returncode == 0
            tracked = bool(self._run_git(repo_dir, ("ls-files", "--", rel), check=False).stdout.strip())
            if not ignored and not tracked:
                specs.append(f":(exclude){rel}")
        return specs

    def capture_root_snapshot(
        self,
        project_dir: Path,
        run_id: str,
        *,
        mounts: Sequence[str] | None = None,
    ) -> str:
        """Capture exact working tree state (including dirty & untracked files) into ``refs/grove/<run_id>/root``."""
        proj = Path(project_dir).resolve()
        clean_run_id = _validate_ref_segment(run_id, field_name="run_id")

        effective_mounts = (
            tuple(_normalize_mount_subpath(m) for m in mounts)
            if mounts is not None
            else self._discover_configured_mounts(proj)
        )

        # Exclude untracked mount directories from being hashed into the root snapshot
        untracked_mounts: list[str] = []
        for rel_m in effective_mounts:
            tracked_out = self._run_git(proj, ("ls-files", "--", rel_m)).stdout.strip()
            if not tracked_out:
                untracked_mounts.append(rel_m)

        real_index = self._resolve_git_index_path(proj)

        with tempfile.TemporaryDirectory(prefix="grove-root-idx-") as tmp_dir:
            tmp_index = Path(tmp_dir) / "index"
            if real_index.is_file():
                shutil.copy2(real_index, tmp_index)

            idx_env = {"GIT_INDEX_FILE": str(tmp_index)}
            exclude_candidates = [".grove", _PYSHIM_DIRNAME, *untracked_mounts]
            exclude_specs = self._unignored_exclude_pathspecs(proj, exclude_candidates)
            add_args: list[str] = ["add", "-A", "--", ".", *exclude_specs]
            self._run_git(proj, add_args, extra_env=idx_env)

            self._run_git(
                proj,
                ("rm", "--cached", "-r", "--ignore-unmatch", "--", *exclude_candidates),
                extra_env=idx_env,
            )

            tree_sha = self._run_git(proj, ("write-tree",), extra_env=idx_env).stdout.strip()

            head_proc = self._run_git(proj, ("rev-parse", "--verify", "HEAD^{commit}"), check=False)
            commit_args: list[str] = ["commit-tree", tree_sha]
            if head_proc.returncode == 0 and head_proc.stdout.strip():
                commit_args.extend(("-p", head_proc.stdout.strip()))
            commit_args.extend(("-m", f"grove root snapshot ({clean_run_id})"))

            root_sha = self._run_git(proj, commit_args, extra_env=idx_env).stdout.strip()

        self._run_git(proj, ("update-ref", f"refs/grove/{clean_run_id}/root", root_sha))
        return root_sha

    def _resolve_base_commit(
        self,
        *,
        project_dir: Path,
        run_id: str,
        spec: WorkdirSpec,
        root_commit: str,
    ) -> str:
        from_ref = spec.from_ref.strip()
        if from_ref == "HEAD":
            candidate = root_commit.strip() if root_commit and root_commit.strip() else f"refs/grove/{run_id}/root"
            proc = self._run_git(project_dir, ("rev-parse", "--verify", f"{candidate}^{{commit}}"), check=False)
            if proc.returncode != 0:
                raise WorkspaceError(f"Root commit {candidate!r} not found in {project_dir}")
            return proc.stdout.strip()

        if from_ref.startswith("task:"):
            raw_tid = from_ref[len("task:") :].strip()
            clean_tid = _validate_ref_segment(raw_tid, field_name="spec.from_ref task_id")
            task_ref = f"refs/grove/{run_id}/{clean_tid}"
            proc = self._run_git(project_dir, ("rev-parse", "--verify", f"{task_ref}^{{commit}}"), check=False)
            if proc.returncode != 0:
                raise WorkspaceError(f"Task snapshot ref {task_ref!r} does not exist in {project_dir}")
            return proc.stdout.strip()

        if from_ref.startswith("-"):
            raise ValueError(f"Invalid git ref in WorkdirSpec.from_ref: {from_ref!r}")

        proc = self._run_git(project_dir, ("rev-parse", "--verify", f"{from_ref}^{{commit}}"), check=False)
        if proc.returncode != 0:
            raise WorkspaceError(f"Git ref {from_ref!r} could not be resolved in {project_dir}")
        return proc.stdout.strip()

    def prepare_worktree(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        spec: WorkdirSpec,
        root_commit: str,
        mounts: Sequence[str] = (),
        python_editable_redirect: bool = False,
    ) -> Path:
        """Checkout detached worktree ``.grove/wt/<run_id>/<task_id>``, attach mounts, and inject PEP 660 shim."""
        proj = Path(project_dir).resolve()
        clean_run_id = _validate_ref_segment(run_id, field_name="run_id")
        clean_task_id = _validate_ref_segment(task_id, field_name="task_id")
        parsed_spec = spec if isinstance(spec, WorkdirSpec) else WorkdirSpec.from_mapping(spec)

        # Ensure /.grove/ and /.grove_pyshim/ are excluded in .git/info/exclude so active worktrees never pollute git status
        self.ensure_git_exclude(proj, ("/.grove/", f"/{_PYSHIM_DIRNAME}/"))

        base_sha = self._resolve_base_commit(
            project_dir=proj,
            run_id=clean_run_id,
            spec=parsed_spec,
            root_commit=root_commit,
        )

        wt_path = (proj / ".grove" / "wt" / clean_run_id / clean_task_id).resolve()
        if wt_path.exists() or _is_link_or_junction(wt_path):
            prev_mounts, _ = self._load_worktree_meta(
                project_dir=proj,
                run_id=clean_run_id,
                task_id=clean_task_id,
                worktree_path=wt_path,
            )
            self._detach_mounts_and_shim(project_dir=proj, worktree_path=wt_path, mounts=prev_mounts)
            self._run_git(proj, ("worktree", "remove", "--force", str(wt_path)), check=False)
            if wt_path.exists() or _is_link_or_junction(wt_path):
                _safe_rmtree_non_link(wt_path)
            self._run_git(proj, ("worktree", "prune"), check=False)

        wt_path.parent.mkdir(parents=True, exist_ok=True)
        self._run_git(proj, ("worktree", "add", "--detach", str(wt_path), base_sha))

        normalized_mounts = self._attach_mounts(project_dir=proj, worktree_path=wt_path, mounts=mounts)
        if python_editable_redirect:
            self._write_pyshim(project_dir=proj, worktree_path=wt_path)

        self._save_worktree_meta(
            project_dir=proj,
            run_id=clean_run_id,
            task_id=clean_task_id,
            worktree_path=wt_path,
            mounts=normalized_mounts,
            python_editable_redirect=python_editable_redirect,
        )
        return wt_path

    def finalize_worktree(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        worktree_path: Path,
        base_commit: str,
        patch_out_path: Path,
        parent_task_id: str | None = None,
        ref_task_ids: Sequence[str] = (),
        mounts: Sequence[str] = (),
    ) -> CommitSnapshot:
        """Commit clean worktree snapshot into ``refs/grove/<run_id>/<task_id>`` and write unified binary diff."""
        proj = Path(project_dir).resolve()
        clean_run_id = _validate_ref_segment(run_id, field_name="run_id")
        clean_task_id = _validate_ref_segment(task_id, field_name="task_id")
        wt_path = Path(worktree_path).resolve()
        patch_target = Path(patch_out_path)

        if not wt_path.is_dir():
            raise WorkspaceError(f"Worktree directory does not exist: {wt_path}")

        base_sha = self._run_git(proj, ("rev-parse", "--verify", f"{base_commit.strip()}^{{commit}}")).stdout.strip()

        recorded_mounts, recorded_redirect = self._load_worktree_meta(
            project_dir=proj,
            run_id=clean_run_id,
            task_id=clean_task_id,
            worktree_path=wt_path,
        )
        had_pyshim = recorded_redirect or (wt_path / _PYSHIM_DIRNAME / "sitecustomize.py").is_file()

        merged_mounts: list[str] = list(recorded_mounts)
        for raw_m in mounts:
            norm = _normalize_mount_subpath(raw_m)
            if norm not in merged_mounts:
                merged_mounts.append(norm)
        all_mounts = tuple(merged_mounts)

        norm_parent_tid: str | None = None
        if parent_task_id is not None and parent_task_id.strip():
            raw_ptid = parent_task_id.strip()
            if raw_ptid.startswith("task:"):
                raw_ptid = raw_ptid[len("task:") :].strip()
            norm_parent_tid = _validate_ref_segment(raw_ptid, field_name="parent_task_id")

        norm_ref_tids: list[str] = []
        for item in ref_task_ids:
            if not isinstance(item, str) or not item.strip():
                continue
            rtid = item.strip()
            if rtid.startswith("task:"):
                rtid = rtid[len("task:") :].strip()
            clean_rtid = _validate_ref_segment(rtid, field_name="ref_task_ids")
            if clean_rtid not in norm_ref_tids:
                norm_ref_tids.append(clean_rtid)

        self._detach_mounts_and_shim(project_dir=proj, worktree_path=wt_path, mounts=all_mounts)
        try:
            with tempfile.TemporaryDirectory(prefix="grove-wt-idx-") as tmp_dir:
                tmp_index = Path(tmp_dir) / "index"
                idx_env = {"GIT_INDEX_FILE": str(tmp_index)}

                self._run_git(wt_path, ("read-tree", base_sha), extra_env=idx_env)
                wt_exclude_specs = self._unignored_exclude_pathspecs(wt_path, (".grove", _PYSHIM_DIRNAME))
                self._run_git(
                    wt_path,
                    ("add", "-A", "--", ".", *wt_exclude_specs),
                    extra_env=idx_env,
                )
                self._run_git(
                    wt_path,
                    ("rm", "--cached", "-r", "--ignore-unmatch", "--", ".grove", _PYSHIM_DIRNAME),
                    extra_env=idx_env,
                )
                for rel_m in all_mounts:
                    self._run_git(wt_path, ("reset", "-q", base_sha, "--", rel_m), extra_env=idx_env)

                tree_sha = self._run_git(wt_path, ("write-tree",), extra_env=idx_env).stdout.strip()

                parent_shas: list[str] = [base_sha]
                for rtid in norm_ref_tids:
                    ref_proc = self._run_git(
                        proj,
                        ("rev-parse", "--verify", f"refs/grove/{clean_run_id}/{rtid}^{{commit}}"),
                        check=False,
                    )
                    if ref_proc.returncode == 0:
                        r_sha = ref_proc.stdout.strip()
                        if r_sha and r_sha not in parent_shas:
                            parent_shas.append(r_sha)

                commit_args: list[str] = ["commit-tree", tree_sha]
                for p_sha in parent_shas:
                    commit_args.extend(("-p", p_sha))
                commit_args.extend(("-m", f"grove task snapshot ({clean_run_id}/{clean_task_id})"))

                head_sha = self._run_git(wt_path, commit_args, extra_env=idx_env).stdout.strip()

            ref_name = f"refs/grove/{clean_run_id}/{clean_task_id}"
            self._run_git(proj, ("update-ref", ref_name, head_sha))

            diff_bytes = self._run_git_bytes(proj, ("diff", "--binary", base_sha, head_sha)).stdout
            _atomic_write_bytes(patch_target, diff_bytes)

            names_raw = self._run_git(proj, ("diff", "--name-only", "-z", base_sha, head_sha)).stdout
            changed_files = tuple(entry for entry in names_raw.split("\x00") if entry)
            diff_stat = self._run_git(proj, ("diff", "--shortstat", base_sha, head_sha)).stdout.strip()
        finally:
            # Always restore mounts and pyshim on worktree_path so downstream script tasks (cwd="task:<id>") work
            if wt_path.is_dir():
                self._attach_mounts(project_dir=proj, worktree_path=wt_path, mounts=all_mounts)
                if had_pyshim:
                    self._write_pyshim(project_dir=proj, worktree_path=wt_path)

        return CommitSnapshot(
            run_id=clean_run_id,
            task_id=clean_task_id,
            ref_name=ref_name,
            base_commit=base_sha,
            head_commit=head_sha,
            parent_task_id=norm_parent_tid,
            ref_task_ids=tuple(norm_ref_tids),
            changed_files=changed_files,
            diff_stat=diff_stat,
            patch_path=patch_target,
        )

    def prune_unreferenced(
        self,
        *,
        project_dir: Path,
        run_id: str,
        referenced_task_ids: frozenset[str] | Iterable[str],
    ) -> list[str]:
        """Remove unreferenced ``.grove/wt/<run_id>/<tid>`` checkouts while preserving ``refs/grove/<run_id>/*``."""
        proj = Path(project_dir).resolve()
        clean_run_id = _validate_ref_segment(run_id, field_name="run_id")
        run_wt_root = proj / ".grove" / "wt" / clean_run_id
        if not run_wt_root.is_dir():
            return []

        keep_ids: set[str] = set()
        for raw_id in referenced_task_ids:
            if not isinstance(raw_id, str):
                continue
            tid = raw_id.strip()
            if tid.startswith("task:"):
                tid = tid[len("task:") :].strip()
            if tid:
                keep_ids.add(tid)

        pruned: list[str] = []
        for entry in sorted(run_wt_root.iterdir(), key=lambda p: p.name):
            if entry.name.startswith("."):
                continue
            tid = entry.name
            if tid in keep_ids:
                continue

            wt_resolved = entry.resolve()
            recorded_mounts, _ = self._load_worktree_meta(
                project_dir=proj,
                run_id=clean_run_id,
                task_id=tid,
                worktree_path=entry,
            )
            self._detach_mounts_and_shim(project_dir=proj, worktree_path=entry, mounts=recorded_mounts)
            self._run_git(proj, ("worktree", "remove", "--force", str(entry)), check=False)
            if entry.exists() or _is_link_or_junction(entry):
                _safe_rmtree_non_link(entry)

            meta_file = self._meta_file_path(proj, clean_run_id, tid)
            meta_file.unlink(missing_ok=True)
            self._recorded_mounts.pop(wt_resolved, None)
            self._recorded_redirect.pop(wt_resolved, None)
            pruned.append(tid)

        if pruned:
            self._run_git(proj, ("worktree", "prune"), check=False)

        # Clean up empty .meta and run_wt_root directories if all worktrees were pruned
        meta_dir = run_wt_root / _WT_META_DIRNAME
        if meta_dir.is_dir() and not any(meta_dir.iterdir()):
            meta_dir.rmdir()
        if run_wt_root.is_dir() and not any(run_wt_root.iterdir()):
            run_wt_root.rmdir()

        return pruned

    def apply_snapshot(
        self,
        *,
        project_dir: Path,
        run_id: str,
        task_id: str,
        branch: str | None = None,
        patch_out: Path | None = None,
        in_place: bool = False,
        force: bool = False,
        checkout: bool = False,
    ) -> Path | str:
        """Export unified diff patch, create/checkout a Git branch, or apply snapshot files in-place."""
        proj = Path(project_dir).resolve()
        clean_run_id = _validate_ref_segment(run_id, field_name="run_id")
        raw_tid = task_id.strip() if isinstance(task_id, str) else ""
        if raw_tid.startswith("task:"):
            raw_tid = raw_tid[len("task:") :].strip()
        clean_task_id = _validate_ref_segment(raw_tid, field_name="task_id")

        if checkout and branch is None:
            raise ValueError("--checkout requires --branch <name>")

        target_ref = f"refs/grove/{clean_run_id}/{clean_task_id}"
        head_proc = self._run_git(proj, ("rev-parse", "--verify", f"{target_ref}^{{commit}}"), check=False)
        if head_proc.returncode != 0:
            raise WorkspaceError(f"Snapshot ref {target_ref!r} not found in {proj}")
        head_sha = head_proc.stdout.strip()

        root_proc = self._run_git(
            proj,
            ("rev-parse", "--verify", f"refs/grove/{clean_run_id}/root^{{commit}}"),
            check=False,
        )
        if root_proc.returncode == 0 and root_proc.stdout.strip():
            base_sha = root_proc.stdout.strip()
        else:
            parent_proc = self._run_git(proj, ("rev-parse", "--verify", f"{head_sha}^1"), check=False)
            if parent_proc.returncode == 0 and parent_proc.stdout.strip():
                base_sha = parent_proc.stdout.strip()
            else:
                # Git canonical empty tree SHA-1
                base_sha = (
                    self._run_git(
                        proj,
                        ("hash-object", "-t", "tree", "/dev/null" if os.name != "nt" else "NUL"),
                        check=False,
                    ).stdout.strip()
                    or "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
                )

        clean_branch: str | None = None
        if branch is not None:
            if not isinstance(branch, str) or not branch.strip() or branch.strip().startswith("-"):
                raise ValueError(f"Invalid branch name: {branch!r}")
            clean_branch = branch.strip()
            chk = self._run_git(proj, ("check-ref-format", "--branch", clean_branch), check=False)
            if chk.returncode != 0:
                raise ValueError(f"Invalid Git branch name: {branch!r}")
            branch_args = ("branch", "-f", clean_branch, head_sha) if force else ("branch", clean_branch, head_sha)
            self._run_git(proj, branch_args)
            if checkout:
                co_args = ("checkout", "-f", clean_branch) if force else ("checkout", clean_branch)
                self._run_git(proj, co_args)

        applied_paths: list[str] = []
        if in_place:
            ns_bytes = self._run_git_bytes(
                proj, ("diff", "--name-status", "-z", "--no-renames", base_sha, head_sha)
            ).stdout
            tokens = [tok.decode("utf-8", errors="surrogateescape") for tok in ns_bytes.split(b"\x00") if tok]
            entries: list[tuple[str, str]] = []
            idx = 0
            while idx + 1 < len(tokens):
                st_code = tokens[idx][:1]
                rel_p = tokens[idx + 1]
                idx += 2
                target_p = (proj / rel_p).resolve()
                if not target_p.is_relative_to(proj):
                    raise WorkspaceError(f"Snapshot path escapes project root: {rel_p!r}")
                rel_parts = Path(rel_p).parts
                if rel_parts and rel_parts[0] in (".git", ".grove", _PYSHIM_DIRNAME):
                    continue
                entries.append((st_code, rel_p))

            if not force:
                for st_code, rel_p in entries:
                    target_p = proj / rel_p
                    if st_code == "A":
                        if target_p.exists():
                            head_blob = self._run_git_bytes(proj, ("show", f"{head_sha}:{rel_p}")).stdout
                            if not target_p.is_file() or target_p.read_bytes() != head_blob:
                                raise WorkspaceError(
                                    f"Refusing to overwrite existing local file {rel_p!r}; pass --force to overwrite"
                                )
                    else:
                        base_res = self._run_git_bytes(proj, ("show", f"{base_sha}:{rel_p}"), check=False)
                        if base_res.returncode == 0 and target_p.exists():
                            if not target_p.is_file() or target_p.read_bytes() != base_res.stdout:
                                raise WorkspaceError(
                                    f"Refusing to overwrite locally modified file {rel_p!r}; pass --force to overwrite"
                                )

            for st_code, rel_p in entries:
                target_p = proj / rel_p
                if st_code == "D":
                    target_p.unlink(missing_ok=True)
                    applied_paths.append(f"-{rel_p}")
                else:
                    blob = self._run_git_bytes(proj, ("show", f"{head_sha}:{rel_p}")).stdout
                    _atomic_write_bytes(target_p, blob)
                    ls_line = self._run_git(proj, ("ls-tree", head_sha, "--", rel_p), check=False).stdout.strip()
                    if ls_line.startswith("100755") and os.name != "nt":
                        os.chmod(target_p, 0o755)
                    applied_paths.append(rel_p)

        if patch_out is not None:
            out_path = Path(patch_out).resolve()
            diff_bytes = self._run_git_bytes(proj, ("diff", "--binary", base_sha, head_sha)).stdout
            _atomic_write_bytes(out_path, diff_bytes)
            return out_path

        if in_place:
            if not applied_paths:
                return f"No file changes to apply from {clean_run_id}/{clean_task_id}"
            return f"Applied {len(applied_paths)} file(s) in-place from {clean_run_id}/{clean_task_id}: {', '.join(applied_paths)}"

        if clean_branch is not None:
            return clean_branch

        diff_bytes = self._run_git_bytes(proj, ("diff", "--binary", base_sha, head_sha)).stdout
        return diff_bytes.decode("utf-8", errors="replace")


__all__ = [
    "WorkspaceError",
    "WorkspaceManager",
    "build_worktree_pythonpath",
]
