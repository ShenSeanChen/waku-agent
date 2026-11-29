"""Slack as an event source (spec 023): an @mention becomes one row in `events`,
and so does a later reply in a thread the agent already answered in.

Setup:
  1. Create a Slack app from the manifest beside this file,
     slack-app-manifest.yaml (spec 025): Socket Mode on, the `app_mentions:read`
     and `chat:write` scopes (to hear a mention and to reply) and the
     `app_mention` event. Three more scopes are optional: `reactions:write`
     for the eyes mark, and `channels:history` and `groups:history` with the
     events `message.channels` and `message.groups` for follow-ups in a
     thread. Socket Mode means this machine calls Slack, so a laptop needs no
     public address.
  2. pip install 'waku-agent[slack]'
  3. In .env: SLACK_APP_TOKEN (starts xapp-), SLACK_BOT_TOKEN (starts xoxb-)
     and SLACK_ALLOWED_CHANNELS, a comma-separated list of channel ids.
  4. waku serve

`waku connections` checks the two tokens and names a scope that is missing.

Who is heard: an `app_mention`, written by a person, in the workspace the bot
token belongs to, in a channel on the allowlist. Everything else is dropped.
The allowlist is a closed set, so an empty SLACK_ALLOWED_CHANNELS hears nobody.

A follow-up is heard too: a person's reply inside a thread, with no new
mention, when that thread already holds a mention this agent stored. It gets
the thread's session and reply address, so the worker answers in the thread
with the earlier turns. A message at the top of a channel with no mention is
never taken, so the agent does not answer a whole channel. An app that keeps
only the two required scopes is sent no `message` events: mentions are
answered as before, and follow-ups simply do not arrive.

A click on Approve or Reject (spec 035) in an allowed channel of the same
workspace becomes the same "yes <code>" or "no <code>" a person types in
Telegram, marked as a click. Whether that person may approve is decided when
the worker reads it, not here.

A watchdog checks the connection every WATCH_SECONDS and reconnects it when
it is gone or silent, with one line in the log when it drops and one when it
is back. slack_sdk reconnects on its own as well, but in the live check
(2026-11-26) a short network drop left the listener deaf until a restart,
and slack_sdk's own log lines go to a logger nothing prints.

  external_id   Slack's event_id, so a resent event is a no-op
  session_id    slack:<channel>:<thread>, so each thread keeps its own history

Written against slack_sdk 3.47.0 (2026-11-16). It has been run against that
library's classes and against fake envelopes, never against a live workspace.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from waku.alwayson.events import Inbox
from waku.alwayson.senders.slack import APPROVE_ACTION, REJECT_ACTION
from waku.alwayson.sources import MissingExtra

# The app manifest a person creates their Slack app from. It ships in the
# package, so an install from PyPI has it too.
MANIFEST = Path(__file__).with_name("slack-app-manifest.yaml")
# What the bot token must be allowed to do, and the one event the app must
# be sent. `waku connections` fails without these scopes.
BOT_SCOPES = ("app_mentions:read", "chat:write")
BOT_EVENT = "app_mention"
# What makes the agent nicer and is never required: an app that lacks them
# still answers mentions. Each scope maps to what a person misses without it,
# and `waku connections` says so on its line.
OPTIONAL_SCOPES = {
    "reactions:write": "the eyes mark on a message it heard",
    "channels:history": "follow-ups in a thread of a public channel",
    "groups:history": "follow-ups in a thread of a private channel",
}
# The events that carry a reply in a thread: message.channels for public
# channels (needs channels:history), message.groups for private ones (needs
# groups:history). Both arrive as an event of type "message".
THREAD_EVENTS = ("message.channels", "message.groups")
MESSAGE_EVENT = "message"
# The manifest grants exactly these, in this order.
MANIFEST_SCOPES = BOT_SCOPES + tuple(OPTIONAL_SCOPES)
MANIFEST_EVENTS = (BOT_EVENT, *THREAD_EVENTS)
# A `message` event with a subtype is not a person writing something new
# (bot_message, message_changed, message_deleted, channel_join and so on),
# except these two: a reply with a file, and a reply also sent to the channel.
PERSON_SUBTYPES = ("file_share", "thread_broadcast")
# What the app-level token (xapp-) needs to open a Socket Mode connection.
APP_SCOPE = "connections:write"
# A button says yes or no, and its value is the request's 8-character code.
CHOICES = {APPROVE_ACTION: "yes", REJECT_ACTION: "no"}
_CODE_RE = re.compile(r"^[0-9a-f]{8}$")
# How often the watchdog looks at the connection, and how long it may go
# without Slack answering a ping. slack_sdk pings every 5 seconds, so 15 is
# three missed pongs. The live check (2026-11-26) lost a click during a drop
# of a few seconds that the first values, 10 and 60, never noticed. A click
# Slack could not deliver is not sent again: its buttons stay on the message,
# and that is the sign to click once more.
WATCH_SECONDS = 3.0
STALE_SECONDS = 15.0


def allowed_channels() -> set[str]:
    return {c.strip() for c in os.getenv("SLACK_ALLOWED_CHANNELS", "").split(",") if c.strip()}


_threads = threading.local()


def _in_known_thread(inbox: Inbox, session_id: str) -> bool:
    """Whether this agent already took part in the thread: the inbox holds an
    earlier Slack message of that session, which only a mention can have
    started. It reads state.db, never Slack, so it needs no scope. A click on
    Approve or Reject does not count: a request's buttons are not a
    conversation. One connection per thread, as in Inbox."""
    conns = getattr(_threads, "conns", None)
    if conns is None:
        conns = _threads.conns = {}
    conn = conns.get(inbox.home)
    if conn is None:
        from waku.db import connect

        conn = conns[inbox.home] = connect(inbox.home)
    return conn.execute(
        "SELECT 1 FROM events WHERE source = 'slack' AND session_id = ? "
        "AND json_extract(payload, '$.clicked') IS NULL LIMIT 1", (session_id,)).fetchone() is not None


def _is_follow_up(inbox: Inbox, event: dict, *, bot_user_id: str) -> bool:
    """Whether a `message` event is a person's reply in a thread this agent
    is already part of."""
    channel, ts, thread = event.get("channel") or "", event.get("ts") or "", event.get("thread_ts")
    # A reply inside a thread names the thread's first message. A message at
    # the top of a channel does not, and the first message of a thread names
    # itself: neither is a follow-up.
    if not thread or thread == ts:
        return False
    if event.get("subtype") and event["subtype"] not in PERSON_SUBTYPES:
        return False
    # Without the bot's own user id nothing below can be checked, so nothing
    # is taken.
    if not bot_user_id or not event.get("user") or event.get("user") == bot_user_id:
        return False
    # Slack sends a message that mentions the bot twice: once as `app_mention`
    # and once as `message`, each with its own event_id, so the event_id
    # cannot tell they are one message. The mention is the one that is
    # stored, and this copy is skipped, or the agent would answer twice.
    if f"<@{bot_user_id}" in (event.get("text") or ""):
        return False
    return _in_known_thread(inbox, f"slack:{channel}:{thread}")


def record(inbox: Inbox, envelope: dict, *, team_id: str, channels: set[str],
           bot_user_id: str = "") -> bool:
    """Write one Events API envelope into the inbox when it is a mention this
    agent was asked to hear, or a follow-up in a thread it already answered
    in. True when a row was written. Both are stored the same way, so the
    worker cannot tell them apart."""
    event = envelope.get("event") or {}
    event_id = envelope.get("event_id") or ""
    channel, ts = event.get("channel") or "", event.get("ts") or ""
    kind = event.get("type")
    if kind not in (BOT_EVENT, MESSAGE_EVENT) or not event_id or not ts:
        return False
    if event.get("bot_id"):
        return False
    # A shared channel carries people from other workspaces; `user_team` names
    # the sender's. Without it the event's own team is the sender's.
    if envelope.get("team_id") != team_id or event.get("user_team", team_id) != team_id:
        return False
    if channel not in channels:
        return False
    if kind == MESSAGE_EVENT and not _is_follow_up(inbox, event, bot_user_id=bot_user_id):
        return False
    thread = event.get("thread_ts") or ts
    return inbox.add(
        source="slack",
        external_id=event_id,
        session_id=f"slack:{channel}:{thread}",
        payload={"text": event.get("text") or "",
                 "sender": {"id": event.get("user") or ""},
                 "reply_to": {"channel": channel, "thread_ts": thread}},
    )


def record_click(inbox: Inbox, payload: dict, *, team_id: str,
                 channels: set[str]) -> str | None:
    """Write one Approve or Reject click into the inbox (spec 035, decision
    4). The click becomes `yes <code>` or `no <code>`, the row a typed
    Telegram answer writes, so the worker resolves it unchanged. `clicked`
    marks it, because a typed yes in a channel never counts. Returns None
    when a row was written, else the reason it was not, for the log. A
    reason names no token and quotes no message."""
    if payload.get("type") != "block_actions":
        return "it is not a button click"
    actions = payload.get("actions") or []
    action = actions[0] if actions and isinstance(actions[0], dict) else {}
    choice, code = CHOICES.get(action.get("action_id")), str(action.get("value") or "")
    user = payload.get("user") or {}
    channel = (payload.get("channel") or {}).get("id") or ""
    message = payload.get("message") or {}
    ts = message.get("ts") or ""
    if not choice:
        return "the button is not Approve or Reject"
    if not _CODE_RE.match(code):
        return "the button carries no request code"
    if not user.get("id"):
        return "it names no person"
    if not ts:
        return "it names no message"
    if (payload.get("team") or {}).get("id") != team_id or user.get("team_id", team_id) != team_id:
        return "it comes from another workspace"
    if channel not in channels:
        return f"channel {channel or '(none)'} is not in SLACK_ALLOWED_CHANNELS"
    thread = message.get("thread_ts") or ts
    stored = inbox.add(
        source="slack",
        external_id=f"click:{channel}:{ts}:{user['id']}:{action.get('action_ts') or ''}",
        session_id=f"slack:{channel}:{thread}",
        payload={"text": f"{choice} {code}", "clicked": choice, "sender": {"id": user["id"]},
                 "reply_to": {"channel": channel, "thread_ts": thread},
                 "message_ts": ts})
    return None if stored else "Slack delivered the same click twice"


class Watchdog:
    """Keeps one Socket Mode connection alive. `check` is one look: a
    connection that is closed, or that has not answered a ping in
    STALE_SECONDS, is replaced. A failed attempt is tried again at the next
    look, and the log says once that it dropped and once that it is back."""

    def __init__(self, client, *, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time) -> None:
        self.client, self.log, self.clock = client, log, clock
        self.up = True

    def _alive(self) -> bool:
        if not self.client.is_connected():
            return False
        # slack_sdk echoes the send time of its last ping back in the pong.
        last = getattr(getattr(self.client, "current_session", None), "last_ping_pong_time", None)
        return not isinstance(last, (int, float)) or self.clock() - last <= STALE_SECONDS

    def check(self) -> None:
        if self._alive():
            if not self.up:
                self.up = True
                self.log("(slack) reconnected")
            return
        if self.up:
            self.up = False
            self.log("(slack) connection lost; reconnecting")
        try:
            if self.client.is_connected():
                self.client.disconnect()   # open, and silent: drop it first
            self.client.connect_to_new_endpoint()
        except Exception:
            return   # still offline; the next look tries again
        if self._alive():
            self.up = True
            self.log("(slack) reconnected")

    def run(self, stop: threading.Event, every: float = WATCH_SECONDS) -> None:
        while not stop.wait(every):
            try:
                self.check()
            except Exception as exc:
                self.log(f"(slack) the connection check failed: {type(exc).__name__}")


class Handle:
    def __init__(self, client, watchdog: Watchdog | None = None) -> None:
        self.client, self.watchdog = client, watchdog
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        if watchdog is not None:
            self.thread = threading.Thread(target=watchdog.run, args=(self._stop,),
                                           name="slack-watchdog", daemon=True)
            self.thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self.thread is not None:
            self.thread.join(timeout=5)
        self.client.close()


_told_no_reactions = False


def _mark_seen(web, payload: dict, log: Callable[[str], None]) -> None:
    """Put an eyes reaction on a mention or a follow-up that was just stored,
    so the person sees it was heard before the answer is ready. It needs the optional bot
    scope `reactions:write`; without it nothing is marked, and that is said
    once in the log. A failure here never stops the answer."""
    global _told_no_reactions
    event = payload.get("event") or {}
    channel, ts = event.get("channel"), event.get("ts")
    if not channel or not ts:
        return
    try:
        web.reactions_add(channel=channel, timestamp=ts, name="eyes")
    except Exception as exc:  # noqa: BLE001 - a courtesy mark, never a reason to fail
        if not _told_no_reactions:
            _told_no_reactions = True
            log("(slack) could not add the eyes reaction to a message. Add the bot scope "
                f"reactions:write to the Slack app and reinstall it to get one. ({type(exc).__name__})")


def start(inbox: Inbox, log: Callable[[str], None] = print) -> Handle | None:
    """Connect over Socket Mode, or return None when Slack is not configured.
    Raises MissingExtra when the tokens are set and the extra is not installed."""
    app_token, bot_token = os.getenv("SLACK_APP_TOKEN", ""), os.getenv("SLACK_BOT_TOKEN", "")
    if not app_token or not bot_token:
        return None
    try:
        from slack_sdk.socket_mode import SocketModeClient
        from slack_sdk.socket_mode.response import SocketModeResponse
        from slack_sdk.web import WebClient
    except ImportError:
        raise MissingExtra("SLACK_APP_TOKEN", "slack") from None

    channels = allowed_channels()
    web = WebClient(token=bot_token)
    who = web.auth_test()
    team_id = who["team_id"]   # the one workspace this agent hears
    # The bot's own user id: what a mention of it looks like in a message's
    # text, and how its own replies are told from a person's.
    bot_user_id = who.get("user_id") or ""
    client = SocketModeClient(app_token=app_token, web_client=web)

    def listener(client, request) -> None:
        # Store, then acknowledge. Slack resends what was not acknowledged, and
        # the event_id, or the click's own id, makes that second delivery a no-op.
        if request.type == "events_api":
            if record(inbox, request.payload, team_id=team_id, channels=channels,
                      bot_user_id=bot_user_id):
                threading.Thread(target=_mark_seen, args=(web, request.payload, log),
                                 name="slack-seen", daemon=True).start()
        elif request.type == "interactive":
            refused = record_click(inbox, request.payload, team_id=team_id, channels=channels)
            if refused:
                log(f"(slack) ignored a click: {refused}")
        client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))

    client.socket_mode_request_listeners.append(listener)
    client.connect()
    log(f"(slack) listening for mentions in {len(channels)} allowed channel(s)"
        + ("" if channels else ": set SLACK_ALLOWED_CHANNELS, or nobody is heard"))
    return Handle(client, Watchdog(client, log=log))
