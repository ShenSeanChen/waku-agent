"""DETERMINISTIC EVAL -- the proxy asks whether the balance covers the call.

On 2026-11-30 a person had about 4,300 Waku credits. The proxy let the next
call run because the balance was above zero, and that one Sonnet call cost
13,097 credits; a second call in the same turn took the balance to -9,604.
Now, before a call reaches Anthropic, the proxy holds the call's worst case in
credits (counted input plus every output token, at list price, times 37,500 a
dollar) and refuses it with credits_used_up when the person's balance, less
what this proxy charged since that balance was read, less what their other
calls in flight hold, is smaller than that.

Offline: Anthropic and the token lookup are the fakes from test_proxy.py; one
test runs the real WakuMemoryWallet against a local stand-in for Waku Memory.
"""

from __future__ import annotations

import asyncio
import json

import aiohttp
from aiohttp import web

from evals.deterministic.hosted.test_proxy import (
    MEMORY_KEY,
    SONNET,
    FakeUpstream,
    WalletRig,
    _run,
)
from hosted.proxy import credits, prices
from hosted.proxy.wallet import Balance, WakuMemoryWallet

NOTICE = "Add 200,000 credits for $10 to carry on."
# 120,000 counted tokens and 8,192 of output: $0.34592 at Sonnet's list price,
# which Waku Memory would charge as 12,972 credits.
LONG_CALL = {"model": SONNET, "max_tokens": 8192,
             "messages": [{"role": "user", "content": "summarise the thread"}]}
LONG_COUNT = 120_000
# 1,000 counted tokens and 1,000 of output: $0.0122, or 458 credits.
SHORT_CALL = {"model": SONNET, "max_tokens": 1000,
              "messages": [{"role": "user", "content": "hi"}]}


class Wallet:
    """Waku Memory as the proxy sees it: one balance, and the charges sent."""

    def __init__(self, left: int, charged_since: int = 0):
        self.left, self.charged_since = left, charged_since
        self.charges: list[float] = []

    async def balance(self, key):
        return Balance("pro", self.left, allowed=True, notice=NOTICE,
                       charged_since=self.charged_since)

    def charge(self, key, *, turn_id, model, usd, client="", chat_turn=""):
        self.charges.append(usd)


def test_the_estimates_are_the_numbers_this_file_names():
    assert credits.to_credits(prices.worst_case(
        SONNET, input_tokens=LONG_COUNT, max_tokens=8192)) == 12_972
    assert credits.to_credits(prices.worst_case(
        SONNET, input_tokens=1000, max_tokens=1000)) == 458


def test_a_call_estimated_above_the_balance_is_refused_before_anthropic(tmp_path):
    """4,300 credits left, and a call that may cost 12,972: refused, with
    Waku Memory's own notice, and Anthropic never sees it."""
    async def go():
        upstream = FakeUpstream(count=LONG_COUNT)
        async with WalletRig(tmp_path, upstream, Wallet(left=4300)) as rig:
            status, body = await rig.call(LONG_CALL)
            return status, json.loads(body), upstream.bodies

    status, body, sent = _run(go())
    assert status == 403 and sent == []
    assert body["error"] == {"type": "permission_error", "code": "credits_used_up",
                             "message": NOTICE}


def test_a_call_estimated_below_the_balance_runs(tmp_path):
    async def go():
        wallet = Wallet(left=4300)
        async with WalletRig(tmp_path, FakeUpstream(count=1000), wallet) as rig:
            return (await rig.call(SHORT_CALL))[0], wallet.charges

    status, charges = _run(go())
    assert status == 200 and len(charges) == 1


def test_two_parallel_calls_that_fit_alone_but_not_together(tmp_path):
    """700 credits, and two calls of 458 each. The first is held in flight at
    Anthropic while the second asks: 700 - 458 leaves 242, so the second is
    refused. Once the first settles, its hold is released."""
    async def go():
        gate = asyncio.Event()
        upstream = FakeUpstream(count=1000, hold=gate)
        async with WalletRig(tmp_path, upstream, Wallet(left=700)) as rig:
            first = asyncio.create_task(rig.call(SHORT_CALL))
            while not upstream.bodies:
                await asyncio.sleep(0.01)
            # A second call that wrongly passes would wait at Anthropic forever.
            second, _ = await asyncio.wait_for(rig.call(SHORT_CALL), 5)
            held = dict(rig.proxy._held)
            gate.set()
            return (await first)[0], second, held, dict(rig.proxy._held)

    first, second, held_during, held_after = _run(go())
    assert (first, second) == (200, 403)
    assert held_during == {MEMORY_KEY: 458}
    assert held_after == {}


def test_charges_since_the_balance_was_read_reduce_what_is_usable(tmp_path):
    """The balance read says 4,300, but 4,000 of it was charged since: the
    458-credit call no longer fits."""
    def status(charged_since: int, where) -> int:
        async def go():
            wallet = Wallet(left=4300, charged_since=charged_since)
            async with WalletRig(where, FakeUpstream(count=1000), wallet) as rig:
                return (await rig.call(SHORT_CALL))[0]
        return _run(go())

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert status(0, tmp_path / "a") == 200
    assert status(4000, tmp_path / "b") == 403


def test_a_turn_cannot_overspend_a_cached_balance(tmp_path):
    """The real wallet against a stand-in Waku Memory that answers 1,000
    credits and has not yet answered any charge. Each call costs 450 and may
    cost 458. The first two run on the one cached read; the third would
    overspend it and is refused. Before this check all three ran."""
    async def go():
        landed = asyncio.Event()
        reads: list[int] = []

        async def balance(request):
            reads.append(1)
            return web.json_response({"plan": "pro", "credits_left": 1000, "allowed": True})

        async def charge(request):
            await landed.wait()
            return web.json_response({"charged": 450})

        memory = web.Application()
        memory.router.add_route("GET", "/agent-usage/balance", balance)
        memory.router.add_route("POST", "/agent-usage", charge)
        runner = web.AppRunner(memory)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        usage = {"input_tokens": 1000, "output_tokens": 1000}
        upstream = FakeUpstream(count=1000, parts=[json.dumps(
            {"type": "message", "content": [], "usage": usage}).encode()])
        try:
            async with aiohttp.ClientSession() as session:
                wallet = WakuMemoryWallet(session, f"http://127.0.0.1:{port}")
                async with WalletRig(tmp_path, upstream, wallet) as rig:
                    statuses = [(await rig.call(SHORT_CALL))[0] for _ in range(3)]
                landed.set()
                await asyncio.sleep(0.05)
        finally:
            await runner.cleanup()
        return statuses, len(reads)

    statuses, reads = _run(go())
    assert statuses == [200, 200, 403]
    assert reads == 1, "every call used the one cached balance"
