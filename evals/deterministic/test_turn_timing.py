"""DETERMINISTIC EVAL -- the trace says where a turn's time went (spec 039).

On 2026-12-04 finding out why the first word took 6.9 s (warm) or up to 20 s
(cold) took a script outside the agent. Now the agent's own trace ends each
turn with one `timing` line (waku/ops/turn_timing.py), and the Observability
page draws it. The contract:

  1. every model call's `llm` line carries its `duration_ms`: the loop's own
     calls and the small calls metered() reports (the gate, consolidation),
  2. the `timing` line has the first word, the gate, each call's start,
     first token and length, each tool, consolidation and the time after the
     answer, in milliseconds since the turn started,
  3. `cold` is true on the first turn since the process started, only,
  4. each line written inside a turn carries `t_ms`,
  5. the field names are the OTel GenAI names the trace already uses,
  6. observability.build_turn hands the page the timing, and a model call's
     own duration is its span on the waterfall.
"""

from __future__ import annotations

import json

from evals.helpers import ScriptedClient, make_waku, response, text_block, tool_block
from waku.ops import observability, turn_timing
from waku.ops.tracing import Tracer
from waku.ops.turn_timing import TurnClock


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def _lines(tracer: Tracer) -> list[dict]:
    return [json.loads(line) for line in tracer.path.read_text(encoding="utf-8").splitlines()]


def _tracer(tmp_path, clock):
    from waku.config import Settings

    tracer = Tracer(Settings(home=tmp_path))
    (tmp_path / "traces").mkdir(exist_ok=True)
    tracer.clock = TurnClock(now=clock)
    return tracer


def test_the_timing_line_says_where_the_time_went(tmp_path, monkeypatch):
    """The 2026-12-04 warm memory question, replayed on a fake clock: gate
    0.8 s, loop call 1 asks for a search (2.3 s), the search (0.6 s), loop
    call 2 answers, first token 1.0 s in, 2.5 s long, then consolidation."""
    monkeypatch.setattr(turn_timing, "_turns_started", 5)   # not the first turn
    clock = Clock()
    tracer = _tracer(tmp_path, clock)
    ev = tracer.event
    with tracer.turn("What did I decide about pricing last week?"):
        clock.t += 0.8
        ev("llm", {"kind": "gate", "model": "small", "usage": {}, "duration_ms": 800})
        clock.t += 2.3
        ev("llm", {"iteration": 1, "usage": {}, "duration_ms": 2300})
        ev("tool_start", {"tool": "waku_memory_memory_search", "call_id": "tu_1"})
        clock.t += 0.6
        ev("tool", {"tool": "waku_memory_memory_search", "args": {}, "output": "{}",
                    "call_id": "tu_1", "duration_ms": 600})
        clock.t += 1.0
        ev("text", {"delta": "You"})
        clock.t += 1.5
        ev("llm", {"iteration": 2, "usage": {}, "duration_ms": 2500})
        clock.t += 1.1
        ev("llm", {"kind": "consolidation", "model": "small", "usage": {}, "duration_ms": 1100})
    tracer.end_turn("You decided...", 2)

    timing = next(line for line in _lines(tracer) if line["type"] == "timing")
    assert timing["cold"] is False
    assert timing["first_word_ms"] == 4700
    assert timing["total_ms"] == 7300
    assert timing["gate_ms"] == 800
    loops = [c for c in timing["calls"] if c["kind"] == "loop"]
    assert [(c["iteration"], c["start_ms"], c["time_to_first_token_ms"], c["duration_ms"])
            for c in loops] == [(1, 800, None, 2300), (2, 3700, 1000, 2500)]
    assert timing["tools"] == [{"gen_ai.operation.name": "execute_tool",
                                "gen_ai.tool.name": "waku_memory_memory_search",
                                "end_ms": 3700, "duration_ms": 600}]
    assert timing["consolidation_ms"] == 1100
    assert timing["after_answer_ms"] == 1100
    assert all(c["gen_ai.operation.name"] == "chat" for c in timing["calls"])


def test_only_the_first_turn_since_start_is_cold(tmp_path, monkeypatch):
    monkeypatch.setattr(turn_timing, "_turns_started", 0)
    tracer = _tracer(tmp_path, Clock())
    for message in ("first", "second"):
        with tracer.turn(message):
            pass
        tracer.end_turn("ok", 1)
    colds = [line["cold"] for line in _lines(tracer) if line["type"] == "timing"]
    assert colds == [True, False]


def test_each_line_inside_a_turn_has_its_moment(tmp_path):
    clock = Clock()
    tracer = _tracer(tmp_path, clock)
    with tracer.turn("hi"):
        clock.t += 0.25
        tracer.event("gate", {"decision": "skip", "reason": "small talk"})
    tracer.end_turn("hello", 1)
    lines = {line["type"]: line for line in _lines(tracer)}
    assert lines["turn_start"]["t_ms"] == 0
    assert lines["gate"]["t_ms"] == 250
    tracer.event("hook", {"event": "Stop", "turn_id": "t_old"})
    assert "t_ms" not in _lines(tracer)[-1] or _lines(tracer)[-1]["t_ms"] is None


def test_a_real_turn_times_its_calls(tmp_path):
    client = ScriptedClient([
        response([text_block('{"retrieve": false, "query": "", "reason": "x"}')]),
        response([tool_block("list_events", {}, "tu_1")], "tool_use"),
        response([text_block("Nothing on today.")])])
    app = make_waku(tmp_path / "home", client=client, consolidate_every=50)
    app.memory.episodes.add("Alex planned a demo.", happened_at="2026-01-01")
    app.respond("what is on today?")
    lines = _lines(app.tracer)
    llms = [line for line in lines if line["type"] == "llm"]
    assert llms and all(isinstance(line.get("duration_ms"), int) for line in llms)
    timing = next(line for line in lines if line["type"] == "timing")
    assert isinstance(timing["gate_ms"], int)
    assert [c["iteration"] for c in timing["calls"] if c["kind"] == "loop"] == [1, 2]
    assert [t["gen_ai.tool.name"] for t in timing["tools"]] == ["list_events"]


def test_the_page_gets_the_timing_and_a_call_spans_its_own_duration(tmp_path):
    clock = Clock()
    tracer = _tracer(tmp_path, clock)
    with tracer.turn("hi"):
        clock.t += 3.0
        tracer.event("llm", {"iteration": 1, "usage": {}, "duration_ms": 1234})
    tracer.end_turn("hello", 1)
    turn = observability.group_turns(_lines(tracer))[0]
    built = observability.build_turn(turn)
    assert built["timing"]["total_ms"] == 3000
    assert built["timing"]["loops"] == [{"iteration": 1, "first_token_ms": None,
                                         "duration_ms": 1234}]
    step = next(s for s in built["steps"] if s["kind"] == "llm")
    assert step["span_ms"] == 1234


def test_an_older_turn_has_no_timing():
    turn = {"turn_id": "t_1", "ts": "2026-12-01T00:00:00+00:00", "events": [],
            "end_ts": "2026-12-01T00:00:01+00:00"}
    assert observability.build_turn(turn)["timing"] is None
