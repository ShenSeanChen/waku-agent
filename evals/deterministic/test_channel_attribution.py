"""DETERMINISTIC EVAL -- every turn names the channel it came from (waku-memory spec 117).

Waku Memory files each charge and each MCP call under a channel, read from
`X-Waku-Client: <name>/<version>`. The phone apps send it themselves (spec
108, test_client_attribution.py). Here, the channels the agent names, and
the second carrier:

  A. `waku-slack` and `waku-watch` are well-formed names.
  B. turn_client puts the turn's name on the model client and on the MCP
     bridge, and takes it off both when the turn ends, failed or not.
  C. A Slack turn in the always-on worker is `waku-slack/<version>`; any
     other source names nothing.
  D. The MCP bridge sends the name to Waku Memory, and to no other server.
  E. The embedded chat (the page waku.one frames) names itself
     `waku-web/<version>`; the dashboard's own page names nothing.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from waku import __version__
from waku.alwayson import events
from waku.alwayson.worker import AgentRun, Worker, channel_client
from waku.db import connect
from waku.loop.models import TurnTagged, client_name, turn_client
from waku.ops import dashboard

SLACK = f"waku-slack/{__version__}"
STATIC = Path(__file__).resolve().parents[2] / "waku" / "ops" / "static"


class Bridge:
    """The MCP bridge's side of turn_client, nothing else."""

    def __init__(self) -> None:
        self.client_name = ""

    def set_client_name(self, name: str) -> None:
        self.client_name = name


def _agent():
    return SimpleNamespace(client=TurnTagged(SimpleNamespace(api_key="tok")), mcp_bridge=Bridge())


# ---- A. the two new names ----------------------------------------------------

@pytest.mark.parametrize("value", ["waku-slack/0.1.19", "waku-watch/1.0.3"])
def test_slack_and_watch_are_well_formed_names(value):
    from hosted.core.client import client_name as hosted_client_name

    assert client_name(value) == value
    assert hosted_client_name(value) == value


# ---- B. one turn, both carriers ------------------------------------------------

def test_a_turn_labels_the_model_client_and_the_bridge_and_clears_both():
    agent = _agent()
    with turn_client(agent, SLACK) as name:
        assert name == SLACK
        assert (agent.client.client_name, agent.mcp_bridge.client_name) == (SLACK, SLACK)
    assert (agent.client.client_name, agent.mcp_bridge.client_name) == ("", "")


def test_a_failed_turn_still_clears_the_label():
    agent = _agent()
    with pytest.raises(RuntimeError), turn_client(agent, SLACK):
        raise RuntimeError("the model call failed")
    assert (agent.client.client_name, agent.mcp_bridge.client_name) == ("", "")


@pytest.mark.parametrize("value", ["", None, "curl/8.0", "waku-slack/1\r\nX: y"])
def test_a_malformed_name_labels_nothing(value):
    agent = _agent()
    with turn_client(agent, value):
        assert (agent.client.client_name, agent.mcp_bridge.client_name) == ("", "")


def test_an_agent_with_neither_carrier_runs_the_turn_unlabelled():
    """A local provider has no TurnTagged and no Waku Memory has no bridge."""
    agent = SimpleNamespace(client=object(), mcp_bridge=None)
    with turn_client(agent, SLACK) as name:
        assert name == SLACK


def test_the_dashboard_labels_the_bridge_for_its_turn_too(monkeypatch):
    agent, seen = _agent(), []

    def respond(message, observer=None, source="", stream=False):
        seen.append(agent.mcp_bridge.client_name)
        return SimpleNamespace(reply="hi", tool_calls=[], iterations=1)

    agent.respond, agent.settings = respond, SimpleNamespace(model="m", small_model="s")
    monkeypatch.setattr(dashboard, "get_agent", lambda: agent)
    monkeypatch.setattr(dashboard, "maybe_rotate_session", lambda a: None)
    monkeypatch.setattr(dashboard.browser_agent, "follow_connectors", lambda: None)
    dashboard.chat_stream("hello", lambda kind, ev: None, client="waku-web/0.1.19")
    assert seen == ["waku-web/0.1.19"]
    assert agent.mcp_bridge.client_name == ""


# ---- C. the always-on worker -------------------------------------------------

def test_only_a_slack_source_names_the_slack_channel():
    assert channel_client("slack") == SLACK
    assert [channel_client(s) for s in ("telegram", "timer", "github", "approval", "")] == [""] * 5


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKU_OWNER", "slack:U1")
    for name in ("WAKU_OWNER_NAME", "WAKU_APPROVE_ALLOW", "WAKU_APPROVE_ASK", "WAKU_HOSTED"):
        monkeypatch.delenv(name, raising=False)
    connection = connect(tmp_path)
    yield connection
    connection.close()


