"""DETERMINISTIC EVAL -- a memory question is answered in one loop call
(spec 039 G1).

Measured on 2026-12-04, a warm memory question made two loop calls: the first
only asked for waku_memory_memory_search (2.3 s), the second answered. Now,
when the retrieval gate says a message needs memory and Waku Memory is
connected, the harness searches it with the gate's query before the first
loop call. Later that day the hosted service showed that results put in the
system prompt were not enough: in 12 of 21 memory questions the model
searched again. So the search now joins the conversation as the model's own
call. The contract:

  1. on Anthropic's wire, with the search tool shown, the first loop call's
     messages end with the person's message, an assistant tool_use for the
     search tool with the search's arguments, and its tool_result; the
     system prompt holds no block, and the cached prefix is unchanged,
  2. a model that searches only when no search result is in front of it
     answers in one loop call,
  3. the call is never saved: history, the chat log and the loop's
     tool_calls do not carry it; the Used list, read_first and the receipt
     count the one search once,
  4. a provider off Anthropic's wire, or a turn whose model is not shown the
     search tool, gets today's system-prompt block and no call,
  5. a gate that says skip runs no search at all: Waku Memory counts every
     memory a search returns as read, so a search nobody needed would count
     reads nobody made,
  6. a failed or slow search never fails the turn,
  7. a search that found nothing is shown, puts nothing in a system prompt,
     and still goes in as a call, so the same search is not run again,
  8. a research turn keeps its own read-first searches and is not searched
     a third time.
"""

from __future__ import annotations

import copy
import json
import threading

from evals.helpers import ScriptedClient, make_waku, response, text_block, tool_block
from waku.memory import brain, fetch_first
from waku.tools import waku_memory
from waku.tools.registry import Tool

RETRIEVE = response([text_block('{"retrieve": true, "query": "Emily", "reason": "a person"}')])
SKIP = response([text_block('{"retrieve": false, "query": "", "reason": "small talk"}')])
ANSWER = response([text_block("Emily runs design at Waku.One.")])

EMILY = {"id": "mem-emily", "kind": "reference", "scope": "global",
         "created_at": "2026-11-20T09:00:00+00:00",
         "body": "Emily leads design at Waku.One and owns the phone app's look."}


class RecordingClient(ScriptedClient):
    """The scripted model, keeping each call's system prompt and a copy of
    its messages as they were when the call was made."""

    def __init__(self, script):
        super().__init__(script)
        self.systems: list = []
        self.sent: list[list] = []

    def _create(self, **kwargs):
        self.systems.append(kwargs.get("system", ""))
        self.sent.append(copy.deepcopy(kwargs.get("messages", [])))
        return super()._create(**kwargs)


def _has_search_result(messages) -> bool:
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(
                isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return True
    return False


class ResearchingModel(RecordingClient):
    """A model that asks for waku_memory_memory_search unless a search result
    is already in the conversation, then answers. The gate's call is the
    first call and is answered from the script."""

    def __init__(self):
        super().__init__([RETRIEVE])

    def _create(self, **kwargs):
        if self._script:
            return super()._create(**kwargs)
        self.systems.append(kwargs.get("system", ""))
        self.sent.append(copy.deepcopy(kwargs.get("messages", [])))
        if _has_search_result(kwargs.get("messages", [])):
            return ANSWER
        return response([tool_block(brain.TOOL, {"query": "Emily"}, call_id="tu_model")],
                        stop_reason="tool_use")


class FakeBridge:
    def __init__(self, config_path, search):
        self.config_path = config_path
        self.search = search
        self.calls: list[tuple[str, dict]] = []

    def connected(self, server):
        return server == "waku_memory"

    def call(self, server, tool, args):
        self.calls.append((tool, args))
        if tool == "memory.search":
            return self.search(args)
        return json.dumps({"memory": {"id": "new", "body": "x"}})

    def close(self):
        pass


def _found(args):
    return json.dumps({"entries": [EMILY], "scope_effective": "all", "degraded": []})


def _app(tmp_path, monkeypatch, client, search=_found, provider="anthropic", shown=True):
    """A Waku on `provider` with a fake Waku Memory. `shown` registers the
    search tool the way a connected bridge does, so the model is shown it."""
    import waku.app

    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({"servers": [
        {"name": "waku_memory", "url": waku_memory.URL, "auth_env": "WAKU_MEMORY_API_KEY"}]}),
        encoding="utf-8")
    bridge = FakeBridge(path, search)
    real_build = waku.app.build_registry

    def build_with_bridge(*args, **kwargs):
        registry = real_build(*args, **kwargs)
        registry.mcp_bridge = bridge
        if shown:
            registry.register(Tool(
                name=brain.TOOL, description="Search Waku Memory.",
                input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
                fn=lambda **kw: bridge.call("waku_memory", "memory.search", kw),
                mcp=("waku_memory", "memory.search")))
        return registry

    monkeypatch.setattr(waku.app, "build_registry", build_with_bridge)
    return make_waku(tmp_path / "home", client=client, consolidate_every=50,
                     provider=provider), bridge


