"""DETERMINISTIC EVAL -- the hosted agent's prompt is cacheable (spec 039 B3).

Every model call of a turn sent the same tools and system prompt again at
full price (F4). The current time was the second line of the system prompt,
so every byte after it changed once a minute (F6), and no prefix could be
cached. Now:

  1. The system prompt puts what does not change first (SOUL.md, the model
     line, the harness rules) and the time, the retrieved memory and the
     matched skills after it. `Session.stable_prefix` is that first part.
  2. On the hosted free tier (`waku-platform`), every call carries four
     `cache_control` breakpoints, Anthropic's most: the last tool, the end of
     the stable part of the system prompt, the end of the system prompt, and
     the message before the newest user message. Before 2026-11-30 only the
     second was sent, so the conversation was re-sent at full input price on
     every call of a turn; one long turn's call cost 13,097 credits.
  3. Every other provider gets the system prompt as one string, as before.
  4. Each `llm` event reports the call's cache read and cache write tokens.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from evals.helpers import ScriptedClient, make_waku, response, text_block, tool_block
from waku.loop.agent import LIMIT_NOTE, cached_messages, run_loop
from waku.runtime.session import Session
from waku.tools.registry import Tool, ToolRegistry

BREAKPOINT = {"type": "ephemeral"}


class Recording(ScriptedClient):
    def __init__(self, script):
        super().__init__(script)
        self.calls: list[dict] = []

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return super()._create(**kwargs)


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(Tool(name="search", description="search",
                           input_schema={"type": "object", "properties": {}},
                           fn=lambda **_: "found"))
    return registry


# --- 1. the order of the system prompt ------------------------------------------------


class _Memory:
    def gated_retrieve(self, message, notify=None):
        return "- Emily is Sean's designer."

    def matching_skills(self, message):
        return "Skill: weekly brief."


def test_the_time_and_the_memory_come_after_the_stable_prefix(tmp_path):
    app = make_waku(tmp_path / "home", client=ScriptedClient([]))
    session = Session(app.settings, memory=_Memory())
    system = session.build_system("Who is Emily?")
    prefix = session.stable_prefix
    assert prefix and system.startswith(prefix)
    assert "You are Waku" in prefix
    assert "Your model:" in prefix
    for volatile in ("Right now it is", "Emily is Sean's designer.", "Skill: weekly brief."):
        assert volatile not in prefix, volatile
        assert volatile in system[len(prefix):], volatile


def test_the_stable_prefix_is_the_same_for_two_different_questions(tmp_path):
    app = make_waku(tmp_path / "home", client=ScriptedClient([]))
    session = Session(app.settings, memory=_Memory())
    session.build_system("Who is Emily?")
    first = session.stable_prefix
    session.build_system("What is on my calendar tomorrow?")
    assert session.stable_prefix == first


# --- 2 and 3. the breakpoint ------------------------------------------------------------


def test_with_a_cache_prefix_the_system_prompt_is_two_blocks_each_with_a_breakpoint():
    client = Recording([response([tool_block("search", {}, "tu_1")], "tool_use"),
                        response([text_block("done")])])
    run_loop(client, "m", "Soul.\nRules.\nRight now it is 09:14.",
             [{"role": "user", "content": "x"}], _registry(), cache_prefix="Soul.\nRules.")
    assert len(client.calls) == 2
    for call in client.calls:
        assert call["system"] == [
            {"type": "text", "text": "Soul.\nRules.", "cache_control": BREAKPOINT},
            {"type": "text", "text": "\nRight now it is 09:14.", "cache_control": BREAKPOINT}]
    assert client.calls[0]["tools"] == client.calls[1]["tools"]


def test_without_a_cache_prefix_the_system_prompt_stays_one_string():
    client = Recording([response([text_block("done")])])
    run_loop(client, "m", "Soul.", [{"role": "user", "content": "x"}], _registry())
    assert client.calls[0]["system"] == "Soul."


def test_a_prefix_the_prompt_does_not_start_with_is_not_cached():
    client = Recording([response([text_block("done")])])
    run_loop(client, "m", "Soul.", [{"role": "user", "content": "x"}], _registry(),
             cache_prefix="Another soul.")
    assert client.calls[0]["system"] == "Soul."


def test_the_tools_off_answer_after_the_limit_keeps_the_breakpoint():
    client = Recording([response([tool_block("search", {}, "tu_1")], "tool_use"),
                        response([text_block("from what I have")])])
    result = run_loop(client, "m", "Soul.\nnow", [{"role": "user", "content": "x"}],
                      _registry(), max_iterations=1, cache_prefix="Soul.")
    assert result.reply == "from what I have"
    final = client.calls[-1]["system"]
    assert final[0] == {"type": "text", "text": "Soul.", "cache_control": BREAKPOINT}
    assert final[-1] == {"type": "text", "text": f"\n\n{LIMIT_NOTE}"}
    assert _breakpoints(client.calls[-1]) == 4


def _turn_calls(tmp_path, provider: str) -> list[dict]:
    client = Recording([
        response([text_block('{"retrieve": false, "query": "", "reason": "t"}')]),
        response([tool_block("save_note", {"subject": "Emily", "content": "designer"}, "tu_1")],
                 "tool_use"),
        response([text_block("Saved.")]),
    ])
    app = make_waku(tmp_path / "home", client=client, provider=provider)
    app.respond("remember Emily is a designer")
    return [c for c in client.calls if c.get("tools")]


def test_a_hosted_turn_caches_the_same_prefix_on_every_loop_call(tmp_path):
    calls = _turn_calls(tmp_path, "waku-platform")
    assert len(calls) == 2
    first = [c["system"][0] for c in calls]
    assert first[0] == first[1]
    assert first[0]["cache_control"] == BREAKPOINT
    assert "Right now it is" not in first[0]["text"]
    assert "Right now it is" in calls[0]["system"][1]["text"]


def test_a_laptop_turn_sends_one_string_as_before(tmp_path):
    calls = _turn_calls(tmp_path, "anthropic")
    assert all(isinstance(c["system"], str) for c in calls)


# --- 4. the llm event reports cache tokens ------------------------------------------------


def test_each_llm_event_reports_cache_read_and_cache_write_tokens():
    reply = response([text_block("done")])
    reply.usage = SimpleNamespace(input_tokens=500, output_tokens=40,
                                  cache_read_input_tokens=12000,
                                  cache_creation_input_tokens=300)
    events: list = []
    run_loop(ScriptedClient([reply]), "m", "Soul.", [{"role": "user", "content": "x"}],
             _registry(), observer=lambda kind, ev: events.append((kind, ev)))
    usage = next(ev["usage"] for kind, ev in events if kind == "llm")
    assert usage == {"in": 500, "out": 40, "cache_read": 12000, "cache_write": 300}


def test_a_provider_that_reports_no_cache_fields_reports_zero():
    events: list = []
    run_loop(ScriptedClient([response([text_block("done")])]), "m", "Soul.",
             [{"role": "user", "content": "x"}], _registry(),
             observer=lambda kind, ev: events.append((kind, ev)))
    usage = next(ev["usage"] for kind, ev in events if kind == "llm")
    assert usage == {"in": 0, "out": 0, "cache_read": 0, "cache_write": 0}


# --- 5. the tools and the conversation are cached too (2026-11-30) ------------------------


def _breakpoints(call: dict) -> int:
    return json.dumps(call, default=vars).count('"cache_control"')


def _where(call: dict) -> dict:
    """Which parts of one call carry a breakpoint."""
    marked = [i for i, m in enumerate(call["messages"])
              if not isinstance(m["content"], str)
              and any("cache_control" in b for b in m["content"] if isinstance(b, dict))]
    return {"last_tool": "cache_control" in call["tools"][-1],
            "other_tools": any("cache_control" in t for t in call["tools"][:-1]),
            "system": [("cache_control" in b) for b in call["system"]],
            "messages": marked}


def _registry_of_two() -> ToolRegistry:
    registry = _registry()
    registry.register(Tool(name="fetch", description="fetch",
                           input_schema={"type": "object", "properties": {}},
                           fn=lambda **_: "page"))
    return registry


def test_each_cached_call_carries_four_breakpoints_in_the_four_places():
    """History of one earlier exchange, then two loop calls. The first call
    marks the earlier reply (index 1); the second marks the assistant's
    tool_use (index 3), the message before the tool results it has not read."""
    history = [{"role": "user", "content": "earlier question"},
               {"role": "assistant", "content": "earlier answer"},
               {"role": "user", "content": "find it"}]
    client = Recording([response([tool_block("search", {}, "tu_1")], "tool_use"),
                        response([text_block("done")])])
    run_loop(client, "m", "Soul.\nnow", history, _registry_of_two(), cache_prefix="Soul.")
    for call in client.calls:
        assert _breakpoints(call) == 4
    first, second = (_where(c) for c in client.calls)
    assert first == {"last_tool": True, "other_tools": False, "system": [True, True],
                     "messages": [1]}
    assert second["messages"] == [3]
    assert second["last_tool"] and second["system"] == [True, True]
    assert client.calls[1]["messages"][3]["content"][-1] == {
        "type": "tool_use", "id": "tu_1", "name": "search", "input": {},
        "cache_control": BREAKPOINT}


def test_the_breakpoints_are_on_copies_and_the_turns_own_messages_stay_clean():
    history = [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"},
               {"role": "user", "content": "again"}]
    registry = _registry()
    client = Recording([response([text_block("done")])])
    run_loop(client, "m", "Soul.\nnow", history, registry, cache_prefix="Soul.")
    assert "cache_control" not in json.dumps(history, default=vars)
    assert "cache_control" not in json.dumps(registry.schemas())


def test_a_breakpoint_skips_thinking_and_empty_text():
    """Anthropic refuses cache_control on a thinking block and on empty text,
    so the breakpoint goes on the last block that may carry one."""
    messages = [{"role": "user", "content": "q"},
                {"role": "assistant", "content": [
                    {"type": "text", "text": "answer"},
                    {"type": "thinking", "thinking": "hm", "signature": "s"},
                    {"type": "text", "text": ""}]},
                {"role": "user", "content": "again"}]
    marked = cached_messages(messages)[1]["content"]
    assert [("cache_control" in b) for b in marked] == [True, False, False]


def test_with_only_the_newest_message_nothing_in_the_conversation_is_marked():
    messages = [{"role": "user", "content": "first message"}]
    assert cached_messages(messages) is messages


def test_a_laptop_turn_carries_no_breakpoint_anywhere(tmp_path):
    calls = _turn_calls(tmp_path, "anthropic")
    assert all(_breakpoints(c) == 0 for c in calls)


def test_a_hosted_turn_never_carries_more_than_four_breakpoints(tmp_path):
    calls = _turn_calls(tmp_path, "waku-platform")
    assert calls and all(_breakpoints(c) <= 4 for c in calls)
    assert all(_where(c)["last_tool"] for c in calls)
