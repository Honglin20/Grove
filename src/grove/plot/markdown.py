"""Markdown as a method's panels and the run overview show it.

The page reads an agent's prose with markdown-it (``static/vendor``). The server renders Markdown panels with
the same engine, markdown-it-py, set up the same way, so one text reads alike in the live page, in the
offline archive and in the reading view: CommonMark with tables, every heading at its own level, a list
inside a list, and a line break where the author left one.

What comes out is HTML without raw HTML in it: a tag in the text is shown as text. A link that would run
code is not made a link, a link opens beside the page, and a picture is not fetched: its alternative text
stands in its place.
"""

from __future__ import annotations

import functools
import html
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from markdown_it import MarkdownIt
    from markdown_it.token import Token
    from markdown_it.utils import EnvType, OptionsType


def _no_picture(tokens: list[Token], idx: int, options: OptionsType, env: EnvType) -> str:
    """A picture is not fetched to be shown: its alternative text stands in its place."""
    return html.escape(tokens[idx].content, quote=False)


@functools.cache
def _engine() -> MarkdownIt:
    """Built the first time a panel is rendered: the rules of the engine are compiled once."""
    from markdown_it import MarkdownIt

    engine = MarkdownIt("js-default", {"breaks": True})
    renderer = engine.renderer

    def open_link_beside_the_page(tokens: list[Token], idx: int, options: OptionsType, env: EnvType) -> str:
        """A link opens beside the page, never inside it (the page's reading view does the same)."""
        tokens[idx].attrSet("target", "_blank")
        tokens[idx].attrSet("rel", "noopener noreferrer")
        return renderer.renderToken(tokens, idx, options, env)

    renderer.rules["link_open"] = open_link_beside_the_page
    renderer.rules["image"] = _no_picture
    return engine


@functools.lru_cache(maxsize=512)
def _render(text: str) -> str:
    return _engine().render(text)


def render_text(text: str) -> str:
    """Markdown as HTML, without raw HTML in it."""
    return _render(text)


def render_markdown(data: Mapping[str, Any]) -> str:
    """A Markdown panel (``type: markdown``, its text under ``data.text``) as the page shows it."""
    return f'<div class="md">{render_text(str(data.get("text") or ""))}</div>'


__all__ = [
    "render_markdown",
    "render_text",
]
