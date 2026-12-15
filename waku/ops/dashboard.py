"""Dashboard — every pillar on one local page. Zero new dependencies.

    make dashboard        # → http://localhost:7777

One stdlib HTTP server reading the files Waku already writes:
  loop + harness   traces/*.jsonl   (turns, gate decisions, tool calls, tokens)
  memory           state.db         (facts, episodes, chat log, consolidation)
  tools            state.db + calendar.ics + outbox/
  eval             eval_report.json (written by `make gate`)

The overview mirrors the architecture diagram — every box is clickable and
opens that section's live data. The chat dock is a real gateway: type (or speak)
a message and watch the same harness (gate, loop, tools, memory) that the CLI/
voice/telegram gateways drive light up in the browser as it runs.

The frontend is plain static files (static/index.html + style.css + app.js)
served as-is — no build step, no framework. This file is just the server + API.
Bound to 127.0.0.1 unless WAKU_DASHBOARD_HOST says otherwise, which warns.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from waku.alwayson import handover
from waku.config import load_settings
from waku.db import connect
from waku.integrations import (
    apply_integration,
    apply_provider,
    apply_provider_disabled,
    list_connections,
    list_providers,
    test_integration,
)
from waku.key_locations import model_key_locations
from waku.loop.agent import credits_notice, error_text
from waku.loop.models import CLIENT_HEADER, models_for, turn_client
from waku.memory import tool_note
from waku.memory_choice import card as memory_choice_card
from waku.ops import browser_agent, commands, compare_history
from waku.ops.arena import (
    compare_clear,
    compare_delete_run,
    compare_regrade,
    compare_stream,
    history_response,
)
from waku.ops.batch_eval import batch_action
from waku.ops.browser_agent import agent_lock, dash_session, get_agent, maybe_rotate_session
from waku.ops.catalog import list_models
from waku.ops.pricing import price_for, usage_summary
from waku.ops.settings_api import apply_settings, pin_action, settings_info
from waku.ops.tracing import TraceEncodingError, iter_trace_lines
from waku.tools import treg

PORT = 7777
# The frontend lives in its own files (static/index.html + style.css + app.js),
# served as-is by this stdlib server — no build step, no framework. Edit those
# to change the UI; edit this file to change the server/API.
STATIC = Path(__file__).resolve().parent / "static"


_URL = re.compile(r"https?://[^\s)\]]*[^\s)\].,;:!?]")


def failure_event(exc: BaseException) -> dict:
    """The "done" event for a turn that raised.

    A refusal because the person's Waku credits ran out (spec 042) is not an
    error to them: it is a sentence that says what to do, with the address
    to do it at. It arrives as `notice`, its address written as a Markdown
    link so the chat draws one, and the chat shows it as the reply instead of
    "Error: ...". Anything else stays `error`."""
    notice = credits_notice(exc)
    if notice:
        return {"notice": _URL.sub(lambda m: f"[{m.group(0)}]({m.group(0)})", notice)}
    return {"error": error_text(exc)}


def chat(message: str) -> dict:
    """One turn, one JSON result — the non-streaming door to the same room.

    The dashboard itself uses /api/chat/stream; this exists for scripts and for
    `curl`. It deliberately does NOT reimplement the turn: it drives chat_stream
    and keeps the final "done" payload, because the two used to be separate
    copies of the same 25 lines and had already drifted (the streaming one
    reported which model answered, this one didn't). One implementation means
    they cannot disagree again.
    """
    final: dict = {}

    def collect_done(kind: str, ev: dict) -> None:
        if kind == "done":
            final.update(ev)

    chat_stream(message, collect_done)
    return final


def chat_stream(message: str, emit, client: str = "") -> None:
    """Run one turn, calling emit(kind, event) for every harness event AS it
    happens — gate decision, tool calls, and the reply text token by token —
    so the browser can show thinking stream in (like the CLI/voice do). Ends
    with a 'done' event carrying the final structured result.

    A leading slash calls a graph workflow BY NAME instead of running a turn.
    Both doors end in the same 'done' event, so the chat renders the answer the
    same way whether the harness routed it or you named the shape yourself.

    Spec 039 E2: the first event is `thinking`, sent before the agent is
    built or the agent lock is taken, so a client can draw a status line
    within a second of sending. A client that does not know the kind
    ignores it."""
    emit("thinking", {})
    command = commands.parse(message)
    if command is not None:
        _run_command(command, emit)
        return

    events: list[dict] = []

    def observer(kind, ev):
        if kind in ("gate", "consolidation", "route", "triage", "slot", "report"):
            events.append({"kind": kind, **ev})
        emit(kind, ev)

    # Hosted Waku: a connector the person just signed in to has its tools in
    # this answer (spec 029).
    browser_agent.follow_connectors()
    with agent_lock:
        agent = get_agent()
        maybe_rotate_session(agent)
        start = datetime.now(UTC)
        # The app this turn came from rides on every model call to the
        # waku-platform proxy (waku-memory spec 108) and on every request to
        # Waku Memory's MCP endpoint (spec 117), for attribution only.
        with turn_client(agent, client):
            result = agent.respond(message, observer=observer, source="dashboard", stream=True)
        latency_ms = int((datetime.now(UTC) - start).total_seconds() * 1000)

    gate = next((e for e in events if e["kind"] == "gate"), None)
    cons = next((e for e in events if e["kind"] == "consolidation"), None)
    route = next((e for e in events if e["kind"] == "route"), None)
    triage = next((e for e in events if e["kind"] == "triage"), None)
    slot = next((e for e in events if e["kind"] == "slot"), None)
    report = next((e for e in events if e["kind"] == "report"), None)
    quick = bool(route) and route.get("target") == "quick_reply"
    emit("done", {
        "reply": result.reply,
        "gate": {"decision": gate["decision"], "reason": gate.get("reason")} if gate else None,
        "graph": ({"workflow": route.get("workflow", "triage"),
                   "route": "quick" if quick else "full",
                   "reason": (triage or {}).get("reason", "")} if route else None),
        # Spec 009 A: the Waku Memory searches run before a research turn come
        # first, as the cards they were while the turn streamed.
        "tools": [{"tool": c["tool"], "args": c["args"], "output": c["output"],
                   "status": "denied" if c.get("denied") else _tool_status(c["output"]),
                   "summary": (c["output"] or "").split(". ")[0][:120],
                   **({"read_first": True} if c.get("read_first") else {})}
                  for c in [*getattr(result, "read_first", []), *result.tool_calls]],
        # ... and what they found: the turn's Used list
        "used": getattr(result, "used", []),
        "consolidation": ({"new_facts": cons["new_facts"], "kept": cons.get("kept", [])}
                          if cons else None),
        # Spec 005: how many retrieved memories Jev let into the prompt.
        "slot": ({"kept": sum(1 for v in slot["verdicts"] if v["kept"]),
                  "total": len(slot["verdicts"])} if slot else None),
        # Spec 007: the research report this turn saved to Waku Memory, for
        # the chat's card. Also sent as its own `report` event, before this one.
        "report": ({k: v for k, v in report.items() if k != "kind"} if report else None),
        "iterations": result.iterations,
        "latency_ms": latency_ms,
        # which brain answered — shown per card; a quick graph turn was the small model
        "model": agent.settings.small_model if quick else agent.settings.model,
        # Spec 011: the turn's receipt, the same object the chat log keeps in
        # meta.receipt, so a reopened thread draws the same line
        "receipt": getattr(result, "receipt", None),
        # Spec 021: the lines a plugin's hooks asked to show the person
        "notices": getattr(result, "notices", []),
    })


# A NAME -> runner table, never a dynamic import of whatever the browser sent.
# "run the workflow the client named" is one careless refactor away from "import
# and call whatever string arrives", so the indirection is a dict on purpose.
def WORKFLOW_RUNNERS() -> dict[str, str]:  # noqa: N802 — reads as a table
    """Discovered, not hand-listed. A hardcoded table and a slash-command list
    are two registries of the same fact, and they drift."""
    return commands.discover()


def graph_stream(payload: dict, emit) -> None:
    """Run a graph workflow, streaming its node events as SSE.

    Only the engine's own events go out — graph_start / node_start / node_end /
    route / graph_end. They already carry `workflow` and `node`, which is all a
    card needs, and they carry no node OUTPUT, so a digest can never leak into
    a frame. Unlike the Arena this needs no lock of its own: run_graph already
    serialises notify() behind one (engine.py), so events arrive whole.
    """
    name = (payload.get("workflow") or "").strip()
    target = WORKFLOW_RUNNERS().get(name)
    if target is None:
        emit("done", {"error": f"unknown workflow '{name}'"})
        return
    module_name, _, fn_name = target.partition(":")
    try:
        import importlib

        run = getattr(importlib.import_module(module_name), fn_name)
        state = run(observer=lambda kind, ev: emit(kind, ev))
        emit("done", {
            "workflow": name,
            "digest": (state.get("digest") or "")[:4000],
            "draft_path": state.get("draft_path", ""),
            "errors": state.get("errors") or {},
        })
    except Exception as exc:
        # Includes GraphStateCollision, which run_graph raises OUT (unlike node
        # errors) — better shown in the card than dropped on the floor.
        emit("done", failure_event(exc))


def _run_command(command: tuple[str, str], emit) -> None:
    """Handle `/name` from the chat box.

    The node events go out exactly as the engine emits them, so the topology
    chart animates from the same trace poll that animates a normal turn — a
    named workflow lights the picture as readily as a routed one.
    """
    name, arg = command
    start = datetime.now(UTC)
    if name == "connect":
        # Signing in opens YOUR browser and waits for you to click Allow. The
        # dashboard runs on your machine, so it does that in-process: no shell,
        # no terminal. ThreadingHTTPServer keeps the wait to this one request.
        from waku.config import load_settings
        from waku.connect import connect as connect_integration
        from waku.connect import usage as connect_usage

        reply = connect_integration(arg, load_settings().home) if arg else connect_usage()
        emit("done", {"reply": reply, "tools": [], "iterations": 0, "latency_ms": 0, "gate": None})
        return
    if name == "plugin":
        # Spec 021 B3: an install previews what the plugin brings, and the
        # person sends the command again with --yes. A hosted container's
        # servers are set at sign-in, so it refuses every /plugin command.
        from waku.config import load_settings
        from waku.plugins.cli import chat as plugin_chat

        settings = load_settings()
        reply = plugin_chat(arg, settings.home, hosted=settings.provider == "waku-platform")
        emit("done", {"reply": reply, "tools": [], "iterations": 0, "latency_ms": 0, "gate": None})
        return
    if name in ("graphs", "help", "?"):
        emit("done", {"reply": commands.describe(), "tools": [], "iterations": 0,
                      "latency_ms": 0, "gate": None})
        return
    try:
        state = commands.run(name, emit, arg)
    except Exception as exc:
        emit("done", {"reply": f"`/{name}` failed: {type(exc).__name__}: {exc}",
                      "tools": [], "iterations": 0, "latency_ms": 0, "gate": None})
        return
    if state is None:
        emit("done", {"reply": commands.unknown_reply(name), "tools": [],
                      "iterations": 0, "latency_ms": 0, "gate": None})
        return
    reply = state.get("digest") or "(the workflow produced no text)"
    if state.get("ignored_argument"):
        reply = (f"*`/{name}` takes no input, so \u201c{state['ignored_argument']}\u201d "
                 f"was not used — a fixed shape always fetches the same sources. "
                 f"Ask a normal question to use the loop instead.*\n\n") + reply
    if state.get("draft_path"):
        reply += f"\n\n*saved to `{state['draft_path']}`*"
    for node, err in (state.get("errors") or {}).items():
        reply += f"\n\n*{node}: {err}*"
    emit("done", {
        "reply": reply, "tools": [], "gate": None, "consolidation": None,
        "iterations": 0,
        "latency_ms": int((datetime.now(UTC) - start).total_seconds() * 1000),
        "workflow": name,
    })


def _parse_ts(ts: str):
    try:
        return datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None


def _tool_status(output: str) -> str:
    """Classify a tool result for the UI: ok / warn / error — from the output
    string alone (tools already report honestly, so trust their words)."""
    low = (output or "").lower()
    if "failed" in low or "timed out" in low or low.startswith("error"):
        return "error"
    if "already exists" in low or "not synced" in low or "skipped" in low:
        return "warn"
    return "ok"


# Notion-backed episodes live across the network, so the client AND the result
# are cached with a short TTL — collect() runs on every dashboard auto-refresh
# and must not round-trip to Notion every few seconds (rate limits + latency).
# The sqlite path is a local query and doesn't need this.
_NOTION_EPISODES_TTL = 30.0   # seconds; the page polls ~every 5s
_notion_lock = threading.Lock()
_notion_store = None                       # built once (its constructor calls Notion)
_notion_episodes: tuple[float, list] | None = None   # (fetched_at, items)


def invalidate_notion_cache() -> None:
    """Forget cached Notion clients/results after connection settings change."""
    global _notion_store, _notion_episodes
    with _notion_lock:
        _notion_store = None
        _notion_episodes = None


def _get_notion_store():
    """The ONE NotionEpisodeStore for the whole dashboard process. Its
    constructor round-trips to Notion (data-source resolution), so it's built
    lazily and cached. Callers must hold _notion_lock."""
    global _notion_store
    if _notion_store is None:
        from waku.memory.episodic.notion_store import NotionEpisodeStore

        _notion_store = NotionEpisodeStore()
    return _notion_store


def collect() -> dict:
    """Everything the page shows, in one JSON blob."""
    settings = load_settings()
    info = settings_info()
    settings.ensure_home()
    home = settings.home
    conn = connect(home)

    def rows(sql: str) -> list[dict]:
        return [dict(r) for r in conn.execute(sql).fetchall()]

    def episodes_payload() -> dict:
        """Episodes from the active backend: sqlite (default) or notion.
        A Notion outage must not take down the whole dashboard payload."""
        if settings.episodic_store != "notion":
            return {
                "source": "sqlite",
                "error": "",
                "items": rows(
                    "SELECT id, happened_at, summary FROM episodes ORDER BY happened_at DESC"
                ),
            }
        try:
            global _notion_episodes
            with _notion_lock:
                store = _get_notion_store()
                if _notion_episodes and time.time() - _notion_episodes[0] < _NOTION_EPISODES_TTL:
                    return {"source": "notion", "error": "", "items": _notion_episodes[1]}
                items = store.list()
                _notion_episodes = (time.time(), items)
                return {"source": "notion", "error": "", "items": items}
        except Exception as exc:
            # Degrade gracefully: never take the payload down, and serve the
            # last good fetch if we have one (an outage shouldn't blank the tab).
            stale = _notion_episodes[1] if _notion_episodes else []
            return {"source": "notion", "error": str(exc), "items": stale}

    episodes_data = episodes_payload()

    # --- traces → turns (group events between turn_start and turn_end)
    events = []
    trace_errors = []
    trace_files = sorted((home / "traces").glob("*.jsonl"))
    for path in trace_files:
        try:
            lines = list(iter_trace_lines(path))
        except TraceEncodingError as exc:
            trace_errors.append({"file": path.name, "error": str(exc)})
            continue
        for line in lines:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    turns, current, wake_scans = [], None, []
    for ev in events:
        kind = ev.get("type")
        if kind == "turn_start":
            current = {"user_message": ev.get("user_message"), "ts": ev.get("ts"),
                       "gate": None, "llm_calls": [], "tools": [], "reply": None}
        elif kind == "wake_scan":
            wake_scans.append(ev)
        elif current is not None:
            if kind == "gate":
                current["gate"] = ev
            elif kind == "route":
                current["graph"] = {"workflow": ev.get("workflow"),
                                    "route": "quick" if ev.get("target") == "quick_reply" else "full",
                                    "reason": (current.get("graph") or {}).get("reason", "")}
            elif kind == "triage":
                current.setdefault("graph", {})["reason"] = ev.get("reason", "")
            elif kind == "llm":
                current["llm_calls"].append(ev)
            elif kind == "tool":
                current["tools"].append(ev)
            elif kind == "consolidation":
                current["consolidation"] = ev
            elif kind == "turn_end":
                current["reply"] = ev.get("reply")
                current["iterations"] = ev.get("iterations")
                turns.append(current)
                current = None
    if current is not None:  # a turn that never ended = the smoking gun for hangs
        current["reply"] = "TURN NEVER FINISHED — check for a hang after this point"
        current["unfinished"] = True
        turns.append(current)

    # --- derive per-turn latency + dollar cost (the ops numbers humans feel)
    if settings.base_url or settings.provider == "openrouter":
        list_models()  # warm the per-model price cache (5-min cached fetch)
    price_in, price_out = price_for(settings.provider, settings.model or "")
    for t in turns:
        start, end = _parse_ts(t["ts"]), None
        last = t["llm_calls"][-1]["ts"] if t["llm_calls"] else None
        end = _parse_ts(last)
        t["latency_ms"] = int((end - start).total_seconds() * 1000) if start and end else None
        tin = sum(c.get("usage", {}).get("in", 0) for c in t["llm_calls"])
        tout = sum(c.get("usage", {}).get("out", 0) for c in t["llm_calls"])
        t["cost"] = tin / 1e6 * price_in + tout / 1e6 * price_out
        for x in t["tools"]:
            x["status"] = _tool_status(x.get("output", ""))
            x["summary"] = (x.get("output", "") or "").split(". ")[0][:120]

    latencies = sorted(t["latency_ms"] for t in turns if t["latency_ms"] is not None)
    total_cost = sum(t["cost"] for t in turns)

    def pct(p: float) -> int:
        return latencies[min(len(latencies) - 1, int(len(latencies) * p))] if latencies else 0

    from waku.memory import bundled_skill_dirs
    from waku.memory.procedural.loader import SkillLoader

    skills = [{"name": s.name, "description": s.description, "body": s.body,
               "path": str(s.path),
               # relative path (for reveal) + whether it lives in the editable home dir
               "rel": _rel_to_home(s.path, home),
               "editable": str((home / "skills").resolve()) in str(s.path.resolve())}
              for s in SkillLoader([*bundled_skill_dirs(), home / "skills"]).skills]

    eval_report = None
    report_path = home / "eval_report.json"
    if report_path.exists():
        eval_report = json.loads(report_path.read_text(encoding="utf-8"))

    eval_history = []
    hist_path = home / "eval_runs.jsonl"
    if hist_path.exists():
        for line in hist_path.read_text(encoding="utf-8").splitlines()[-20:]:
            try:
                eval_history.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    eval_history.reverse()

    outbox = [{"name": p.name, "text": p.read_text(encoding="utf-8")[:400]}
              for p in sorted((home / "outbox").glob("*.txt"), reverse=True)[:20]]

    # --- state.db introspection: the actual SQLite tables, so the persistence
    # layer is visible (not just its contents). Table names are hard-coded, so
    # the f-string SQL is safe.
    def table_info(name):
        info = conn.execute(f"PRAGMA table_info({name})").fetchall()
        cols = [r["name"] for r in info]
        types = {r["name"]: r["type"] for r in info}
        count = conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        # up to 200 newest rows so each table has its own scrollable tab
        sample = [dict(r) for r in conn.execute(f"SELECT * FROM {name} ORDER BY rowid DESC LIMIT 200").fetchall()]
        return {"name": name, "columns": cols, "types": types, "count": count, "sample": sample}

    db_path = home / "state.db"
    all_tables = [r["name"] for r in
                  conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").fetchall()]
    db_info = {
        "path": str(db_path.resolve()),
        "size": db_path.stat().st_size if db_path.exists() else 0,
        "tables": [table_info(n) for n in ("calendar_events", "facts", "episodes", "chat_log")],
        "fts": [t for t in all_tables if t.endswith("_fts")],
        "all_tables": all_tables,
    }

    # Peek at the shared agent WITHOUT building one — a page load should never
    # pay for an agent nobody has chatted with yet.
    live = browser_agent.current()

    # --- graph workflows: topology straight from the engine (never hand-drawn,
    # so the picture can't drift) + quick/full split from the trace events
    from waku.graph.workflows.gather import gather_topology
    from waku.graph.workflows.triage import triage_topology
    graph_routes = [e.get("target") for e in events if e.get("type") == "route"]
    # The last few completed runs, newest first. Overview needs this because the
    # two workflows are two different JOBS with different triggers — triage runs
    # itself on every message, gather runs when you ask — so "which chart is
    # relevant right now" is a question only the trace can answer. Rendering a
    # fixed workflow there showed triage forever, seconds after a gather ran.
    graph_runs = [{"workflow": e.get("workflow"), "ms": e.get("ms"),
                   "at": e.get("ts"), "steps": e.get("steps"),
                   "path": e.get("path") or [], "error": e.get("error")}
                  for e in events if e.get("type") == "graph_end"][-8:][::-1]

    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "home": str(home.resolve()),
        "provider": settings.provider,
        "model": info["model"],
        "stats": {
            "turns": len(turns),
            "tool_calls": sum(len(t["tools"]) for t in turns),
            "tool_errors": sum(1 for t in turns for x in t["tools"] if x["status"] == "error"),
            "gate_skips": sum(1 for t in turns if t["gate"] and t["gate"].get("decision") == "skip"),
            "gate_retrieves": sum(1 for t in turns if t["gate"] and t["gate"].get("decision") == "retrieve"),
            "tokens_in": sum(c.get("usage", {}).get("in", 0) for t in turns for c in t["llm_calls"]),
            "tokens_out": sum(c.get("usage", {}).get("out", 0) for t in turns for c in t["llm_calls"]),
            "cost": round(total_cost, 4),
            "latency_avg": int(sum(latencies) / len(latencies)) if latencies else 0,
            "latency_p95": pct(0.95),
            "trace_files": len(trace_files),
        },
        "turns": turns[::-1][:50],
        "wake_scans": wake_scans[::-1][:25],
        # last raw trace lines, so Ops shows traces inline (no folder needed)
        "trace_tail": [{"type": e.get("type"), "ts": e.get("ts"),
                        "detail": (e.get("user_message") or e.get("decision") or e.get("tool")
                                   or e.get("reply") or "")}
                       for e in events[-18:]][::-1],
        "trace_file": (trace_files[-1].name if trace_files else None),
        "trace_errors": trace_errors,
        "facts": rows("SELECT id, subject, content, source, created_at FROM facts ORDER BY id DESC"),
        "episodes": episodes_data["items"],
        "episodes_source": episodes_data["source"],
        "episodes_error": episodes_data["error"],
        "soul": (home / "SOUL.md").read_text(encoding="utf-8") if (home / "SOUL.md").exists() else "",
        "chat_pending": conn.execute("SELECT COUNT(*) FROM chat_log WHERE consolidated=0").fetchone()[0],
        "chat_log": rows("SELECT role, content, consolidated, source, session_id, created_at FROM chat_log ORDER BY id DESC LIMIT 80")[::-1],
        "sessions": session_list(conn),
        "current_session": (live.session.session_id if live is not None else dash_session()),
        "consolidate_every": settings.consolidate_every,
        "calendar": rows('SELECT title, start, "end", attendees, created_at FROM calendar_events ORDER BY start'),
        "outbox": outbox,
        "skills": skills,
        "eval_report": eval_report,
        "eval_history": eval_history,
        "graph": {
            # NOTE: `enabled` gates TRIAGE ONLY — the per-message front door.
            # `waku gather` is a routine you run yourself and ignores this flag
            # entirely, so the UI must not say "off = no graphs run".
            "enabled": settings.graph_workflows,
            "workflows": [triage_topology(), gather_topology()],
            "runs": graph_runs,
            "stats": {"quick": sum(1 for t in graph_routes if t == "quick_reply"),
                      "full": sum(1 for t in graph_routes if t == "full_agent")},
        },
        "db": db_info,
        "settings": info,
        "sign_in": sign_in_cards(),
        "providers": [asdict(view) for view in list_providers()],
        # Where a model key was looked for, for the setup page (spec 013).
        # Paths and yes-or-no only: no value ever enters this payload.
        "key_locations": model_key_locations(),
        # The first-run Waku Memory question (spec 020): {pending, what}.
        "memory_choice": memory_choice_card(settings),
        # What waits (spec 024): timers, calls that wait for a yes, messages.
        "waiting": waiting_data(),
        # The servers a person connected themselves, and adding one (spec 025).
        "connectors": connectors_data(),
        "connections": [asdict(view) for view in list_connections()],
        # MCP servers that sign in on their own page rather than through an
        # .env field (spec 007 E). Files only: no browser, no network.
        "mcp_connections": [treg.card(home)],
        # Whether this dashboard runs in a hosted container (WAKU_HOSTED=1).
        # The page then asks the gateway about Slack (spec 030).
        "hosted": handover.enabled(),
        # The Connections page itself: cards in groups (spec 030).
        "connections_page": connections_page_data(),
        "tools": tools_info(events),
        # The outside memory, for the Memory page's "which memory is which".
        "waku_memory": waku_memory_info(settings),
        "usage": usage_summary(home),
    }


def waiting_data() -> dict:
    """The "Waiting" card (spec 024): the timers that have not fired, the
    calls that wait for a yes, and the messages that are queued or dead. The
    same three lists `waku waiting` prints."""
    from dataclasses import asdict as as_dict

    from waku.alwayson import waiting

    settings = load_settings()
    settings.ensure_home()
    conn = connect(settings.home)
    try:
        found = waiting.listing(conn)
    finally:
        conn.close()
    return {name: [as_dict(item) for item in getattr(found, name)]
            for name in ("timers", "calls", "messages")}


def connectors_data() -> dict:
    """The servers behind the Connections page's cards (spec 025, moved there
    by spec 030): every MCP server Waku would connect,
    with its account and its tool count, and the sign-in link while one
    waits. Reads files and this process's own state; opens nothing."""
    from waku.tools import connectors

    settings = load_settings()
    home = settings.home
    live = browser_agent.current()
    tools = list(live.tools._tools.values()) if live is not None else []
    rows = []
    allowed = connectors.writes_allowed(home)
    for spec in mcp_servers(home):
        row = _mcp_row(home, spec, live, tools)
        # A plugin's server goes when the plugin goes (`waku plugin`).
        row["removable"] = not row["plugin"]
        # The switch of spec 025, decision 4. Waku Memory has none: its
        # tools always run.
        kind = getattr(connectors.connector_of(home, row["name"]), "kind", connectors.OWN)
        row["writes"] = ("allow" if kind == connectors.MEMORY or row["name"] in allowed
                         else "ask")
        row["switch"] = kind != connectors.MEMORY
        # How many of its tools ask first, once an agent has listed them.
        own = [t for t in tools if (getattr(t, "mcp", None) or ("",))[0] == row["name"]]
        row["asks"] = connectors.asking(home, row["name"], own) if own else None
        # Waku Memory and treg each have a card of their own on Connections
        # (spec 030), so their server is not drawn a second time.
        row["own_card"] = kind == connectors.MEMORY or row["name"] == treg.NAME
        row["memory"] = kind == connectors.MEMORY
        rows.append(row)
    waiting = connectors.sign_in_waiting(home)
    # A server counts as a starter connector by its address, never by its name.
    at = {str(spec.get("url", "")).rstrip("/"): str(spec.get("name", ""))
          for spec in reversed(mcp_servers(home)) if spec.get("url")}
    return {
        # The starter list; `server` names the entry of mcp.json at the
        # connector's address, and is empty until somebody adds it.
        "starter": [{"name": entry["name"], "title": entry["title"], "docs": entry["docs"],
                     "added": entry["url"].rstrip("/") in at,
                     "server": at.get(entry["url"].rstrip("/"), "")}
                    for entry in connectors.starter().values()],
        # A hosted container's servers are set when the person signs in, and
        # the hosted gateway blocks the three routes (hosted/core/policy.py).
        # The container is hosted whatever provider its person picked.
        "available": settings.provider != "waku-platform" and not handover.enabled(),
        "servers": rows,
        "sign_in": ({"name": waiting.name, "link": waiting.link}
                    if waiting is not None and waiting.link else None),
    }


