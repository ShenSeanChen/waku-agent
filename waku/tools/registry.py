"""Tool registry — the 'Agentic Tools' box on the whiteboard.

A tool is three things: a name+description the model reads, a JSON schema for
its arguments, and a Python function that runs. That's it. (Registry pattern
adapted from launch-agentic-rag's app/agents/tools/registry.py.)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict[str, Any]
    fn: Callable[..., str]  # tools return a string the model observes
    # A long-running tool can opt in to STREAM progress while it works: set
    # wants_notify=True and accept a `_notify(kind, event)` keyword. The loop's
    # observer is passed through, so gateways/traces see inside the tool
    # (delegate_task uses this to relay pi's live events). The underscore keeps
    # it out of the model-facing schema — the model never supplies it.
    wants_notify: bool = False
    # A tool from an MCP server may declare `readOnlyHint` in its annotations.
    # Under `waku serve` such a tool runs without the owner's yes; any other
    # tool the approval table does not know asks (spec 024, decision 6).
    read_only: bool = False
    # For a tool from an MCP server: (the server's name in mcp.json, the
    # tool's own name there). The approval rules of spec 025 read it: which
    # connector a tool belongs to decides whether it asks.
    mcp: tuple[str, str] | None = None

    def to_api(self) -> dict[str, Any]:
        """The shape the Messages API expects in its `tools=` parameter."""
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.input_schema,
        }


class ToolRegistry:
    """Every tool Waku can call, and which of them the model is shown.

    A tool can be registered *on demand* under a group, one group per
    connected service (spec 039 F2). Its schema is not sent until the model
    calls `load_tools` with that group, and then only for the rest of the
    turn. On 2026-11-30 the tools of four connected services were 91% of
    every hosted call's 136,785-token prefix, whether the question needed
    them or not; Notion's 77 alone were 67%."""

    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}
        self._groups: dict[str, str] = {}      # tool name -> its on-demand group
        self._loaded: set[str] = set()         # groups loaded in this turn

    def register(self, tool: Tool, on_demand: str = "") -> None:
        self._tools[tool.name] = tool
        if on_demand:
            self._groups[tool.name] = on_demand
        else:
            self._groups.pop(tool.name, None)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        """Every registered tool, in registration order, shown or not."""
        return list(self._tools.values())

    def visible(self) -> list[Tool]:
        """The tools the model is shown now: every tool not on demand, and
        those of the groups loaded in this turn."""
        return [t for name, t in self._tools.items()
                if self._groups.get(name, "") in ("", *self._loaded)]

    def schemas(self) -> list[dict[str, Any]]:
        return [t.to_api() for t in self.visible()]

    def groups(self) -> dict[str, list[str]]:
        """Each on-demand group and the names of its tools."""
        out: dict[str, list[str]] = {}
        for name, group in self._groups.items():
            out.setdefault(group, []).append(name)
        return out

    def load(self, group: str) -> list[Tool]:
        """Show a group's tools for the rest of this turn. Returns them."""
        if group not in self.groups():
            return []
        self._loaded.add(group)
        return [self._tools[name] for name in self.groups()[group]]

    def new_turn(self) -> None:
        """Hide every on-demand group again, so a turn starts with the
        smallest prompt and a prompt-cache prefix that does not change."""
        self._loaded.clear()

    def execute(self, name: str, args: dict[str, Any], notify=None) -> str:
        """Run one tool call safely: the model observes errors as text instead
        of crashing the loop (execute_tool_safely pattern)."""
        tool = self._tools.get(name)
        if tool is None:
            return f"Error: unknown tool '{name}'"
        group = self._groups.get(name, "")
        if group and group not in self._loaded:
            return f"Error: '{name}' is not loaded. Call load_tools with service '{group}' first."
        try:
            if tool.wants_notify:
                return tool.fn(**args, _notify=notify or (lambda kind, ev: None))
            return tool.fn(**args)
        except Exception as exc:  # surface, don't crash — the model can retry
            return f"Error running {name}: {exc}"
