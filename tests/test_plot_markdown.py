"""Markdown panels on the server: the page's own engine (markdown-it), so that one text reads alike in the
live page, in the offline archive and in the reading view, and that nothing in a panel runs code, opens inside
the page or fetches a picture."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from grove.plot import markdown
from grove.plot.markdown import render_markdown, render_text
from grove.plot.tokens import STATIC_DIR

VENDOR_MARKDOWN_IT = STATIC_DIR / "vendor" / "markdown-it-15.1.1.umd.min.js"
# ``node``, when it is installed
NODE = shutil.which("node")

NOTE = (
    "## 候选对比\n\n"
    "| 结构 | 参数量 | 结论 |\n"
    "|---|---:|---|\n"
    "| Fused-MBConv | 1.1M | **采用** |\n\n"
    "### 下一步\n\n"
    "1. 在 `blocks.py` 里设为默认。\n"
    "2. 消融：\n"
    "   - 去掉 SE 分支\n"
    "   - 核从 3 改成 5\n"
    "     - 并对比 dilated 版本\n\n"
    "> 算子融合后首层延迟下降 18%。\n\n"
    "```python\n"
    "def fused(x):\n"
    "    return x + residual\n"
    "```\n"
)


class TestWhatTheEngineKnows:
    def test_tables_nested_lists_and_heading_levels_are_kept(self) -> None:
        out = render_text(NOTE)
        assert "<h2>候选对比</h2>" in out and "<h3>下一步</h3>" in out
        assert "<table>" in out and "<th" in out and "<td" in out
        assert out.count("<ul>") == 2 and out.count("<ol>") == 1
        assert "<pre><code class=\"language-python\">def fused(x):" in out

    def test_a_line_break_inside_a_paragraph_is_a_break_as_on_the_page(self) -> None:
        assert render_text("第一行\n第二行") == "<p>第一行<br>\n第二行</p>\n"

    def test_a_blockquote_and_a_rule_are_kept(self) -> None:
        out = render_text("> 引用\n\n---\n\n之后")
        assert "<blockquote>" in out and "<hr>" in out and out.endswith("<p>之后</p>\n")


class TestWhatAPanelMayNotDo:
    def test_raw_html_is_shown_as_text(self) -> None:
        out = render_text("<script>alert(1)</script> 与 <img src=x onerror=alert(1)>")
        assert "<script>" not in out and "<img" not in out
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
        assert "&lt;img src=x onerror=alert(1)&gt;" in out

    @pytest.mark.parametrize(
        "href",
        ["javascript:alert(1)", "JaVaScRiPt:alert(1)", "vbscript:msgbox", "data:text/html;base64,PHNjcmlwdD4=", "file:///etc/passwd"],
    )
    def test_a_link_that_would_run_code_or_read_a_file_is_not_a_link(self, href: str) -> None:
        out = render_text(f"[点我]({href})")
        assert "<a " not in out
        assert "点我" in out

    def test_a_link_opens_beside_the_page(self) -> None:
        out = render_text("[外链](https://example.com/a?b=1&c=2)")
        assert '<a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener noreferrer">外链</a>' in out

    def test_a_picture_is_not_fetched_its_words_stand_in_its_place(self) -> None:
        out = render_text("![结构图](https://example.com/a.png \"标题\")")
        assert "<img" not in out and "example.com" not in out
        assert "结构图" in out

    def test_an_autolink_that_would_run_code_is_not_a_link_either(self) -> None:
        assert "<a " not in render_text("<javascript:alert(1)>")


class TestThePanel:
    def test_a_panel_is_wrapped_the_way_the_page_styles_it(self) -> None:
        assert render_markdown({"text": "一句"}) == '<div class="md"><p>一句</p>\n</div>'

    def test_no_text_is_an_empty_panel(self) -> None:
        assert render_markdown({}) == '<div class="md"></div>'
        assert render_markdown({"text": None}) == '<div class="md"></div>'
        assert render_markdown({"text": "  \n "}) == '<div class="md"></div>'

    def test_the_same_text_is_rendered_once(self) -> None:
        text = f"缓存 {id(object())}"
        before = markdown._render.cache_info().hits
        render_markdown({"text": text})
        render_markdown({"text": text})
        assert markdown._render.cache_info().hits == before + 1

    def test_the_engine_is_built_once(self) -> None:
        assert markdown._engine() is markdown._engine()


needs_the_page_engine = pytest.mark.skipif(
    NODE is None or not VENDOR_MARKDOWN_IT.is_file(), reason="node or the page's markdown-it is missing"
)


@needs_the_page_engine
def test_the_page_s_engine_gives_the_same_html(tmp_path: Path) -> None:
    """What the page's vendored markdown-it makes of a text, the server makes too (links included)."""
    texts = [
        NOTE,
        "# 标题\n\n- **加粗** 与 `inline_code`\n- [安全链接](https://example.com)\n\n```\nraw <tag> block\n```",
        "<script>alert(1)</script> 与 <b>粗</b>\n\n[危险链接](javascript:alert(1))",
        "第一行\n第二行\n\n1. 一\n2. 二\n",
        "文字 *斜体* ~~删除~~ 与 https://example.com 不自动成链",
    ]
    script = (
        "const fs = require('fs'); const path = require('path');"
        "const md = require(path.resolve(process.argv[1]))("
        "{ html: false, linkify: false, breaks: true, typographer: false });"
        "md.renderer.rules.link_open = (tokens, idx, options, env, self) => {"
        " tokens[idx].attrSet('target', '_blank'); tokens[idx].attrSet('rel', 'noopener noreferrer');"
        " return self.renderToken(tokens, idx, options, env); };"
        "const texts = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));"
        "process.stdout.write(JSON.stringify(texts.map((t) => md.render(t))));"
    )
    texts_file = tmp_path / "texts.json"
    texts_file.write_text(json.dumps(texts, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run(
        [str(NODE), "-e", script, str(VENDOR_MARKDOWN_IT), str(texts_file)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert [render_text(text) for text in texts] == json.loads(done.stdout)
