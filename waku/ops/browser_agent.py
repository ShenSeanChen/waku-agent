"""The browser gateway's agent — one Waku, shared by every tab.

The dashboard is a gateway like the CLI or Telegram: it only moves text. But
unlike those it is multi-threaded (a stdlib ThreadingHTTPServer) and long-lived
across page refreshes, so it needs two things the other gateways don't:

  ONE agent, built lazily on the first chat and reused, behind `agent_lock` so
  turns run one at a time. Correct for a single-user local tool, and required:
  the SQLite connection is shared across worker threads.

  ONE chat thread per dashboard RUN, dated, resumed on restart. Never the
  eternal "default" session — a returning user should see their conversation,
  not an infinite scroll of every chat they have ever had. `maybe_rotate_session`
  handles the other half of that: come back after an idle gap and you get a new
  thread, with the old one one click away in History. (Live bug this fixes: a
  tester came back days later and their new message landed in a week-old
  32-message thread.)

This lives in its own module because two callers mutate the singleton —
dashboard.py builds it for a chat, settings_api rebuilds it when you switch
provider — and a module global can only be rebound by the module that owns it.
Import the MODULE, not the name: `browser_agent.current()` sees the swap,
`from browser_agent import _agent` freezes None forever.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime

from waku.config import load_settings
from waku.db import connect

# One shared agent for the browser gateway. Built lazily (first chat), reused
# across the threaded server's workers via a cross-thread connection + a lock
# so chats run one at a time — correct for a single-user local tool.
_agent = None
agent_lock = threading.Lock()
_dashboard_session = None  # this dashboard run's chat thread (dated; stable across refreshes)


def dash_session() -> str:
    """The thread new dashboard chats belong to. Resolved once per process:
    RESUME the most recent recent dashboard thread (so a restart keeps the chat
    on screen), else start a fresh dated one. Never the eternal 'default'."""
    global _dashboard_session
    if _dashboard_session is None:
        try:
            conn = connect(load_settings().home)
            _dashboard_session = resume_or_new_session(conn)
            conn.close()
        except Exception:
            _dashboard_session = datetime.now().strftime("dashboard-%Y%m%d-%H%M%S")
    return _dashboard_session


def resume_or_new_session(conn) -> str:
    """Pick this run's thread: RESUME the most recent dashboard thread if its
    last message is still fresh (within the idle window), else start a new dated
    one. Without this, every server restart minted a brand-new empty thread and
    the visible chat 'vanished' (it was only parked under the old id). An idle
    gap still rotates — that's maybe_rotate_session's job once we're running."""
    idle_min = int(os.getenv("WAKU_SESSION_IDLE_MINUTES", "60"))
    # Match by source, not id prefix: "+ New chat" makes 's-...' ids, so a
    # 'dashboard-%' filter would orphan those threads on restart. Every dashboard
    # message is tagged source='dashboard' — that's the reliable signal.
    row = conn.execute(
        "SELECT session_id, MAX(created_at) AS last_at FROM chat_log "
        "WHERE source='dashboard' GROUP BY session_id "
        "ORDER BY last_at DESC LIMIT 1"
    ).fetchone()
    if row and row["last_at"]:
        try:
            last = datetime.strptime(row["last_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
            if idle_min <= 0 or (datetime.now(UTC) - last).total_seconds() <= idle_min * 60:
                return row["session_id"]
        except ValueError:
            pass
    return datetime.now().strftime("dashboard-%Y%m%d-%H%M%S")


# The servers the shared agent was built with, in a hosted container.
_connectors = None


def _ready_servers():
    from waku.tools import connectors

    return connectors.ready(load_settings().home)


def follow_connectors() -> None:
    """In a hosted container, build the shared agent again when the servers
    in mcp.json changed since it was built (spec 029): the person signed in
    to Notion on the platform's page, and the platform wrote the server into
    this container's mcp.json. Call it before taking `agent_lock`, never
    under it: `rebuild` takes the lock itself. On a person's own machine it
    does nothing, and a restart loads a new server as before."""
    global _connectors
    from waku.tools import connectors

    if not connectors.hosted() or _agent is None:
        return
    now = _ready_servers()
    if _connectors is not None and now != _connectors:
        rebuild()
    elif missing_servers(_agent, now) and _retry_due():
        # A server that should connect without a browser did not, when the
        # agent was built: Waku Memory mid-deploy or slow to wake. The agent
        # is built once per container, so without this it kept no memory
        # tools for the container's whole life, and the model went to paid
        # people search instead of the team space (2026-12-15, a new member
        # of a team space).
        print(f"(hosted) not connected: {', '.join(sorted(missing_servers(_agent, now)))}; "
              "building the agent again", flush=True)
        rebuild()
    _connectors = now


# At most one reconnect attempt this often, so a server that is down does not
# cost every message a full connect timeout.
RECONNECT_EVERY_SECONDS = 60.0
_last_retry = 0.0


def _retry_due() -> bool:
    global _last_retry
    now = time.monotonic()
    if _last_retry and now - _last_retry < RECONNECT_EVERY_SECONDS:
        return False
    _last_retry = now
    return True


def missing_servers(agent, ready) -> frozenset[str]:
    """The servers in `ready` that the agent's live bridge has no session
    with. Only Waku Memory counts: another service's tools wait for
    load_tools, and its own sign-in flow already says when it is not there."""
    from waku.tools.waku_memory import NAME

    if NAME not in ready:
        return frozenset()
    bridge = getattr(agent, "mcp_bridge", None)
    if bridge is not None and bridge.connected(NAME):
        return frozenset()
    return frozenset({NAME})


def get_agent():
    global _agent, _dashboard_session, _connectors
    if _agent is None:
        from waku.app import Waku

        settings = load_settings()
        settings.ensure_home()
        conn = connect(settings.home, check_same_thread=False)
        _agent = Waku(settings=settings, conn=conn)
        _connectors = _ready_servers()
        # A dashboard run resumes its last recent thread (so a restart/refresh
        # keeps the chat on screen), or starts fresh if that thread is idle.
        # Same id collect() reports, so the dock restores the right conversation.
        _dashboard_session = resume_or_new_session(conn)
        _agent.session.switch(_dashboard_session)
    return _agent


def warm_up() -> None:
    """Build the shared agent now and run its Waku Memory warm-up search
    (spec 039 G1), for a hosted container as it starts. A container starts
    because someone is about to chat (POST /v1/warm, a sign-in or a turn),
    so building the agent then costs nothing a person would not pay anyway,
    and it connects the MCP servers before the first turn instead of during
    it. The first search after Waku Memory has been idle took 3.1 to 4.6 s
    on 2026-12-04, past the turn's wait; the warm-up pays that here.

    The agent is built under `agent_lock`, the way a chat builds it; the
    search runs after the lock is released, so a chat that arrives meanwhile
    is not held behind it. Never raises: a failed warm-up leaves the first
    chat to build the agent, as before."""
    import logging

    try:
        with agent_lock:
            agent = get_agent()
        took = agent.warm_memory()
        if took is not None:
            print(f"Waku Memory warm-up search took {took:.2f}s", flush=True)
    except (Exception, SystemExit):  # get_client raises SystemExit
        logging.getLogger(__name__).exception("the agent warm-up failed")


def maybe_rotate_session(agent) -> None:
    """A returning user should get a FRESH thread, not last week's. If the
    current session's newest message is older than WAKU_SESSION_IDLE_MINUTES
    (default 60), rotate to a new dated session id — the old thread stays one
    click away in History. Live bug: a tester came back days later and their
    new chat landed in a week-old 32-message thread."""
    idle_min = int(os.getenv("WAKU_SESSION_IDLE_MINUTES", "60"))
    if idle_min <= 0:
        return
    row = agent.conn.execute("SELECT MAX(created_at) FROM chat_log WHERE session_id=?",
                             (agent.session.session_id,)).fetchone()
    if not row or not row[0]:
        return
    try:  # sqlite datetime('now') is UTC "YYYY-MM-DD HH:MM:SS"
        last = datetime.strptime(row[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return
    if (datetime.now(UTC) - last).total_seconds() > idle_min * 60:
        agent.session.start_new(datetime.now().strftime("dashboard-%Y%m%d-%H%M%S"))


def current():
    """The shared agent, or None if nobody has chatted yet. Read-only peek —
    use this for status (collect, tools_info) so a page load never pays for
    building an agent nobody asked for."""
    return _agent


def rebuild() -> str | None:
    """Rebuild the shared agent from the CURRENT environment, so a provider or
    model switch is live on the next message. Returns an error string on
    failure — in which case the OLD agent is kept running, because a broken key
    should not also take away the working agent you already had.

    The global is rebound here rather than by the caller: this module owns it,
    and a `global` statement in someone else's file is how two writers end up
    disagreeing about which agent is live."""
    global _agent, _dashboard_session
    with agent_lock:
        old = _agent
        try:
            from waku.app import Waku

            settings = load_settings()
            settings.ensure_home()
            conn = connect(settings.home, check_same_thread=False)
            fresh = Waku(settings=settings, conn=conn)
            # Restore the saved exchanges as well as the id; otherwise the dock
            # shows the conversation while the model receives an empty history.
            fresh.session.switch(
                old.session.session_id if old is not None else resume_or_new_session(conn)
            )
            _dashboard_session = fresh.session.session_id
            _agent = fresh
        except (Exception, SystemExit) as exc:   # get_client raises SystemExit
            _agent = old
            return str(exc)
    if old is not None:
        old.close()
    return None
