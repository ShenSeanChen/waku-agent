"""The mail tools' door on the tenant network (spec 031, part A).

A hosted container holds no Google token. Its three mail tools post here, to
POST /mail/search, /mail/read and /mail/draft on the metering proxy, with the
container's own platform token. The proxy is where they arrive because the
proxy is the one service on the tenant network.

PER REQUEST, IN ORDER:

  1. Which. The action is search, read or draft. There is no fourth: a
     request to /mail/send is a 404, like any address that is not a route.
  2. Who. The bearer token resolves to a tenant through the gateway, exactly
     as a model call's x-api-key does. Unknown or disabled is a 401.
  3. What. A JSON object with that action's fields and no other. Nothing in
     a request names a tenant, a mailbox, a recipient or a token.
  4. How many. A tenant may make CALLS_PER_MINUTE calls in any 60 seconds.
     One more is a 429.
  5. The gateway is asked over run/gateway/gateway.sock (hosted/gateway/
     mail.py). It holds the person's Google token and calls Gmail; this
     process never sees a Google token, and neither does the container.

The answer is the gateway's: {"ok": true, "mailbox": <address>, ...} or
{"ok": false, "error": <code>}.

A DRAFT MAY NAME FILES (the amendment of 2026-12-14). `attach` is a list of
file names, `cc_me` is true or false and `from_alias` is one address. A name
is all that crosses this door: the gateway reads the file from the person's
own sent mail and writes it into the draft, so a file's bytes are never in a
request here, in an answer here, or on gateway.sock.

The list of names a person allowed has a route of its own, POST
/mail-files/add, /remove and /list, with the same token, the same count and
one field, `name`. The yes that comes before a change is asked for in the
container, before its tool calls here.
"""

from __future__ import annotations

import json
import re
import time
from collections import defaultdict, deque
from collections.abc import Callable
from pathlib import Path

from aiohttp import web

from hosted import jsonsock, log
from hosted.proxy.app import MAIL_FILES_PATH, MAIL_PATH, Resolve

_LOG = log.get(__name__)

PATH = MAIL_PATH
FILES_PATH = MAIL_FILES_PATH
# The most calls one tenant makes in RATE_WINDOW_SECONDS. A question about
# mail is a search and a few reads; this stops a run that reads in a loop.
CALLS_PER_MINUTE = 30
RATE_WINDOW_SECONDS = 60.0
# The gateway gives each request to Gmail 8 seconds; the container's tool
# waits 15 for the whole answer.
GATEWAY_TIMEOUT_SECONDS = 14.0
# A draft with files: the gateway reads each from Gmail and uploads the
# draft, with 30 seconds for each of those requests. The tool waits 60.
FILES_TIMEOUT_SECONDS = 55.0
# The same bounds as hosted/gateway/mail.py: the names one call may carry,
# and the longest of them.
MAX_NAMES_ASKED = 5
MAX_NAME_CHARS = 200
# The longest answer taken from the gateway: a thread of ten mails.
MAX_ANSWER_LINE = 1024 * 1024
SEARCH_DEFAULT, SEARCH_MAX = 10, 20
MAX_QUERY_CHARS = 300
# Under jsonsock.MAX_LINE once it is JSON: 8,000 characters are at most
# 48,000 bytes.
MAX_DRAFT_CHARS = 8000
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _answer(status: int, error: str) -> web.Response:
    return web.json_response({"ok": False, "error": error}, status=status)


