"""DETERMINISTIC EVAL -- the warm-up route (spec 039 D1).

The gateway stops a container after 15 idle minutes, and on 2026-12-04 the
first question after that waited 15.9 to 20.2 s for its first word, 4.2 to
4.8 s of it for the container to start. `POST https://agent.waku.one/v1/warm`
lets the phone and the waku.one dock start the person's container when chat
opens, before the question. The contract:

  1. it is a bearer route exactly like /v1/chat: no token, a bad token or a
     disabled tenant is refused, and it needs a JSON POST,
  2. it starts the person's container and runs no turn: nothing is
     forwarded, and the turn quota is not charged,
  3. a container already running is not started again,
  4. it starts inside the running cap (Launcher.prewarm), never outside it,
  5. a start that fails answers `running: false`, not an error page.
"""

from __future__ import annotations

import asyncio
import json

from gatewaylib import FakeSpawner, Harness, sign

from hosted.gateway.launch import StartFailed

APEX = "agent.waku.one"
SUB = "sub-mei"


async def _warm(harness: Harness, token: str | None, *, method: str = "POST",
                content_type: str = "application/json"):
    headers = {"Content-Type": content_type}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return await harness.send(method, "/v1/warm", host=APEX, body=b"{}", headers=headers)


def _starts(harness: Harness) -> list[str]:
    return [r["tenant_id"] for r in harness.spawner.requests if r["op"] == "start"]


def test_a_warm_up_starts_the_container_and_runs_no_turn(tmp_path):
    harness = Harness(tmp_path, FakeSpawner())

    async def run():
        await harness.start()
        status, _, body = await _warm(harness, sign(harness.private, now=harness.clock.t))
        tenant = harness.store.tenant_by_sub(SUB)
        await harness.stop()
        return status, json.loads(body), tenant

    status, body, tenant = asyncio.run(run())
    assert status == 200 and body == {"running": True}
    assert _starts(harness) == [tenant.id]
    assert harness.forwarder.calls == [], "a warm-up is not a turn"


def test_a_running_container_is_not_started_again(tmp_path):
    harness = Harness(tmp_path, FakeSpawner())

    async def run():
        await harness.start()
        token = sign(harness.private, now=harness.clock.t)
        first = await _warm(harness, token)
        second = await _warm(harness, token)
        await harness.stop()
        return first[0], second[0], json.loads(second[2])

    first, second, body = asyncio.run(run())
    assert (first, second) == (200, 200) and body == {"running": True}
    assert len(_starts(harness)) == 1


def test_no_token_a_bad_token_or_an_expired_token_is_refused(tmp_path):
    harness = Harness(tmp_path, FakeSpawner())

    async def run():
        await harness.start()
        none = await _warm(harness, None)
        bad = await _warm(harness, "not-a-jwt")
        expired = await _warm(harness, sign(harness.private, now=harness.clock.t - 7200))
        await harness.stop()
        return none[0], bad[0], expired[0]

    assert asyncio.run(run()) == (401, 401, 401)
    assert _starts(harness) == []


def test_only_a_json_post_is_served(tmp_path):
    harness = Harness(tmp_path, FakeSpawner())

    async def run():
        await harness.start()
        token = sign(harness.private, now=harness.clock.t)
        get = await _warm(harness, token, method="GET")
        plain = await _warm(harness, token, content_type="text/plain")
        await harness.stop()
        return get[0], plain[0]

    assert asyncio.run(run()) == (405, 415)
    assert _starts(harness) == []


def test_a_disabled_tenant_is_refused_and_not_started(tmp_path):
    harness = Harness(tmp_path, FakeSpawner())

    async def run():
        await harness.start()
        token = sign(harness.private, now=harness.clock.t)
        await _warm(harness, token)
        tenant = harness.store.tenant_by_sub(SUB)
        await harness.launcher.stop(tenant.id)
        harness.store.set_status(tenant.id, "disabled")
        status = (await _warm(harness, token))[0]
        await harness.stop()
        return status

    assert asyncio.run(run()) == 403
    assert len(_starts(harness)) == 1


def test_the_running_cap_holds(tmp_path):
    """At the cap, with nothing evictable, a warm-up starts nothing."""
    harness = Harness(tmp_path, FakeSpawner(), max_running=0)

    async def run():
        await harness.start()
        status, _, body = await _warm(harness, sign(harness.private, now=harness.clock.t))
        await harness.stop()
        return status, json.loads(body)

    assert asyncio.run(run()) == (200, {"running": False})
    assert _starts(harness) == []


def test_a_start_that_fails_is_an_answer_not_an_error(tmp_path):
    spawner = FakeSpawner()
    spawner.fail_start = StartFailed("no room")
    harness = Harness(tmp_path, spawner)

    async def run():
        await harness.start()
        status, _, body = await _warm(harness, sign(harness.private, now=harness.clock.t))
        await harness.stop()
        return status, json.loads(body)

    assert asyncio.run(run()) == (200, {"running": False})