def connections_page_data() -> dict:
    """The Connections page (spec 030): every card, in its group, with its
    state and its one button. `waku/ops/connections_page.py` composes it from
    the registry, treg's card, the servers a person connected and Waku
    Memory. Reads files and this process's own state; opens nothing."""
    from waku.ops import connections_page

    settings = load_settings()
    return connections_page.page(
        [asdict(view) for view in list_connections()],
        [treg.card(settings.home)],
        connectors_data(),
        waku_memory_info(settings),
        hosted=handover.enabled())


def connectors_add(payload: dict) -> dict:
    """Add the server a starter button names or the card's field holds, and
    start its sign-in. The card takes a starter name or an address only: a web page that makes Waku run a
    program is the attack spec 025 names, so a command is added from the
    command line."""
    from waku.tools import connectors

    if len(payload) != 1 or set(payload) - {"url", "name"}:
        return {"error": "The card takes a starter name or the address of a server."}
    home = load_settings().ensure_home()
    try:
        if "name" in payload and str(payload["name"]).lower() not in connectors.starter():
            raise connectors.Refused(f"'{payload['name']}' is not on the starter list.")
        _, url, _ = connectors.resolve(str(payload.get("url") or payload.get("name") or ""))
        message = connectors.connect(home, url)
        spec = connectors.find(home, url) or {}
    except connectors.Refused as refused:
        return {"error": str(refused)}
    waiting = connectors.sign_in_waiting(home)
    return {"ok": True, "name": str(spec.get("name", "")), "message": message,
            "link": waiting.link if waiting is not None else None}


