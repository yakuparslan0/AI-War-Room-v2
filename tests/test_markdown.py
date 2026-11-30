from app.drivers.markdown import html_to_markdown as md


def test_claude_style_code_block_with_language():
    html = '<p>Şöyle:</p><pre class="x"><code class="language-python">def f(x):\n    return x &lt; 3\n</code></pre><p>Bitti</p>'
    out = md(html)
    assert "```python\ndef f(x):\n    return x < 3\n```" in out
    assert out.startswith("Şöyle:") and out.endswith("Bitti")


def test_gemini_style_language_from_decoration_and_button_dropped():
    html = ('<code-block><div class="code-block-decoration"><span>Python</span>'
            '<button>Copy code</button></div><pre><code class="code-container">print("a")\nprint("b")</code></pre></code-block>')
    out = md(html)
    assert out == '```python\nprint("a")\nprint("b")\n```'
    assert "Copy" not in out


def test_no_language_gives_plain_fence():
    assert md("<pre><code>x = 1</code></pre>") == "```\nx = 1\n```"


def test_decoration_language_does_not_leak_to_next_block():
    html = ('<div class="code-block-decoration"><span>bash</span></div><pre><code>ls</code></pre>'
            '<pre><code>plain</code></pre>')
    out = md(html)
    assert "```bash\nls\n```" in out and "```\nplain\n```" in out


def test_inline_formatting_lists_headings():
    html = ('<h2>Başlık</h2><p>Bu <strong>önemli</strong> ve <em>net</em>, <code>x=1</code> kullan.</p>'
            '<ul><li>bir</li><li>iki</li></ul><ol><li>a</li><li>b</li></ol><p><a href="http://e.com">link</a></p>')
    out = md(html)
    assert "## Başlık" in out
    assert "**önemli**" in out and "*net*" in out and "`x=1`" in out
    assert "- bir\n- iki" in out and "1. a\n2. b" in out
    assert "[link](http://e.com)" in out


def test_scripts_buttons_removed_and_blank_lines_collapsed():
    out = md("<p>a</p><button>Copy</button><script>evil()</script><p></p><p></p><p>b</p>")
    assert out == "a\n\nb"


def test_code_whitespace_preserved_inside_pre_only():
    out = md("<p>a    b</p><pre><code>  indented\n\n\n  more</code></pre>")
    assert "a b" in out and "  indented\n\n\n  more" in out


def test_screen_reader_only_elements_skipped():
    html = '<h3 class="sr-only select-none">Claude said:</h3><p>Gerçek yanıt</p><span class="screen-reader-user-query-label">Siz dediniz</span>'
    assert md(html) == "Gerçek yanıt"


def test_malformed_html_tolerated():
    assert "metin" in md("<p>metin <strong>kalın</p>")
