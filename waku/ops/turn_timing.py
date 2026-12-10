"""Where a turn's time went (spec 039).

A person waits for the first word, and on the hosted agent that wait was 6.9 s
warm and up to 20 s cold on 2026-12-04. Finding out why took a script outside
the agent. This module lets the agent's own trace say it: the Tracer feeds it
every event of a turn, and at the end of the turn it writes one `timing` line:

    {"type": "timing", "turn_id": "t_...",
     "cold": true, "process_age_ms": 5210,      first turn since the process started
     "first_word_ms": 2950, "total_ms": 4780,
     "gate_ms": 810,
     "calls": [{"gen_ai.operation.name": "chat", "kind": "loop", "iteration": 1,
                "gen_ai.request.model": "...", "start_ms": 1440,
                "time_to_first_token_ms": 1510, "duration_ms": 2490}, ...],
     "tools": [{"gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "waku_memory_memory_search",
                "end_ms": 1430, "duration_ms": 610}, ...],
     "consolidation_ms": 1100, "after_answer_ms": 1830}

Every time is in milliseconds since the turn started. How each one is known:

- A model call's `duration_ms` comes on its own `llm` event (the loop and
  `metered()` time the call). Its start is its end less its duration.
- Time to first token is the first streamed `text` event after that start.
  Only a streamed call has one; a call that only asked for tools has none.
- A tool's `duration_ms` comes on its `tool` event, as before.
- `first_word_ms` is the turn's first streamed `text` event.
- `cold` is true on the first turn since this process started. On the hosted
  agent the process starts with its container, so `cold` marks the turn that
  waited for a container start. The start itself happens before the process
  exists, so the gateway, not this trace, knows how long it took.
- `after_answer_ms` is the time from the end of the last loop call to the end
  of the turn: the report check, consolidation and the receipt, which the
  person waits for before `done` but not before the answer.

The field names follow the OTel GenAI names this trace already uses
(`gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.tool.name`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

# When this module was first imported: close enough to when the process
# started, since tracing loads with the agent.
PROCESS_STARTED = time.monotonic()
_turns_lock = threading.Lock()
_turns_started = 0

# The model calls that stream an answer, and so can have a first token.
ANSWERING = ("loop", "final", "quick")


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def _first_turn() -> bool:
    global _turns_started
    with _turns_lock:
        _turns_started += 1
        return _turns_started == 1


class TurnClock:
    """One turn's timings, fed by the Tracer. `now` is injectable so an eval
    can drive the clock."""

    def __init__(self, now: Callable[[], float] = time.perf_counter) -> None:
        self._now = now
        self._started: float | None = None

    @property
    def running(self) -> bool:
        return self._started is not None

    def start(self) -> None:
        self._started = self._now()
        self.cold = _first_turn()
        self.process_age_ms = _ms(time.monotonic() - PROCESS_STARTED)
        self.first_word_ms: int | None = None
        self.gate_ms: int | None = None
        self.calls: list[dict] = []
        self.tools: list[dict] = []
        self.consolidation_ms = 0
        self._last_answer_end: int | None = None
        # The first text since the last model call or tool ended: it belongs
        # to the next model call to end.
        self._text_since: int | None = None

    def elapsed_ms(self) -> int | None:
        """Milliseconds since the turn started, or None between turns."""
        return None if self._started is None else _ms(self._now() - self._started)

    def see(self, kind: str, event: dict) -> None:
        at = self.elapsed_ms()
        if at is None:
            return
        if kind == "text":
            if self.first_word_ms is None:
                self.first_word_ms = at
            if self._text_since is None:
                self._text_since = at
        elif kind == "llm":
            self._call(event, at)
            self._text_since = None
        elif kind == "tool":
            duration = event.get("duration_ms")
            self.tools.append({"gen_ai.operation.name": "execute_tool",
                               "gen_ai.tool.name": event.get("tool") or "",
                               "end_ms": at,
                               "duration_ms": duration if isinstance(duration, int) else None})
            self._text_since = None

    def _call(self, event: dict, at: int) -> None:
        call_kind = event.get("kind") or "loop"
        duration = event.get("duration_ms")
        duration = duration if isinstance(duration, int) else None
        start = at - duration if duration is not None else None
        first = None
        if (call_kind in ANSWERING and start is not None and self._text_since is not None
                and self._text_since >= start):
            first = self._text_since - start
        self.calls.append({"gen_ai.operation.name": "chat", "kind": call_kind,
                           "iteration": event.get("iteration"),
                           "gen_ai.request.model": event.get("model") or "",
                           "start_ms": start, "time_to_first_token_ms": first,
                           "duration_ms": duration})
        if call_kind == "gate" and duration is not None:
            self.gate_ms = (self.gate_ms or 0) + duration
        if call_kind == "consolidation" and duration is not None:
            self.consolidation_ms += duration
        if call_kind in ("loop", "final"):
            self._last_answer_end = at

    def finish(self) -> dict:
        """The turn's `timing` record, and the clock stopped."""
        total = self.elapsed_ms() or 0
        record = {"cold": self.cold, "process_age_ms": self.process_age_ms,
                  "first_word_ms": self.first_word_ms, "total_ms": total,
                  "gate_ms": self.gate_ms, "calls": self.calls, "tools": self.tools,
                  "consolidation_ms": self.consolidation_ms,
                  "after_answer_ms": (total - self._last_answer_end
                                      if self._last_answer_end is not None else None)}
        self._started = None
        return record
