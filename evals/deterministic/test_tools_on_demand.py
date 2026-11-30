"""DETERMINISTIC EVAL — a connected service's tools are sent only when a turn needs them.

Spec 039 F2. On 2026-11-30 one hosted turn sent 190 tool schemas, 364,931
characters, before the person's words; Notion, Linear, GitHub and treg were
91% of it. Every other MCP server's tools now wait behind `load_tools`: the
model sees one tool that names each service, loads the one a request needs,
and uses its tools for the rest of the turn. The next turn starts hidden
again. Waku Memory's tools and Waku's own are always shown.

The acceptance this spec set: a question that needs a vendor tool still gets
it. `test_a_question_that_needs_notion_still_reaches_its_tool` plays that
turn through the real loop.
"""

from __future__ import annotations

import json

import pytest

from evals.helpers import ScriptedClient, make_waku, response, text_block, tool_block
from waku.loop import prefix
from waku.loop.agent import run_loop
from waku.tools import build_registry, mcp_client, on_demand
from waku.tools.registry import Tool, ToolRegistry


def _tool(name: str, description: str = "does a thing", calls: list | None = None, mcp=None) -> Tool:
    return Tool(name=name, description=description,
                input_schema={"type": "object", "properties": {}},
                fn=lambda **_: (calls.append(name) if calls is not None else None) or f"{name} ran",
                mcp=mcp)


def _registry(calls: list | None = None) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(_tool("search_web", calls=calls))
    registry.register(_tool("waku_memory_memory_search", calls=calls, mcp=("waku_memory", "memory.search")))
    registry.register(_tool("notion_search", "Search the workspace.\nLong detail.", calls,
                            ("notion", "search")), on_demand="notion")
    registry.register(_tool("notion_create_page", "Create a page.", calls, ("notion", "create-page")),
                      on_demand="notion")
    registry.register(_tool("linear_list_issues", "List issues.", calls, ("linear", "list_issues")),
                      on_demand="linear")
    registry.register(on_demand.make_tool(registry))
    return registry


def _names(registry: ToolRegistry) -> set[str]:
    return {s["name"] for s in registry.schemas()}


def test_a_services_tools_are_hidden_until_loaded():
    registry = _registry()
    assert _names(registry) == {"search_web", "waku_memory_memory_search", "load_tools"}
    registry.load("notion")
    assert {"notion_search", "notion_create_page"} <= _names(registry)
    assert "linear_list_issues" not in _names(registry), "only the service asked for"


def test_a_new_turn_hides_them_again():
    registry = _registry()
    registry.load("notion")
    registry.new_turn()
    assert "notion_search" not in _names(registry)


def test_an_unloaded_tool_is_refused_with_the_way_to_load_it():
    calls: list = []
    registry = _registry(calls)
    answer = registry.execute("notion_search", {})
    assert "load_tools" in answer and "'notion'" in answer and calls == []
    registry.load("notion")
    registry.execute("notion_search", {})
    assert calls == ["notion_search"]


def test_load_tools_names_every_service_and_its_count():
    tool = _registry().get("load_tools")
    assert "linear (1 tools)" in tool.description and "notion (2 tools)" in tool.description
    assert tool.input_schema["properties"]["service"]["enum"] == ["linear", "notion"]


def test_load_tools_lists_what_it_loaded_and_takes_any_case():
    registry = _registry()
    answer = registry.get("load_tools").fn(service="Notion")
    assert answer.startswith("Loaded 2 notion tools")
    assert "- notion_search: Search the workspace." in answer and "Long detail" not in answer
    assert "No connected service is called 'jira'" in registry.get("load_tools").fn(service="jira")


def test_a_question_that_needs_notion_still_reaches_its_tool():
    calls: list = []
    registry = _registry(calls)
    seen_tools: list[set[str]] = []

    class Recording(ScriptedClient):
        def _create(self, **kwargs):
            seen_tools.append({t["name"] for t in kwargs["tools"]})
            return self._script.pop(0)

    client = Recording([
        response([tool_block("load_tools", {"service": "notion"}, "tu_1")], "tool_use"),
        response([tool_block("notion_search", {}, "tu_2")], "tool_use"),
        response([text_block("Found it in Notion.")], "end_turn"),
    ])
    result = run_loop(client, "m", "Soul.", [{"role": "user", "content": "find the launch plan in notion"}],
                      registry, max_iterations=5)
    assert result.reply == "Found it in Notion."
    assert "notion_search" not in seen_tools[0], "the first call carries no Notion schema"
    assert "notion_search" in seen_tools[1], "the call after load_tools does"
    assert calls == ["notion_search"]


def test_the_prefix_record_counts_waiting_tools_apart():
    registry = _registry()
    record = prefix.sizes(registry, "", "", [])
    assert "notion" not in record["tools_by_source"]
    assert record["on_demand_by_source"]["notion"]["count"] == 2
    assert "on demand, not sent: notion 2, linear 1" in prefix.line(record)


@pytest.fixture
def built(tmp_path, monkeypatch):
    from evals.helpers import ScriptedClient as _Client

    home = tmp_path / "home"
    app = make_waku(home, client=_Client([]))
    (home / "mcp.json").write_text(json.dumps({"servers": [
        {"name": "waku_memory", "url": "https://memory.example/mcp"},
        {"name": "notion", "url": "https://mcp.notion.com/mcp"}]}), encoding="utf-8")

    async def connect_all(self, servers):
        return {"waku_memory": [{"name": "memory.search", "description": "search", "inputSchema": None,
                                 "readOnly": True}],
                "notion": [{"name": "search", "description": "search notion", "inputSchema": None,
                            "readOnly": True}]}

    monkeypatch.setattr(mcp_client.MCPBridge, "_connect_all", connect_all)
    monkeypatch.setattr(mcp_client.MCPBridge, "_deadline", lambda self, servers: 5.0)
    monkeypatch.delenv("WAKU_HOSTED", raising=False)

    def make():
        registry = build_registry(app.conn, app.settings)
        names = {s["name"] for s in registry.schemas()}
        registry.mcp_bridge.close()
        return names
    return make


def test_build_registry_puts_other_services_behind_load_tools(built, monkeypatch):
    monkeypatch.delenv(on_demand.ENV, raising=False)
    names = built()
    assert "waku_memory_memory_search" in names, "Waku Memory is always shown"
    assert "load_tools" in names
    assert not any(n.startswith("notion") for n in names)


def test_the_switch_shows_every_tool_as_before(built, monkeypatch):
    monkeypatch.setenv(on_demand.ENV, "0")
    names = built()
    assert any(n.startswith("notion") for n in names) and "load_tools" not in names


def test_a_turn_starts_with_nothing_loaded():
    from pathlib import Path

    app = (Path(__file__).resolve().parents[2] / "waku" / "app.py").read_text(encoding="utf-8")
    start = app.index("with self.tracer.turn(user_message):")
    assert "self.tools.new_turn()" in app[start:start + 400]
