"""The person's Waku Memory credits, from the proxy's side (spec 004 D).

Two calls, both made with the PERSON'S OWN Waku Memory key, so they can only
ever read or charge that person (waku-memory spec 040 D1):

  balance  GET  <api>/agent-usage/balance, cached 60 seconds per key. It
           answers whether the person may still call (`allowed`) and what
           to tell them (`notice`); app.wallet_verdict obeys it before the
           call reaches Anthropic (spec 042).
  charge   POST <api>/agent-usage after a call settles, in the background,
           retried; idempotent on turn_id, so a retry never bills twice.
           The task it returns answers the credits Waku Memory took
           (`charged`), or None when that is not known; the turn receipt
           adds them up (turns.py).

And one report, made the same way (waku-memory spec 117):

  refused  POST <api>/agent-usage/refused, no body, when the proxy refuses a
           call because the person's credits are used up. Waku Memory answers
           204 and records the refusal. Sent once, in the background, never
           retried: a lost report costs one row on an admin chart, and a
           retried one could count one refusal twice.

None of them ever blocks or fails a model call. An unreachable Waku Memory leaves
the $1 cap as the only limit, which is where the free tier started.

A cached balance goes stale the moment this proxy charges the person, and a
turn makes several calls inside one minute. So the wallet remembers every
charge it sent until a balance read that started after Waku Memory took it,
and each Balance it returns says how many credits those charges hold
(`charged_since`). The proxy subtracts them before it lets the next call run.
"""

from __future__ import annotations

import asyncio
import dataclasses
import time
from collections.abc import Callable
from dataclasses import dataclass

import aiohttp

from hosted import log
from hosted.core.client import HEADER, client_name
from hosted.proxy import credits
from hosted.proxy.turns import turn_id

# The chat turn a model call belongs to, as the container sent it (app.py).
CHAT_TURN_HEADER = "X-Waku-Turn"

_LOG = log.get(__name__)
BALANCE_CACHE_SECONDS = 60.0
TIMEOUT_SECONDS = 10
RETRY_DELAYS = (1.0, 4.0, 15.0)
CREDIT_STATES = frozenset({"ok", "low", "empty"})


@dataclass(frozen=True)
class Balance:
    """One answer from /agent-usage/balance.

    `allowed`, `notice` and `state` arrived with waku-memory spec 106. An older
    Waku Memory sends none of them, and each is then None, so the proxy can
    tell "not allowed" from "not said"."""

    plan: str
    credits_left: int
    allowed: bool | None = None
    notice: str | None = None
    state: str | None = None
    # Credits this proxy charged that `credits_left` does not show yet: sent
    # after the balance was read, or still on their way to Waku Memory.
    charged_since: int = 0


@dataclass
class _Sent:
    """One charge this wallet sent, until a balance read includes it."""

    credits: int
    landed_at: float | None = None   # when Waku Memory answered 200