def connectors_approve(payload: dict) -> dict:
    """The card's switch: let one connector write without asking, or make
    its writes ask again."""
    from waku.tools import connectors

    name, allow = str(payload.get("name") or ""), payload.get("allow")
    if not isinstance(allow, bool):
        return {"error": "`allow` is true or false."}
    try:
        connectors.set_writes(load_settings().ensure_home(), name, allow)
    except connectors.Refused as refused:
        return {"error": str(refused)}
    return {"ok": True, "name": name, "writes": "allow" if allow else "ask"}


def sign_in_cards() -> list[str]:
    """Spec 038 G: the connectors the chat's top card asks about, by name.
    Empty on hosted Waku, whose connectors sign in at agent.waku.one/setup."""
    from waku.tools import connectors

    if connectors.hosted() or handover.enabled():
        return []
    home = load_settings().home
    return connectors.sign_in_due(home, connectors.needing_sign_in(home))


def connectors_sign_in(payload: dict) -> dict:
    """Sign in on the chat's card or under a reply (spec 038 G): start the
    named server's sign-in and return its link, which the page opens because
    the person pressed the button. A stale token is not trusted: the server
    is asked again, and a refused refresh hands over the link. Once the
    sign-in finishes, the agent is built again so the next turn has the tools."""
    from waku.ops import browser_agent
    from waku.tools import connectors

    name = str(payload.get("name") or "")
    if not name:
        return {"error": "Which connector? Send its name."}

    def after(flow) -> None:
        if flow.ok:
            browser_agent.rebuild()

    try:
        flow = connectors.start_sign_in(load_settings().ensure_home(), name, on_done=after)
    except connectors.Refused as refused:
        return {"error": str(refused)}
    if flow.done.is_set() and flow.ok:
        return {"ok": True, "link": None, "message": f"'{name}' is connected."}
    if flow.link:
        return {"ok": True, "link": flow.link, "message": connectors.link_words(name, flow)}
    return {"error": flow.reason or f"The sign-in to '{name}' did not start. "
                                    f"Run: waku mcp login {name}"}


def connectors_snooze(payload: dict) -> dict:
    """Not now on the chat's sign-in card: quiet for a day (spec 038 G)."""
    from waku.tools import connectors

    name = str(payload.get("name") or "")
    if not name:
        return {"error": "Which connector? Send its name."}
    connectors.snooze_sign_in(load_settings().ensure_home(), name)
    return {"ok": True, "sign_in": sign_in_cards()}


