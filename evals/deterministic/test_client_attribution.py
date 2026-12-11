"""DETERMINISTIC EVAL -- which app a hosted chat turn came from (waku-memory spec 108).

The phone sends `X-Waku-Client: waku-ios/1.2.2`; the gateway passes it to the
container only when well-formed (hosted/gateway/forward.py). Here, the
container's half: the dashboard's /api/chat/stream puts it on the
`waku-platform` client for that one turn, every model call carries it to the
metering proxy, and it is cleared when the turn ends. Anything malformed is
dropped. Attribution only: nothing else reads it.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from waku.loop.models import CLIENT_HEADER, TurnTagged, client_name
from waku.ops import dashboard


class _Messages:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs.get("extra_headers") or {})
        return "ok"


def _tagged() -> tuple[TurnTagged, _Messages]:
    messages = _Messages()
    return TurnTagged(SimpleNamespace(api_key="tok", messages=messages)), messages


@pytest.mark.parametrize(("value", "kept"), [
    ("waku-ios/1.2.2", "waku-ios/1.2.2"),
    ("waku-android/2.0.0-beta.1", "waku-android/2.0.0-beta.1"),
    ("waku-web/3f9c2ab", "waku-web/3f9c2ab"),
    ("waku-slack/0.1.19", "waku-slack/0.1.19"),   # spec 117
    ("waku-watch/1.0", "waku-watch/1.0"),         # spec 117
    ("", ""),
    (None, ""),
    ("waku-mac/1.0", ""),
    ("Waku-iOS/1.2.2", ""),
    ("waku-ios/", ""),
    ("waku-ios/" + "9" * 41, ""),
    ("waku-ios/1.2.2\r\nX-Evil: 1", ""),
    ("waku-ios/1.2 2", ""),
])
def test_only_the_exact_shape_is_kept(value, kept):
    assert client_name(value) == kept


def _agent(client):
    seen: list[str] = []

    def respond(message, observer=None, source="", stream=False):
        seen.append(client.client_name)
        client.messages.create(model="m", max_tokens=1, messages=[])
        return SimpleNamespace(reply="hi", tool_calls=[], iterations=1)

    settings = SimpleNamespace(model="m", small_model="s")
    return SimpleNamespace(client=client, respond=respond, settings=settings), seen


def _turn(monkeypatch, client, sent):
    agent, seen = _agent(client)
    monkeypatch.setattr(dashboard, "get_agent", lambda: agent)
    monkeypatch.setattr(dashboard, "maybe_rotate_session", lambda a: None)
    monkeypatch.setattr(dashboard.browser_agent, "follow_connectors", lambda: None)
    dashboard.chat_stream("hello", lambda kind, ev: None, client=sent)
    return seen


def test_a_well_formed_app_name_rides_on_every_model_call_of_that_turn(monkeypatch):
    client, messages = _tagged()
    seen = _turn(monkeypatch, client, "waku-ios/1.2.2")
    assert seen == ["waku-ios/1.2.2"]
    assert messages.calls[0][CLIENT_HEADER] == "waku-ios/1.2.2"
    assert client.client_name == ""   # cleared when the turn ends


@pytest.mark.parametrize("sent", ["", "curl/8.0", "waku-ios/1.2.2\r\nX: y"])
def test_a_missing_or_malformed_name_sends_no_header(monkeypatch, sent):
    client, messages = _tagged()
    _turn(monkeypatch, client, sent)
    assert CLIENT_HEADER not in messages.calls[0]
    assert client.client_name == ""


def test_a_later_turn_without_the_header_is_not_labelled_by_the_earlier_one(monkeypatch):
    client, messages = _tagged()
    _turn(monkeypatch, client, "waku-ios/1.2.2")
    _turn(monkeypatch, client, "")
    assert [CLIENT_HEADER in h for h in messages.calls] == [True, False]