def _turn(app, message):
    events = []
    result = app.respond(message, observer=lambda kind, ev: events.append((kind, ev)))
    return result, events


def _loop_index(client):
    """The index of the loop's first call. The gate's call and the side
    calls after the answer carry no system prompt or a short one of their
    own, so the loop's is the first that holds the model line."""
    return next(i for i, s in enumerate(client.systems)
                if isinstance(s, str) and "Your model:" in s)


def _loop_system(client):
    return client.systems[_loop_index(client)]


def _loop_messages(client):
    return client.sent[_loop_index(client)]


def _loop_calls(events):
    # the gate's call names its kind (spec 011 A2); the loop's calls do not
    return [ev for kind, ev in events if kind == "llm" and "kind" not in ev]


def _searches(bridge):
    return [args for tool, args in bridge.calls if tool == "memory.search"]


ARGS = {"query": "Emily", "scope": "all", "limit": fetch_first.LIMIT}


def test_the_first_call_carries_the_search_as_a_call_and_its_result(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, bridge = _app(tmp_path, monkeypatch, client)
    result, events = _turn(app, "Who is Emily?")

    assert result.reply == "Emily runs design at Waku.One."
    assert len(_loop_calls(events)) == 1, "no second call just to search"
    assert _searches(bridge) == [ARGS]

    *_, asked, called, answered = _loop_messages(client)
    assert asked == {"role": "user", "content": "Who is Emily?"}
    assert called["role"] == "assistant"
    assert called["content"] == [{"type": "tool_use", "id": fetch_first.CALL_ID,
                                  "name": brain.TOOL, "input": ARGS}]
    assert answered["role"] == "user"
    [block] = answered["content"]
    assert block["type"] == "tool_result" and block["tool_use_id"] == fetch_first.CALL_ID
    assert "Emily leads design at Waku.One" in block["content"]

    # nothing in the system prompt, and the cached prefix is as it was
    system = _loop_system(client)
    assert fetch_first.HEADING not in system
    assert system.startswith(app.session.stable_prefix)

    shown = [ev for kind, ev in events if kind == "tool"]
    assert [ev["tool"] for ev in shown] == [brain.TOOL]
    assert shown[0]["read_first"] is True
    assert [u["id"] for u in result.used] == ["mem-emily"]


def test_a_model_that_searches_when_it_has_no_result_answers_in_one_call(tmp_path, monkeypatch):
    client = ResearchingModel()
    app, bridge = _app(tmp_path, monkeypatch, client)
    result, events = _turn(app, "Who is Emily?")

    assert result.reply == "Emily runs design at Waku.One."
    assert len(_loop_calls(events)) == 1
    assert len(_searches(bridge)) == 1, "the model did not search again"
    assert result.tool_calls == []


def test_the_same_model_searches_again_when_the_result_is_only_in_the_system_prompt(
        tmp_path, monkeypatch):
    """The 2026-12-04 behaviour, kept for a provider off Anthropic's wire:
    the result in the system prompt, and a second loop call."""
    client = ResearchingModel()
    app, bridge = _app(tmp_path, monkeypatch, client, provider="openai")
    result, events = _turn(app, "Who is Emily?")

    assert result.reply == "Emily runs design at Waku.One."
    assert len(_loop_calls(events)) == 2
    assert len(_searches(bridge)) == 2


def test_the_call_is_never_saved_and_counted_once(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client)
    result, _ = _turn(app, "Who is Emily?")

    assert result.tool_calls == [], "the loop ran no call of its own"
    assert [c["call_id"] for c in result.read_first] == [fetch_first.CALL_ID]
    # history keeps the person's words and the reply, as plain text
    assert app.session.history[-2:] == [
        {"role": "user", "content": "Who is Emily?"},
        {"role": "assistant", "content": "Emily runs design at Waku.One."}]
    rows = app.conn.execute(
        "SELECT content FROM chat_log ORDER BY id DESC LIMIT 2").fetchall()
    assert all("tools used" not in r[0] and fetch_first.CALL_ID not in r[0] for r in rows)
    assert len(result.receipt["memory"]["searches"]) == 1
    assert result.receipt["memory"]["used"] == 1


def test_a_provider_off_anthropics_wire_reads_the_system_prompt_block(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client, provider="openai")
    result, _ = _turn(app, "Who is Emily?")

    assert result.reply == "Emily runs design at Waku.One."
    system = _loop_system(client)
    assert fetch_first.HEADING in system and "Emily leads design at Waku.One" in system
    assert fetch_first.HEADING not in app.session.stable_prefix
    assert not _has_search_result(_loop_messages(client))
    assert _loop_messages(client)[-1] == {"role": "user", "content": "Who is Emily?"}


def test_a_model_not_shown_the_search_tool_reads_the_system_prompt_block(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client, shown=False)
    _turn(app, "Who is Emily?")
    assert fetch_first.HEADING in _loop_system(client)
    assert not _has_search_result(_loop_messages(client))


def test_the_search_is_shown_as_started_before_it_is_shown_as_done(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client)
    _, events = _turn(app, "Who is Emily?")
    kinds = [(kind, ev.get("tool"), ev.get("call_id"))
             for kind, ev in events if kind in ("tool_start", "tool")]
    assert kinds == [("tool_start", brain.TOOL, fetch_first.CALL_ID),
                     ("tool", brain.TOOL, fetch_first.CALL_ID)]


def test_a_gate_that_says_skip_runs_no_search(tmp_path, monkeypatch):
    client = RecordingClient([SKIP, response([text_block("Four.")])])
    app, bridge = _app(tmp_path, monkeypatch, client)
    result, events = _turn(app, "what is 2 + 2?")

    assert result.reply == "Four."
    assert _searches(bridge) == [], "a search counts reads in Waku Memory"
    assert fetch_first.HEADING not in _loop_system(client)
    assert not _has_search_result(_loop_messages(client))
    assert not [ev for kind, ev in events if kind in ("tool", "tool_start")]
    assert result.used == []


def test_a_failed_search_never_fails_the_turn(tmp_path, monkeypatch):
    def broken(args):
        raise RuntimeError("Waku Memory is down")

    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client, search=broken)
    result, events = _turn(app, "Who is Emily?")

    assert result.reply == "Emily runs design at Waku.One."
    assert fetch_first.HEADING not in _loop_system(client)
    assert not _has_search_result(_loop_messages(client))
    # only the event that closes its tool_start (test_fetch_memory_cold_start.py)
    assert all(ev.get("skipped") for kind, ev in events if kind == "tool")


