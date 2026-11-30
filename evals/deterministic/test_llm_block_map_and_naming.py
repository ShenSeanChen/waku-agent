"""DETERMINISTIC EVAL — the LLM page's map of a block, the vocabulary as text, the name.

The LLM page opens on Run, because watching one token being chosen is the
way in; the file's tables are the second tab. A block is drawn with the name
the Transformer paper gives each part beside the file's own name.

The vocabulary is shown as text a person can read. A "gpt2" vocabulary stores
a token's bytes in GPT-2's display alphabet, where a space is U+0120, so a
search for " Paris" has to be put into that alphabet before it is looked up.

In the chat, a message that came in from Slack shows the person's words: the
harness's own bracketed notes and Slack's raw mention codes are not theirs.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from waku.ops import weights

STATIC = Path(__file__).resolve().parents[2] / "waku" / "ops" / "static"
MODEL = (STATIC / "js" / "model.js").read_text(encoding="utf-8")
RENDER = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
HTML = (STATIC / "index.html").read_text(encoding="utf-8")


def _model(tokens: list[str], tokenizer: str | None):
    fake = SimpleNamespace(name="m:1", tokens=tokens, _ids=None,
                           meta={"tokenizer.ggml.model": tokenizer} if tokenizer else {})
    return lambda text: weights.Model.token_find(fake, text)


def test_a_gpt2_vocabulary_is_searched_in_its_own_alphabet():
    find = _model(["Paris", "ĠParis", "Ċ"], "gpt2")
    assert find(" Paris")["id"] == 1, "a leading space is stored as U+0120"
    assert find("Paris")["id"] == 0
    assert find("\n")["id"] == 2, "a new line is stored as U+010A"
    assert find("nowhere")["id"] is None


def test_another_tokenizer_is_searched_as_written():
    find = _model(["▁Paris", "Paris"], "llama")
    assert find("Paris")["id"] == 1
    assert find(" Paris")["id"] is None, "no guess is made about an alphabet the file does not name"


def test_the_display_alphabet_is_one_character_for_every_byte():
    chars = weights._GPT2_CHAR
    assert len(chars) == 256 and len(set(chars.values())) == 256
    assert chars[ord("A")] == "A" and chars[ord(" ")] == "Ġ" and chars[ord("\n")] == "Ċ"


def test_the_page_opens_on_run():
    assert 'const MW_TABS = [["run", "Run"], ["file", "Open weights"]];' in MODEL


def test_a_block_is_drawn_with_the_papers_names():
    for name in ("Embedding", "Multi-head attention", "Feed forward", "Softmax"):
        assert name in MODEL, name
    assert "function mwPaper(name)" in MODEL and "function mwFlow(" in MODEL
    assert "if (!(mwBlockShown < n)) mwBlockShown = 0;" in MODEL, \
        "a model with fewer blocks than the last one shown falls back to its first"


def test_the_product_is_named_waku_agent():
    assert "<title>Waku Agent</title>" in HTML
    assert 'class="r-name">WAKU AGENT</span>' in HTML


def test_a_slack_message_shows_the_persons_words():
    bubble = RENDER[RENDER.index("function userBubble(m){"):]
    bubble = bubble[:bubble.index("\n}\n") + 3]
    assert r"replace(/<@[UW][A-Z0-9]+>\s*/g, \"\")".replace('\\"', '"') in bubble, "a raw mention code is not the person's"
    assert '"Slack"' in bubble and '"Telegram"' in bubble
    assert "esc(said || raw)" in bubble, "the words are escaped, and an emptied message falls back to the whole"
    assert "? userBubble(m)" in RENDER
