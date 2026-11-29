"""DETERMINISTIC EVAL — small dashboard changes from recording the LLM video.

Each one answers something that got in the way on camera:

- a table of numbers showed only its top-left corner, so a table of 151,936
  rows looked like a table of sixteen. A corner now comes with the last rows
  and columns of the whole table and the real index of each;
- a sign-in reminder under a reply had no way to say "not now";
- a model that searched nineteen times drew nineteen identical chips;
- the closed chat was a text button; it is the bird's head, as on waku.one.
"""

from __future__ import annotations

from pathlib import Path

from waku.ops import weights

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "waku" / "ops" / "static"
RENDER = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
COMPARE = (STATIC / "js" / "compare.js").read_text(encoding="utf-8")
MODEL = (STATIC / "js" / "model.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "style.css").read_text(encoding="utf-8")
WEIGHTS = (ROOT / "waku" / "ops" / "weights.py").read_text(encoding="utf-8")


def test_a_corner_with_a_tail_names_the_rows_and_columns_it_holds():
    body = WEIGHTS[WEIGHTS.index("def corner("):WEIGHTS.index("class ", WEIGHTS.index("def corner("))
                   if "class " in WEIGHTS[WEIGHTS.index("def corner("):] else len(WEIGHTS)]
    assert "tail: int = 0" in body, "old callers ask for no tail and get the corner alone"
    assert "tail = max(0, min(int(tail), 8))" in body, "a tail is small and never negative"
    assert "range(total_rows - tail, total_rows) if i >= rows" in body, "a short table is not shown twice"
    assert "range(total_cols - tail, total_cols) if i >= cols" in body
    assert '_int(q, "tail", 0)' in WEIGHTS


def test_the_ids_of_a_corner_and_its_tail_never_overlap():
    def ids(n, total, tail):
        return list(range(n)) + [i for i in range(total - tail, total) if i >= n]
    assert ids(9, 151936, 2) == [*range(9), 151934, 151935]
    assert ids(9, 10, 2) == list(range(10)), "nine rows and a tail of two in a table of ten"
    assert ids(4, 4, 2) == [0, 1, 2, 3]
    assert ids(1, 1, 2) == [0], "a one-row table (a vector) has no tail rows"
    assert weights.MAX_CORNER >= 9


def test_the_page_asks_for_a_tail_and_draws_the_gap():
    assert 'rows: 9, cols: 9, tail: 2' in MODEL
    assert 'class="mw-gap"' in MODEL and "d.row_ids ||" in MODEL and "d.col_ids ||" in MODEL
    assert ".mw-grid td.mw-gap" in CSS


def test_not_now_quiets_a_sign_in_reminder_for_a_day():
    assert 'uiButton("Not now"' in RENDER
    quiet = RENDER[RENDER.index("function signInQuiet(){"):RENDER.index("// While a turn runs")]
    assert "24 * 3600 * 1000" in quiet
    assert "snoozeSignIn(name)" in quiet, "the server-side snooze is still the one that counts"
    assert quiet.count("try {") == 2, "a browser without storage still hides the line on screen"
    assert 'if (m && signInQuiet().includes(m[1])) return "";' in RENDER


def test_repeated_tools_are_one_chip_with_a_count():
    assert "toolRuns.set(t.tool, (toolRuns.get(t.tool) || 0) + 1)" in COMPARE
    assert '" ×" + n' in COMPARE


def test_recent_races_scroll_inside_their_card():
    assert '<div class="cmp-recent">' in COMPARE
    assert ".cmp-recent{max-height:260px;overflow-y:auto}" in CSS


def test_the_closed_chat_button_is_named_for_a_screen_reader():
    button = HTML[HTML.index('<button id="dock-reopen"'):]
    button = button[:button.index("</button>")]
    assert 'aria-label="Open chat"' in button and 'aria-hidden="true"' in button
    assert "mask:url(/static/waku-mark.svg)" in CSS
    assert (STATIC / "waku-mark.svg").is_file()
