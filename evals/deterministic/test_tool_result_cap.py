"""DETERMINISTIC EVAL -- one tool result has a budget (spec 039).

On 2026-12-04 the question "What was the last thing I asked you to remember?"
made waku_memory_memory_recall answer with the person's whole memory index:
the loop call after it read 188,140 input tokens, and the turn cost about
$0.40 against $0.025 for the same question when the model searched instead.

Now a result longer than trim.RESULT_CHARS reaches the model cut to that
budget, with a note that says it was trimmed, how long it was, and how to ask
for less. The contract:

  1. the 188k-token recall reaches the model at no more than the budget plus
     the note, and the note names memory_search and memory_get,
  2. any other tool's long result is cut the same way, with a general note,
  3. a result inside the budget is sent exactly as it was,
  4. the trace and the turn keep the whole result (the `tool` event's
     output): only the model's copy is cut,
  5. the cut keeps the opening, where memory.recall puts the newest entries.
"""

from __future__ import annotations

import json

from evals.helpers import ScriptedClient, response, text_block, tool_block
from waku.loop import trim
from waku.loop.agent import run_loop
from waku.tools.registry import Tool, ToolRegistry

RECALL = "waku_memory_memory_recall"
# 188,140 tokens, as measured, at the 3 characters a token the budget assumes.
RECALL_CHARS = 188_140 * trim.CHARS_PER_TOKEN


def _big_recall() -> str:
    """memory.recall's answer shape, newest first, about RECALL_CHARS long."""
    entries, size, n = [], 0, 0
    while size < RECALL_CHARS:
        n += 1
        body = f"Memory number {n}: " + "a detail worth keeping. " * 20
        entries.append({"id": f"mem-{n:05d}", "created_at": "2026-12-04", "body": body})
        size += len(body) + 60
    return json.dumps({"entries": entries, "strategy": "ranked", "truncated": True})


def _registry(name: str, output: str) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(Tool(name=name, description=name,
                           input_schema={"type": "object", "properties": {}},
                           fn=lambda **_: output))
    return registry


def _turn(name: str, output: str):
    events: list = []
    messages = [{"role": "user", "content": "What was the last thing I asked you to remember?"}]
    script = [response([tool_block(name, {}, "tu_1")], "tool_use"),
              response([text_block("You asked me to remember the Northwind date.")])]
    run_loop(ScriptedClient(script), "m", "system", messages, _registry(name, output),
             observer=lambda kind, ev: events.append((kind, ev)))
    sent = next(block["content"] for m in messages if m["role"] == "user"
                and isinstance(m["content"], list) for block in m["content"]
                if block.get("type") == "tool_result")
    shown = next(ev for kind, ev in events if kind == "tool")
    return sent, shown


def test_the_188k_token_recall_reaches_the_model_within_the_budget():
    output = _big_recall()
    assert len(output) >= RECALL_CHARS
    sent, _ = _turn(RECALL, output)
    assert len(sent) <= trim.RESULT_CHARS + 600
    assert len(sent) // trim.CHARS_PER_TOKEN < 10_000, "about 8,000 tokens, not 188,000"


def test_the_note_says_it_was_trimmed_and_how_to_ask_for_less():
    sent, _ = _turn(RECALL, _big_recall())
    note = sent[trim.RESULT_CHARS:]
    assert "Trimmed" in note
    assert f"{len(_big_recall()):,}" in note
    assert "waku_memory_memory_search" in note
    assert "waku_memory_memory_get" in note


def test_the_opening_is_kept_where_recall_puts_the_newest():
    sent, _ = _turn(RECALL, _big_recall())
    assert sent.startswith('{"entries": [{"id": "mem-00001"')


def test_the_trace_keeps_the_whole_result():
    output = _big_recall()
    _, shown = _turn(RECALL, output)
    assert shown["output"] == output


def test_any_other_long_result_is_cut_with_a_general_note():
    output = "row\n" * 20_000
    sent, _ = _turn("notion_search", output)
    assert len(sent) <= trim.RESULT_CHARS + 600
    assert "narrower" in sent[trim.RESULT_CHARS - 10:]


def test_a_result_inside_the_budget_is_sent_as_it_was():
    output = "x" * trim.RESULT_CHARS
    sent, _ = _turn("list_events", output)
    assert sent == output


def test_the_cut_lands_on_a_line_end_when_one_is_near():
    text = ("line of text\n" * 5000)
    cut = trim.cap_result("list_events", text)
    assert cut.split("\n\n[Trimmed")[0].endswith("line of text")
