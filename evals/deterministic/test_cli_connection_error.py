"""DETERMINISTIC EVAL - a provider we cannot reach reads as one actionable
line in the terminal, not a Python traceback (issue #363).

The retrieval gate already fails open on an APIConnectionError. The main
model call is different: the terminal CLI was the only gateway that let the
SDK's transport error escape as a full traceback. Mirror of
test_out_of_credits.py's terminal case, with a connection failure instead.
"""

from __future__ import annotations

from types import SimpleNamespace

import anthropic
import httpx2
import openai
import pytest

NOTICE = "error: model connection failed; check network or proxy settings and retry"


def _request():
    """A real transport request. Both SDKs' connection/timeout exceptions read
    request.headers at construction time (>3.57), so a bare None breaks on some
    versions — a real httpx2.Request works on every version."""
    return httpx2.Request("POST", "https://api.example.com/v1/chat/completions")


class _DisconnectedAgent:
    def __init__(self, exc, home):
        self.exc = exc
        self.session = SimpleNamespace(session_id="")
        self.settings = SimpleNamespace(home=home, model="m")
        self.closed = False

    def respond(self, text, **kwargs):
        raise self.exc

    def close(self):
        self.closed = True


def _run_cli(tmp_path, monkeypatch, capsys, exc):
    from rich.console import Console

    from waku import app, config, memory_choice
    from waku.gateway import cli

    agent = _DisconnectedAgent(exc, tmp_path)
    typed = iter(["hello", "this is never read"])
    monkeypatch.setattr(app, "Waku", lambda: agent)
    monkeypatch.setattr(cli, "Waku", lambda: agent)
    monkeypatch.setattr(config, "load_settings", lambda: None)
    monkeypatch.setattr(config, "home_notice", lambda: "")
    monkeypatch.setattr(memory_choice, "maybe_ask", lambda settings: None)
    monkeypatch.setattr(cli, "console", Console(width=400, force_terminal=False))
    monkeypatch.setattr(cli.console, "input", lambda prompt: next(typed))

    with pytest.raises(SystemExit) as stopped:
        cli.main()
    return stopped.value, capsys.readouterr().out, agent


@pytest.mark.parametrize(
    "exc",
    [
        openai.APIConnectionError(request=_request()),
        openai.APITimeoutError(request=_request()),
        anthropic.APIConnectionError(request=_request()),
        anthropic.APITimeoutError(request=_request()),
    ],
)
def test_a_provider_we_cannot_reach_reads_as_one_line_and_exits_non_zero(
    tmp_path, monkeypatch, capsys, exc
):
    stopped, out, agent = _run_cli(tmp_path, monkeypatch, capsys, exc)

    assert stopped.code == 1
    assert NOTICE in out
    assert "Traceback" not in out
    assert "httpx" not in out  # no HTTP client internals in the terminal
    assert agent.closed


def test_only_a_transport_failure_is_a_connection_notice():
    from waku.loop.agent import connection_notice

    for exc in (
        openai.APIConnectionError(request=_request()),
        openai.APITimeoutError(request=_request()),
        anthropic.APIConnectionError(request=_request()),
        anthropic.APITimeoutError(request=_request()),
    ):
        assert connection_notice(exc).startswith(NOTICE)
    # A refusal, a bad key, a bug in Waku: none of these is "check the network".
    assert connection_notice(RuntimeError("model is down")) is None
    assert connection_notice(ValueError("credits_used_up")) is None
