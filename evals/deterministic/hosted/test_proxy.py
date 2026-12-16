"""DETERMINISTIC EVAL -- the metering proxy, per model call (spec 004 C3, spec 001 steps 1-10).

Offline: the gateway's token lookup and Anthropic are fakes, the ledger is a
real ledger.db in a temporary directory. What is pinned is money: a call is
charged its priced usage, a cut stream its whole reservation, a refused one
nothing; and a tenant at their $1 never reaches Anthropic.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json

import aiohttp
import pytest
from aiohttp import web

from hosted import jsonsock
from hosted.core.quota import utc_month
from hosted.ports.upstream import UpstreamResponse
from hosted.proxy import prices
from hosted.proxy.app import MeteringProxy
from hosted.proxy.config import ProxyConfig
from hosted.proxy.ledger import Ledger
from hosted.proxy.upstream import AnthropicUpstream
from hosted.proxy.wallet import Balance

TOKEN, TENANT = "t" * 43, "k3fq7x2mza4b"
NOW = 1_790_000_000.0
MONTH = utc_month(NOW)
# What a person reads when refused at zero (spec 042). NOW is in September, so
# the Free sentence names the first of October.
FREE_EMPTY = ("You've used this month's free Waku credits, so Waku Agent is paused until "
              "1 Oct. Pro gives you 500,000 credits a month for $20: "
              "https://www.waku.one/settings/plan")
PRO_EMPTY = ("You've used this month's Waku credits, so Waku Agent is paused. "
             "Add 200,000 credits for $10 to carry on: https://www.waku.one/settings/plan")
SONNET = "claude-sonnet-5-5"
USAGE = {"input_tokens": 1000, "output_tokens": 200}


def _config(tmp_path, **overrides) -> ProxyConfig:
    base = ProxyConfig(
        bind_host="127.0.0.1", port=0, ledger_db=tmp_path / "ledger.db",
        gateway_socket=tmp_path / "gateway.sock", proxy_socket=tmp_path / "proxy.sock",
        platform_key="sk-ant-platform", free_models=(SONNET, "claude-haiku-4-5"),
        monthly_cap_usd=1.0, concurrent_calls=4, requests_per_minute=60,
        global_concurrent_calls=16, max_tokens_ceiling=8192, max_body_bytes=4 * 1024 * 1024,
        upstream_base_url="https://api.anthropic.com")
    return dataclasses.replace(base, **overrides)


async def _chunks(parts):
    for part in parts:
        await asyncio.sleep(0)
        yield part


class FakeUpstream:
    def __init__(self, *, status=200, parts=None, count=1000, count_raises=False,
                 hold: asyncio.Event | None = None):
        self.status = status
        self.parts = parts if parts is not None else [json.dumps(
            {"type": "message", "content": [], "usage": USAGE}).encode()]
        self.count = count
        self.count_raises = count_raises
        self.hold = hold
        self.bodies: list[dict] = []
        self.headers: list[dict] = []

    async def count_tokens(self, body):
        if self.count_raises:
            raise RuntimeError("count_tokens is down")
        return self.count

    async def messages(self, body, headers):
        self.bodies.append(body)
        self.headers.append(headers)
        if self.hold is not None:
            await self.hold.wait()
        kind = "text/event-stream" if body.get("stream") else "application/json"
        return UpstreamResponse(status=self.status, content_type=kind,
                                chunks=_chunks(self.parts))


def _sse(*events) -> list[bytes]:
    return [f"event: {e['type']}\ndata: {json.dumps(e)}\n\n".encode() for e in events]


STREAM = _sse(
    {"type": "message_start", "message": {"usage": {"input_tokens": 1000, "output_tokens": 1}}},
    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "hi"}},
    {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 200}},
    {"type": "message_stop"},
)


class Rig:
    def __init__(self, tmp_path, upstream: FakeUpstream, *, resolve=None, **config):
        self.ledger = Ledger(tmp_path / "ledger.db")
        self.upstream = upstream
        self.clock = [NOW]
        self.mono = [100.0]
        self.config = _config(tmp_path, **config)

        async def default_resolve(token):
            return (TENANT, "active") if token == TOKEN else None

        self.proxy = MeteringProxy(config=self.config, ledger=self.ledger,
                                   resolve=resolve or default_resolve, upstream=upstream,
                                   now=lambda: self.clock[0], monotonic=lambda: self.mono[0])

    async def __aenter__(self):
        self.runner = web.AppRunner(self.proxy.build())
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
        self.session = aiohttp.ClientSession()
        return self

    async def __aexit__(self, *exc):
        await self.session.close()
        await self.runner.cleanup()

    async def call(self, body: dict | None = None, *, token=TOKEN, path="/v1/messages",
                   method="POST", headers: dict | None = None):
        body = body if body is not None else {
            "model": SONNET, "max_tokens": 1000,
            "messages": [{"role": "user", "content": "hi"}]}
        async with self.session.request(
                method, self.base + path, data=json.dumps(body),
                headers={"x-api-key": token, "anthropic-version": "2023-06-01",
                         "content-type": "application/json",
                         "anthropic-beta": "smuggled", **(headers or {})}) as response:
            return response.status, await response.read()


def _run(coro):
    return asyncio.run(coro)


def test_a_call_is_charged_its_priced_usage_and_the_reservation_is_released(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream()) as rig:
            status, body = await rig.call()
            return status, json.loads(body), rig.ledger.spend(TENANT, MONTH)

    status, body, (settled, reserved) = _run(go())
    assert status == 200 and body["usage"] == USAGE
    assert settled == pytest.approx(prices.cost(SONNET, USAGE))
    assert reserved == 0


def test_a_stream_passes_through_and_is_charged_from_its_final_usage(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream(parts=STREAM)) as rig:
            status, body = await rig.call({"model": SONNET, "max_tokens": 1000, "stream": True,
                                           "messages": [{"role": "user", "content": "hi"}]})
            return status, body, rig.ledger.spend(TENANT, MONTH)

    status, body, (settled, reserved) = _run(go())
    assert status == 200 and body == b"".join(STREAM)
    assert settled == pytest.approx(prices.cost(SONNET, {"input_tokens": 1000, "output_tokens": 200}))
    assert reserved == 0


def test_a_stream_cut_before_its_final_usage_is_charged_its_whole_reservation(tmp_path):
    cut = STREAM[:2]

    async def go():
        async with Rig(tmp_path, FakeUpstream(parts=cut, count=1000)) as rig:
            await rig.call({"model": SONNET, "max_tokens": 1000, "stream": True,
                            "messages": [{"role": "user", "content": "hi"}]})
            return rig.ledger.spend(TENANT, MONTH)

    settled, reserved = _run(go())
    assert settled == pytest.approx(prices.worst_case(SONNET, input_tokens=1000, max_tokens=1000))
    assert reserved == 0


def test_an_upstream_refusal_with_no_usage_charges_nothing(tmp_path):
    error = json.dumps({"type": "error", "error": {"type": "invalid_request_error",
                                                    "message": "no"}}).encode()

    async def go():
        async with Rig(tmp_path, FakeUpstream(status=400, parts=[error])) as rig:
            status, body = await rig.call()
            return status, body, rig.ledger.spend(TENANT, MONTH)

    status, body, spend = _run(go())
    assert status == 400 and body == error
    assert spend == (0.0, 0.0)


def test_unknown_disabled_and_unreachable_tokens(tmp_path):
    async def disabled(token):
        return (TENANT, "disabled")

    async def unreachable(token):
        raise jsonsock.Unreachable("gateway.sock is gone")

    async def go(resolve, token):
        async with Rig(tmp_path, FakeUpstream(), resolve=resolve) as rig:
            status, _ = await rig.call(token=token)
            return status, rig.upstream.bodies

    assert _run(go(None, "x" * 43)) == (401, [])
    assert _run(go(disabled, TOKEN)) == (401, [])
    assert _run(go(unreachable, TOKEN)) == (529, [])


def test_a_tenant_at_their_dollar_never_reaches_anthropic(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream()) as rig:
            rig.ledger.reserve(TENANT, MONTH, 0.40)
            rig.ledger.settle(TENANT, MONTH, reserved=0.40, actual=1.0)
            status, body = await rig.call()
            return status, json.loads(body), rig.upstream.bodies

    status, body, sent = _run(go())
    assert status == 403 and body["error"] == {
        "type": "permission_error", "code": "credits_used_up", "message": FREE_EMPTY}
    assert sent == []


def test_a_call_whose_worst_case_would_pass_the_cap_is_refused_before_anthropic(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream(count=90_000)) as rig:
            rig.ledger.reserve(TENANT, MONTH, 0.10)
            rig.ledger.settle(TENANT, MONTH, reserved=0.10, actual=0.95)
            status, _ = await rig.call({"model": SONNET, "max_tokens": 8192,
                                        "messages": [{"role": "user", "content": "hi"}]})
            return status, rig.upstream.bodies, rig.ledger.spend(TENANT, MONTH)

    status, sent, (_settled, reserved) = _run(go())
    assert status == 403 and sent == [] and reserved == 0


def test_a_failed_count_still_runs_the_call_on_an_estimate(tmp_path):
    # Sean, 2026-11-26: a failed count_tokens refused every chat turn with a 529.
    async def go():
        async with Rig(tmp_path, FakeUpstream(count_raises=True)) as rig:
            status, _ = await rig.call()
            return status, len(rig.upstream.bodies)

    assert _run(go()) == (200, 1)


def test_the_fallback_estimate_is_above_the_real_count():
    from hosted.proxy.app import estimate_input_tokens
    english = {"model": SONNET, "messages": [{"role": "user", "content": "What is waiting for me on the board? " * 50}]}
    chinese = {"model": SONNET, "messages": [{"role": "user", "content": "手机说一句，每个AI都记得。" * 50}]}
    # About 9 tokens per English sentence and about 12 per Chinese one.
    assert estimate_input_tokens(english) > 9 * 50
    assert estimate_input_tokens(chinese) > 12 * 50


def test_a_fifth_call_at_once_is_a_429(tmp_path):
    hold = asyncio.Event()

    async def go():
        async with Rig(tmp_path, FakeUpstream(hold=hold)) as rig:
            first = [asyncio.create_task(rig.call()) for _ in range(4)]
            while len(rig.upstream.bodies) < 4:
                await asyncio.sleep(0.01)
            fifth = await rig.call()
            hold.set()
            done = await asyncio.gather(*first)
            return fifth[0], [s for s, _ in done]

    fifth, first = _run(go())
    assert fifth == 429 and first == [200, 200, 200, 200]


def test_the_sixty_first_request_in_a_minute_is_a_429(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream(), requests_per_minute=3) as rig:
            statuses = [(await rig.call())[0] for _ in range(4)]
            rig.mono[0] += 61
            statuses.append((await rig.call())[0])
            return statuses

    assert _run(go()) == [200, 200, 200, 429, 200]


def test_the_platform_call_time_is_recorded_even_when_the_call_is_refused(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream()) as rig:
            await rig.call({"model": "claude-opus-5-5", "max_tokens": 10,
                            "messages": [{"role": "user", "content": "hi"}]})
            return rig.ledger.last_platform_call(TENANT)

    assert _run(go()) == NOW


def test_what_goes_upstream_is_the_clamped_body_and_two_headers(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream(), max_tokens_ceiling=4096) as rig:
            await rig.call({"model": SONNET, "max_tokens": 64000,
                            "messages": [{"role": "user", "content": "hi"}]})
            return rig.upstream.bodies[0], rig.upstream.headers[0]

    body, headers = _run(go())
    assert body["max_tokens"] == 4096
    assert headers == {"anthropic-version": "2023-06-01", "content-type": "application/json"}


def test_models_lists_the_allowlist_and_every_other_path_is_a_404(tmp_path):
    async def go():
        async with Rig(tmp_path, FakeUpstream()) as rig:
            models = await rig.call(path="/v1/models", method="GET")
            other = await rig.call(path="/v1/complete")
            return models[0], json.loads(models[1]), other[0]

    status, models, other = _run(go())
    assert status == 200 and [m["id"] for m in models["data"]] == [SONNET, "claude-haiku-4-5"]
    assert other == 404


def test_the_platform_key_replaces_the_tenants_token_upstream():
    seen: list[dict] = []

    async def go():
        async def handler(request):
            seen.append(dict(request.headers))
            return web.json_response({"input_tokens": 12})

        app = web.Application()
        app.router.add_post("/v1/messages/count_tokens", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            async with aiohttp.ClientSession() as session:
                upstream = AnthropicUpstream(session, f"http://127.0.0.1:{port}", "sk-ant-platform")
                return await upstream.count_tokens(
                    {"model": SONNET, "messages": [], "max_tokens": 5, "stream": True})
        finally:
            await runner.cleanup()

    assert _run(go()) == 12
    assert seen[0]["x-api-key"] == "sk-ant-platform"
    # The session does not decompress, so a gzipped answer would not parse.
    assert {k.lower(): v for k, v in seen[0].items()}["accept-encoding"] == "identity"


# --- spec 004 D: one wallet ----------------------------------------------------
# Each settled call is charged to the person's Waku Memory credits, with their
# own key, after the reply; a Free person at zero credits is refused before.

MEMORY_KEY = "mem_sk_" + "w" * 43


class FakeWallet:
    """`allowed` and `notice` are None for an older Waku Memory that sends neither."""

    def __init__(self, plan="free", left=1000, raises=False, allowed=None, notice=None):
        self.plan, self.left, self.raises = plan, left, raises
        self.allowed, self.notice = allowed, notice
        self.charges: list[tuple[str, str, float]] = []
        self.clients: list[str] = []
        self.chat_turns: list[str] = []
        self.refusals: list[tuple[str, str]] = []

    async def balance(self, key):
        if self.raises:
            raise OSError("api.waku.one unreachable")
        return Balance(self.plan, self.left, allowed=self.allowed, notice=self.notice)

    def charge(self, key, *, turn_id, model, usd, client="", chat_turn=""):
        self.charges.append((key, model, usd))
        self.clients.append(client)
        self.chat_turns.append(chat_turn)

    def refused(self, key, *, client=""):
        self.refusals.append((key, client))


class WalletRig(Rig):
    def __init__(self, tmp_path, upstream, wallet, key=MEMORY_KEY, **config):
        super().__init__(tmp_path, upstream, **config)
        self.proxy = MeteringProxy(
            config=self.config, ledger=self.ledger, upstream=upstream,
            resolve=self.proxy._resolve, now=lambda: self.clock[0],
            monotonic=lambda: self.mono[0], memory_key=lambda token: key, wallet=wallet)


def test_a_settled_call_is_charged_to_the_persons_credits(tmp_path):
    wallet = FakeWallet()

    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), wallet) as rig:
            return (await rig.call())[0]

    assert _run(go()) == 200
    assert wallet.charges == [(MEMORY_KEY, SONNET, pytest.approx(prices.cost(SONNET, USAGE)))]


@pytest.mark.parametrize(("sent", "charged_as"), [
    ({"X-Waku-Client": "waku-ios/1.2.2"}, "waku-ios/1.2.2"),
    ({"X-Waku-Client": "waku-slack/0.1.19"}, "waku-slack/0.1.19"),
    ({}, ""),
    ({"X-Waku-Client": "evil-bot/1.0"}, ""),
    ({"X-Waku-Client": "waku-ios/" + "9" * 41}, ""),
    ({"X-Waku-Client": "waku-ios/1.2 bad"}, ""),
])
def test_the_app_a_call_came_from_reaches_the_charge_only_when_well_formed(
        tmp_path, sent, charged_as):
    """Waku-memory spec 108: the charge names the app, for attribution only,
    and the header never reaches Anthropic."""
    wallet = FakeWallet()

    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), wallet) as rig:
            status = (await rig.call(headers=sent))[0]
            return status, rig.upstream.headers

    status, upstream_headers = _run(go())
    assert status == 200
    assert wallet.clients == [charged_as]
    assert all("x-waku-client" not in {k.lower() for k in h} for h in upstream_headers)


@pytest.mark.parametrize(("sent", "charged_as"), [
    ({"X-Waku-Turn": "t_0123456789abcdef"}, "t_0123456789abcdef"),
    ({}, ""),
    ({"X-Waku-Turn": "bad turn"}, ""),
    ({"X-Waku-Turn": "t" * 65}, ""),
])
def test_the_chat_turn_reaches_the_charge_only_when_well_formed(tmp_path, sent, charged_as):
    """Waku-memory spec 108: the charge carries the person's chat turn, so
    the admin counts messages, not model calls. It never reaches Anthropic."""
    wallet = FakeWallet()

    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), wallet) as rig:
            status = (await rig.call(headers=sent))[0]
            return status, rig.upstream.headers

    status, upstream_headers = _run(go())
    assert status == 200
    assert wallet.chat_turns == [charged_as]
    assert all("x-waku-turn" not in {k.lower() for k in h} for h in upstream_headers)


def test_a_free_person_at_zero_credits_never_reaches_anthropic(tmp_path):
    wallet = FakeWallet(plan="free", left=0)

    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), wallet) as rig:
            status, body = await rig.call()
            return status, json.loads(body), rig.upstream.bodies

    status, body, sent = _run(go())
    assert status == 403 and body["error"] == {
        "type": "permission_error", "code": "credits_used_up", "message": FREE_EMPTY}
    assert sent == []


def test_a_pro_person_below_zero_is_still_served(tmp_path):
    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), FakeWallet(plan="pro", left=-50)) as rig:
            return (await rig.call())[0]

    assert _run(go()) == 200


def test_an_unreachable_wallet_falls_back_to_the_dollar_cap(tmp_path):
    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), FakeWallet(raises=True)) as rig:
            return (await rig.call())[0]

    assert _run(go()) == 200


def test_no_key_means_no_wallet_check_and_no_charge(tmp_path):
    wallet = FakeWallet(left=0)

    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), wallet, key="") as rig:
            return (await rig.call())[0]

    assert _run(go()) == 200 and wallet.charges == []


# --- spec 004 D: the dollar cap gives way to the credit balance ----------------
# 2026-10-02: a Pro person with 746k credits was refused "Free tier used up"
# once one research turn had spent $1, because the cap was checked first.


def _past_the_dollar(rig):
    rig.ledger.reserve(TENANT, MONTH, 0.40)
    rig.ledger.settle(TENANT, MONTH, reserved=0.40, actual=1.5)


@pytest.mark.parametrize("plan,left", [("pro", 746_000), ("pro", -50), ("free", 20_000)])
def test_past_the_dollar_a_person_with_a_balance_is_still_served(tmp_path, plan, left):
    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), FakeWallet(plan=plan, left=left)) as rig:
            _past_the_dollar(rig)
            return (await rig.call())[0]

    assert _run(go()) == 200


def test_past_the_dollar_a_free_person_at_zero_is_refused(tmp_path):
    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), FakeWallet(plan="free", left=0)) as rig:
            _past_the_dollar(rig)
            status, body = await rig.call()
            return status, json.loads(body), rig.upstream.bodies

    status, body, sent = _run(go())
    assert status == 403 and body["error"] == {
        "type": "permission_error", "code": "credits_used_up", "message": FREE_EMPTY}
    assert sent == []


@pytest.mark.parametrize("wallet,key", [(FakeWallet(raises=True), MEMORY_KEY), (FakeWallet(), "")])
def test_with_no_balance_to_read_the_dollar_cap_still_holds(tmp_path, wallet, key):
    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), wallet, key=key) as rig:
            _past_the_dollar(rig)
            return (await rig.call())[0], rig.upstream.bodies

    assert _run(go()) == (403, [])


# --- spec 042: Waku Memory decides who is out of credits ----------------------
# 2026-11-26: a Pro account reached -132,565 credits because the proxy refused
# only Free. Waku Memory now answers `allowed` and `notice`; the proxy obeys.


def _refused(wallet, tmp_path, *, past_the_dollar=False):
    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), wallet) as rig:
            if past_the_dollar:
                _past_the_dollar(rig)
            status, body = await rig.call()
            return status, json.loads(body), rig.upstream.bodies

    return _run(go())


@pytest.mark.parametrize("plan", ["pro", "free"])
def test_not_allowed_is_refused_on_any_plan_with_waku_memorys_notice(tmp_path, plan):
    notice = f"The {plan} sentence Waku Memory wrote."
    status, body, sent = _refused(
        FakeWallet(plan=plan, left=-10, allowed=False, notice=notice), tmp_path)
    assert status == 403 and sent == []
    assert body == {"type": "error", "error": {
        "type": "permission_error", "code": "credits_used_up", "message": notice}}


@pytest.mark.parametrize("plan,sentence", [("pro", PRO_EMPTY), ("free", FREE_EMPTY)])
def test_not_allowed_without_a_notice_gets_the_plans_sentence(tmp_path, plan, sentence):
    status, body, _ = _refused(FakeWallet(plan=plan, left=0, allowed=False), tmp_path)
    assert status == 403 and body["error"]["message"] == sentence


def test_allowed_with_credits_that_cover_the_call_is_served(tmp_path):
    status, _, sent = _refused(FakeWallet(plan="free", left=1000, allowed=True), tmp_path)
    assert status == 200 and len(sent) == 1


def test_an_older_waku_memory_keeps_the_free_at_zero_rule(tmp_path):
    status, body, sent = _refused(FakeWallet(plan="free", left=0), tmp_path)
    assert status == 403 and sent == []
    assert body["error"]["code"] == "credits_used_up"
    assert body["error"]["message"] == FREE_EMPTY
    (tmp_path / "pro").mkdir()
    assert _refused(FakeWallet(plan="pro", left=-50), tmp_path / "pro")[0] == 200


def test_an_unreadable_balance_falls_back_to_the_dollar_cap_with_the_same_code(tmp_path):
    status, body, sent = _refused(FakeWallet(raises=True), tmp_path, past_the_dollar=True)
    assert status == 403 and sent == []
    assert body["error"] == {
        "type": "permission_error", "code": "credits_used_up", "message": FREE_EMPTY}


# --- waku-memory spec 117: a refusal for credits is reported -------------------
# The proxy tells Waku Memory, in the background, each time it refuses a call
# because the person's credits are used up. The report never changes or
# delays the refusal, and a call that is served or capped by the dollar cap
# reports nothing.


def _refusals(wallet, tmp_path, *, headers=None, past_the_dollar=False, count=None):
    async def go():
        upstream = FakeUpstream() if count is None else FakeUpstream(count=count)
        async with WalletRig(tmp_path, upstream, wallet) as rig:
            if past_the_dollar:
                _past_the_dollar(rig)
            status, body = await rig.call(headers=headers)
            return status, json.loads(body)

    status, body = _run(go())
    return status, body, wallet.refusals


@pytest.mark.parametrize(("sent", "reported_as"), [
    ({"X-Waku-Client": "waku-slack/0.1.19"}, "waku-slack/0.1.19"),
    ({}, ""),
    ({"X-Waku-Client": "evil-bot/1.0"}, ""),
])
def test_a_call_refused_for_credits_is_reported_with_the_app(tmp_path, sent, reported_as):
    status, body, refusals = _refusals(
        FakeWallet(plan="pro", left=0, allowed=False), tmp_path, headers=sent)
    assert status == 403 and body["error"]["code"] == "credits_used_up"
    assert refusals == [(MEMORY_KEY, reported_as)]


def test_a_call_the_balance_cannot_cover_is_reported_too(tmp_path):
    """Allowed, but 10 credits cannot hold this call's worst case: the person
    reads the same credits_used_up, so Waku Memory hears of it the same way."""
    status, body, refusals = _refusals(FakeWallet(plan="free", left=10, allowed=True), tmp_path)
    assert status == 403 and body["error"]["code"] == "credits_used_up"
    assert refusals == [(MEMORY_KEY, "")]


def test_a_served_call_reports_nothing(tmp_path):
    status, _, refusals = _refusals(FakeWallet(plan="free", left=1000, allowed=True), tmp_path)
    assert status == 200 and refusals == []


def test_the_dollar_caps_refusal_reports_nothing(tmp_path):
    """No balance was read, so Waku Memory never said the credits were empty."""
    status, _, refusals = _refusals(FakeWallet(raises=True), tmp_path, past_the_dollar=True)
    assert status == 403 and refusals == []


def test_a_report_that_fails_never_changes_the_refusal(tmp_path):
    class Broken(FakeWallet):
        def refused(self, key, *, client=""):
            raise RuntimeError("the loop is closing")

    notice = "Waku Memory's own sentence."
    status, body, _ = _refusals(Broken(plan="pro", left=0, allowed=False, notice=notice), tmp_path)
    assert status == 403 and body["error"] == {
        "type": "permission_error", "code": "credits_used_up", "message": notice}


def test_a_wallet_without_the_report_still_refuses(tmp_path):
    """An older wallet, or a test double, without `refused`."""
    class Older:
        async def balance(self, key):
            return Balance("free", 0, allowed=False)

        def charge(self, key, **kwargs):
            return None

    async def go():
        async with WalletRig(tmp_path, FakeUpstream(), Older()) as rig:
            return (await rig.call())[0]

    assert _run(go()) == 403


# --- spec 039 B2: a warm prompt cache is reserved at the cache read price ----------------

CACHED_BODY = {"model": SONNET, "max_tokens": 1000,
               "system": [{"type": "text", "text": "You are Waku.",
                           "cache_control": {"type": "ephemeral"}}],
               "messages": [{"role": "user", "content": "hi"}]}
WROTE = json.dumps({"type": "message", "content": [], "usage": {
    "input_tokens": 5000, "cache_creation_input_tokens": 85_000, "output_tokens": 200}}).encode()


def _near_the_cap(rig, at: float = 0.85) -> None:
    settled, _ = rig.ledger.spend(TENANT, MONTH)
    rig.ledger.reserve(TENANT, MONTH, 0.0)
    rig.ledger.settle(TENANT, MONTH, reserved=0.0, actual=at - settled)


@pytest.mark.parametrize("case,expected", [
    ("warm", 200),             # the prefix was written a minute ago: reserved at $0.10/M
    ("cold", 403),             # no call wrote a cache: all 90k at the full price
    ("expired", 403),          # written six minutes ago: the five-minute cache is gone
    ("no_breakpoint", 403),    # this call asks for no cache, so it reads none
])
def test_a_person_near_the_cap_is_not_refused_for_tokens_the_cache_serves(tmp_path, case, expected):
    """90k counted tokens, 85k of them the prefix an earlier call wrote. At the
    full price the worst case is $0.21 and $0.85 + $0.21 passes the $1 cap;
    with the prefix at the cache read price it is $0.03."""
    async def go():
        upstream = FakeUpstream(count=90_000, parts=[WROTE])
        async with Rig(tmp_path, upstream) as rig:
            if case != "cold":
                assert (await rig.call(CACHED_BODY))[0] == 200
            rig.mono[0] += 360 if case == "expired" else 60
            _near_the_cap(rig)
            body = CACHED_BODY if case != "no_breakpoint" else {
                **CACHED_BODY, "system": "You are Waku."}
            status, _ = await rig.call(body)
            return status

    assert _run(go()) == expected
