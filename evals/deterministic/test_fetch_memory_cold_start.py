"""DETERMINISTIC EVAL -- the memory search before the turn on a fresh
container (spec 039 G1).

On 2026-12-04 a fresh hosted container's first turn never had its search in
time: the stream showed the search's `tool_start` (call_id "fetch-first")
and no `tool` event, and the turn took two loop calls. The first search
after Waku Memory sat idle took 3.1 to 4.6 s, past the 3.0 s the turn
waited; searches right after took 0.4 to 0.8 s. The contract:

  1. a search that runs out of time or fails still closes its tool_start
     with a `tool` event of the same call_id, marked skipped, whose output
     starts with "Error"; the receipt does not count it as a search, and
     the turn's read_first and Used list stay empty,
  2. the turn waits long enough for the slowest cold search measured,
  3. the warm-up search goes down memory.search's own path with a `since`
     no memory can match, so it reads none; it never raises,
  4. a hosted container's warm-up builds the shared agent under the lock a
     chat takes, then searches after releasing it, and never raises.
"""

from __future__ import annotations

import json
import threading

from evals.deterministic.test_fetch_memory_first import (
    ANSWER,
    RETRIEVE,
    RecordingClient,
    _app,
    _found,
    _turn,
)
from waku.memory import brain, fetch_first
from waku.ops import browser_agent

# The slowest first search after Waku Memory sat idle, measured 2026-12-04.
SLOWEST_COLD_SEARCH = 4.6


def _closing(events):
    return [ev for kind, ev in events if kind == "tool"]


def test_a_search_that_runs_out_of_time_still_closes_its_start(tmp_path, monkeypatch):
    release = threading.Event()

    def slow(args):
        release.wait(5)
        return _found(args)

    monkeypatch.setattr(fetch_first, "WAIT_SECONDS", 0.05)
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client, search=slow)
    try:
        result, events = _turn(app, "Who is Emily?")
    finally:
        release.set()

    assert result.reply == "Emily runs design at Waku.One."
    started = [ev for kind, ev in events if kind == "tool_start"]
    [closing] = _closing(events)
    assert started[0]["call_id"] == closing["call_id"] == fetch_first.CALL_ID
    assert closing["tool"] == brain.TOOL
    assert closing["skipped"] is True
    assert closing["output"].startswith("Error")
    assert result.read_first == [] and result.used == []
    assert result.receipt["memory"]["searches"] == [], "a skipped search is not a search"


def test_a_failed_search_still_closes_its_start(tmp_path, monkeypatch):
    def broken(args):
        raise RuntimeError("Waku Memory is down")

    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client, search=broken)
    _, events = _turn(app, "Who is Emily?")
    [closing] = _closing(events)
    assert closing["call_id"] == fetch_first.CALL_ID and closing["skipped"] is True


def test_a_search_that_finishes_is_not_marked_skipped(tmp_path, monkeypatch):
    client = RecordingClient([RETRIEVE, ANSWER])
    app, _ = _app(tmp_path, monkeypatch, client)
    result, events = _turn(app, "Who is Emily?")
    [closing] = _closing(events)
    assert "skipped" not in closing
    assert len(result.receipt["memory"]["searches"]) == 1


def test_the_turn_waits_for_a_cold_search():
    assert fetch_first.WAIT_SECONDS > SLOWEST_COLD_SEARCH
    # and not much longer: a search that never answers holds the first word
    assert fetch_first.WAIT_SECONDS <= SLOWEST_COLD_SEARCH + 1


def test_the_warm_up_search_can_read_no_memory():
    seen = []

    def search(args):
        seen.append(args)
        return json.dumps({"entries": []})

    assert fetch_first.warm(search) is not None
    [args] = seen
    assert args["since"].startswith("2999-"), "no memory is newer, so none is read"
    assert args["limit"] == 1 and args["query"]


def test_the_warm_up_never_raises():
    def broken(args):
        raise RuntimeError("Waku Memory is down")

    assert fetch_first.warm(broken) is None
    assert fetch_first.warm(None) is None


def test_the_agent_warms_through_its_own_bridge(tmp_path, monkeypatch):
    app, bridge = _app(tmp_path, monkeypatch, RecordingClient([]))
    assert app.warm_memory() is not None
    assert bridge.calls == [("memory.search", fetch_first.WARM_ARGS)]


class _Agent:
    def __init__(self):
        self.lock_held = None

    def warm_memory(self):
        self.lock_held = browser_agent.agent_lock.locked()
        return 0.4


def test_a_container_warm_up_builds_the_agent_then_searches_outside_the_lock(monkeypatch):
    agent = _Agent()
    built = []

    def get_agent():
        built.append(browser_agent.agent_lock.locked())
        return agent

    monkeypatch.setattr(browser_agent, "get_agent", get_agent)
    browser_agent.warm_up()
    assert built == [True], "built under the lock a chat takes"
    assert agent.lock_held is False, "a chat is not held behind the search"


def test_a_container_warm_up_never_raises(monkeypatch):
    def no_key():
        raise SystemExit("no API key found")

    monkeypatch.setattr(browser_agent, "get_agent", no_key)
    browser_agent.warm_up()
    assert not browser_agent.agent_lock.locked()
