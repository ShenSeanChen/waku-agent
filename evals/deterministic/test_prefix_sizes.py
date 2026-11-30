"""DETERMINISTIC EVAL — every turn says how large each part of its call is.

Spec 039 F1. A hosted question cost $0.35 when the prompt cache was cold,
because every call carried 136,785 tokens before the person's words, and
nothing recorded which part was large. One record a turn names each part:
the tools grouped by where they come from, the unchanging start of the system
prompt, the rest of it, and the history.
"""

from __future__ import annotations

import json

from waku.loop import prefix
from waku.tools.registry import Tool, ToolRegistry


def _tool(name: str, description: str, mcp: tuple[str, str] | None = None) -> Tool:
    return Tool(name=name, description=description,
                input_schema={"type": "object", "properties": {}}, fn=lambda: "", mcp=mcp)


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(_tool("search_web", "search"))
    registry.register(_tool("treg_run", "x" * 4000, mcp=("treg", "run")))
    registry.register(_tool("treg_search", "y" * 2000, mcp=("treg", "search")))
    registry.register(_tool("waku_memory_recall", "z" * 500, mcp=("waku_memory", "memory.recall")))
    return registry


def test_tools_are_counted_by_where_they_come_from_largest_first():
    record = prefix.sizes(_registry(), "SOUL", "SOUL\nnow", [])
    by = record["tools_by_source"]
    assert list(by) == ["treg", "waku_memory", prefix.BUILT_IN]
    assert by["treg"]["count"] == 2 and by[prefix.BUILT_IN]["count"] == 1
    assert by["treg"]["chars"] > 6000


def test_a_tool_is_counted_as_the_json_the_model_is_sent():
    registry = ToolRegistry()
    tool = _tool("t", "说明")
    registry.register(tool)
    record = prefix.sizes(registry, "", "", [])
    assert record["chars"]["tools"] == len(json.dumps(tool.to_api(), ensure_ascii=False))


def test_the_system_prompt_is_split_at_the_cache_breakpoint():
    record = prefix.sizes(ToolRegistry(), "SOUL and rules", "SOUL and rules\nRight now it is noon.", [])
    assert record["chars"]["prefix"] == len("SOUL and rules")
    assert record["chars"]["turn"] == len("\nRight now it is noon.")


def test_a_prompt_that_does_not_start_with_the_prefix_has_no_cached_text():
    record = prefix.sizes(ToolRegistry(), "SOUL", "something else", [])
    assert record["chars"]["prefix"] == 0 and record["chars"]["turn"] == len("something else")


def test_history_counts_text_and_tool_blocks():
    messages = [{"role": "user", "content": "hello"},
                {"role": "assistant", "content": [{"type": "text", "text": "hi"}]}]
    record = prefix.sizes(ToolRegistry(), "", "", messages)
    assert record["chars"]["history"] == 5 + len(json.dumps([{"type": "text", "text": "hi"}]))


def test_the_cached_part_is_tools_plus_prefix_and_the_token_count_is_an_estimate():
    record = prefix.sizes(_registry(), "SOUL", "SOUL\nnow", [{"role": "user", "content": "q"}])
    assert record["cached_chars"] == record["chars"]["tools"] + record["chars"]["prefix"]
    assert record["total_chars"] == sum(record["chars"].values())
    assert record["approx_cached_tokens"] == round(record["cached_chars"] / 4)
    assert "estimate" in prefix.line(record), "a log line never passes chars/4 off as a count"


def test_the_log_line_names_every_source():
    text = prefix.line(prefix.sizes(_registry(), "SOUL", "SOUL\nnow", []))
    for name in ("treg 2 tools", "waku_memory 1 tools", "built-in 1 tools"):
        assert name in text


def test_a_turn_records_its_sizes_once_and_counting_cannot_fail_the_turn():
    from pathlib import Path

    app = (Path(__file__).resolve().parents[2] / "waku" / "app.py").read_text(encoding="utf-8")
    assert app.count("prefix.sizes(") == 1
    block = app[app.index("# Spec 039 F1"):app.index("# Spec 009 A: research starts")]
    assert 'self.tracer.event("prefix", record)' in block
    assert "except Exception" in block, "a measurement is never a reason to fail a turn"
