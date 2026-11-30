"""load_tools: a connected service's tools are shown to the model only when
a turn needs them (spec 039 F2).

Every tool Waku registers is sent to the model on every call, and a call
re-sends them all again. On 2026-11-30 one hosted turn carried 190 tool
schemas, 364,931 characters, before the person's words; the tools of Notion,
Linear, GitHub and treg were 91% of it, and Notion's 77 tools alone were 67%.
A question that used none of them paid for all of them.

Waku Memory's tools and Waku's own stay shown, because nearly every turn uses
them. Every other MCP server's tools are registered *on demand*: hidden
until the model calls `load_tools` with that service's name, then shown for
the rest of the turn. The next turn starts hidden again, so the prompt-cache
prefix stays the same from turn to turn.

`WAKU_TOOLS_ON_DEMAND=0` shows every tool on every call, as before.

This is the tool side of what the retrieval gate does for memory: memory is
fetched only when a cheap judge says the question needs it, and a service's
tools are loaded only when the model says the question needs them.
"""

from __future__ import annotations

import os

from waku.tools.registry import Tool, ToolRegistry

NAME = "load_tools"
ENV = "WAKU_TOOLS_ON_DEMAND"
_SUMMARY_CHARS = 90


def enabled() -> bool:
    return os.getenv(ENV, "").strip() != "0"


def _first_line(text: str) -> str:
    line = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return line if len(line) <= _SUMMARY_CHARS else line[:_SUMMARY_CHARS - 1].rstrip() + "…"


def make_tool(registry: ToolRegistry) -> Tool:
    """The one tool that loads a service's tools. Its description names every
    service and how many tools each has; it is built once, so it does not
    change from turn to turn."""
    groups = registry.groups()
    services = ", ".join(f"{name} ({len(tools)} tools)" for name, tools in sorted(groups.items()))

    def load_tools(service: str = "") -> str:
        wanted = (service or "").strip()
        match = next((g for g in registry.groups() if g.lower() == wanted.lower()), None)
        if match is None:
            return (f"No connected service is called '{wanted}'. "
                    f"Connected: {', '.join(sorted(registry.groups()))}.")
        loaded = registry.load(match)
        lines = [f"- {t.name}: {_first_line(t.description)}" for t in loaded]
        return (f"Loaded {len(loaded)} {match} tools for the rest of this turn. "
                "Call them by name now:\n" + "\n".join(lines))

    return Tool(
        name=NAME,
        description=(
            "Load a connected service's tools so you can use them in this turn. "
            f"Connected services: {services}. Their tools are not listed until "
            "you load them. Call this first whenever the request involves one of "
            "these services (reading, searching, creating or changing anything in "
            "it); the tools then stay available until the turn ends."
        ),
        input_schema={
            "type": "object",
            "properties": {"service": {"type": "string", "enum": sorted(groups),
                                       "description": "The service whose tools to load"}},
            "required": ["service"],
        },
        fn=load_tools,
    )