@pytest.mark.parametrize(("source", "labelled"), [("slack", SLACK), ("telegram", "")])
def test_a_slack_turn_carries_waku_slack_on_its_model_and_memory_calls(conn, tmp_path,
                                                                      source, labelled):
    seen: list[tuple[str, str]] = []

    class Session:
        session_id = f"{source}:1"

    class Agent:
        settings = SimpleNamespace(home=tmp_path)
        session = Session()

        def __init__(self, connection):
            self.conn = connection
            self.client = TurnTagged(SimpleNamespace(api_key="tok"))
            self.mcp_bridge = Bridge()

        def respond(self, text, **kwargs):
            seen.append((self.client.client_name, self.mcp_bridge.client_name))
            return SimpleNamespace(reply="Done.", credits_state=None,
                                   receipt=None, sign_in_notices=[])

    agents: list[Agent] = []

    def factory():
        agents.append(Agent(conn))
        return agents[-1]

    run = AgentRun(factory, log=lambda line: None)
    events.insert(conn, source=source, external_id="1", session_id=f"{source}:1",
                  payload={"text": "Hi", "reply_to": {"chat_id": 1, "channel": "D1"}})
    noon = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
    Worker(conn, run, wait=lambda s: None, now=lambda: noon, log=lambda line: None).step()
    assert seen == [(labelled, labelled)]
    assert (agents[0].client.client_name, agents[0].mcp_bridge.client_name) == ("", "")


# ---- D. the MCP bridge -------------------------------------------------------

def _headers_sent(monkeypatch, tmp_path, spec: dict, label: str) -> list[str | None]:
    """Open `spec`'s streams with the transport stubbed, then send one request
    through the http client the bridge built, with `label` set."""
    pytest.importorskip("mcp", reason="the MCP connector is an optional extra")
    import httpx2
    from mcp.client import streamable_http

    from waku.tools.mcp_client import MCPBridge

    seen: list[str | None] = []
    built: dict = {}

    def handler(request):
        seen.append(request.headers.get("X-Waku-Client"))
        return httpx2.Response(200)

    def make_client(headers=None, auth=None, timeout=None):
        return httpx2.AsyncClient(headers=headers, transport=httpx2.MockTransport(handler))

    @asynccontextmanager
    async def no_session(url, http_client=None, **_):
        built["client"] = http_client
        yield None, None

    monkeypatch.setattr(streamable_http, "create_mcp_http_client", make_client)
    monkeypatch.setattr(streamable_http, "streamable_http_client", no_session)
    bridge = MCPBridge(tmp_path / "mcp.json")

    async def go():
        async with AsyncExitStack() as stack:
            await bridge._open_streams(spec, stack)
            bridge.set_client_name(label)
            await built["client"].post(spec["url"], json={})
            bridge.set_client_name("")
            await built["client"].post(spec["url"], json={})

    asyncio.run(go())
    return seen


def test_waku_memory_hears_the_turns_channel_while_the_turn_runs(monkeypatch, tmp_path):
    spec = {"name": "waku_memory", "url": "https://api.waku.one/mcp"}
    assert _headers_sent(monkeypatch, tmp_path, spec, SLACK) == [SLACK, None]


def test_another_server_is_never_told_the_channel(monkeypatch, tmp_path):
    spec = {"name": "someone_else", "url": "https://mcp.example.test/mcp"}
    assert _headers_sent(monkeypatch, tmp_path, spec, SLACK) == [None, None]


# ---- E. the embedded chat ----------------------------------------------------

def test_the_embedded_chat_is_served_named_as_the_web_console():
    page = dashboard.embed_page(None).decode()
    assert f'data-waku-client="waku-web/{__version__}"' in page
    assert client_name(dashboard.embed_client()) == dashboard.embed_client()
    index = (STATIC / "index.html").read_text(encoding="utf-8")
    assert "data-waku-client" not in index


NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize(("named", "sent"), [("waku-web/0.1.19", "waku-web/0.1.19"), ("", None)])
def test_send_chat_sends_the_pages_name_and_only_that(named, sent):
    source = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
    body = re.search(r"function chatHeaders\(\)\{.*?\n\}", source, re.DOTALL)
    assert body, "render.js lost chatHeaders()"
    script = (f"const document = {{body: {{dataset: {{wakuClient: {named!r}}}}}}};\n"
              f"{body.group(0)}\n"
              "const h = chatHeaders();\n"
              "console.log(JSON.stringify([h['Content-Type'], h['X-Waku-Client'] || null]));")
    out = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == ["application/json", sent]