def _bearer(request: web.Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def _is_text(value: object, most: int) -> bool:
    return isinstance(value, str) and 0 < len(value.strip()) and len(value) <= most


def arguments(action: str, sent: object) -> dict | None:
    """What the gateway is asked with, or None when the body is not this
    action's fields and nothing else."""
    if not isinstance(sent, dict):
        return None
    if action == "search":
        limit = sent.get("limit", SEARCH_DEFAULT)
        if (set(sent) - {"query", "limit"} or not _is_text(sent.get("query"), MAX_QUERY_CHARS)
                or not isinstance(limit, int) or isinstance(limit, bool)
                or not 1 <= limit <= SEARCH_MAX):
            return None
        return {"query": sent["query"], "limit": limit}
    thread_id = sent.get("thread_id")
    if not isinstance(thread_id, str) or not _ID.fullmatch(thread_id):
        return None
    if action == "read":
        return None if set(sent) - {"thread_id"} else {"thread_id": thread_id}
    attach, cc_me = sent.get("attach", []), sent.get("cc_me", False)
    from_alias = sent.get("from_alias", "")
    if (set(sent) - {"thread_id", "body", "attach", "cc_me", "from_alias"}
            or not _is_text(sent.get("body"), MAX_DRAFT_CHARS)
            or not isinstance(attach, list) or len(attach) > MAX_NAMES_ASKED
            or not all(_is_text(name, MAX_NAME_CHARS) for name in attach)
            or not isinstance(cc_me, bool)
            or not isinstance(from_alias, str) or len(from_alias) > 320):
        return None
    asked = {"thread_id": thread_id, "body": sent["body"]}
    # Only what was asked for, so a draft of text is the request it was.
    if attach:
        asked["attach"] = attach
    if cc_me:
        asked["cc_me"] = True
    if from_alias.strip():
        asked["from_alias"] = from_alias.strip()
    return asked


def file_arguments(action: str, sent: object) -> dict | None:
    """The same, for the list of file names: `name` for add and remove, and
    nothing for list."""
    if not isinstance(sent, dict):
        return None
    if action == "list":
        return None if sent else {}
    if set(sent) - {"name"} or not _is_text(sent.get("name"), MAX_NAME_CHARS):
        return None
    return {"name": sent["name"]}


class MailDoor:
    def __init__(self, *, resolve: Resolve, gateway_socket: Path,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._resolve = resolve
        self._socket = gateway_socket
        self._monotonic = monotonic
        # tenant id -> when each of its calls in the last minute was taken.
        self._recent: dict[str, deque[float]] = defaultdict(deque)

    def _take(self, tenant: str) -> bool:
        now = self._monotonic()
        recent = self._recent[tenant]
        while recent and now - recent[0] >= RATE_WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= CALLS_PER_MINUTE:
            return False
        recent.append(now)
        return True

    async def handle(self, request: web.Request) -> web.Response:
        return await self._handle(request, files=False)

    async def handle_files(self, request: web.Request) -> web.Response:
        """The list of file names a draft may carry: add, remove or list."""
        return await self._handle(request, files=True)

    async def _handle(self, request: web.Request, *, files: bool) -> web.Response:
        action = request.match_info.get("action", "")
        if request.method != "POST":
            return _answer(405, "post_only")
        try:
            resolved = await self._resolve(_bearer(request))
        except jsonsock.Unreachable:
            return _answer(503, "relay_unreachable")
        if resolved is None or resolved[1] != "active":
            return _answer(401, "not_signed_in")
        tenant = resolved[0]
        try:
            sent = json.loads(await request.read())
        except (ValueError, web.HTTPRequestEntityTooLarge):
            sent = None
        args = file_arguments(action, sent) if files else arguments(action, sent)
        if args is None:
            return _answer(400, "bad_request")
        # After the checks above, so only a call that would be made counts.
        if not self._take(tenant):
            _LOG.info("tenant=%s: over %s mail calls a minute", tenant, CALLS_PER_MINUTE)
            return _answer(429, "rate_limited")
        try:
            answer = await jsonsock.ask(
                self._socket,
                {"op": "mail_files", "tenant": tenant, "action": action, **args} if files
                else {"op": "mail", "tenant": tenant, "action": action, "args": args},
                timeout=(FILES_TIMEOUT_SECONDS if args.get("attach")
                         else GATEWAY_TIMEOUT_SECONDS), limit=MAX_ANSWER_LINE)
        except jsonsock.Unreachable:
            return _answer(503, "relay_unreachable")
        if "ok" not in answer:
            # An older gateway, or its handler failed.
            _LOG.warning("tenant=%s: the gateway did not make a mail call", tenant)
            return _answer(503, "relay_unreachable")
        return web.json_response(answer)
