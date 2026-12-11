"""DETERMINISTIC EVAL -- the proxy's view of a person's credits (spec 004 D).

WakuMemoryWallet against a local stand-in for Waku Memory's /agent-usage: it
sends the person's own key, caches the balance for a minute, retries a charge
that failed with a 5xx (idempotent on turn_id upstream), and gives up on a 4xx.
"""

from __future__ import annotations

import asyncio

import aiohttp
from aiohttp import web

from hosted.proxy import wallet as wallet_module
from hosted.proxy.wallet import Balance, WakuMemoryWallet

KEY = "mem_sk_" + "w" * 43


def _serve(handlers: dict, test):
    async def run():
        app = web.Application()
        for (method, path), handler in handlers.items():
            app.router.add_route(method, path, handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            async with aiohttp.ClientSession() as session:
                clock = [0.0]
                wallet = WakuMemoryWallet(session, f"http://127.0.0.1:{port}",
                                          now=lambda: clock[0])
                return await test(wallet, clock)
        finally:
            await runner.cleanup()

    return asyncio.run(run())


def test_the_balance_is_read_with_the_persons_key_and_cached_a_minute():
    seen: list[str] = []

    async def balance(request):
        seen.append(request.headers["Authorization"])
        return web.json_response({"plan": "free", "credits_left": 420})

    async def test(wallet, clock):
        first = await wallet.balance(KEY)
        second = await wallet.balance(KEY)
        clock[0] += 61
        third = await wallet.balance(KEY)
        return first, second, third

    answers = _serve({("GET", "/agent-usage/balance"): balance}, test)
    assert answers == (Balance("free", 420),) * 3
    assert seen == [f"Bearer {KEY}"] * 2


def test_the_balance_carries_waku_memorys_verdict_and_ignores_malformed_fields():
    """Spec 042: `allowed`, `notice` and `state` from waku-memory spec 106. A field
    that is missing or the wrong shape is None, never a guess."""
    answers = iter([
        {"plan": "pro", "credits_left": -3, "allowed": False, "state": "empty",
         "notice": "Add 200,000 credits."},
        {"plan": "free", "credits_left": 9, "allowed": "no", "state": "full", "notice": " "},
    ])

    async def balance(request):
        return web.json_response(next(answers))

    async def test(wallet, clock):
        first = await wallet.balance(KEY)
        clock[0] += 61
        return first, await wallet.balance(KEY)

    first, second = _serve({("GET", "/agent-usage/balance"): balance}, test)
    assert first == Balance("pro", -3, allowed=False, notice="Add 200,000 credits.",
                            state="empty")
    assert second == Balance("free", 9)


def test_a_charge_is_retried_after_a_5xx_and_not_after_a_4xx(monkeypatch):
    monkeypatch.setattr(wallet_module, "RETRY_DELAYS", (0.0, 0.0, 0.0))
    reports: list[dict] = []
    answers = {"turn-a": [500, 200], "turn-b": [422, 200]}

    async def usage(request):
        report = await request.json()
        reports.append(report)
        return web.json_response({}, status=answers[report["turn_id"]].pop(0))

    async def test(wallet, clock):
        wallet.charge(KEY, turn_id="turn-a", model="claude-sonnet-5-5", usd=0.0123456789)
        wallet.charge(KEY, turn_id="turn-b", model="claude-haiku-4-5", usd=0.001)
        while wallet._pending:
            await asyncio.sleep(0.01)

    _serve({("POST", "/agent-usage"): usage}, test)
    assert [r["turn_id"] for r in reports].count("turn-a") == 2
    assert [r["turn_id"] for r in reports].count("turn-b") == 1
    assert reports[0]["usd"] == 0.012346


def test_a_refusal_is_not_cached_so_buying_credits_takes_effect_at_once():
    """Review, 2026-11-26: a cached refusal kept a person who had just bought a
    pack refused for up to a minute. An allowed answer is still cached."""
    answers = iter([
        {"plan": "pro", "credits_left": -5, "allowed": False, "state": "empty", "notice": "Add."},
        {"plan": "pro", "credits_left": 249_995, "allowed": True, "state": "ok"},
    ])
    seen: list[int] = []

    async def balance(request):
        seen.append(1)
        return web.json_response(next(answers))

    async def test(wallet, clock):
        refused = await wallet.balance(KEY)
        after_buying = await wallet.balance(KEY)
        cached = await wallet.balance(KEY)
        return refused.allowed, after_buying.allowed, cached.allowed

    assert _serve({("GET", "/agent-usage/balance"): balance}, test) == (False, True, True)
    assert len(seen) == 2


def test_an_unknown_plan_is_an_unread_balance_so_the_dollar_cap_applies():
    """Review, 2026-11-26: a Waku Memory that could not read the balance once
    answered 200 with plan "unknown"; read as a balance, that switched the $1
    monthly cap off. It is NO_BALANCE, like any unreadable answer."""
    from hosted.proxy import app

    class Unknown:
        async def balance(self, key):
            return Balance("unknown", 0, allowed=True)

    verdict = asyncio.run(app.wallet_verdict(Unknown(), KEY, 0.0))
    assert verdict.kind == app.NO_BALANCE


def test_a_charge_counts_against_the_cached_balance_until_a_read_includes_it():
    """A $0.01 charge is 375 credits. While Waku Memory has not answered it,
    the cached 1,000 carries charged_since 375; once it has, the next read
    is fresh and the charge is in credits_left, so it no longer counts. A
    charge Waku Memory refuses never took anything."""
    landed = asyncio.Event()
    status = iter([200, 400])

    async def balance(request):
        return web.json_response({"plan": "pro", "credits_left": 1000, "allowed": True})

    async def charge(request):
        await landed.wait()
        return web.json_response({"charged": 375}, status=next(status))

    async def test(wallet, clock):
        await wallet.balance(KEY)
        task = wallet.charge(KEY, turn_id="t1", model="m", usd=0.01)
        in_flight = (await wallet.balance(KEY)).charged_since
        landed.set()
        await task
        clock[0] += 1
        after = (await wallet.balance(KEY)).charged_since
        refused = wallet.charge(KEY, turn_id="t2", model="m", usd=0.01)
        await refused
        return in_flight, after, (await wallet.balance(KEY)).charged_since

    answers = _serve({("GET", "/agent-usage/balance"): balance,
                      ("POST", "/agent-usage"): charge}, test)
    assert answers == (375, 0, 0)


def test_a_charge_names_the_app_only_when_it_is_well_formed(monkeypatch):
    """Waku-memory spec 108: Waku Memory records the usage row's harness from
    X-Waku-Client; a missing or malformed name sends no header at all."""
    monkeypatch.setattr(wallet_module, "RETRY_DELAYS", ())
    seen: dict[str, str | None] = {}

    async def usage(request):
        report = await request.json()
        seen[report["turn_id"]] = request.headers.get("X-Waku-Client")
        return web.json_response({"charged": 1})

    async def test(wallet, clock):
        wallet.charge(KEY, turn_id="ios", model="m", usd=0.01, client="waku-ios/1.2.2")
        wallet.charge(KEY, turn_id="none", model="m", usd=0.01)
        wallet.charge(KEY, turn_id="bad", model="m", usd=0.01, client="waku-ios/1\r\nX: y")
        wallet.charge(KEY, turn_id="other", model="m", usd=0.01, client="curl/8.0")
        while wallet._pending:
            await asyncio.sleep(0.01)

    _serve({("POST", "/agent-usage"): usage}, test)
    assert seen == {"ios": "waku-ios/1.2.2", "none": None, "bad": None, "other": None}


def test_a_charge_carries_the_chat_turn_only_when_well_formed(monkeypatch):
    """Waku-memory spec 108: X-Waku-Turn lets Waku Memory count one chat
    message once, however many model calls it made. turn_id in the body
    stays the per-call idempotency key."""
    monkeypatch.setattr(wallet_module, "RETRY_DELAYS", ())
    seen: dict[str, str | None] = {}

    async def usage(request):
        report = await request.json()
        seen[report["turn_id"]] = request.headers.get("X-Waku-Turn")
        return web.json_response({"charged": 1})

    async def test(wallet, clock):
        wallet.charge(KEY, turn_id="a", model="m", usd=0.01, chat_turn="t_0123456789abcdef")
        wallet.charge(KEY, turn_id="b", model="m", usd=0.01, chat_turn="t_0123456789abcdef")
        wallet.charge(KEY, turn_id="none", model="m", usd=0.01)
        wallet.charge(KEY, turn_id="bad", model="m", usd=0.01, chat_turn="t\r\nX: y")
        while wallet._pending:
            await asyncio.sleep(0.01)

    _serve({("POST", "/agent-usage"): usage}, test)
    assert seen == {"a": "t_0123456789abcdef", "b": "t_0123456789abcdef",
                    "none": None, "bad": None}


# --- waku-memory spec 117: the refusal report ------------------------------------

def test_a_refusal_is_reported_once_with_the_key_the_app_and_no_body():
    seen: list[tuple[str, str | None, bytes]] = []

    async def refused(request):
        seen.append((request.headers["Authorization"], request.headers.get("X-Waku-Client"),
                     await request.read()))
        return web.Response(status=204)

    async def test(wallet, clock):
        await wallet.refused(KEY, client="waku-slack/0.1.19")
        await wallet.refused(KEY, client="curl/8.0")
        await wallet.refused(KEY)

    _serve({("POST", "/agent-usage/refused"): refused}, test)
    assert seen == [(f"Bearer {KEY}", "waku-slack/0.1.19", b""),
                    (f"Bearer {KEY}", None, b""),
                    (f"Bearer {KEY}", None, b"")]


def test_a_refusal_report_that_fails_is_dropped_not_retried_and_never_raises():
    calls: list[int] = []

    async def broken(request):
        calls.append(1)
        return web.Response(status=500)

    async def test(wallet, clock):
        assert await wallet.refused(KEY) is None
        assert await wallet.refused(KEY) is None

    _serve({("POST", "/agent-usage/refused"): broken}, test)
    assert calls == [1, 1]   # one POST per refusal, none retried


def test_an_unreachable_waku_memory_never_fails_the_report():
    async def run():
        async with aiohttp.ClientSession() as session:
            wallet = WakuMemoryWallet(session, "http://127.0.0.1:1")
            return await wallet.refused(KEY, client="waku-web/0.1.19")

    assert asyncio.run(run()) is None
