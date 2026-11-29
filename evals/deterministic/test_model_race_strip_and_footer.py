"""DETERMINISTIC EVAL — the Model race strip, the sidebar's footer, the Run tab's load.

Model race: a race of seventeen models was seventeen cards wrapping down the
page, with the scoreboard far below. The cards are now one strip that scrolls
sideways, with one chip per model above it; pressing a chip, or a model's
mark on the chart, picks that card out. The page redraws every few seconds,
so which card is picked and how far the strip is scrolled are kept in the
script, not in the page.

Sidebar footer: links to the phone apps, then GitHub with its star count.

Run tab: a model that is not in memory is read into memory before its first
token. Ollama reports no progress for that, so the memory bar fills on an
estimate and never claims to be full until a token has arrived.
"""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "waku" / "ops" / "static"
COMPARE = (STATIC / "js" / "compare.js").read_text(encoding="utf-8")
MODEL = (STATIC / "js" / "model.js").read_text(encoding="utf-8")
GRAPH = (STATIC / "js" / "graph.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")


def test_the_race_is_one_strip_and_the_graph_page_still_wraps():
    assert "cmp-grid cmp-strip" in COMPARE
    assert "cmp-strip" not in GRAPH, "the graph page's grid is not a strip"
    assert ".cmp-grid.cmp-strip{display:flex;flex-wrap:nowrap" in CSS


def test_selection_and_scroll_survive_a_redraw():
    assert "let compareSelected = null;" in COMPARE and "let compareStripX = 0;" in COMPARE
    assert "queueMicrotask(restoreCompareStrip)" in COMPARE, "the strip is put back after every redraw"


def test_a_chip_says_which_model_and_where_it_is_in_the_race():
    assert 'role="group" aria-label="Models in this race"' in COMPARE
    assert 'aria-pressed="${on ? "true" : "false"}"' in COMPARE
    for state in ("waiting", "error", "running", "done"):
        assert f'"{state}"' in COMPARE, f"the chip's label says {state} in words, not only by a dot's colour"


def test_a_mark_on_the_chart_picks_its_model():
    assert "onclick=\"selectCompareModel('${esc(p.a.spec)}')\"" in COMPARE
    assert ".scatter .sc-dot.sel" in CSS


def test_the_footer_links_to_both_phone_apps_and_github():
    footer = HTML[HTML.index('<div class="r-bottom">'):HTML.index('id="theme-toggle"')]
    links = re.findall(r'<a [^>]*href="([^"]+)"[^>]*aria-label="([^"]+)"', footer)
    assert [href for href, _ in links] == [
        "https://apps.apple.com/app/waku-agent/id6822512635",
        "https://play.google.com/store/apps/details?id=one.waku.app",
        "https://github.com/ShenSeanChen/waku-agent",
    ]
    assert all(label for _, label in links), "an icon-only link has a name"
    assert footer.count('target="_blank"') == 3 and footer.count("noopener") == 3
    assert 'id="gh-stars" hidden' in footer, "no number is shown until one has been read"


def test_the_load_bar_never_reaches_the_end_by_itself():
    now = MODEL[MODEL.index("function mwLoadShowNow(){"):MODEL.index("function mwLoadShowEnd(")]
    assert "0.9 * t" in now and "0.9 + 0.09 * (1 - Math.exp(-(t - 1)))" in now, \
        "at most 99% on the estimate alone"
    assert "if (mwLoadShow) mwLoadShowEnd(true);" in MODEL, "the first token is what ends it"
    assert "if (mwLoadShow) mwLoadShowEnd(false);" in MODEL, "a failed or stopped run ends it too"
    start = MODEL[MODEL.index("function mwLoadShowStart(){"):MODEL.index("function mwLoadShowNow(){")]
    assert "if (inMem || !mwModel || !mwModel.totals) return;" in start, "a model already in memory shows no loading"


def test_the_captions_sit_beside_the_answer():
    assert '<div class="mw-two">' in MODEL
    assert "@container (max-width:760px){ .mw-two{grid-template-columns:1fr} }" in CSS