def connectors_remove(payload: dict) -> dict:
    """Remove one server of the card by its name, and its sign-in."""
    from waku.tools import connectors

    name = str(payload.get("name") or "")
    try:
        connectors.remove(load_settings().home, name)
    except connectors.Refused as refused:
        return {"error": str(refused)}
    return {"ok": True, "removed": name}


def waiting_cancel(payload: dict) -> dict:
    """Cancel one row of the "Waiting" card by its id (t3, r7 or m12)."""
    from dataclasses import asdict as as_dict

    from waku.alwayson import waiting

    settings = load_settings()
    settings.ensure_home()
    conn = connect(settings.home)
    try:
        item = waiting.cancel(conn, str(payload.get("id") or ""))
    except waiting.NotWaiting as exc:
        return {"error": str(exc)}
    finally:
        conn.close()
    return {"ok": True, "cancelled": as_dict(item)}


def observability_data(window: str = "7d") -> dict:
    """The Observability page's data (spec 012, `waku/ops/observability.py`).
    A hosted container runs the `waku-platform` provider and ships no
    `evals/`, so the Evals page explains where evals run instead, and shows
    the release record its image was built with when WAKU_RELEASE_FILE names
    one (hosted/image/tenant.Dockerfile sets it)."""
    from waku.ops import observability

    settings = load_settings()
    settings.ensure_home()
    if settings.base_url or settings.provider == "openrouter":
        list_models()  # warm the per-model price cache, as collect() does
    try:   # the model "Judge this turn" would call: the provider's small model
        judge_model = models_for(settings.provider, settings.model or "", settings.small_model or "")[1]
    except Exception:
        judge_model = ""
    return observability.payload(settings.home, provider=settings.provider,
                                 model=settings.model or "", window=window, judge_model=judge_model,
                                 hosted=settings.provider == "waku-platform",
                                 release_file=Path(os.environ["WAKU_RELEASE_FILE"])
                                 if os.environ.get("WAKU_RELEASE_FILE") else None)


def judge_turn(payload: dict) -> dict:
    """POST /api/turn-evals/judge {turn_id} (spec 015): ask the small model of
    the provider in use whether one stored turn's reply answers its question
    and stays grounded in its tool outputs. The turn is read from this home's
    own traces, so a request cannot supply text to judge. On the hosted free
    tier the call goes through the metering proxy and is charged in credits.
    Answers {"score": <the score event>} or {"error": <sentence>}."""
    from waku.ops import turn_evals

    settings = load_settings()
    settings.ensure_home()
    turn_id = payload.get("turn_id") if isinstance(payload, dict) else None
    try:
        client, model, provider = turn_evals.judge_client(settings)
        return {"score": turn_evals.judge_turn(settings.home, turn_id, client, model, provider)}
    except turn_evals.JudgeRefused as exc:
        return {"error": str(exc)}
    except SystemExit as exc:   # get_client's "no key" and "unknown provider" sentences
        return {"error": str(exc)}


def _rel_to_home(path, home) -> str:
    """Path relative to WAKU_HOME if it lives there, else the repo-relative
    'skills/...' path — either way something reveal_path can open."""
    try:
        return str(path.resolve().relative_to(home.resolve()))
    except ValueError:
        return str(path)


def session_list(conn) -> list[dict]:
    """One row per conversation for the chat-history picker: id, its first user
    message (the title), message count, newest first. Sessions are just a
    session_id label on chat_log rows — the same table, no new storage."""
    groups = conn.execute(
        """SELECT session_id, COUNT(*) AS messages, MAX(created_at) AS last_at
           FROM chat_log GROUP BY session_id ORDER BY last_at DESC"""
    ).fetchall()
    out = []
    for g in groups:
        sid = g["session_id"]
        first = conn.execute(
            "SELECT content FROM chat_log WHERE session_id=? AND role='user' ORDER BY id LIMIT 1",
            (sid,),
        ).fetchone()
        last = conn.execute(
            "SELECT role, content FROM chat_log WHERE session_id=? ORDER BY id DESC LIMIT 1", (sid,)
        ).fetchone()
        sources = [r["source"] for r in conn.execute(
            "SELECT DISTINCT source FROM chat_log WHERE session_id=?", (sid,)).fetchall()]
        preview = ""
        if last:
            content = tool_note.strip(last["content"])
            excerpt = content[:80] + ("..." if len(content) > 80 else "")
            preview = ("you: " if last["role"] == "user" else "waku: ") + excerpt
        out.append({"id": sid,
                    "title": (first["content"][:60] if first else "(empty)"),
                    "last": preview,
                    "sources": sources,
                    "messages": g["messages"],
                    "last_at": g["last_at"]})
    return out


# A tool's origin, for grouping in the Tools tab (name → category).
_FLAGSHIP = {"create_event", "list_events", "save_note", "send_message", "schedule_task"}
_SELFMGMT = {"manage_memory", "update_soul", "create_skill"}
_APPLE = {"read_apple_calendar", "read_apple_mail", "create_reminder", "create_note"}
_WEB = {"search_web"}


def _tool_source(name: str, mcp_servers: list[str]) -> str:
    if name in _FLAGSHIP:
        return "flagship"
    if name in _WEB:
        return "web"
    if name in _SELFMGMT:
        return "self-management"
    if name in _APPLE:
        return "apple"
    if any(name.startswith(f"{s}_") for s in mcp_servers):
        return "mcp"
    return "other"


def mcp_servers(home: Path) -> list[dict]:
    """Every MCP server Waku would connect: mcp.json's, then the ones enabled
    plugins bring, merged as the bridge merges them. Reads files, opens
    nothing. Until 2026-11-14 the Tools page read mcp.json alone, so the
    server a plugin brought (Waku Memory, after `waku plugin install`) was
    not listed anywhere and its tools were filed under "Other"."""
    from waku.plugins import store
    from waku.tools.mcp_client import merge

    try:
        config = json.loads((home / "mcp.json").read_text(encoding="utf-8")).get("servers", [])
    except (OSError, ValueError, AttributeError):
        config = []
    try:
        brought = store.servers(home)
    except (OSError, ValueError):
        brought = []
    return merge(config if isinstance(config, list) else [], brought)[0]


def _mcp_row(home: Path, spec: dict, live, tools: list) -> dict:
    """One server as the Connections page lists it. `connected` and `tools` are None
    until a chat turn has built the agent: the page never opens a connection
    of its own."""
    from waku.tools.mcp_cli import _auth_file, _identity

    name = str(spec.get("name", "?"))
    bridge = getattr(live, "mcp_bridge", None) if live is not None else None
    remote = bool(spec.get("url"))
    account = None
    if remote and not spec.get("auth_env") and not spec.get("headers"):
        # a server that signs in on its own page; the line says who, or that
        # nobody has yet
        try:
            account = _identity(_auth_file(home, name))
        except Exception:
            account = None
    return {
        "name": name,
        "address": str(spec.get("url") or f"{spec.get('command', '')} (runs on this machine)").strip(),
        "plugin": str(spec.get("plugin") or ""),
        "connected": bool(bridge.connected(name)) if bridge is not None else None,
        "tools": (sum(1 for t in tools if t.name.startswith(f"{name}_"))
                  if bridge is not None else None),
        "account": account,
        # Spec 038: the agent left it out of its turns because its sign-in
        # lapsed, though a token is still on disk.
        "needs_sign_in": bool(bridge is not None
                              and name in (getattr(bridge, "needs_sign_in", None) or [])),
    }


def hooks_info(home: Path, events: list[dict] | None = None) -> dict:
    """The hooks enabled plugins declare (spec 021), one row per hook, with
    the last time each ran. A hook is a call Waku makes by itself at a fixed
    moment of a turn, so it is listed beside the tools: Observability shows
    each run, and this shows what exists. An event no plugin uses is listed
    too, so the four moments are all visible."""
    from waku.plugins import manifest, store

    try:
        plugins = store.enabled(home)
    except (OSError, ValueError):
        plugins = []
    last: dict[tuple, dict] = {}
    for ev in events or []:
        if ev.get("type") == "hook":
            last[(ev.get("plugin"), ev.get("event"), ev.get("tool"))] = {
                "ok": bool(ev.get("ok")), "duration_ms": ev.get("duration_ms"),
                "ts": ev.get("ts"), "error": (str(ev.get("error"))[:200] if ev.get("error") else None)}
    rows = []
    for event in manifest.EVENTS:
        found = [(p, h) for p in plugins for h in p.hooks.get(event, [])]
        if not found:
            rows.append({"event": event, "plugin": None})
            continue
        for plugin, hook in found:
            tool = str(hook.get("tool") or hook.get("command") or "")
            rows.append({"event": event, "plugin": plugin.name,
                         "kind": str(hook.get("type") or ""),
                         "server": str(hook.get("server") or ""), "tool": tool,
                         "last": last.get((plugin.name, event, tool))})
    return {"rows": rows, "count": sum(1 for r in rows if r["plugin"]),
            # a Claude Code plugin loads here without its hooks (spec 021)
            "skipped": [p.name for p in plugins if p.hooks_skipped]}


def waku_memory_info(settings) -> dict:
    """What the Memory page says about the outside memory: whether Waku
    Memory is connected, as whom, and which of the two ways facts reach it.
    Files only."""
    from waku.memory_choice import already_connected
    from waku.plugins import store
    from waku.tools.mcp_cli import _auth_file, _identity
    from waku.tools.waku_memory import is_waku_memory

    home = settings.home
    try:
        connected = already_connected(home)
    except (OSError, ValueError):
        connected = False
    spec = next((s for s in mcp_servers(home) if is_waku_memory(s)), None)
    account = None
    if spec is not None and not spec.get("auth_env"):
        try:
            account = _identity(_auth_file(home, str(spec.get("name"))))
        except Exception:
            account = None
    try:
        by_plugin = any(is_waku_memory(s) for s in store.servers(home))
    except (OSError, ValueError):
        by_plugin = False
    return {"connected": connected, "account": account, "by_plugin": by_plugin,
            "mode": settings.memory_mode}


