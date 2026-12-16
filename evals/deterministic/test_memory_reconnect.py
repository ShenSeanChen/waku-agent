"""A hosted agent that started without Waku Memory connects it later.

2026-12-15: a new member of a team space asked their hosted Waku Agent for
people "in Sean's network". The container's agent is built once, and its
Waku Memory connection had failed at that moment, so it held no memory tools
for the container's whole life. connector_status still said "connected", and
the model went to paid people search. These tests pin the three fixes.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from waku.ops import browser_agent
from waku.runtime.session import team_space_line
from waku.tools import connectors

MEMORY = {"name": "waku_memory", "url": "https://api.waku.one/mcp",
          "auth_env": "WAKU_MEMORY_API_KEY"}


class _Bridge:
    def __init__(self, live: set[str]):
        self.live = live

    def connected(self, server: str) -> bool:
        return server in self.live


def _agent(live: set[str]):
    return SimpleNamespace(mcp_bridge=_Bridge(live))


def _hosted(monkeypatch, agent, ready=frozenset({"waku_memory"})):
    monkeypatch.setenv("WAKU_HOSTED", "1")
    monkeypatch.setattr(connectors, "hosted", lambda: True)
    monkeypatch.setattr(browser_agent, "_agent", agent)
    monkeypatch.setattr(browser_agent, "_connectors", ready)
    monkeypatch.setattr(browser_agent, "_ready_servers", lambda: ready)
    monkeypatch.setattr(browser_agent, "_last_retry", 0.0)
    rebuilt = []
    monkeypatch.setattr(browser_agent, "rebuild", lambda: rebuilt.append(1))
    return rebuilt


def test_an_agent_without_its_waku_memory_session_is_built_again(monkeypatch):
    rebuilt = _hosted(monkeypatch, _agent(set()))
    browser_agent.follow_connectors()
    assert rebuilt == [1]


def test_a_connected_agent_is_left_alone(monkeypatch):
    rebuilt = _hosted(monkeypatch, _agent({"waku_memory"}))
    browser_agent.follow_connectors()
    assert rebuilt == []


def test_a_server_that_stays_down_is_retried_at_most_once_a_minute(monkeypatch):
    rebuilt = _hosted(monkeypatch, _agent(set()))
    browser_agent.follow_connectors()
    browser_agent.follow_connectors()
    assert rebuilt == [1]


def test_an_agent_built_with_no_bridge_at_all_counts_as_missing():
    assert browser_agent.missing_servers(SimpleNamespace(), {"waku_memory"}) == {"waku_memory"}


def test_a_server_not_in_mcp_json_is_never_missing():
    assert browser_agent.missing_servers(_agent(set()), frozenset()) == frozenset()


def _home(tmp_path):
    (tmp_path / "mcp.json").write_text(json.dumps({"servers": [MEMORY]}), encoding="utf-8")
    return tmp_path


def test_status_says_not_connected_when_the_live_session_is_missing(monkeypatch, tmp_path):
    _hosted(monkeypatch, _agent(set()))
    monkeypatch.setattr(connectors, "hosted_offered", lambda: None)
    monkeypatch.setattr(connectors, "hosted_offer_line", lambda offered: "")
    monkeypatch.setattr(connectors, "hosted_mail_lines", lambda offered: [])
    line = connectors.status(_home(tmp_path))
    assert "waku_memory): not connected right now" in line


def test_status_says_connected_when_the_live_session_is_there(monkeypatch, tmp_path):
    _hosted(monkeypatch, _agent({"waku_memory"}))
    monkeypatch.setattr(connectors, "hosted_offered", lambda: None)
    monkeypatch.setattr(connectors, "hosted_offer_line", lambda offered: "")
    monkeypatch.setattr(connectors, "hosted_mail_lines", lambda offered: [])
    line = connectors.status(_home(tmp_path))
    assert "waku_memory): connected." in line


def test_the_prompt_names_team_spaces_and_puts_memory_search_first():
    line = team_space_line("waku_memory_memory_search")
    assert "team space" in line
    assert "waku_memory_memory_search first, before any web or paid tool" in line
