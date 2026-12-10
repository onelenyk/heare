"""The chat's Markdown renderer, checked without a browser."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[2] / "packages/heare/heare/api"
MARKDOWN = API / "ui/markdown.js"


def rendered(cases: list[str], tmp_path: Path) -> list[str]:
    """Run the real ES module under Node and return its HTML for each case."""
    runner = tmp_path / "render.mjs"
    runner.write_text(
        f"import {{ renderMarkdown }} from {json.dumps(MARKDOWN.as_uri())};\n"
        "let data = '';\n"
        "process.stdin.on('data', chunk => data += chunk);\n"
        "process.stdin.on('end', () => {\n"
        "  const cases = JSON.parse(data);\n"
        "  process.stdout.write(JSON.stringify(cases.map(renderMarkdown)));\n"
        "});\n",
        encoding="utf-8",
    )
    checked = subprocess.run(
        ["node", str(runner)],
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert checked.returncode == 0, checked.stderr
    return json.loads(checked.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_markdown_turns_the_session_shapes_into_html(tmp_path):
    cases = [
        "**Коротко:** `gather` — це «запусти все».\n\n1. **Помилки.** text\n2. **Результати.** text",
        "| A | B |\n| --- | --- |\n| x | y |",
        "```html\n<!doctype html>\n<html><body>x</body></html>\n```",
        "- [x] done\n- [ ] todo",
        "> quote\n\n---\n\n# Header",
    ]
    got = rendered(cases, tmp_path)
    assert got[0] == (
        '<p><strong>Коротко:</strong> <code>gather</code> — це «запусти все».</p>'
        '<ol class="md-list"><li><strong>Помилки.</strong> text</li>'
        '<li><strong>Результати.</strong> text</li></ol>'
    )
    assert got[1] == (
        '<table class="md-table"><thead><tr><th>A</th><th>B</th></tr></thead>'
        '<tbody><tr><td>x</td><td>y</td></tr></tbody></table>'
    )
    assert got[2].startswith('<div class="md-codebox"><div class="md-code-head">')
    assert '<pre class="md-code" data-lang="html"><code>' in got[2]
    assert "&lt;!doctype html&gt;" in got[2]
    assert got[3] == (
        '<ul class="md-list"><li><input type="checkbox" disabled checked> done</li>'
        '<li><input type="checkbox" disabled> todo</li></ul>'
    )
    assert got[4] == (
        '<blockquote class="md-quote"><p>quote</p></blockquote>'
        '<hr class="md-rule"><h1 class="md-h1">Header</h1>'
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_markdown_never_passes_raw_html_or_dangerous_urls(tmp_path):
    cases = [
        "<script>alert(1)</script>",
        "[bad](javascript:alert(1)) [good](https://example.com)",
        "![x](data:text/html,<script>alert(1)</script>)",
    ]
    body, links, image = rendered(cases, tmp_path)
    assert body == "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>"
    assert 'href="javascript:' not in links and 'href="https://example.com"' in links
    assert "<img" not in image and "data:text/html" in image
    assert "<script" not in image


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_huge_unmarked_reply_falls_back_to_escaped_text(tmp_path):
    got = rendered(["<b>" + "x" * 17_000], tmp_path)[0]
    assert got.startswith('<pre class="md-plain">')
    assert "&lt;b&gt;" in got and "<b>" not in got


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_loose_numbered_list_stays_one_list(tmp_path):
    got = rendered(["1. one\n\n2. two\n\n3. three"], tmp_path)[0]
    assert got == (
        '<ol class="md-list"><li>one</li><li>two</li><li>three</li></ol>'
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_code_cards_highlight_and_offer_copy(tmp_path):
    got = rendered(["```python\ndef add(a, b):\n    return a + b  # sum\n```"], tmp_path)[0]
    assert '<button type="button" class="md-copy" data-copy>Copy</button>' in got
    assert '<span class="tok-k">def</span>' in got
    assert '<span class="tok-f">add</span>' in got
    assert '<span class="tok-c"># sum</span>' in got


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_highlighting_escapes_html_inside_code(tmp_path):
    got = rendered(["```html\n<script>alert(1)</script>\n```"], tmp_path)[0]
    assert "<script>" not in got
    assert '<span class="tok-t">&lt;script&gt;</span>' in got


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_large_code_keeps_every_token(tmp_path):
    code = "\n".join(f"let x{i} = {i};" for i in range(1500))
    got = rendered([f"```javascript\n{code}\n```"], tmp_path)[0]
    assert "let x1499" in got or "x1499" in got
    assert "\ue000" not in got