def tools_info(events: list[dict] | None = None) -> dict:
    """The agent's available tools, every MCP server it would connect and
    every hook its plugins declare — so the Tools tab shows CAPABILITIES, not
    just the artifacts tool calls produced. Reflects the live agent's registry
    when one exists (exact), else builds a display-only catalog (no MCP
    subprocess is spawned just to render the page). `events` are the trace
    events `data()` already read; a hook's last run comes from them."""
    settings = load_settings()
    settings.ensure_home()
    specs = mcp_servers(settings.home)
    mcp = {"configured": bool(specs), "servers": [str(s.get("name", "?")) for s in specs],
           "live": False, "rows": []}

    catalog = []
    live = browser_agent.current()
    if live is not None:
        mcp["live"] = getattr(live, "mcp_bridge", None) is not None
        tools = list(live.tools._tools.values())
    else:
        # Display-only: same tools minus MCP (building the real registry would
        # start MCP servers, which we don't want on a 5-second poll).
        from waku.memory import Memory
        from waku.tools import calendar, memory_admin, messages, notes, search

        conn = connect(settings.home)
        try:
            # Notion mode: reuse the dashboard's one cached client instead of
            # letting Memory() build a fresh one per poll (issue #20).
            episode_store = None
            if settings.episodic_store == "notion":
                with _notion_lock:
                    episode_store = _get_notion_store()
            mem = Memory(conn, settings, None, episode_store=episode_store)
        except Exception:
            # A misconfigured optional backend (notion/supabase) must not take
            # the dashboard down — drop the memory-admin tools from the
            # display-only catalog instead.
            mem = None
        tools = [calendar.make_tool(
                     conn,
                     settings.home,
                     apple_calendar=settings.apple_calendar,
                     google_calendar=settings.google_calendar,
                     google_calendar_id=settings.google_calendar_id,
                 ),
                 calendar.make_list_tool(conn),
                 notes.make_tool(conn), messages.make_tool(settings.home),
                 search.make_tool(),
                 memory_admin.make_update_soul_tool(settings)]
        if mem is not None:
            tools += [memory_admin.make_manage_memory_tool(mem),
                      memory_admin.make_create_skill_tool(settings, mem)]
        if settings.apple_tools:
            from waku.tools import apple

            tools += apple.make_tools()
        if settings.experimental:
            # Mirror build_registry: without this the catalog LIES after you
            # flip the experimental toggle — delegate_task is missing until the
            # first chat turn builds the real agent, so it looks like the
            # switch did nothing.
            from waku.tools import experimental as experimental_tools

            tools += experimental_tools.make_tools(settings)
    # Where each ability comes from (spec 030): None for a tool that is
    # built in, or the card on the Connections page that controls it.
    from waku.ops import connections_page

    page = connections_page_data()
    servers = connectors_data()
    origin = connections_page.tool_sources([t.name for t in tools], page, servers)
    for t in tools:
        catalog.append({"name": t.name, "description": t.description,
                        "source": _tool_source(t.name, mcp["servers"]),
                        "from": origin[t.name]})
    catalog.sort(key=lambda c: (c["source"], c["name"]))
    from waku.tools.experimental import PLANNED

    mcp["rows"] = [_mcp_row(settings.home, spec, live, tools) for spec in specs]
    return {"catalog": catalog, "mcp": mcp, "hooks": hooks_info(settings.home, events),
            "apple_on": settings.apple_tools,
            # Starter connections nobody connected, listed once on the page.
            "not_connected": connections_page.not_connected(page),
            # What is connected right now, with logos: the page's first row.
            "connected": connections_page.connected(page),
            "planned": PLANNED}   # whiteboard boxes not wired in yet (coming soon)


def run_query(payload: dict) -> dict:
    """A tiny read-only SQL console (the Supabase-editor idea, scoped down).
    Opens state.db in read-only mode so a write can't slip through, and only
    accepts a single SELECT/WITH statement. Caps at 200 rows."""
    sql = (payload.get("sql") or "").strip().rstrip(";").strip()
    if not sql:
        return {"error": "Type a SELECT query."}
    low = sql.lower()
    if not (low.startswith(("select", "with"))):
        return {"error": "Only SELECT (or WITH … SELECT) queries are allowed."}
    if ";" in sql:
        return {"error": "One statement at a time (no semicolons)."}
    import sqlite3

    settings = load_settings()
    settings.ensure_home()
    db = (settings.home / "state.db").resolve()
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        c.row_factory = sqlite3.Row
        cur = c.execute(sql)
        cols = [d[0] for d in cur.description] if cur.description else []
        data = [[str(r[i]) if r[i] is not None else "" for i in range(len(cols))]
                for r in cur.fetchmany(200)]
        c.close()
        return {"columns": cols, "rows": data}
    except sqlite3.Error as exc:
        return {"error": str(exc)}


_whisper = None
_whisper_lock = threading.Lock()


def transcribe_audio(raw: bytes) -> dict:
    """Server-side speech-to-text for the dashboard mic button — the SAME local
    Whisper (`make voice` uses it), so voice works in the browser without any
    cloud. Needs the [voice] extra. Returns {text} or a friendly {error}."""
    if not raw:
        return {"error": "no audio received"}
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return {"error": "voice isn't installed — run: pip install -e '.[voice]'"}
    global _whisper
    import os as _os
    import tempfile

    with _whisper_lock:
        if _whisper is None:
            _whisper = WhisperModel(os.getenv("WAKU_WHISPER_MODEL", "base"), compute_type="int8")
    # the browser sends WAV (PCM) — Whisper/PyAV decode it reliably (WebM/Opus
    # from MediaRecorder often fails to decode).
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
        tmp.write(raw)
    try:
        segments, _ = _whisper.transcribe(tmp.name)
        return {"text": " ".join(s.text for s in segments).strip()}
    except Exception as exc:
        return {"error": f"transcription failed: {exc}"}
    finally:
        try:
            _os.unlink(tmp.name)
        except OSError:
            pass


def _thread_history(conn, sid: str) -> list[dict]:
    """The ONE way to load a thread for the chat dock: role + content + the
    per-turn meta (gate/stats/tools/model) so every card renders in full.
    id '__all__' returns the whole cross-thread timeline (like the Loop tab,
    but as chat). Every history-loading path goes through here so they can't
    drift apart (they used to: 'switch' dropped meta and showed only text)."""
    if sid == "__all__":
        rows = conn.execute(
            "SELECT role, content, meta FROM chat_log ORDER BY id DESC LIMIT 200"
        ).fetchall()[::-1]
    else:
        rows = conn.execute(
            "SELECT role, content, meta FROM chat_log WHERE session_id=? ORDER BY id",
            (sid,),
        ).fetchall()
    # An assistant row's content is the model's record, which ends in a
    # "[tools used: ...]" note (waku/memory/tool_note.py). People read the
    # reply, so the note comes off here, for the dock and for the front door's
    # GET /v1/conversations/<id> alike; render.js's histItem strips it again.
    return [{"role": r["role"],
             "content": tool_note.strip(r["content"]) if r["role"] == "assistant" else r["content"],
             "meta": json.loads(r["meta"]) if r["meta"] else None} for r in rows]


def conversation_list(conn) -> list[dict]:
    """session_list in the shape the front door's GET /v1/conversations
    answers (spec 007 D): id, title, last_at, count. The title is the first
    user message with its whitespace folded, so a multi-line opener reads as
    one line in a list."""
    return [{"id": s["id"], "title": " ".join(s["title"].split()),
             "last_at": s["last_at"], "count": s["messages"]}
            for s in session_list(conn)]


def chat_state() -> dict:
    """What the chat column draws besides the conversation, and nothing else
    (spec 008). The embedded chat reads this instead of /api/data, which
    carries the memory, the traces, the spend and the database: the chat's
    header needs the conversations for History, the current one to restore,
    and the model and pinned models for the picker."""
    settings = load_settings()
    settings.ensure_home()
    conn = connect(settings.home)
    live = browser_agent.current()
    info = settings_info()
    return {"ok": True, "sessions": session_list(conn),
            "current_session": live.session.session_id if live is not None else dash_session(),
            "settings": {k: info.get(k) for k in
                         ("provider", "model", "small_model", "pinned", "disabled_providers")}}


def session_action(payload: dict) -> dict:
    """Chat history control: start a new conversation, switch to a past one, or
    read a conversation's history (read-only, for the live inbox). Sessions live
    in chat_log. "list", "history" and "state" never touch the agent, which is
    why they are also served on GET (the hosted front door's two reads, and
    the embedded chat's header)."""
    action = payload.get("action")
    if action == "state":
        return chat_state()
    if action == "list":
        settings = load_settings()
        settings.ensure_home()
        conn = connect(settings.home)
        live = browser_agent.current()
        return {"ok": True, "conversations": conversation_list(conn),
                "current": live.session.session_id if live is not None else dash_session()}
    if action == "history":
        # read-only view of a conversation — never touches the agent, so the
        # dashboard can poll it live (e.g. to show new Telegram messages arrive).
        settings = load_settings()
        settings.ensure_home()
        conn = connect(settings.home)
        sid = payload.get("id") or "default"
        return {"ok": True, "session_id": sid, "history": _thread_history(conn, sid)}
    with agent_lock:
        agent = get_agent()
        if action == "new":
            sid = datetime.now().strftime("s-%Y%m%d-%H%M%S")
            agent.session.start_new(sid)
            return {"ok": True, "session_id": sid, "history": []}
        if action == "switch":
            sid = payload.get("id") or "default"
            agent.session.switch(sid)
            # Same meta-rich rows as the read-only "history" action, so a
            # switched thread renders its full turn cards (gate/stats/tools/
            # model) — not just the text. (These two paths used to disagree.)
            return {"ok": True, "session_id": sid, "history": _thread_history(agent.conn, sid)}
    return {"error": f"unknown action {action}"}


def _editor_cmd() -> list[str] | None:
    """The user's code editor CLI: $WAKU_EDITOR, then cursor, then code."""

    custom = os.getenv("WAKU_EDITOR")
    if custom and shutil.which(custom):
        return [custom]
    for cli in ("cursor", "code"):
        if shutil.which(cli):
            return [cli]
    return None


def reveal_path(rel: str) -> dict:
    """Open a file/folder under WAKU_HOME — in the user's code editor if one
    is on PATH (cursor/code/$WAKU_EDITOR), otherwise reveal in Finder.
    Restricted to paths inside WAKU_HOME."""
    import subprocess
    import sys

    settings = load_settings()
    settings.ensure_home()
    home = settings.home.resolve()
    target = (home / (rel or ".")).resolve()
    if target != home and home not in target.parents:
        return {"error": "path is outside the .waku home"}
    if not target.exists():
        return {"error": f"not found: {target}"}

    editor = _editor_cmd()
    if editor and target.is_file() and target.suffix != ".db":  # editors choke on sqlite
        subprocess.run([*editor, str(target)], check=False)
        return {"ok": True, "opened_in": editor[0], "path": str(target)}
    if sys.platform != "darwin":
        return {"error": f"no editor found and reveal is macOS-only — the path is {target}"}
    subprocess.run(
        ["open", "-R", str(target)] if target.is_file() else ["open", str(target)],
        check=False,
    )
    return {"ok": True, "revealed": str(target)}


