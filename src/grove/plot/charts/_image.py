"""Controlled run-local image and gallery renderers (never accepts external URLs)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath
from typing import Any

from grove.plot.charts._svg import esc
from grove.spec import MEDIA_IMAGE_EXTENSIONS

_FORBIDDEN_SCHEMES = ("http://", "https://", "data:", "javascript:", "file:")


def is_safe_media_src(src: Any) -> tuple[str, str] | None:
    """Validate and return ``(task_id, rel_path)`` or ``None`` for any unsafe or URL source."""
    if not isinstance(src, Mapping):
        return None
    task, rel = src.get("task"), src.get("path")
    if not isinstance(task, str) or not isinstance(rel, str):
        return None
    tid, path = task.strip(), rel.strip()
    if (
        not tid
        or not path
        or any(ch in tid for ch in ("\x00", "/", "\\"))
        or ".." in tid
        or "\x00" in path
        or "\\" in path
        or path.startswith("/")
        or path.lower().startswith(_FORBIDDEN_SCHEMES)
    ):
        return None
    parts = PurePosixPath(path).parts
    if not parts or any(p in ("..", ".") for p in parts):
        return None
    if PurePosixPath(path).suffix.lower() not in MEDIA_IMAGE_EXTENSIONS:
        return None
    return (tid, path)


def _figure_html(item: Mapping[str, Any]) -> str:
    safe = is_safe_media_src(item.get("src"))
    if safe is None:
        return ""
    tid, path = safe
    alt = str(item.get("alt") or item.get("caption") or path)
    caption = str(item.get("caption") or "")
    img = (
        f'<img data-media-task="{esc(tid)}" data-media-path="{esc(path)}"'
        f' loading="lazy" alt="{esc(alt)}">'
    )
    cap_html = f"<figcaption>{esc(caption)}</figcaption>" if caption else ""
    return f'<figure class="gimg-fig">{img}{cap_html}</figure>'


def render_image(data: Mapping[str, Any]) -> str:
    fig = _figure_html(data)
    if not fig:
        return '<div class="empty">无有效的附图引用</div>'
    return f'<div class="gimg-wrap">{fig}</div>'


def render_gallery(data: Mapping[str, Any]) -> str:
    raw_items = data.get("items")
    if not isinstance(raw_items, Sequence) or isinstance(raw_items, (str, bytes)):
        return '<div class="empty">暂无附图</div>'
    figs = [_figure_html(it) for it in raw_items if isinstance(it, Mapping)]
    figs = [f for f in figs if f]
    if not figs:
        return '<div class="empty">暂无有效附图</div>'
    raw_cols = data.get("columns")
    if isinstance(raw_cols, int) and not isinstance(raw_cols, bool):
        cols = max(1, min(4, raw_cols))
    else:
        cols = min(2, max(1, len(figs)))
    return f'<div class="gimg-gallery" style="--cols:{cols}">{"".join(figs)}</div>'


__all__ = ["is_safe_media_src", "render_gallery", "render_image"]
