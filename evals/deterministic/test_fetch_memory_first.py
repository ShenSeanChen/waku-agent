"""DETERMINISTIC EVAL -- a memory question is answered in one loop call
(spec 039 G1).

Measured on 2026-12-04, a warm memory question made two loop calls: the first
only asked for waku_memory_memory_search (2.3 s), the second answered. Now,
when the retrieval gate says a message needs memory and Waku Memory is
connected, the harness searches it with the gate's query before the first
loop call, and the results are in that call's system prompt, after the cache
breakpoint. The contract:

  1. a gate that says retrieve puts the results in the first call's system
     prompt, after the stable prefix the loop caches, and the turn needs one
     loop call; the search is shown (tool_start, then tool) and the memories
     are the turn's Used list,
  2. a gate that says skip runs no search at all: Waku Memory counts every
     memory a search returns as read, so a search nobody needed would count
     reads nobody made,
  3. a failed or slow search never fails the turn,
  4. a search that found nothing is shown and puts nothing in the prompt,
  5. a research turn keeps its own read-first searches and is not searched
     a third time.
"""

from __future__ import annotations

import json
import threading

from evals.helpers import ScriptedClient, make_waku, response, text_block
from waku.memory import brain, fetch_first
from waku.tools import waku_memory

RETRIEVE = response([text_block('{"retrieve": true, "query": "Emily", "reason": "a person"}')])
SKIP = response([text_block('{"retrieve": false, "query": "", "reason": "small talk"}')])
ANSWER = response([text_block("Emily runs design at Waku.One.")])

EMILY = {"id": "mem-emily", "kind": "reference", "scope": "global",
         "created_at": "2026-11-20T09:00:00+00:00",
         "body": "Emily leads design at Waku.One and owns the phone app's look."}


class RecordingClient(ScriptedClient):
    """The scripted model, keeping each call's system prompt."""

    def __init__(self, script):
        super().__init__(script)
        self.systems: list = []

    def _create(self, **kwargs):
        self.systems.append(kwargs.get("system", ""))
        return super()._create(**kwargs)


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


def _app(tmp_path, monkeypatch, client, search=_found):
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
        return registry

    monkeypatch.setattr(waku.app, "build_registry", build_with_bridge)
    return make_waku(tmp_path / "home", client=client, consolidate_every=50), bridge


def _turn(app, message):
    events = []
    result = app.respond(message, observer=lambda kind, ev: events.append((kind, ev)))
    return result, events


def _loop_system(client):
    """The system prompt of the loop's first call. The gate's call and the
    side calls after the answer carry no system prompt or a short one of
    their own, so the loop's is the first that holds the model line."""
    return next(s for s in client.systems if isinstance(s, str) and "Your model:" in s)


def _loop_calls(events):
    # the gate's call names its kind (spec 011 A2); the loop's calls do not
    return [ev for kind, ev in events if kind == "llm" and "kind" not in ev]


def _searches(bridge):
    return [args for tool, args in bridge.calls if tool == "memory.search"]


def test_a_memory_question_is_answered_in_one_loop_call(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, bridge = _app(tmp_path, monkeypatch, client)
    result, events = _turn(app, "Who is Emily?")

    assert result.reply == "Emily runs design at Waku.One."
    assert len(_loop_calls(events)) == 1, "no second call just to search"
    assert _searches(bridge) == [{"query": "Emily", "scope": "all", "limit": fetch_first.LIMIT}]

    system = _loop_system(client)
    assert "Emily leads design at Waku.One" in system
    assert fetch_first.HEADING in system
    # after the cache breakpoint: the cached prefix does not hold it
    prefix = app.session.stable_prefix
    assert system.startswith(prefix)
    assert fetch_first.HEADING not in prefix

    shown = [ev for kind, ev in events if kind == "tool"]
    assert [ev["tool"] for ev in shown] == [brain.TOOL]
    assert shown[0]["read_first"] is True
    assert [u["id"] for u in result.used] == ["mem-emily"]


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
    assert not [ev for kind, ev in events if kind == "tool"]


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


def test_nothing_found_is_shown_and_puts_nothing_in_the_prompt(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client,
                  search=lambda args: json.dumps({"entries": []}))
    _, events = _turn(app, "Who is Emily?")
    assert fetch_first.HEADING not in _loop_system(client)
    assert [ev["tool"] for kind, ev in events if kind == "tool"] == [brain.TOOL]


def test_a_research_turn_is_not_searched_a_third_time(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, response([text_block("Two vendors.")]),
                              response([text_block('{"company_research": false}')])])
    app, bridge = _app(tmp_path, monkeypatch, client)
    _turn(app, "research the competitors of mem0")
    assert len(_searches(bridge)) == 2, "only the research read-first searches"
    assert fetch_first.HEADING not in _loop_system(client)
