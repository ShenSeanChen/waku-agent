"""DETERMINISTIC EVAL -- the metering proxy passes a streamed answer on as it
arrives, and says when the answer's text arrived (spec 039, amendment H).

On 2026-12-04 every hosted answer written after a tool call reached the phone
in one burst at the end of the model call, while answers written by the first
call streamed. Every hop between the model and the phone forwards chunks as
they come. These evals pin the proxy's half of that, and the log line that
shows, per model call, whether the text arrived from Anthropic spread out or
in one burst.

Offline: Anthropic is the fake from test_proxy.py, and the proxy's clock is
the rig's.
"""

from __future__ import annotations

import asyncio
import json
import logging

from evals.deterministic.hosted.test_proxy import (
    SONNET,
    TOKEN,
    FakeUpstream,
    Rig,
    _sse,
)
from hosted.ports.upstream import UpstreamResponse

STREAM_BODY = {"model": SONNET, "max_tokens": 1000, "stream": True,
               "messages": [{"role": "user", "content": "hi"}]}

START = {"type": "message_start",
         "message": {"usage": {"input_tokens": 1000, "output_tokens": 1}}}
TEXT_A = {"type": "content_block_delta", "index": 0,
          "delta": {"type": "text_delta", "text": "Hello "}}
TEXT_B = {"type": "content_block_delta", "index": 0,
          "delta": {"type": "text_delta", "text": "there."}}
END = [{"type": "message_delta", "delta": {"stop_reason": "end_turn"},
        "usage": {"output_tokens": 200}},
       {"type": "message_stop"}]


class HeldUpstream(FakeUpstream):
    """Sends the first text delta, then holds the rest until `release` is set."""

    def __init__(self, release: asyncio.Event):
        super().__init__()
        self.release = release

    async def messages(self, body, headers):
        async def chunks():
            yield _sse(START)[0]
            yield _sse(TEXT_A)[0]
            await self.release.wait()
            yield _sse(TEXT_B)[0]
            for part in _sse(*END):
                yield part

        return UpstreamResponse(status=200, content_type="text/event-stream", chunks=chunks())


def test_the_first_text_reaches_the_container_before_anthropic_has_finished(tmp_path):
    """The client reads "Hello " while the fake Anthropic still holds the rest.
    A proxy that collected the whole answer before writing would never send
    it, and the read would time out."""
    async def go():
        release = asyncio.Event()
        async with Rig(tmp_path, HeldUpstream(release)) as rig, rig.session.post(
                rig.base + "/v1/messages", data=json.dumps(STREAM_BODY),
                headers={"x-api-key": TOKEN, "anthropic-version": "2023-06-01",
                         "content-type": "application/json"}) as response:
            seen = b""
            while b"Hello " not in seen:
                seen += await asyncio.wait_for(response.content.readany(), timeout=2)
            release.set()
            rest = await response.content.read()
        return seen, rest

    seen, rest = asyncio.run(go())
    assert b'"text_delta"' in seen and b"there." not in seen
    assert b"there." in rest


class TimedUpstream(FakeUpstream):
    """Moves the rig's clock forward between parts, as a real answer takes time."""

    def __init__(self, rig_clock: list[float], steps: list[tuple[float, dict]]):
        super().__init__()
        self.clock = rig_clock
        self.steps = steps

    async def messages(self, body, headers):
        async def chunks():
            for wait, event in self.steps:
                self.clock[0] += wait
                await asyncio.sleep(0)
                yield _sse(event)[0]

        return UpstreamResponse(status=200, content_type="text/event-stream", chunks=chunks())


def _timing_line(caplog) -> str:
    lines = [r.getMessage() for r in caplog.records if "first_text_ms" in r.getMessage()]
    assert len(lines) == 1, lines
    return lines[0]


def test_each_streamed_call_logs_when_its_text_arrived(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="hosted.proxy.app")

    async def go():
        clock = [100.0]
        steps = [(0.3, START), (1.2, TEXT_A), (0.8, TEXT_B), (0.1, END[0]), (0.0, END[1])]
        upstream = TimedUpstream(clock, steps)
        rig = Rig(tmp_path, upstream)
        rig.mono = clock
        async with rig:
            status, _ = await rig.call(STREAM_BODY)
        return status

    assert asyncio.run(go()) == 200
    line = _timing_line(caplog)
    assert "first_byte_ms=300" in line
    assert "first_text_ms=1500" in line
    assert "last_text_ms=2300" in line
    assert "text_deltas=2" in line
    assert "end_ms=2400" in line


def test_a_call_with_no_text_logs_no_text_times(tmp_path, caplog):
    """A call that only asks for a tool streams no text. Its line says so
    instead of a made-up number."""
    caplog.set_level(logging.INFO, logger="hosted.proxy.app")
    tool = {"type": "content_block_delta", "index": 0,
            "delta": {"type": "input_json_delta", "partial_json": "{}"}}

    async def go():
        clock = [100.0]
        upstream = TimedUpstream(clock, [(0.5, START), (0.4, tool), (0.1, END[0]),
                                         (0.0, END[1])])
        rig = Rig(tmp_path, upstream)
        rig.mono = clock
        async with rig:
            status, _ = await rig.call(STREAM_BODY)
        return status

    assert asyncio.run(go()) == 200
    line = _timing_line(caplog)
    assert "first_text_ms=none" in line and "text_deltas=0" in line
