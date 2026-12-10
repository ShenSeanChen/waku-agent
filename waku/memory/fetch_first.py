"""Fetch memory before the first model call (spec 039 G1).

A question such as "Who is Emily?" used to take two loop calls. The first only
asked for waku_memory_memory_search (2.3 s on 2026-12-04), the search ran
(0.6 s), and the second call wrote the answer. The first word waited for all
of it.

Now, when the retrieval gate says the message needs memory, the harness runs
that search itself, with the gate's query, before the model's first call:

    retrieval gate (~0.8 s) ── memory.search (~0.6 s) ── one loop call

WHERE THE RESULT GOES. The search goes into the conversation as if the model
had made it: after the person's message, an assistant turn that calls the
memory search tool with the search's own arguments, then that call's result
(as_messages below). The model reads it as a search it already made.

Until 2026-12-04 the result went into the system prompt as a block of text
that said "search again only for something they do not cover". Measured on
the hosted service that day, 12 of 21 memory questions called
waku_memory_memory_search again anyway, and so still took two loop calls.

Only a provider on Anthropic's wire is sent the call. The openai adapter
(waku/loop/models.py) reads an assistant turn's blocks as SDK objects, and
Gemini refuses a function call in the current turn that carries no thought
signature, so every other provider still gets the system-prompt block that
context() writes. So does a turn whose model is not shown the search tool.
Neither way changes the cached prefix. The model keeps its memory tools, for
a second search the first did not cover.

WHY THE SEARCH WAITS FOR THE GATE. Starting it beside the gate would save
about 0.6 s, but a search is not free to throw away: Waku Memory counts every
memory a search returns as read (`read_count`), and uses that count to decide
which memories matter. A search started for "what is 2 + 2?" and then dropped
would count reads nobody made. So the search runs only once the gate has said
the message needs memory.

A search that fails, or takes longer than WAIT_SECONDS, is skipped: the model
can still search for itself, as it did before. Its `tool_start` still gets a
closing `tool` event, marked `skipped`, so a client never shows a search
that hangs.

THE FIRST SEARCH AFTER WAKU MEMORY HAS BEEN IDLE IS SLOW. On 2026-12-04 a
fresh hosted container's first turn never had its search in time. The bridge
is not the cause: it connects (handshake and tools/list) when the agent is
built, before any turn. The search itself is slow when Waku Memory has not
been asked anything for a while. Measured that day from a local agent: the
first search after a few idle minutes took 3.1, 3.3 and 4.6 s, and searches
right after it took 0.4 to 0.8 s, even from a newly connected bridge. The
cause is on the server's side, not this client's. Two things here make up
for it:

  - warm() runs one search that cannot return a memory (its `since` is in
    the year 2999, so nothing is read and no read is counted). A hosted
    container runs it as soon as it starts, and POST /v1/warm is what starts
    a container, so the server's search path is ready by the time the
    question comes,
  - WAIT_SECONDS is 5.0, not 3.0. The cold searches above took 3.1 to
    4.6 s. Giving up on one costs more than waiting for it: the model then
    spends a loop call asking for the search (2.3 s) and runs it again
    (0.6 s), about 2.9 s, while waiting at most 2 s longer saves that call.
    A search that never answers holds the first word 2 s longer than it did.

Like brain.py, this module never sees the transport: app.py passes
search_via()'s callable, so a fake stands in for it in the evals.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass

from waku.loop.trim import cap_result
from waku.memory import brain

# How many memories one search asks for. Each is cut to brain.TEXT_CHARS, so
# the block stays under about 4,000 characters.
LIMIT = 6
# How long the turn waits for the search. A warm search took 0.4 to 0.8 s on
# 2026-12-04 and a cold one 3.1 to 4.6 s; the docstring says why waiting up
# to 5 s costs less than giving up (it was 3.0 s until then).
WAIT_SECONDS = 5.0
# The warm-up search: a real memory.search, so it goes down the same path on
# the server, that can return no memory, since none was saved after 2999.
WARM_ARGS = {"query": "warm-up", "scope": "all", "since": "2999-01-01T00:00:00Z", "limit": 1}

HEADING = "What Waku Memory holds for this message"
# The call id on the search's `tool_start` and `tool` events, and on the
# tool_use the conversation carries. The model never made this call, so it
# has no id from the model. Anthropic takes an id of [a-zA-Z0-9_-] only.
CALL_ID = "fetch-first"

Search = Callable[[dict], str]

log = logging.getLogger(__name__)


@dataclass
class Fetched(brain.ReadFirst):
    # The `tool` event that closes the search's `tool_start` when the search
    # did not finish in time or failed, or None. It is shown and traced like
    # any tool event, and is never a call the turn made: `calls` stays empty.
    skipped: dict | None = None


def fetch(search: Search | None, query: str) -> Fetched:
    """One memory.search for `query`, as the same ReadFirst a research turn
    uses: the call to show, the Used list and the prompt block. Empty when
    Waku Memory is not connected or the search failed or timed out; then
    `skipped` is the event that says so. A search that found nothing is
    still shown and still goes into the conversation as a call (so the
    model does not run the same search again), and puts no block in a
    system prompt."""
    out = Fetched()
    if search is None:
        return out
    args = {"query": query, "scope": "all", "limit": LIMIT}
    started = time.perf_counter()
    if not query.strip():
        out.skipped = _skipped(args, started, "there was nothing to search for.")
        return out
    try:
        text = _within(WAIT_SECONDS, lambda: search(args))
    except FutureTimeout:
        log.warning("Waku Memory search before the turn took over %ss; the model "
                    "can search for itself", WAIT_SECONDS)
        out.skipped = _skipped(args, started, f"Waku Memory did not answer within "
                                              f"{WAIT_SECONDS:g}s.")
        return out
    except Exception as exc:  # noqa: BLE001 - a help, never a reason to fail a turn
        log.warning("Waku Memory search before the turn failed (%s); the turn goes "
                    "on without it", exc)
        out.skipped = _skipped(args, started, "the search failed.")
        return out
    out.calls = [{"tool": brain.TOOL, "args": args, "output": text, "read_first": True,
                  "call_id": CALL_ID,
                  "duration_ms": int((time.perf_counter() - started) * 1000)}]
    out.used = [brain.used_entry(entry) for entry in brain.entries(text)]
    out.context = context(out.used) if out.used else ""
    return out


def _skipped(args: dict, started: float, why: str) -> dict:
    """The closing `tool` event of a search that did not finish. Its output
    starts with "Error", which is how the dashboard and waku.one mark a
    failed call."""
    return {"tool": brain.TOOL, "args": args, "call_id": CALL_ID, "read_first": True,
            "skipped": True,
            "output": f"Error: skipped, {why} The model can search for itself.",
            "duration_ms": int((time.perf_counter() - started) * 1000)}


def warm(search: Search | None) -> float | None:
    """Run the warm-up search (WARM_ARGS), so the next real one finds Waku
    Memory's search path ready. Returns how long it took in seconds, or None
    when Waku Memory is not connected or the search failed; never raises."""
    if search is None:
        return None
    started = time.perf_counter()
    try:
        search(dict(WARM_ARGS))
    except Exception as exc:  # noqa: BLE001 - a warm-up, never a reason to fail
        log.warning("Waku Memory warm-up search failed (%s)", exc)
        return None
    took = time.perf_counter() - started
    log.info("Waku Memory warm-up search took %.2fs", took)
    return took


def _within(seconds: float, call: Callable[[], str]) -> str:
    """`call()`'s answer, or FutureTimeout after `seconds`. The call runs on a
    daemon thread, so one that hangs never keeps the process alive."""
    future: Future = Future()

    def run() -> None:
        try:
            future.set_result(call())
        except Exception as exc:  # noqa: BLE001 - handed back through the future
            future.set_exception(exc)

    threading.Thread(target=run, name="waku-fetch-first", daemon=True).start()
    return future.result(timeout=seconds)


def context(used: list[dict]) -> str:
    """The system-prompt block for a provider that is not sent the search as
    a call, and the text consolidation reads as already recalled: each
    memory with its date and id, newest first, and what to do with them."""
    newest = sorted(used, key=lambda u: u["created_at"], reverse=True)
    lines = [f"\n{HEADING} (searched before this turn; each item has the date it was saved):"]
    for u in newest:
        text = u["text"] or u["title"] or "(no text)"
        lines.append(f"- {u['created_at'] or 'date unknown'}: {text} (memory {u['id']})")
    lines.append("Answer from these when they answer the question. Search Waku Memory "
                 "again only for something they do not cover.")
    return "\n".join(lines)


def as_messages(call: dict, tool: str) -> list[dict]:
    """The search as the conversation carries it: an assistant turn calling
    `tool`, the name the model is shown (waku_memory_memory_search), with the
    search's own arguments, then the user turn holding its result, cut the
    way the loop cuts any result the first time it is read. They go after
    the person's message, where the model's own call would have been."""
    return [
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": CALL_ID, "name": tool, "input": dict(call["args"])}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": CALL_ID,
             "content": cap_result(tool, call["output"])}]},
    ]
