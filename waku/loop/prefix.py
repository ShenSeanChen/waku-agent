"""What one model call carries before the person's question, part by part.

Spec 039 F1. On hosted Waku every loop call read a cached prefix of 136,785
tokens (measured 2026-11-27), three times what anyone had guessed, and no
log said which part was the large one. This module counts each part, so the
next cut is made where the size is.

The parts, in the order Anthropic renders them:

  tools     every tool sent on this call: its name, description and input
            schema, grouped by where it comes from (Waku's own, or one MCP
            server each). A service's tools that wait for load_tools are
            counted apart, under `on_demand_by_source` (spec 039 F2)
  prefix    the part of the system prompt that does not change from turn to
            turn (SOUL.md, the model line, the harness rules)
  turn      the rest of the system prompt: the time, retrieved memory, skills
  history   the earlier messages and the new one

Sizes are characters of the JSON or text that is sent. A token count needs
the model's own tokenizer, so `approx_tokens` is characters divided by 4 and
is named as an estimate everywhere it is shown. The cached prefix is `tools`
plus `prefix`.
"""

from __future__ import annotations

import json
from typing import Any

BUILT_IN = "built-in"
CHARS_PER_TOKEN = 4


def _chars(value: Any) -> int:
    return len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))


def sizes(tools: Any, stable_prefix: str, system: str, messages: list) -> dict:
    """One record for one turn. `tools` is the ToolRegistry."""
    shown = tools.visible() if hasattr(tools, "visible") else tools.all()
    shown_names = {t.name for t in shown}
    by_source: dict[str, dict[str, int]] = {}
    on_demand: dict[str, dict[str, int]] = {}
    for tool in tools.all():
        source = tool.mcp[0] if tool.mcp else BUILT_IN
        into = by_source if tool.name in shown_names else on_demand
        row = into.setdefault(source, {"count": 0, "chars": 0})
        row["count"] += 1
        row["chars"] += _chars(tool.to_api())
    tool_chars = sum(row["chars"] for row in by_source.values())
    prefix = len(stable_prefix) if system.startswith(stable_prefix) else 0
    parts = {
        "tools": tool_chars,
        "prefix": prefix,
        "turn": len(system) - prefix,
        "history": sum(_chars(m.get("content", "")) for m in messages),
    }
    total = sum(parts.values())
    return {
        "tools_by_source": dict(sorted(by_source.items(), key=lambda kv: -kv[1]["chars"])),
        # spec 039 F2: registered but not sent, until load_tools asks
        "on_demand_by_source": dict(sorted(on_demand.items(), key=lambda kv: -kv[1]["chars"])),
        "chars": parts,
        "cached_chars": parts["tools"] + parts["prefix"],
        "total_chars": total,
        "approx_tokens": round(total / CHARS_PER_TOKEN),
        "approx_cached_tokens": round((parts["tools"] + parts["prefix"]) / CHARS_PER_TOKEN),
    }


def line(record: dict) -> str:
    """The record as one log line a person can read in a container's log."""
    sources = ", ".join(f"{name} {row['count']} tools {row['chars']:,} chars"
                        for name, row in record["tools_by_source"].items())
    waiting = ", ".join(f"{name} {row['count']}" for name, row in
                        record.get("on_demand_by_source", {}).items())
    c = record["chars"]
    return (f"prefix sizes: about {record['approx_cached_tokens']:,} tokens cached "
            f"(estimate, chars/4). tools {c['tools']:,} chars [{sources}]; "
            f"prefix {c['prefix']:,}; turn {c['turn']:,}; history {c['history']:,}"
            + (f"; on demand, not sent: {waiting}" if waiting else ""))
