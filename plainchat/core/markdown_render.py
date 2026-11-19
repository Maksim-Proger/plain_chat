"""Превращает Markdown из ответа модели в HTML для показа в окне.

Ответ модели — недоверенные данные. Сырой HTML показываем текстом (кроме <br>, частого в таблицах),
а картинки — ссылками: иначе ответ мог бы заставить программу обратиться к чужому адресу или файлу.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from markdown_it import MarkdownIt

_BR = re.compile(r"&lt;br\s*/?&gt;", re.IGNORECASE)


@dataclass
class RenderedMarkdown:
    html: str
    code_blocks: list[str] = field(default_factory=list)


def _raw_html(self, tokens, index, options, env) -> str:
    return _BR.sub("<br>", html.escape(tokens[index].content))


def _image(self, tokens, index, options, env) -> str:
    token = tokens[index]
    source = html.escape(str(token.attrGet("src") or ""))
    label = html.escape(token.content or str(token.attrGet("src") or ""))
    return f'<a href="{source}">{label}</a>'


def _code_block(self, tokens, index, options, env) -> str:
    code = tokens[index].content.removesuffix("\n")
    env["code_blocks"].append(code)
    number = len(env["code_blocks"]) - 1
    # Таблица нужна ради отступов и рамки: у обычных блоков в Qt их нет.
    return (
        f'<p class="code-head" align="right"><a href="copy:{number}">Копировать</a></p>'
        '<table width="100%" border="1" cellspacing="0" cellpadding="9"><tr><td class="code-cell">'
        f"<pre>{html.escape(code)}</pre></td></tr></table>"
    )


def _table_open(self, tokens, index, options, env) -> str:
    return '<table border="1" cellspacing="0" cellpadding="6">'


_markdown = MarkdownIt("gfm-like", {"html": True})
_markdown.add_render_rule("html_block", _raw_html)
_markdown.add_render_rule("html_inline", _raw_html)
_markdown.add_render_rule("image", _image)
_markdown.add_render_rule("fence", _code_block)
_markdown.add_render_rule("code_block", _code_block)
_markdown.add_render_rule("table_open", _table_open)


def render_markdown(text: str) -> RenderedMarkdown:
    env: dict = {"code_blocks": []}
    return RenderedMarkdown(_markdown.render(text, env), env["code_blocks"])