class WakuMemoryWallet:
    def __init__(self, session: aiohttp.ClientSession, api_url: str,
                 now: Callable[[], float] = time.monotonic) -> None:
        self._session = session
        self._api = api_url.rstrip("/")
        self._now = now
        self._balances: dict[str, tuple[float, Balance]] = {}
        self._pending: set[asyncio.Task] = set()
        self._sent: dict[str, list[_Sent]] = {}

    async def balance(self, key: str) -> Balance | None:
        cached = self._balances.get(key)
        if cached is not None and self._now() - cached[0] < BALANCE_CACHE_SECONDS:
            return self._with_sent(key, cached[1])
        started = self._now()
        async with self._session.get(
                f"{self._api}/agent-usage/balance",
                headers={"Authorization": f"Bearer {key}"},
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)) as response:
            if response.status != 200:
                return None
            body = await response.json()
        if not isinstance(body, dict):
            return None
        plan, left = body.get("plan"), body.get("credits_left")
        if not isinstance(plan, str) or not isinstance(left, int) or isinstance(left, bool):
            return None
        allowed, notice, state = body.get("allowed"), body.get("notice"), body.get("state")
        balance = Balance(
            plan=plan, credits_left=left,
            allowed=allowed if isinstance(allowed, bool) else None,
            notice=notice if isinstance(notice, str) and notice.strip() else None,
            state=state if state in CREDIT_STATES else None)
        # A charge Waku Memory took before this read started is in
        # credits_left now; one still on its way, or taken since, is not.
        self._sent[key] = [sent for sent in self._sent.get(key, [])
                           if sent.landed_at is None or sent.landed_at > started]
        # A refusal is not cached: a person who just bought credits must not
        # stay refused for the rest of the cache window (review, 2026-11-26).
        if balance.allowed is not False:
            self._balances[key] = (started, balance)
        return self._with_sent(key, balance)

    def _with_sent(self, key: str, balance: Balance) -> Balance:
        held = sum(sent.credits for sent in self._sent.get(key, []))
        return dataclasses.replace(balance, charged_since=held)

    def charge(self, key: str, *, turn_id: str, model: str, usd: float,
               client: str = "", chat_turn: str = "") -> asyncio.Task:
        # Counted against the balance from this moment, before the POST has
        # even started, so the person's next call cannot spend these credits.
        sent = _Sent(credits.to_credits(usd))
        self._sent.setdefault(key, []).append(sent)
        task = asyncio.get_running_loop().create_task(
            self._charge(key, {"turn_id": turn_id, "model": model, "usd": round(usd, 6)}, sent,
                         client_name(client), chat_turn))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        return task

    def refused(self, key: str, *, client: str = "") -> asyncio.Task:
        """Tell Waku Memory the person was refused for credits, in the
        background. The refusal the person gets never waits for this."""
        task = asyncio.get_running_loop().create_task(self._refused(key, client_name(client)))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)
        return task

    async def _refused(self, key: str, client: str) -> None:
        headers = {"Authorization": f"Bearer {key}"}
        if client:
            headers[HEADER] = client
        try:
            async with self._session.post(
                    f"{self._api}/agent-usage/refused", headers=headers,
                    timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)) as response:
                if response.status >= 300:
                    _LOG.info("refusal report answered %s", response.status)
        except Exception as exc:   # a report never fails anything
            _LOG.info("refusal report failed: %s", exc)

    def _forget(self, key: str, sent: _Sent) -> None:
        """A charge Waku Memory never took holds no credits."""
        charges = self._sent.get(key, [])
        if sent in charges:
            charges.remove(sent)

    async def _charge(self, key: str, report: dict, sent: _Sent,
                      client: str = "", chat_turn: str = "") -> int | None:
        headers = {"Authorization": f"Bearer {key}"}
        if client:
            # Waku Memory records the usage row's harness from it (spec 108).
            headers[HEADER] = client
        if turn_id(chat_turn):
            # The person's chat turn, so the admin counts messages, not the
            # several model calls one message makes. turn_id above stays the
            # per-call idempotency key. An old Waku Memory ignores the header.
            headers[CHAT_TURN_HEADER] = chat_turn
        for attempt, delay in enumerate((0.0, *RETRY_DELAYS)):
            if delay:
                await asyncio.sleep(delay)
            try:
                async with self._session.post(
                        f"{self._api}/agent-usage", json=report,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS)) as response:
                    if response.status == 200:
                        sent.landed_at = self._now()
                        self._balances.pop(key, None)   # the next read sees the charge
                        try:
                            body = await response.json(content_type=None)
                        except ValueError:
                            body = None
                        return _charged(body)
                    if response.status < 500:
                        _LOG.warning("agent usage %s refused: %s", report["turn_id"],
                                     response.status)
                        self._forget(key, sent)
                        return None
            except (aiohttp.ClientError, TimeoutError) as exc:
                _LOG.info("agent usage %s attempt %s failed: %s",
                          report["turn_id"], attempt + 1, exc)
        _LOG.warning("agent usage %s not charged after retries", report["turn_id"])
        self._forget(key, sent)
        return None


def _charged(body: object) -> int | None:
    """The credits one charge took. A duplicate answers 0 for a charge an
    earlier attempt made, so its number is not known here."""
    if not isinstance(body, dict) or body.get("duplicate"):
        return None
    charged = body.get("charged")
    return charged if isinstance(charged, int) and not isinstance(charged, bool) else None
