"""Route policy, path hygiene and payload filters -- design section 8.

Pure logic. The gateway's outermost layer calls these and does the I/O.

WHAT MAKES THIS TABLE TRUSTWORTHY. Design section 8 says a route with no entry
passes, and that is right: isolation comes from the container, not from here,
so a new upstream route can at worst spend its own tenant's quota. What would
NOT be right is nobody noticing that a route arrived. So the table is closed
against waku's own pinned route list: evals/deterministic/hosted/
test_route_contract.py asserts that the keys here are exactly the routes
evals/deterministic/test_dashboard_routes.py pins, plus two prefixes that are
not routes of their own ("/" and "/api/compare").  Add a route to the dashboard
and that test names it until somebody classifies it.

Exactly two entries are NOT routes the dashboard serves, and the route
contract's ALLOWED_EXTRA_ENTRIES names the same two:
  "/"              the catch-all. It is what makes design section 8's "a path
                   with no entry passes" a line of this table rather than an
                   unwritten default, and decide() relies on it matching
                   everything that survives path hygiene
  "/api/compare"   a prefix, so a compare route added upstream is blocked
                   rather than passed
"/api/memory-arena" is a prefix too, and it is longer than "/api/memory" so it
wins -- but it is also a live GET route the dashboard serves and A5 pins, so it
is not one of the extras. "/api/compare/history" is longer than "/api/compare"
and passes, which is the one compare route the hosted dashboard needs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

PASS = "pass"
BLOCK = "block"
FILTER = "filter"

PLATFORM_PROVIDER = "waku-platform"
BACKGROUND_HEADER = "X-Waku-Background"

PAUSED_STATUS = 503
PAUSED_CODE = "paused"
PAUSED_BODY = {"error": "Paused. Send a message to wake it.", "code": PAUSED_CODE}

# Every `code` a hosted error body may carry. B4's test_paused_contract.py
# pins this against every `.code` comparison in the dashboard's JavaScript, in
# both directions: a code here that no page branch reads fails, and a page
# branch reading a code that is not here fails. Add to this set and to the
# page in the same PR, or do neither.
#
# A HOSTED ERROR BODY IS A DICT CARRYING A `code` KEY, and test_paused_contract.py
# finds them structurally: every dict this module declares, and every dict one
# level inside one, is checked for that key, and their codes must be exactly
# this set. There is no name you can give a body that hides it -- that is the
# point, and it is why the rule is the code's and not this comment's.
#
# Name one `*_BODY` anyway. It is good practice, and the test reads the name
# too, for the one thing structure cannot give: a dict named like a body but
# carrying no `code` can only fall through the page's branch, and the name is
# what lets the test say so.
#
# This started as a list of bodies written out by hand in the test, then as a
# scan by name. Review defeated both: an AT_CAPACITY_BODY with no entry here,
# then a MAINTENANCE not ending in _BODY, then a nested ERROR_BODIES -- each
# left every test in that file green with a live code the page never reads.
CODES = frozenset({PAUSED_CODE})

BAD_PATH = "That is not a path this dashboard serves."
WRONG_METHOD = "That route only takes a POST."
ARENA_BLOCKED = "The arenas are not available on hosted waku."
VOICE_BLOCKED = "Voice is not available on hosted waku."
REVEAL_BLOCKED = "Opening a file in an editor only works on your own machine."
# Spec 026: two routes a container answers for the gateway alone. The
# scheduler and the idle loop connect to the container themselves, so nothing
# that arrives through the forwarder is ever one of their calls.
GATEWAY_ONLY = "Only the gateway may call this."
# waku-agent spec 021: a tenant's MCP servers and memory are set when they
# sign in, so a chat message that is a /plugin command is refused here. The
# container refuses it too, but only while its provider is the platform's,
# and a tenant can change the provider.
PLUGIN_REFUSED = ("Plugins are not available on hosted Waku. A hosted container's "
                  "servers and memory are set up when you sign in.")
# waku-agent spec 025: the same holds for a server a tenant would add from the
# "Connectors" card. Whether a tenant gets the card is the hosted spec's
# decision, so its routes are blocked until it is made.
CONNECTORS_BLOCKED = ("Connectors are not available on hosted Waku. A hosted "
                      "container's servers are set up when you sign in.")
# Spec 046: the Model page reads a model file and the Ollama beside it.
WEIGHTS_BLOCKED = ("Looking inside a model only works on your own machine, with "
                   "Ollama installed.")
PLUGIN_COMMAND = "/plugin"
CHAT_ROUTES = ("/api/chat", "/api/chat/stream")
PLATFORM_FIELDS_REFUSED = ("The hosted free tier's key and endpoint are set by the "
                           "platform. Pick another provider to use your own key.")
CONNECTION_REFUSED = ("Only Tavily, Notion and your own treg key can be connected "
                      "on hosted waku.")
CONNECTION_FIELD_REFUSED = "Only the treg API key can be set here."

# Routes a browser may only GET. /api/events is two things on one path: the
# page's own feed (GET) and the gateway's hand-over of a tenant's waiting
# events (POST, spec 026). Any other method on it is refused here.
READ_ONLY_ROUTES = frozenset({"/api/events"})

# Design section 9: a turn is one request to one of these three. The gateway
# sees turns; the proxy only sees individual model calls.
TURN_ROUTES = frozenset({"/api/chat", "/api/chat/stream", "/api/graph/stream"})

# Routes the browser reads as a stream. Spec, "Error shape": on one of these
# an error is a single terminal `done` event carrying `error`, not a JSON
# body. Four of the six are blocked, and E3 must not re-derive which by hand.
STREAMING_ROUTES = frozenset({
    "/api/chat/stream", "/api/graph/stream", "/api/compare/stream",
    "/api/memory-arena/stream", "/api/judgment-arena/stream", "/api/voice",
})

# Design section 8: everything else on /api/connections is a channel (deferred),
# a host-bound integration (cannot work in a container), a hosted memory
# backend or telemetry (platform decisions). An allowlist, so a connection
# added upstream is refused until somebody decides.
ALLOWED_CONNECTIONS = frozenset({"notion", "tavily", "treg"})

# Spec 014: a connection here may set only these fields, in `values` or
# `clear`. treg's is the person's own key and nothing else: no field may name
# a URL or an auth_env, so the dashboard can never point a tenant's treg
# server at the relay, or anywhere, with a token that is not theirs. The
# override's address is a constant in waku/tools/treg.py.
CONNECTION_FIELDS: dict[str, frozenset[str]] = {"treg": frozenset({"TREG_API_KEY"})}

# memory_mode: a tenant's Waku Memory path is set by provisioning, never by the
# tenant (spec 020), so a save that carries it loses that field.
DROPPED_SETTINGS_FIELDS = ("experimental", "memory_mode")
PLATFORM_REFUSED_FIELDS = ("key", "base_url", "custom_key")

DECISIONS: dict[str, str] = {
    # per-tenant by construction: own process, own home
    "/": PASS,
    "/static/": PASS,
    "/api/data": PASS,
    "/api/events": PASS,
    "/api/session": PASS,
    "/api/memory": PASS,
    "/api/chat": PASS,
    "/api/chat/stream": PASS,
    "/api/graph/stream": PASS,
    "/api/pin": PASS,
    "/api/models": PASS,
    "/api/query": PASS,
    "/api/compare/history": PASS,
    # spec 008: the chat column alone, for waku.one's iframe. Framing and the
    # embed session's narrower reach are the gateway's (hosted/gateway/embed.py)
    "/embed/chat": PASS,
    # spec 012: the Observability page reads only this tenant's own traces,
    # ledger and receipts, so it is per-tenant like /api/data
    "/api/observability": PASS,
    # spec 015: judges one of this tenant's own stored turns. Like /api/chat it
    # spends through the tenant's own provider, so on the free tier the
    # metering proxy charges it in credits; one call per click, 300 tokens out
    "/api/turn-evals/judge": PASS,
    # spec 024: the timers, waiting calls and queued messages of this tenant's
    # own home, and cancelling one of them. Per-tenant like /api/data
    "/api/waiting": PASS,
    "/api/waiting/cancel": PASS,
    # filtered: the payload decides
    "/api/providers": FILTER,
    "/api/settings": FILTER,
    "/api/connections": FILTER,
    "/api/connections/test": FILTER,
    # blocked in the MVP
    "/api/compare": BLOCK,
    "/api/compare/clear": BLOCK,
    "/api/compare/regrade": BLOCK,
    "/api/compare/batch": BLOCK,
    "/api/compare/delete_run": BLOCK,
    "/api/compare/stream": BLOCK,
    "/api/memory-arena": BLOCK,
    "/api/memory-arena/stores": BLOCK,
    "/api/memory-arena/clean": BLOCK,
    "/api/memory-arena/stream": BLOCK,
    "/api/judgment-arena": BLOCK,
    "/api/judgment-arena/key": BLOCK,
    "/api/judgment-arena/stream": BLOCK,
    "/api/voice": BLOCK,
    "/api/reveal": BLOCK,
    # spec 026: what work a container has left, asked by the gateway only
    "/api/alwayson/next": BLOCK,
    # spec 025: listing, adding and removing a server of the tenant's own, and
    # the switch that lets one write without asking
    "/api/connectors": BLOCK,
    "/api/connectors/add": BLOCK,
    "/api/connectors/remove": BLOCK,
    "/api/connectors/approve": BLOCK,
    "/api/connectors/snooze": BLOCK,
    "/api/connectors/sign_in": BLOCK,
    # spec 046: a local model's file and the Ollama on the same machine. A
    # tenant container has neither, and nothing here should read its disk
    "/api/weights/": BLOCK,
}

BLOCK_MESSAGES: dict[str, str] = {
    "/api/compare": ARENA_BLOCKED,
    "/api/compare/clear": ARENA_BLOCKED,
    "/api/compare/regrade": ARENA_BLOCKED,
    "/api/compare/batch": ARENA_BLOCKED,
    "/api/compare/delete_run": ARENA_BLOCKED,
    "/api/compare/stream": ARENA_BLOCKED,
    "/api/memory-arena": ARENA_BLOCKED,
    "/api/memory-arena/stores": ARENA_BLOCKED,
    "/api/memory-arena/clean": ARENA_BLOCKED,
    "/api/memory-arena/stream": ARENA_BLOCKED,
    "/api/judgment-arena": ARENA_BLOCKED,
    "/api/judgment-arena/key": ARENA_BLOCKED,
    "/api/judgment-arena/stream": ARENA_BLOCKED,
    "/api/voice": VOICE_BLOCKED,
    "/api/reveal": REVEAL_BLOCKED,
    "/api/alwayson/next": GATEWAY_ONLY,
    "/api/connectors": CONNECTORS_BLOCKED,
    "/api/connectors/add": CONNECTORS_BLOCKED,
    "/api/connectors/remove": CONNECTORS_BLOCKED,
    "/api/connectors/approve": CONNECTORS_BLOCKED,
    "/api/connectors/snooze": CONNECTORS_BLOCKED,
    "/api/connectors/sign_in": CONNECTORS_BLOCKED,
    "/api/weights/": WEIGHTS_BLOCKED,
}

# Substrings no path may contain. The query is split off first, so a percent
# sign in a query string is untouched.
_BAD_IN_PATH = ("//", "/./", "/../", "\\", "%")


def _has_control_character(text: str) -> bool:
    """Any C0 control, DEL, or C1 control. Checked across the WHOLE request
    target, query included, because forward_line forwards the query as
    received and a request line splits wherever the newline sits.

    The spec's list of forbidden path shapes (spec.md, "Route policy") names
    five: no leading //, /./, /../, backslash, percent. Control characters are
    a sixth, added here because a raw newline in the target E3 sends with
    encoded=True is a second request line on the wire. The spec sentence wants
    the same clause; it lives in the other repository, so it is called out in
    this task's report rather than edited here.
    """
    return any(ord(char) < 0x20 or 0x7F <= ord(char) <= 0x9F for char in text)


@dataclass(frozen=True)
class FilterResult:
    allowed: bool
    payload: dict | None = None
    message: str = ""


@dataclass(frozen=True)
class Outcome:
    verdict: str            # "pass" | "block" | "refuse" | "rewrite"
    status: int = 200
    message: str = ""
    payload: dict | None = None
    route: str = ""
    # True when the answer has to be one terminal `done` event carrying
    # `error` instead of a JSON body, because the page reads this route as a
    # stream. Set from STREAMING_ROUTES so E3 reads it rather than deciding.
    streaming: bool = False


def split_path(raw_path: str) -> tuple[str, str]:
    """(path, raw query). The query is forwarded as received and never
    matched, so /api/events?cursor=42 keeps its cursor."""
    path, _, query = raw_path.partition("?")
    return path, query


def forward_line(raw_path: str) -> str:
    """Exactly what the gateway sends the container as the request target.

    The raw path it matched plus the raw query, never a re-encoded form. The
    wire half -- aiohttp's encoded=True, so nothing re-encodes it on the way
    out -- is E3's; this is the string E3 must send. Acceptance 22.
    """
    path, query = split_path(raw_path)
    return f"{path}?{query}" if query else path


def path_refusal(raw_path: object) -> str:
    """Empty when the path is fine, the 400 sentence when it is not."""
    if not isinstance(raw_path, str) or not raw_path.startswith("/"):
        return BAD_PATH
    if _has_control_character(raw_path):
        return BAD_PATH
    path, _ = split_path(raw_path)
    if any(bad in path for bad in _BAD_IN_PATH):
        return BAD_PATH
    if path.endswith(("/.", "/..")):
        return BAD_PATH
    return ""


def match(path: str) -> str | None:
    """The longest entry that is a plain string prefix of `path`."""
    best: str | None = None
    for route in DECISIONS:
        if path.startswith(route) and (best is None or len(route) > len(best)):
            best = route
    return best


def is_turn(path: str) -> bool:
    return path in TURN_ROUTES


def is_background(headers: Mapping[str, str]) -> bool:
    """A background request never starts a container and never counts as
    activity. A tenant who strips the header only keeps their own container
    awake, which the running cap already bounds."""
    for name, value in headers.items():
        if name.lower() == BACKGROUND_HEADER.lower():
            return isinstance(value, str) and value.strip() == "1"
    return False


def _filter_settings(payload: dict) -> FilterResult:
    return FilterResult(True, {k: v for k, v in payload.items()
                               if k not in DROPPED_SETTINGS_FIELDS})


def _filter_providers(payload: dict) -> FilterResult:
    if payload.get("provider") != PLATFORM_PROVIDER:
        return FilterResult(True, dict(payload))
    if any(payload.get(field) not in (None, "") for field in PLATFORM_REFUSED_FIELDS):
        return FilterResult(False, None, PLATFORM_FIELDS_REFUSED)
    return FilterResult(True, dict(payload))


def _filter_connections(payload: dict) -> FilterResult:
    key = payload.get("key")
    if key not in ALLOWED_CONNECTIONS:
        return FilterResult(False, None, CONNECTION_REFUSED)
    allowed = CONNECTION_FIELDS.get(key)
    if allowed is not None:
        values, clear = payload.get("values") or {}, payload.get("clear") or []
        if not isinstance(values, dict) or not isinstance(clear, list | tuple):
            return FilterResult(False, None, CONNECTION_FIELD_REFUSED)
        if not set(values) <= allowed or not set(map(str, clear)) <= allowed:
            return FilterResult(False, None, CONNECTION_FIELD_REFUSED)
    return FilterResult(True, dict(payload))


FILTERS: dict[str, Callable[[dict], FilterResult]] = {
    "/api/settings": _filter_settings,
    "/api/providers": _filter_providers,
    "/api/connections": _filter_connections,
    "/api/connections/test": _filter_connections,
}


def _is_plugin_command(payload: dict | None) -> bool:
    """Whether a chat body is a /plugin command. Text only: hosted/ never
    imports waku/, so this reads the message the way a person types it."""
    message = (payload or {}).get("message") if isinstance(payload, dict) else None
    return isinstance(message, str) and message.lstrip().startswith(PLUGIN_COMMAND)


def decide(method: str, raw_path: str, payload: dict | None = None) -> Outcome:
    """The per-request decision, with no HTTP anywhere near it.

    `method` matters for exactly one thing: a filter rewrites a JSON body, and
    a request with no body has none to rewrite. All four filtered routes are
    POST-only in dashboard.py today, so anything else on one of them is
    refused rather than forwarded with a synthesised {} body.
    """
    refusal = path_refusal(raw_path)
    if refusal:
        return Outcome("refuse", 400, refusal)
    path, _query = split_path(raw_path)
    streaming = path in STREAMING_ROUTES
    route = match(path)
    # match() cannot answer None here, and the branch that pretended it could
    # was unreachable: path_refusal has already required a leading "/", and
    # "/" is itself an entry, so every path that gets this far matches at
    # least that one. test_every_path_that_survives_hygiene_matches_an_entry
    # pins the invariant -- delete "/" from DECISIONS and it fails there,
    # rather than here as a KeyError on somebody's live request.
    decision = DECISIONS[route]
    if route in CHAT_ROUTES and _is_plugin_command(payload):
        return Outcome("refuse", 403, PLUGIN_REFUSED, route=route, streaming=streaming)
    if route in READ_ONLY_ROUTES and method.upper() != "GET":
        return Outcome("block", 403, GATEWAY_ONLY, route=route, streaming=streaming)
    if decision == BLOCK:
        return Outcome("block", 403, BLOCK_MESSAGES[route], route=route, streaming=streaming)
    if decision == FILTER:
        if method.upper() != "POST":
            return Outcome("refuse", 405, WRONG_METHOD, route=route, streaming=streaming)
        result = FILTERS[route](payload or {})
        if not result.allowed:
            return Outcome("refuse", 403, result.message, route=route, streaming=streaming)
        return Outcome("rewrite", payload=result.payload, route=route, streaming=streaming)
    return Outcome(PASS, route=route, streaming=streaming)