def memory_action(payload: dict) -> dict:
    """Human CRUD on memory from the dashboard: update/delete facts & episodes,
    rewrite SOUL.md. Writes the same sqlite file the agent uses (busy_timeout
    covers contention); changes are live for the next agent turn."""
    from waku.memory.episodic.store import SqliteEpisodeStore
    from waku.memory.semantic.store import SqliteFactStore

    settings = load_settings()
    settings.ensure_home()
    action = payload.get("action")
    if action == "save_soul":
        text = (payload.get("content") or "").strip()
        if not text:
            return {"error": "SOUL cannot be empty"}
        (settings.home / "SOUL.md").write_text(text + "\n", encoding="utf-8")
        return {"ok": True}
    if action == "save_skill":
        # Edit any loaded SKILL.md by hand (same file the agent's create_skill
        # writes) — repo skills and home skills alike. Sandboxed to the two
        # skills folders; validates the frontmatter before writing.
        from pathlib import Path

        from waku.memory import bundled_skill_dirs
        from waku.memory.procedural.loader import _parse_text

        text = (payload.get("content") or "").strip()
        dest = Path(payload.get("path") or "").resolve()
        allowed = [d.resolve() for d in bundled_skill_dirs()] + [(settings.home / "skills").resolve()]
        if dest.name != "SKILL.md" or not any(a in dest.parents for a in allowed):
            return {"error": "can only edit SKILL.md files inside the skills folders"}
        if _parse_text(text, dest) is None:
            return {"error": "invalid SKILL.md — needs a name and description in the frontmatter"}
        dest.write_text(text.rstrip() + "\n", encoding="utf-8")
        return {"ok": True}

    conn = connect(settings.home)
    facts, episodes = SqliteFactStore(conn), SqliteEpisodeStore(conn)
    if action == "delete_episode" and settings.episodic_store == "notion":
        global _notion_episodes
        with _notion_lock:
            ok = _get_notion_store().delete(str(payload.get("id", "")))
            # bust the TTL cache so the next collect() refetches — otherwise a
            # deleted episode would linger on the page for up to 30s
            _notion_episodes = None
        return {"ok": ok}
    try:
        rid = int(payload.get("id", 0))
    except (TypeError, ValueError):
        return {"error": "bad id"}
    if action == "update_fact":
        return {"ok": facts.update(rid, payload.get("content", ""), payload.get("subject") or None)}
    if action == "delete_fact":
        return {"ok": facts.delete(rid)}
    if action == "delete_episode":
        return {"ok": episodes.delete(rid)}
    return {"error": f"unknown action {action}"}




def events_since(cursor):
    """New trace events past `cursor` (a line count in today's trace file).
    Any gateway — browser, CLI, voice, Telegram — appends to this same file,
    so the live diagram lights up for all of them. cursor=None returns just
    the current tail so the browser starts fresh instead of replaying history."""
    settings = load_settings()
    settings.ensure_home()
    path = settings.home / "traces" / (datetime.now().strftime("%Y-%m-%d") + ".jsonl")
    if not path.exists():
        return {"events": [], "cursor": 0}
    try:
        lines = list(iter_trace_lines(path))
    except TraceEncodingError as exc:
        return {"events": [], "cursor": 0, "error": str(exc)}
    if cursor is None or cursor < 0 or cursor > len(lines):
        return {"events": [], "cursor": len(lines)}
    out = []
    for ln in lines[cursor:]:
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            pass
    return {"events": out, "cursor": len(lines)}


# --- the embedded chat (spec 008) ------------------------------------------
#
# GET /embed/chat serves the chat column alone (static/embed.html) for
# waku.one to put in an iframe. The page posts to the page around it only when
# that page's origin is on this list. Hosted, the gateway sends the list it
# lets frame the page (X-Waku-Embed-Origins, set by the gateway alone);
# locally nothing sends it and the default is waku.one's three hosts, the same
# three the gateway defaults to (hosted/gateway/config.py -- duplicated, not
# imported: waku/ never imports hosted/).
EMBED_ORIGINS = ("https://www.waku.one", "https://waku.one", "https://dev.waku.one")
EMBED_ORIGINS_HEADER = "X-Waku-Embed-Origins"
_ORIGIN = re.compile(r"https?://[a-z0-9.-]+(?::[0-9]{1,5})?")


def same_origin(origin: str | None, host: str | None) -> bool:
    """Whether a POST may run: it carries no Origin, or its Origin's host and
    port are the Host it was sent to (spec 021 review). A browser adds Origin
    to every cross-site POST, so another site's page cannot post /plugin or
    anything else to localhost:7777 directly. This does not stop DNS
    rebinding, where the attacker's own name is made to mean this machine and
    Origin and Host both carry it; host_allowed() below does. The hosted
    gateway forwards no Origin (hosted/gateway/forward.py REQUEST_HEADERS) and
    checks it itself, so a container sees none, and a script with no browser
    sends none."""
    if not origin:
        return True
    from urllib.parse import urlsplit

    netloc = urlsplit(origin.strip()).netloc.lower()
    return bool(netloc) and netloc == (host or "").strip().lower()


def loopback_only() -> bool:
    """Whether this dashboard listens on this machine alone. A container binds
    0.0.0.0 and sits behind the hosted gateway, which checks the Host itself."""
    host = os.getenv("WAKU_DASHBOARD_HOST", "127.0.0.1").strip() or "127.0.0.1"
    return host in LOOPBACK


def host_allowed(host: str | None) -> bool:
    """Whether a request's Host names this machine. DNS rebinding makes a
    page's own name, say evil.test, resolve to 127.0.0.1 after the page loads,
    so the browser sends this dashboard `Host: evil.test` and the same name in
    Origin. same_origin() sees two matching labels and passes it. A dashboard
    bound to loopback therefore answers only to localhost, 127.0.0.1 and
    [::1], on any port. A request with no Host is a script, not a browser, and
    a dashboard bound anywhere else was exposed on purpose."""
    if not loopback_only() or not host or not host.strip():
        return True
    value = host.strip().lower()
    if value.startswith("["):                       # [::1]:7777
        name = value[1:].split("]", 1)[0]
    else:
        name = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
    return name in LOOPBACK


def embed_origins(header: str | None) -> tuple[str, ...]:
    """The header's origins, or the default. Anything that is not exactly an
    origin is dropped: these land in the page and in postMessage's target."""
    given = tuple(v for v in (header or "").split() if _ORIGIN.fullmatch(v))
    return given or EMBED_ORIGINS


# The theme of the page around the frame (waku-memory spec 040 T): waku.one
# adds ?theme=light|dark to the embed address, the gateway carries it to
# /embed/chat, and the page is served with data-theme already on <html>, so
# its first paint is the console's and there is no light flash in a dark
# console. Exactly these two values; anything else is no attribute at all.
EMBED_THEMES = ("light", "dark")


def embed_theme(query: str) -> str | None:
    """The one `theme` in the request's query string, when it is light or dark."""
    from urllib.parse import parse_qs

    given = parse_qs(query).get("theme", [])
    return given[0] if len(given) == 1 and given[0] in EMBED_THEMES else None


# The channel the embedded chat names itself as (waku-memory spec 117). Only
# waku.one may frame /embed/chat, so a turn sent from this page is the web
# console's. The version is this agent's: the page is served by the agent,
# and the web console has no version of its own that the page could know.
def embed_client() -> str:
    from waku import __version__

    return f"waku-web/{__version__}"


def embed_page(header: str | None, theme: str | None = None) -> bytes:
    page = (STATIC / "embed.html").read_text(encoding="utf-8")
    attr = f' data-theme="{theme}"' if theme in EMBED_THEMES else ""
    return (page.replace("@@EMBED_ORIGINS@@", html.escape(" ".join(embed_origins(header))))
                .replace("@@WAKU_CLIENT@@", html.escape(embed_client()))
                .replace("<html@@THEME@@>", f"<html{attr}>")).encode("utf-8")


# Content types for /static/. .woff2 is here because the dashboard serves its
# own fonts (static/design/fonts.css) instead of fetching them.
STATIC_TYPES = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
                ".html": "text/html; charset=utf-8", ".woff2": "font/woff2"}


