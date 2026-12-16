"""A bare address in a chat reply is a link (2026-12-15).

The model listed LinkedIn profiles as `linkedin.com/in/someone`, with no
markdown, and the dashboard drew them as text nobody could click. util.js now
links a bare https://, www. or domain-with-path address, and leaves emails and
markdown links as they were. Checked in node; skipped where node is absent.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

UTIL = Path(__file__).resolve().parents[2] / "waku" / "ops" / "static" / "js" / "util.js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node not installed")


def _inline(text: str) -> str:
    src = UTIL.read_text(encoding="utf-8")
    body = src[src.index("const BARE_URL"):src.index("function renderMarkdown")]
    program = (f"{body}\nprocess.stdout.write(mdInline({json.dumps(text)}));")
    out = subprocess.run([NODE, "-e", program], capture_output=True, text=True,  # noqa: S603
                         timeout=30, check=True)
    return out.stdout


@needs_node
def test_a_bare_linkedin_path_becomes_a_link():
    html = _inline("Diana Zhang: linkedin.com/in/drdianazhang")
    assert '<a href="https://linkedin.com/in/drdianazhang"' in html


@needs_node
def test_trailing_punctuation_stays_outside_the_link():
    html = _inline("see https://b.io/p_q_r.")
    assert 'href="https://b.io/p_q_r"' in html and html.endswith("</a>.")


@needs_node
def test_an_email_is_not_linked():
    assert "<a" not in _inline("write to someone@waku.one")


@needs_node
def test_underscores_in_an_address_are_not_emphasis():
    html = _inline("[docs](https://a.com/x_y_z) and https://c.com/a_b_c")
    assert "<em>" not in html and html.count("<a ") == 2


@needs_node
def test_plain_text_is_left_alone():
    assert _inline("plain **bold** text, file.txt") == "plain <strong>bold</strong> text, file.txt"
