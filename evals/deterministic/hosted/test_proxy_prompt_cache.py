"""DETERMINISTIC EVAL -- a hosted turn's prompt cache, from the agent to the bill.

The agent marks four places with `cache_control` (waku/loop/agent.py): the
last tool, the end of the stable system prompt, the end of the system prompt,
and the message before the newest user message. These evals pin the proxy's
half: it admits that request as built, it charges a call's cache reads and
writes at their own prices, and it reserves a warm call's cached prefix at the
cache read price and the rest at the cache write price, in dollars and in
credits.

Offline: the agent's request is built by run_loop against a scripted client;
Anthropic and Waku Memory are the fakes from test_proxy.py.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from evals.deterministic.hosted.test_proxy import (
    MEMORY_KEY,
    MONTH,
    SONNET,
    TENANT,
    FakeUpstream,
    FakeWallet,
    WalletRig,
    _run,
)
from evals.helpers import ScriptedClient, response, text_block, tool_block
from hosted.proxy import credits
from hosted.proxy.admission import admit
from waku.loop.agent import run_loop
from waku.tools.registry import Tool, ToolRegistry


class Recording(ScriptedClient):
    def __init__(self, script):
        super().__init__(script)
        self.calls: list[dict] = []

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return super()._create(**kwargs)


def _agent_request() -> dict:
    """The second call of a hosted turn, as the agent sends it."""
    registry = ToolRegistry()
    for name in ("search", "fetch"):
        registry.register(Tool(name=name, description=name,
                               input_schema={"type": "object", "properties": {}},
                               fn=lambda **_: "found"))
    client = Recording([response([tool_block("search", {}, "tu_1")], "tool_use"),
                        response([text_block("done")])])
    history = [{"role": "user", "content": "earlier"},
               {"role": "assistant", "content": "an earlier answer"},
               {"role": "user", "content": "find it"}]
    run_loop(client, SONNET, "You are Waku.\nRight now it is 09:14.", history, registry,
             max_tokens=1000, cache_prefix="You are Waku.")
    call = client.calls[-1]
    # What the SDK puts on the wire: SDK blocks become their fields.
    return json.loads(json.dumps(
        {k: call[k] for k in ("model", "system", "messages", "tools", "max_tokens")},
        default=lambda o: vars(o) if isinstance(o, SimpleNamespace) else o))


def test_the_proxy_admits_the_agents_four_breakpoints():
    body = _agent_request()
    raw = json.dumps(body).encode()
    assert raw.count(b'"cache_control"') == 4
    admitted = admit(raw, models=(SONNET,), ceiling=8192)
    assert json.dumps(admitted).count('"cache_control"') == 4
    assert "cache_control" in admitted["tools"][-1]
    assert all("cache_control" in block for block in admitted["system"])


def test_a_call_with_cache_reads_and_writes_is_charged_their_own_prices(tmp_path):
    """2,000 input at $2/M, 100,000 read at $0.10/M, 3,000 written at $2.50/M
    and 500 output at $10/M: $0.0265. At the full input price the same call
    would have cost $0.215."""
    usage = {"input_tokens": 2000, "cache_read_input_tokens": 100_000,
             "cache_creation_input_tokens": 3000, "output_tokens": 500}
    wallet = FakeWallet(plan="pro", left=100_000, allowed=True)

    async def go():
        upstream = FakeUpstream(count=105_000, parts=[json.dumps(
            {"type": "message", "content": [], "usage": usage}).encode()])
        async with WalletRig(tmp_path, upstream, wallet) as rig:
            return (await rig.call(_agent_request()))[0]

    assert _run(go()) == 200
    assert wallet.charges == [(MEMORY_KEY, SONNET, pytest.approx(0.0265))]


def test_a_warm_call_holds_its_prefix_at_the_read_price_and_the_rest_at_the_write_price(
        tmp_path):
    """The first call wrote 85,000 tokens to the cache. The second counts
    90,000: 85,000 at $0.10/M, the other 5,000 at the $2.50/M a write costs,
    and 1,000 of output at $10/M is $0.031, held as 1,163 credits."""
    wrote = json.dumps({"type": "message", "content": [], "usage": {
        "input_tokens": 5000, "cache_creation_input_tokens": 85_000,
        "output_tokens": 200}}).encode()

    async def go():
        upstream = FakeUpstream(count=90_000, parts=[wrote])
        wallet = FakeWallet(plan="pro", left=100_000, allowed=True)
        async with WalletRig(tmp_path, upstream, wallet) as rig:
            assert (await rig.call(_agent_request()))[0] == 200
            rig.mono[0] += 60
            upstream.hold = asyncio.Event()
            second = asyncio.create_task(rig.call(_agent_request()))
            while len(upstream.bodies) < 2:
                await asyncio.sleep(0.01)
            held, (_, reserved) = dict(rig.proxy._held), rig.ledger.spend(TENANT, MONTH)
            upstream.hold.set()
            await second
            return held, reserved

    held, reserved = _run(go())
    assert reserved == pytest.approx(0.031)
    assert held == {MEMORY_KEY: 1163} == {MEMORY_KEY: credits.to_credits(0.031)}