class Handler(BaseHTTPRequestHandler):
    def _send(self, body: bytes, ctype: str, *, no_cache: bool = False) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # The frontend files (app.js/style.css) change as we develop; without
        # this the browser serves a stale cached copy and edits look "missing".
        if no_cache:
            self.send_header("Cache-Control", "no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _foreign_host(self) -> bool:
        """Refuse a request whose Host is not this machine (DNS rebinding).
        True when it did, and the caller returns."""
        if host_allowed(self.headers.get("Host")):
            return False
        body = json.dumps({"error": "this request used a name that is not this machine"}).encode()
        self.send_response(403)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return True

    def do_GET(self):
        if self._foreign_host():
            return
        if self.path == "/api/data":
            self._send(json.dumps(collect(), default=str).encode(), "application/json")
        elif self.path == "/api/session" or self.path.startswith("/api/session?"):
            # The two reads of chat history, for the hosted front door
            # (spec 007 D): ?action=list, and ?action=history&id=<session>.
            # The writes (new, switch) stay POST-only.
            from urllib.parse import parse_qs, urlparse

            q = parse_qs(urlparse(self.path).query)
            action = (q.get("action", [""])[0] or "").strip()
            out = (session_action({"action": action, "id": q.get("id", [""])[0]})
                   if action in ("list", "history", "state")
                   else {"error": "GET /api/session reads only: action=list, history or state"})
            self._send(json.dumps(out, default=str).encode(), "application/json")
        elif self.path == "/api/observability" or self.path.startswith("/api/observability?"):
            # Spec 012: the Observability page's turns, tools, memory, spend
            # and evals, read from this home's traces and ledger only.
            from urllib.parse import parse_qs, urlparse

            window = parse_qs(urlparse(self.path).query).get("window", ["7d"])[0]
            self._send(json.dumps(observability_data(window), default=str).encode(),
                       "application/json")
        elif self.path == "/api/waiting":
            # Spec 024: what waits in this home, the lists `waku waiting` prints.
            self._send(json.dumps(waiting_data()).encode(), "application/json")
        elif self.path == "/api/connectors":
            # Spec 025: the connected servers and the waiting sign-in.
            self._send(json.dumps(connectors_data()).encode(), "application/json")
        elif self.path == "/api/judgment-arena":
            from waku.ops import judgment_arena, judgment_cases  # noqa: PLC0415
            self._send(json.dumps({"suites": judgment_cases.suite_list(),
                                   "contestants": judgment_arena.contestants(),
                                   "runs": judgment_arena.load_runs()}).encode(),
                       "application/json")
            return
        elif self.path == "/api/compare/history":
            runs = compare_history.load_runs(load_settings().home)
            self._send(json.dumps(history_response(runs)).encode(), "application/json")
        elif self.path.startswith("/api/memory-arena/stores"):
            # What each configured store holds right now. On demand only —
            # every hosted backend here is a live round trip, and a dashboard
            # that bills you for leaving a tab open is not one to ship.
            from urllib.parse import parse_qs, urlparse

            from waku.ops import memory_arena

            try:
                q = parse_qs(urlparse(self.path).query)
                # "see all" asks for ONE store in full. It used to be a link to
                # the Memory page, which only ever renders sqlite — so clicking
                # it under mem0 showed you waku's local facts and said nothing.
                only = (q.get("store", [""])[0] or "").strip()
                limit = 500 if only else 8
                # Track and model identify WHICH arena home to read for sqlite,
                # so the cards compare the same seeding rather than putting the
                # live agent's months of real use next to a benchmark run.
                # Same path-safety rule as the race: only a probe set this
                # server offered, never a browser-supplied path.
                from pathlib import Path as _P

                wanted = (q.get("probes", [""])[0] or "").strip()
                hit = next((s for s in memory_arena.probe_sets() if s["id"] == wanted), None)
                fixture = memory_arena.load_fixture(_P(hit["path"])) if hit else None
                track = hit["track"] if hit else (q.get("track", [""])[0] or "").strip()
                model = (q.get("model", [""])[0] or "").strip()
                self._send(json.dumps(memory_arena.store_contents(
                    limit, only, track=track, model=model, fixture=fixture)).encode(),
                    "application/json")
            except Exception as exc:
                self._send(json.dumps([{"store": "?", "error": f"{type(exc).__name__}: {exc}"}]).encode(),
                           "application/json")
        elif self.path.startswith("/api/memory-arena?") or self.path == "/api/memory-arena":
            # The bake-off fixture, so the Arena's Memory tab can show WHAT is
            # being asked before any of it has been run. It lives in evals/,
            # which a wheel does not ship — a pip-installed Waku answers with
            # `available: false` instead of 500ing on a file that was never
            # meant to be there.
            from waku.ops import memory_arena

            try:
                from pathlib import Path as _P
                from urllib.parse import parse_qs, unquote, urlparse

                wanted = unquote(parse_qs(urlparse(self.path).query).get("probes", [""])[0]).strip()
                sets = memory_arena.probe_sets()
                hit = next((s for s in sets if s["id"] == wanted), None)
                payload = {"available": True, "backends": memory_arena._available_backends(),
                           "sets": sets, "chosen": hit["id"] if hit else "",
                           "models": memory_arena.arena_models(),
                           **memory_arena.load_fixture(_P(hit["path"]) if hit else None)}
                self._send(json.dumps(payload).encode(), "application/json")
            except (OSError, ValueError):
                self._send(json.dumps({"available": False}).encode(), "application/json")
        elif self.path.startswith("/api/models"):
            from urllib.parse import parse_qs, urlparse

            prov = parse_qs(urlparse(self.path).query).get("provider", [None])[0]
            self._send(json.dumps(list_models(prov)).encode(), "application/json")
        elif self.path == "/api/alwayson/next":
            # Spec 026: the hosted gateway asks this before it stops an idle
            # container. The route exists only in a hosted container.
            if not handover.enabled():
                self._send_json(404, {})
                return
            conn = connect(load_settings().home)
            try:
                self._send_json(200, handover.next_work(conn))
            finally:
                conn.close()
        elif self.path.startswith("/api/events"):
            from urllib.parse import parse_qs, urlparse

            raw = parse_qs(urlparse(self.path).query).get("cursor", [None])[0]
            cursor = int(raw) if raw and raw.lstrip("-").isdigit() else None
            self._send(json.dumps(events_since(cursor)).encode(), "application/json")
        elif self.path.startswith("/api/reveal"):
            from urllib.parse import parse_qs, unquote, urlparse

            rel = unquote(parse_qs(urlparse(self.path).query).get("path", [""])[0])
            self._send(json.dumps(reveal_path(rel)).encode(), "application/json")
        elif self.path == "/embed/chat" or self.path.startswith("/embed/chat?"):
            from urllib.parse import urlparse

            self._send(embed_page(self.headers.get(EMBED_ORIGINS_HEADER),
                                  embed_theme(urlparse(self.path).query)),
                       "text/html; charset=utf-8", no_cache=True)
        elif self.path.startswith("/api/weights/"):
            # Spec 046: the Model page reads the local model's file and asks
            # the Ollama on this machine what it holds. Read-only; hosted blocks it.
            from urllib.parse import parse_qs, urlparse

            from waku.ops import weights

            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            self._send_json(*weights.answer_get(q.get("what", ""), q))
        elif self.path.startswith("/static/"):
            self._serve_static(self.path)
        else:
            self._send((STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")

    def _serve_static(self, path: str) -> None:  # the frontend files
        name = path.split("/static/", 1)[1].split("?")[0]
        target = (STATIC / name).resolve()
        if STATIC.resolve() not in target.parents or not target.is_file():
            self.send_response(404)
            self.end_headers()
            return
        ctype = STATIC_TYPES.get(target.suffix, "application/octet-stream")
        self._send(target.read_bytes(), ctype, no_cache=True)

    def _weights_post(self, length: int) -> None:
        """Spec 046: run one prompt on the local model and relay Ollama's
        stream line by line. It is the only action. The run is relayed, not
        buffered, so the page lights each piece as it arrives; closing the
        page's request closes the connection to Ollama, which stops the run."""
        from waku.ops import weights

        try:
            body = json.loads(self.rfile.read(length) or "{}")
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        if body.get("action") not in ("run", "terminal", "pull"):
            self._send_json(404, {"error": "not found"})
            return
        name = str(body.get("model") or "")
        if body.get("action") == "pull":
            # Install one of the offered models: relay Ollama's own download,
            # line by line, so the page can show how far it is. Only a name on
            # the page's own short list, and never hosted: a click here writes
            # gigabytes to the disk of whoever runs this server.
            if name not in weights.INSTALLABLE or handover.enabled():
                self._send_json(404, {"error": "not a model this page installs"})
                return
            try:
                conn, resp = weights.ollama("POST", "/api/pull", {"model": name, "stream": True}, timeout=3600)
            except OSError:
                self._send_json(502, {"error": "Ollama is not running. Install or open Ollama first."})
                return
            try:
                self.send_response(200 if resp.status == 200 else 502)
                self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while line := resp.readline():
                    self.wfile.write(line)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                conn.close()
            return
        if name not in {m["name"] for m in weights.list_models()}:
            self._send_json(404, {"error": f"model {name!r} is not installed in Ollama"})
            return
        if body.get("action") == "terminal":
            # Open the Mac's Terminal on the same prompt, run by Ollama itself,
            # so a person can see the raw speed next to the page. This is the
            # one route that starts a program a person can see, so it runs only
            # on their own Mac: never hosted, where the "Mac" is a container.
            if sys.platform != "darwin" or handover.enabled():
                self._send_json(400, {"error": "Opening Terminal only works on your own Mac."})
                return
            cmd = weights.terminal_command(name, str(body.get("prompt") or ""), bool(body.get("think")))
            try:
                subprocess.run(["osascript", *weights.terminal_script(cmd)],
                               check=True, capture_output=True, timeout=15)
            except (OSError, subprocess.SubprocessError) as e:
                self._send_json(502, {"error": f"Could not open Terminal: {e}"})
                return
            self._send_json(200, {"ok": True, "command": cmd})
            return
        try:
            conn, resp = weights.ollama("POST", "/api/generate",
                                        weights.run_request(name, str(body.get("prompt") or ""),
                                                            think=bool(body.get("think"))))
        except OSError as e:
            self._send_json(502, {"error": f"Ollama is not reachable: {e}"})
            return
        try:
            if resp.status != 200:
                self._send_json(502, {"error": resp.read().decode("utf-8", "replace")[:300] or "Ollama error"})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            while line := resp.readline():
                self.wfile.write(line)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the page went away mid-run; closing below stops Ollama
        finally:
            conn.close()

    def do_POST(self):
        if self._foreign_host():
            return
        if not same_origin(self.headers.get("Origin"), self.headers.get("Host")):
            body = json.dumps({"error": "this request came from another site"}).encode()
            self.send_response(403)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        length = int(self.headers.get("Content-Length", 0))
        # /api/voice takes a raw audio blob, not JSON — handle it first.
        if self.path == "/api/voice":
            raw = self.rfile.read(length)
            self._send(json.dumps(transcribe_audio(raw)).encode(), "application/json")
            return
        if self.path.startswith("/api/weights/"):
            self._weights_post(length)
            return
        # /api/chat/stream streams harness events (SSE) as the turn runs.
        if self.path == "/api/events":
            # Spec 026: the hosted gateway hands over the events it kept while
            # this container was stopped. GET /api/events is the page's own
            # feed and has nothing to do with this.
            if not handover.enabled():
                self._send_json(404, {})
                return
            try:
                payload = json.loads(self.rfile.read(length) or "{}")
            except ValueError:
                self._send_json(400, {"error": "the body is not JSON"})
                return
            conn = connect(load_settings().home)
            try:
                self._send_json(*handover.accept(conn, payload))
            finally:
                conn.close()
            return
        if self.path == "/api/chat/stream":
            payload = json.loads(self.rfile.read(length) or "{}")
            message = (payload.get("message") or "").strip()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def emit(kind, ev):
                try:
                    self.wfile.write(f"data: {json.dumps({'kind': kind, **ev}, default=str)}\n\n".encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the browser navigated away mid-stream — fine

            if not message:
                emit("done", {"error": "empty message"})
                return
            try:
                chat_stream(message, emit,
                            client=self.headers.get(CLIENT_HEADER, ""))
            except Exception as exc:  # surface as a terminal event, don't 500
                emit("done", failure_event(exc))
            return
        # /api/compare/stream races several models, emitting each result as it lands.
        if self.path == "/api/compare/stream":
            payload = json.loads(self.rfile.read(length) or "{}")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def emit(kind, ev):
                try:
                    self.wfile.write(f"data: {json.dumps({'kind': kind, **ev}, default=str)}\n\n".encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            try:
                compare_stream((payload.get("message") or "").strip(), payload.get("models") or [],
                               emit, judge=bool(payload.get("judge")), coding=bool(payload.get("coding")),
                               judge_spec=(payload.get("judge_model") or ""), apple=bool(payload.get("apple")))
            except Exception as exc:
                emit("done", {"error": f"{type(exc).__name__}: {exc}"})
            return
        if self.path == "/api/judgment-arena/key":
            from waku.ops import judgment_arena

            payload = json.loads(self.rfile.read(length) or "{}")
            out = judgment_arena.save_key(payload.get("key", ""))
            self._send(json.dumps(out).encode(), "application/json")
            return
        # /api/judgment-arena/stream — the third race: same harness, same cases,
        # same policy, and only WHO makes the judgment changes.
        if self.path == "/api/judgment-arena/stream":
            from waku.ops import judgment_arena

            payload = json.loads(self.rfile.read(length) or "{}")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def emit_judge(kind, ev):
                try:
                    self.wfile.write(
                        f"data: {json.dumps({'kind': kind, **ev}, default=str)}\n\n".encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            try:
                judgment_arena.race((payload.get("suite") or "").strip(),
                                    payload.get("specs") or [], emit_judge)
            except Exception as exc:
                emit_judge("done", {"error": f"{type(exc).__name__}: {exc}"})
            return
        # /api/memory-arena/stream — same shape as the model race above, one dial
        # over: every contestant is the same agent on the same model, and only
        # the semantic store changes.
        if self.path == "/api/memory-arena/clean":
            # Deletes only what a race wrote: the .waku-arena homes for this
            # seed and the waku-arena-<key> partition. It cannot reach the live
            # store or the `waku` partition because it never asks for them by
            # name. Same probe-set validation as the race — a browser-supplied
            # path must never reach the filesystem.
            from pathlib import Path as _P

            from waku.ops import memory_arena

            payload = json.loads(self.rfile.read(length) or "{}")
            wanted = (payload.get("probes") or "").strip()
            hit = next((s for s in memory_arena.probe_sets() if s["id"] == wanted), None)
            fixture = memory_arena.load_fixture(_P(hit["path"])) if hit else None
            track = hit["track"] if hit else (payload.get("track") or "")
            try:
                out = memory_arena.clean_stores(
                    track=track, model=(payload.get("model") or "").strip(), fixture=fixture)
            except Exception as exc:
                out = {"error": f"{type(exc).__name__}: {exc}"}
            self._send(json.dumps(out).encode(), "application/json")
            return
        if self.path == "/api/memory-arena/stream":
            payload = json.loads(self.rfile.read(length) or "{}")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def emit_mem(kind, ev):
                try:
                    self.wfile.write(f"data: {json.dumps({'kind': kind, **ev}, default=str)}\n\n".encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            try:
                # The chosen file must be one this server offered. Echoing a
                # browser-supplied path straight into read_text() would turn a
                # benchmark page into an arbitrary local file reader.
                from pathlib import Path as _P

                from waku.ops import memory_arena

                wanted = (payload.get("probes") or "").strip()
                hit = next((s for s in memory_arena.probe_sets() if s["id"] == wanted), None)
                fixture = memory_arena.load_fixture(_P(hit["path"])) if hit else None
                track = hit["track"] if hit else (payload.get("track") or "example")
                memory_arena.run_arena(payload.get("backends") or ["sqlite"],
                                       track, emit_mem, fixture=fixture,
                                       model=(payload.get("model") or "").strip(),
                                       seed_only=bool(payload.get("seed_only")))
            except Exception as exc:
                emit_mem("done", {"error": f"{type(exc).__name__}: {exc}"})
            return
        if self.path == "/api/graph/stream":
            payload = json.loads(self.rfile.read(length) or "{}")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def emit(kind, ev):
                try:
                    self.wfile.write(f"data: {json.dumps({'kind': kind, **ev}, default=str)}\n\n".encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
            graph_stream(payload, emit)
            return
        routes = {"/api/chat": None, "/api/memory": memory_action, "/api/settings": apply_settings,
                  "/api/query": run_query, "/api/session": session_action, "/api/pin": pin_action,
                  "/api/connections": None, "/api/connections/test": None,
                  "/api/providers": None,
                  "/api/compare/batch": batch_action,
                  "/api/compare/clear": compare_clear,
                  "/api/compare/regrade": compare_regrade, "/api/compare/delete_run": compare_delete_run,
                  "/api/turn-evals/judge": judge_turn,
                  "/api/waiting/cancel": waiting_cancel,
                  "/api/connectors/add": connectors_add,
                  "/api/connectors/remove": connectors_remove,
                  "/api/connectors/approve": connectors_approve,
                  "/api/connectors/snooze": connectors_snooze,
                  "/api/connectors/sign_in": connectors_sign_in}
        if self.path not in routes:
            self.send_response(404)
            self.end_headers()
            return
        payload = json.loads(self.rfile.read(length) or "{}")
        try:
            if self.path == "/api/chat":
                message = (payload.get("message") or "").strip()
                out = chat(message) if message else {"error": "empty message"}
            elif self.path == "/api/connections":
                result = apply_integration(payload.get("key", ""), payload.get("values") or {},
                                           tuple(payload.get("clear") or ()), force=bool(payload.get("force")))
                if result.ok and payload.get("key") == "notion":
                    invalidate_notion_cache()
                out = asdict(result)
            elif self.path == "/api/connections/test":
                out = asdict(test_integration(payload.get("key", "")))
            elif self.path == "/api/providers":
                # A payload that only toggles availability goes to the enable/
                # disable path; everything else is the existing provider apply.
                if "disabled" in payload and set(payload) <= {"provider", "disabled"}:
                    out = asdict(apply_provider_disabled(payload.get("provider", ""),
                                                         disabled=bool(payload["disabled"])))
                else:
                    out = asdict(apply_provider(**payload))
            else:
                out = routes[self.path](payload)
        except Exception as exc:  # surface, don't 500 — the browser shows it
            out = {"error": f"{type(exc).__name__}: {exc}"}
        self._send(json.dumps(out, default=str).encode(), "application/json")

    def log_message(self, *args):  # keep the terminal quiet
        pass


LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def bind_host() -> str:
    """Where the dashboard listens. Loopback unless told otherwise.

    A container has to answer on its own address, so this is configurable —
    but the dashboard has no authentication and its SQL console runs
    arbitrary SQL, so leaving loopback prints a warning to the terminal that
    chose it.
    """
    host = os.getenv("WAKU_DASHBOARD_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if host not in LOOPBACK:
        print(f"warning: WAKU_DASHBOARD_HOST={host} — the dashboard has no "
              f"authentication and its SQL console runs arbitrary SQL. "
              f"Only do this behind something that authenticates.")
    return host


def _start_local_serve(settings):
    """Start what `waku serve` runs (worker, timers, dispatcher, the Slack and
    GitHub sources) inside the dashboard. Returns the service, or None when
    another `waku serve` holds the lock or it cannot start."""
    from waku.alwayson import senders
    from waku.alwayson.serve import AgentRun, Service, configured, sources_line
    from waku.alwayson.worker import AlreadyRunning
    from waku.app import Waku
    from waku.gateway.cli import _observer

    try:
        settings.ensure_home()
        sources, reply_routes = configured(settings)
        sources.pop("telegram", None)
        # The agent is built from the settings as they are when a run starts,
        # so a model picked in the chat is the model the next Slack reply uses.
        run = AgentRun(lambda: Waku(settings=load_settings()), observer=_observer)
        service = Service(settings, sources=sources, routes=reply_routes,
                          senders=senders.configured(settings), run=run)
        service.start()
    except AlreadyRunning:
        print("(serve) `waku serve` is already running, so it keeps answering Slack and GitHub.")
        return None
    except Exception as exc:  # noqa: BLE001 - the dashboard must still open
        print(f"(serve) could not start the Slack and GitHub listeners: {exc}")
        return None
    print("(serve) " + sources_line(service).strip())
    return service


def main() -> None:
    # Port precedence: WAKU_DASHBOARD_PORT, then the conventional PORT (used by
    # deploy platforms and IDE preview panes), then 7777. If it's taken, walk on.
    base = int(os.getenv("WAKU_DASHBOARD_PORT") or os.getenv("PORT") or PORT)
    # Resolved once, above the walk: the environment cannot change between
    # iterations, and bind_host() prints the off-loopback security warning. Ten
    # busy ports used to print it ten times, which teaches people to skip it.
    host = bind_host()
    from waku.config import home_notice
    if notice := home_notice():
        print(notice)
    for port in range(base, base + 10):  # walk past a busy port instead of crashing
        try:
            server = ThreadingHTTPServer((host, port), Handler)
        except OSError:
            print(f"port {port} busy, trying {port + 1}…")
            continue
        # One owner for gateway lifecycle: configuration saves can now stop and
        # restart a bot in-process instead of requiring a dashboard restart.
        from waku.gateway.discord import start_in_background as start_discord
        from waku.gateway.supervisor import GatewaySupervisor
        from waku.gateway.telegram import start_in_background as start_telegram
        from waku.gateway.whatsapp import start_in_background as start_whatsapp
        from waku.integrations import (
            INTEGRATIONS,
            register_gateway_reloader,
            register_gateway_status_provider,
        )

        gateway_items = [item for item in INTEGRATIONS if item.reload.value == "gateway"]
        supervisor = GatewaySupervisor(
            {"telegram": start_telegram, "discord": start_discord, "whatsapp": start_whatsapp},
            {item.key: tuple(field.name for field in item.env) for item in gateway_items},
        )
        register_gateway_status_provider(supervisor.status)
        register_gateway_reloader(supervisor.reconcile)
        supervisor.reconcile()
        # Spec 026: a hosted container runs the always-on worker, timer loop
        # and dispatcher in this process. None on a person's own machine.
        alwayson = handover.start(load_settings())
        if alwayson is None and not handover.enabled() and os.getenv("WAKU_DASHBOARD_SERVE", "1") != "0":
            # On a person's own machine the dashboard also listens for Slack
            # mentions and GitHub events, so one command is enough. Telegram
            # stays with the dashboard's own gateway above. If `waku serve`
            # already runs, it keeps the job and this is skipped.
            # WAKU_DASHBOARD_SERVE=0 leaves the listeners to `waku serve`.
            alwayson = _start_local_serve(load_settings())
        # Spec 038 F: find lapsed sign-ins before anyone asks, in the
        # background and with no browser, so the chat can show its card.
        if not handover.enabled():
            from waku.tools import connectors as _connectors

            threading.Thread(target=_connectors.check_sign_ins,
                             args=(load_settings().home,), daemon=True,
                             name="sign-in-check").start()
        else:
            # Spec 039 G1: a hosted container builds its agent and warms
            # Waku Memory's search as it starts, so the first turn's search
            # before the loop is not the slow first one.
            threading.Thread(target=browser_agent.warm_up, daemon=True,
                             name="agent-warm-up").start()
        print(f"Waku dashboard → http://localhost:{port}  (Ctrl-C to stop)")
        try:
            server.serve_forever()
        finally:
            if alwayson is not None:
                alwayson.stop()
            supervisor.shutdown()
        return
    raise SystemExit(f"no free port in {base}–{base + 9}")


if __name__ == "__main__":
    main()
