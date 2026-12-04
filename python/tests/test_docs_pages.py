"""Reference pages: text from recipes is escaped, so VitePress (Markdown plus Vue templates) shows it as written."""

from __future__ import annotations

from opendata.docs import _cell


def test_cells_escape_html_and_vue():
    assert _cell("<volume>FR<first page> | x") == "&lt;volume&gt;FR&lt;first page&gt; \\| x"
    assert "{{" not in _cell("a {{ config['x'] }} b")
