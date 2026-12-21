"""Links inside a worktree and their safe removal: the detection of symlinks and Windows reparse points,
the mount links a worktree attaches to its project, and the removal that never follows a link."""


from __future__ import annotations

import contextlib
import os
import stat
import subprocess
import time
from pathlib import Path

from grove.runtime._proc import NO_WINDOW


def detach_link(path: Path) -> None:
    """Safely detach a symlink or Windows directory junction without ever touching target contents."""
    if path.is_symlink():
        path.unlink()
    elif _is_windows_reparse_point(path):
        try:
            os.rmdir(path)
        except OSError:
            path.unlink()


def ensure_writable_dir(dir_path: Path) -> None:
    """Give the owner write access back on a directory a removal or checkout must change."""
    try:
        st = os.lstat(dir_path)
        if stat.S_ISDIR(st.st_mode) and not is_link_or_junction(dir_path):
            dir_path.chmod(st.st_mode | stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
    except OSError:
        pass


def first_corrupted_ancestor(worktree_root: Path, rel_posix: str) -> Path | None:
    """Return the highest strict ancestor of ``worktree_root / rel_posix`` that is a link/junction or non-dir."""
    parts = [p for p in rel_posix.split("/") if p]
    cur = worktree_root
    for seg in parts[:-1]:
        cur = cur / seg
        if is_link_or_junction(cur):
            return cur
        try:
            st = os.lstat(cur)
        except OSError:
            return None
        if not stat.S_ISDIR(st.st_mode):
            return cur
    return None


def _ancestors_block_removal(lexical_target: Path, lexical_wt: Path) -> bool:
    """Whether a link, missing, or non-directory ancestor stops the removal before it reaches ``target``.

    A tampered worktree can hide the real target behind such an ancestor; the caller leaves the
    subtree alone, and the verification restores the ancestor first.
    """
    rel_parts = lexical_target.relative_to(lexical_wt).parts
    cur = lexical_wt
    for seg in rel_parts[:-1]:
        cur = cur / seg
        if is_link_or_junction(cur):
            return True
        try:
            anc_st = os.lstat(cur)
        except OSError:
            return True
        if not stat.S_ISDIR(anc_st.st_mode):
            return True
    return False


def _remove_tree(lexical_target: Path) -> None:
    """Unlink every file and detach every inner link of a directory tree, bottom-up, then remove it."""
    ensure_writable_dir(lexical_target)
    for root, dirs, _ in os.walk(lexical_target, topdown=True, followlinks=False):
        root_p = Path(root)
        ensure_writable_dir(root_p)
        for dname in dirs:
            dp = root_p / dname
            if not is_link_or_junction(dp):
                ensure_writable_dir(dp)

    for root, dirs, files in os.walk(lexical_target, topdown=False, followlinks=False):
        root_p = Path(root)
        ensure_writable_dir(root_p)
        for fname in files:
            fp = root_p / fname
            if is_link_or_junction(fp):
                detach_link(fp)
            else:
                with contextlib.suppress(OSError):
                    fp.chmod(stat.S_IWUSR | stat.S_IRUSR)
                fp.unlink(missing_ok=True)
        for dname in dirs:
            dp = root_p / dname
            if is_link_or_junction(dp):
                detach_link(dp)
            else:
                ensure_writable_dir(dp)
                dp.rmdir()
    ensure_writable_dir(lexical_target.parent)
    ensure_writable_dir(lexical_target)
    lexical_target.rmdir()


def force_remove_inside_worktree(target: Path, *, worktree_root: Path | None = None) -> None:
    """Physically delete a tampered file, directory, or symlink inside ``worktree_root`` without following links."""
    lexical_target = Path(os.path.abspath(str(target)))
    if worktree_root is not None:
        lexical_wt = Path(os.path.abspath(str(worktree_root)))
        if lexical_target == lexical_wt or not lexical_target.is_relative_to(lexical_wt):
            raise ValueError(f"Refusing to remove target outside worktree ({lexical_wt}): {lexical_target}")
        if _ancestors_block_removal(lexical_target, lexical_wt):
            return

    if is_link_or_junction(lexical_target):
        ensure_writable_dir(lexical_target.parent)
        detach_link(lexical_target)
        return

    try:
        target_st = os.lstat(lexical_target)
    except OSError:
        return

    if not stat.S_ISDIR(target_st.st_mode):
        ensure_writable_dir(lexical_target.parent)
        with contextlib.suppress(OSError):
            lexical_target.chmod(stat.S_IWUSR | stat.S_IRUSR)
        lexical_target.unlink(missing_ok=True)
        return

    _remove_tree(lexical_target)


def _is_windows_reparse_point(path: Path) -> bool:
    """Whether the path carries the Windows reparse attribute (junctions and other links do)."""
    if os.name != "nt":
        return False
    try:
        st = os.lstat(path)
    except OSError:
        return False
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(file_attrs & reparse_flag)


def is_link_or_junction(path: Path) -> bool:
    """Whether the path is a symlink or, on Windows, another reparse point (a junction)."""
    return path.is_symlink() or _is_windows_reparse_point(path)


def create_mount_link(src: Path, dst: Path) -> None:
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


def rmdir_when_free(target: Path, *, attempts: int = 6, delay: float = 0.05) -> None:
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


def safe_rmtree_non_link(target: Path) -> None:
    """Remove a plain file or directory inside a worktree, detaching any inner links safely first."""
    if is_link_or_junction(target):
        detach_link(target)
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
            if is_link_or_junction(fp):
                detach_link(fp)
            else:
                with contextlib.suppress(OSError):
                    fp.chmod(stat.S_IWUSR | stat.S_IRUSR)
                fp.unlink(missing_ok=True)
        for dname in dirs:
            dp = root_p / dname
            if is_link_or_junction(dp):
                detach_link(dp)
            else:
                with contextlib.suppress(OSError):
                    dp.chmod(stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
                rmdir_when_free(dp)
    with contextlib.suppress(OSError):
        target.chmod(stat.S_IWUSR | stat.S_IRUSR | stat.S_IXUSR)
    rmdir_when_free(target)


__all__ = [
    "_is_windows_reparse_point",
    "create_mount_link",
    "detach_link",
    "ensure_writable_dir",
    "first_corrupted_ancestor",
    "force_remove_inside_worktree",
    "is_link_or_junction",
    "rmdir_when_free",
    "safe_rmtree_non_link",
]