def test_a_slow_search_is_not_waited_for(monkeypatch):
    release = threading.Event()

    def slow(args):
        release.wait(5)
        return _found(args)

    monkeypatch.setattr(fetch_first, "WAIT_SECONDS", 0.05)
    try:
        found = fetch_first.fetch(slow, "Emily")
    finally:
        release.set()
    assert found.calls == [] and found.context == ""


def test_nothing_found_is_shown_and_still_goes_in_as_a_call(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client,
                  search=lambda args: json.dumps({"entries": []}))
    _, events = _turn(app, "Who is Emily?")
    assert fetch_first.HEADING not in _loop_system(client)
    assert _has_search_result(_loop_messages(client))
    assert [ev["tool"] for kind, ev in events if kind == "tool"] == [brain.TOOL]


def test_nothing_found_puts_nothing_in_the_system_prompt_off_anthropics_wire(
        tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client, provider="openai",
                  search=lambda args: json.dumps({"entries": []}))
    _turn(app, "Who is Emily?")
    assert fetch_first.HEADING not in _loop_system(client)
    assert not _has_search_result(_loop_messages(client))


def test_a_research_turn_is_not_searched_a_third_time(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, response([text_block("Two vendors.")]),
                              response([text_block('{"company_research": false}')])])
    app, bridge = _app(tmp_path, monkeypatch, client)
    _turn(app, "research the competitors of mem0")
    assert len(_searches(bridge)) == 2, "only the research read-first searches"
    assert fetch_first.HEADING not in _loop_system(client)
    assert not _has_search_result(_loop_messages(client))


def test_the_call_survives_the_prompt_cache_marks(tmp_path, monkeypatch):
    """On the hosted free tier the loop marks the message before the newest
    user message for the cache. With the search in the conversation that is
    the search's tool_use, and the copy sent is marked, not the turn's own."""
    from waku.loop.agent import cached_messages

    messages = [{"role": "user", "content": "Who is Emily?"},
                *fetch_first.as_messages({"args": ARGS, "output": _found(ARGS)}, brain.TOOL)]
    sent = cached_messages(messages)
    assert sent[1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in messages[1]["content"][0]
    assert sent[2] is messages[2]
