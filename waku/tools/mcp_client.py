"""MCP connector — plug any Model Context Protocol server into Waku's tools.

Waku's loop is synchronous; the MCP SDK is async. The bridge below runs one
asyncio event loop on a daemon thread, holds every server's session on that loop
via a single AsyncExitStack (anyio requires the stack be entered/exited on the
same task), and lets the sync loop call tools via run_coroutine_threadsafe.

Config: WAKU_HOME/mcp.json — two transports, picked by which key is present.

  stdio: the client launches the server as a local subprocess.
  {"servers": [{"name": "fs", "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"],
                "env": {}}]}

  Streamable HTTP: the server is already running, somewhere else.
  {"servers": [{"name": "waku_memory", "url": "https://host/mcp",
                "auth_env": "WAKU_MEMORY_API_KEY"}]}

A remote server is authorised one of two ways, and naming both is refused:

  "auth_env": "VAR"   a long-lived key, held in an environment variable
  "oauth": true       the browser flow — no key to issue, none to hand over

`auth_env` names an environment variable, and never holds the credential
itself: mcp.json is a config file people paste into bug reports, and a
bearer token in one is a leaked credential. The variable's value is sent as
`Authorization: Bearer <value>`.

`oauth` signs in through the server's own page on first use and keeps the
result under WAKU_HOME/mcp-auth/. Nothing has to be issued out of band, which
is what makes a remote server installable by someone who does not know us.
See mcp_oauth.py.

Streamable HTTP is the MCP spec's transport for remote servers. The older
HTTP+SSE transport is deprecated and is deliberately not supported here.

Each server's tools register as `<server>_<tool>` on the ToolRegistry. A server
that fails to connect is skipped with a warning — Waku still starts.

A remote server keeps each session in its own memory, so a server that
restarts (a redeploy) forgets every session it had and answers the next call
with HTTP 404 "Session not found". The MCP spec says the client must then
start a new session, and the bridge does: it opens a new session and sends
the call once more (`_acall`).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import re
import threading
from contextlib import AsyncExitStack
from pathlib import Path

from waku import __version__
from waku.tools.registry import Tool

# The name every server sees in `initialize`. Waku Memory labels a write's
# Origin from it (`waku` for any name containing "waku"); a client that sends
# no name of its own is filed under the SDK's default and shows up as `web`.
CLIENT_NAME = "waku-agent"
# The header that names the app a turn came from (waku/loop/models.py).
CLIENT_HEADER = "X-Waku-Client"

log = logging.getLogger(__name__)


def _session_expired(exc: BaseException) -> bool:
    """Whether a failed call means the server no longer knows our session.

    A Streamable HTTP server answers a request for a session it does not hold
    with HTTP 404. The SDK hands that back as an error whose message is the
    server's own, "Session not found", or, when the 404 carries no JSON-RPC
    body, its stand-in "Session terminated". Nothing else is a reason to start
    over: a tool's own error must reach the model as it is.
    """
    text = str(exc).lower()
    return "session not found" in text or "session terminated" in text


def _model_safe_name(server: str, tool: str) -> str:
    """`<server>_<tool>`, reduced to what a model provider will accept.

    Tool names reach Anthropic and OpenAI under `^[a-zA-Z0-9_-]{1,64}$`. MCP
    itself places no such limit, and dotted names are a common convention --
    waku-memory publishes `memory.remember`, `memory.recall` and four more --
    so a server whose names are perfectly legal MCP produced a request the
    provider rejected, on the first turn, before the model saw anything.

    Only the name the model reads is rewritten. The name sent back to the
    server is the original, so this cannot break dispatch.
    """
    safe = re.sub(r"[^a-zA-Z0-9_-]", "_", f"{server}_{tool}")
    if len(safe) <= 64:
        return safe
    # Keep the tail: the tool's own name is what disambiguates, and the
    # server prefix is the part a reader can afford to lose.
    return safe[-64:].lstrip("_")


def tool_meta(tool) -> dict:
    """What Waku keeps of one tool a server listed."""
    notes = getattr(tool, "annotations", None)
    return {
        "name": tool.name,
        "description": tool.description,
        "inputSchema": getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None),
        # The server's own word that the tool changes nothing. `readOnlyHint`
        # on the wire; the SDK's 2.x line may spell it `read_only_hint`.
        "readOnly": bool(getattr(notes, "read_only_hint", None)
                         or getattr(notes, "readOnlyHint", None)),
    }


def as_tool(server: str, meta: dict, call) -> Tool:
    """The Tool the model is offered for one listed tool. `call` is
    (server, tool name, arguments) -> text."""
    return Tool(
        name=_model_safe_name(server, meta["name"]),
        description=f"[MCP:{server}] {meta.get('description','') or ''}",
        input_schema=meta.get("inputSchema") or {"type": "object", "properties": {}},
        # `tname` is the server's OWN name, unsanitised — the rename above is
        # only how the model refers to the tool, never what goes back over
        # the wire.
        fn=(lambda srv=server, tname=meta["name"], **kw: call(srv, tname, kw)),
        read_only=bool(meta.get("readOnly")),
        mcp=(server, meta["name"]),
    )


def merge(config_servers: list[dict], plugin_servers: list[dict]) -> tuple[list[dict], list[tuple[str, str]]]:
    """mcp.json's servers, then each plugin server mcp.json does not already
    have (spec 021). A plugin server at a URL mcp.json names is the same
    server, and is left out without a word. A plugin server with an id
    mcp.json names is a different server under a taken name: mcp.json wins,
    and the skipped one is returned so `waku plugin list` can say so. Two
    plugins naming one id are resolved the same way: the first one wins."""
    merged = [s for s in config_servers if isinstance(s, dict) and s.get("name")]
    names = {s["name"] for s in merged}
    urls = {str(s.get("url", "")).rstrip("/") for s in merged if s.get("url")}
    skipped: list[tuple[str, str]] = []
    for spec in plugin_servers:
        url = str(spec.get("url", "")).rstrip("/")
        if url and url in urls:
            continue
        if spec.get("name") in names:
            skipped.append((str(spec.get("plugin", "")), str(spec["name"])))
            continue
        merged.append(spec)
        names.add(spec["name"])
        if url:
            urls.add(url)
    return merged, skipped


def _auth_hint(spec: dict, auth_dir: Path) -> str:
    """What to tell someone whose remote server would not connect.

    The SDK reports a rejected HTTP request as a generic "Server returned an
    error response" with no status on the exception, so a 401 and a 500 are
    indistinguishable by the time we see it. Name what the caller can actually
    check rather than inventing a cause — and name the right thing: an `oauth`
    server has no `auth_env`, so pointing its user at one sends them to a
    setting their config does not contain.
    """
    if spec.get("oauth"):
        return (
            f"  {spec['url']} — sign-in did not complete. Run waku again to use a token "
            f"that was saved, or delete {auth_dir} to start over"
        )
    return (
        f"  {spec['url']} — if the server requires auth, check that "
        f"{spec.get('auth_env') or 'auth_env'} holds a current credential"
    )


class MCPBridge:
    def __init__(self, config_path: Path, timeout: float = 30.0,
                 call_timeout: float | None = None, skip=None, extra_servers=(),
                 open_url=None, interactive: bool = True):
        self.config_path = config_path
        # Spec 038: False when a turn is connecting. A server that would need
        # a sign-in is then left out and named in `needs_sign_in`, and no
        # browser opens. `waku mcp login` and the chat's connect keep True.
        self.interactive = interactive
        self.needs_sign_in: list[str] = []
        # Spec 025: what receives a sign-in link in place of this machine's
        # browser. None opens the browser, as `waku mcp login` does.
        self._open_url = open_url
        # Spec 021: the servers installed plugins bring, in mcp.json's shape.
        # They join mcp.json's own (merge below), and `servers` keeps the
        # merged list, so Waku Memory is found whichever file named it.
        self._extra = [dict(s) for s in extra_servers]
        self.servers: list[dict] = []
        # Plugin servers left out because mcp.json names the same id:
        # (plugin, server id), for `waku plugin list`.
        self.skipped: list[tuple[str, str]] = []
        # A predicate on an mcp.json entry: True leaves that server unconnected.
        # Waku Memory's "off" choice uses it (spec 020); other servers are not
        # touched.
        self._skip = skip
        self.timeout = timeout
        # How long one tool call may take, apart from how long connecting may
        # take. 30 seconds was both until 2026-10-02, when two treg product
        # extractions on agent.waku.one took longer: the agent gave up at 30s
        # with an empty "failed:", treg finished anyway and charged for both,
        # and neither the model nor the person saw the result or the cost.
        self.call_timeout = call_timeout if call_timeout is not None else float(
            os.environ.get("WAKU_MCP_CALL_TIMEOUT", "120"))
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._stack: AsyncExitStack | None = None
        self._sessions: dict = {}
        # Each server's mcp.json entry, kept so an expired session can be
        # opened again the way the first one was.
        self._specs: dict[str, dict] = {}
        # One lock per server, so calls that all find the session expired
        # open one new session between them, not one each. Every call runs on
        # the bridge's one event loop, which makes an asyncio.Lock enough.
        self._reopening: dict[str, asyncio.Lock] = {}
        # The app the current turn came from, e.g. waku-slack/0.1.19, or ""
        # (spec 117). Sent as X-Waku-Client on every request to Waku Memory
        # while a turn holds it; set and cleared by models.turn_client.
        self.client_name = ""

    def set_client_name(self, name: str) -> None:
        """Label the requests to Waku Memory with the turn's app, or stop
        labelling them with ""."""
        self.client_name = name

    async def _name_the_client(self, request) -> None:
        """An httpx request hook on Waku Memory's connection: the turn's app
        rides as X-Waku-Client, which the server records as the call's
        channel. Only Waku Memory gets it; no other server is told which app
        the person is using. Read at send time, so one long-lived session
        carries each turn's own label."""
        if self.client_name:
            request.headers[CLIENT_HEADER] = self.client_name

    def _deadline(self, servers: list[dict]) -> float:
        """How long to wait for every server to connect.

        Normally twice the per-call timeout. But a server configured for oauth
        with no token yet is about to open a browser and wait for a person to
        read a consent screen, and that is minutes. Waiting the ordinary amount
        means giving up while the browser is still open — which looks like a
        broken server and leaves the sign-in half-finished.

        The margin over SIGN_IN_TIMEOUT matters: expiring first would mean the
        callback is still patiently listening on a connection nobody is holding
        any more.
        """
        from waku.tools.mcp_oauth import SIGN_IN_TIMEOUT

        if not self.interactive:
            return self.timeout * 2
        if any(s.get("oauth") and not self._token_exists(s) for s in servers):
            return SIGN_IN_TIMEOUT + 60.0
        return self.timeout * 2

    def start(self) -> list[Tool]:
        """Connect every configured server and return their tools (as Tools)."""
        self._thread.start()
        servers = (json.loads(self.config_path.read_text(encoding="utf-8")).get("servers", [])
                   if self.config_path.exists() else [])
        servers, self.skipped = merge(servers, self._extra)
        if self._skip is not None:
            servers = [s for s in servers if not self._skip(s)]
        self.servers = servers
        # A treg key of the person's own wins over mcp.json's treg entry
        # (spec 014); every other server is connected as written.
        from waku.tools.treg import resolve

        servers = resolve(servers)
        # Before the coroutine, not as fut.result()'s argument: _deadline is
        # the first import of the `mcp` package in this thread, and
        # _connect_one imports it on the loop thread. Two threads importing it
        # for the first time at once fail with a circular-import ImportError,
        # which build_registry reports as "the 'mcp' package is missing".
        deadline = self._deadline(servers)
        fut = asyncio.run_coroutine_threadsafe(self._connect_all(servers), self._loop)
        listed = fut.result(deadline)  # {server: [tool metas]}
        tools: list[Tool] = []
        for srv, metas in listed.items():
            tools.extend(as_tool(srv, meta, self.call) for meta in metas)
        return tools

    async def _open_streams(self, spec: dict, stack: AsyncExitStack):
        """Connect one server and return its (read, write) streams.

        The transport is chosen by the config's shape rather than by a
        `transport` field: a server entry either names a local command or a
        remote url, and one that somehow names both is a mistake worth
        refusing rather than resolving by precedence.
        """
        from mcp import StdioServerParameters
        from mcp.client.stdio import stdio_client

        url = spec.get("url")
        if url and spec.get("command"):
            raise ValueError("server has both 'url' and 'command' — pick one transport")

        if not url:
            params = StdioServerParameters(
                command=spec["command"], args=spec.get("args", []), env=spec.get("env") or None
            )
            return await stack.enter_async_context(stdio_client(params))

        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        headers = {}
        auth = None
        auth_env = spec.get("auth_env")
        use_oauth = bool(spec.get("oauth"))

        if auth_env and use_oauth:
            # Same reasoning as command-vs-url above: two credentials named,
            # no stated precedence, so refusing beats picking one silently.
            raise ValueError("server names both 'auth_env' and 'oauth' — pick one")

        if isinstance(spec.get("headers"), dict):
            # Spec 021: a plugin server that brings its own static header,
            # the way Claude Code's .mcp.json allows. It signs in no other way.
            headers.update({str(k): str(v) for k, v in spec["headers"].items()})

        if auth_env:
            token = os.environ.get(auth_env)
            if not token:
                # Fail here rather than connecting anonymously: the server
                # would answer 401 and the tools would simply be missing,
                # which reads as "the server is down" instead of "you did
                # not export the key".
                raise ValueError(f"{auth_env} is not set (named by 'auth_env' in mcp.json)")
            headers["Authorization"] = f"Bearer {token}"
        elif use_oauth:
            from waku.tools.mcp_oauth import build_provider

            # An httpx auth flow, not a header: the SDK drives the 401, the
            # discovery and the refresh itself, so this is handed to the
            # client once and never thought about again.
            auth = build_provider(url, spec["name"], self.config_path.parent,
                                  open_url=self._open_url,
                                  on_sign_in_needed=None if self.interactive
                                  else self._note_sign_in_needed)

        # create_mcp_http_client applies the SDK's own timeouts and
        # follow_redirects; a header or an auth flow are the two supported ways
        # to authenticate this transport. Because we build the client rather
        # than letting the transport build one, we own its lifecycle — hence
        # entering it on the stack ourselves.
        client = await stack.enter_async_context(
            create_mcp_http_client(headers=headers, auth=auth)
        )
        from waku.tools.waku_memory import is_waku_memory

        if is_waku_memory(spec):
            client.event_hooks["request"].append(self._name_the_client)
        return await stack.enter_async_context(
            streamable_http_client(url, http_client=client)
        )

    def _note_sign_in_needed(self, name: str) -> None:
        if name not in self.needs_sign_in:
            self.needs_sign_in.append(name)

    def _token_exists(self, spec: dict) -> bool:
        """Whether a sign-in has already produced a token for this server.

        Read from disk rather than remembered, because the token is written by
        the SDK's auth flow on a different task than this one.
        """
        if not spec.get("oauth"):
            return False
        from waku.tools.mcp_oauth import FileTokenStorage

        # The file is written when this client registers, before any token.
        return FileTokenStorage(self.config_path.parent, spec["name"],
                                spec.get("url")).has_tokens()

    async def _connect_one(self, spec: dict) -> list[dict]:
        """Open one server's session and return its tool metadata."""
        from mcp import ClientSession, types

        name = spec["name"]
        self._specs[name] = spec
        # One exit stack per server (spec 038). A server that fails while
        # connecting is closed here, at once, in this task: its transport's
        # task group otherwise stayed open on the shared stack and cancelled
        # every server connected after it.
        stack = AsyncExitStack()
        try:
            read, write = await self._open_streams(spec, stack)
            info = types.Implementation(name=CLIENT_NAME, version=__version__)
            session = await stack.enter_async_context(
                ClientSession(read, write, client_info=info))
            await session.initialize()
            tools = (await session.list_tools()).tools
        except BaseException:
            try:
                await stack.aclose()
            except BaseException:
                pass
            raise
        self._stack.push_async_callback(stack.aclose)
        self._sessions[name] = session
        # `input_schema` in the SDK's 2.x line; it was `inputSchema` in 1.x.
        # getattr covers both so a user on either pin gets a working connector
        # rather than an AttributeError reported as "failed to connect".
        return [tool_meta(t) for t in tools]

    async def _connect_all(self, servers) -> dict:
        self._stack = AsyncExitStack()
        listed: dict = {}
        for spec in servers:
            name = spec["name"]
            had_token = self._token_exists(spec)
            if not self.interactive and spec.get("oauth") and not had_token:
                # Never signed in: there is nothing to refresh, so skip it
                # without asking the server (spec 038).
                self._note_sign_in_needed(name)
                continue
            try:
                listed[name] = await self._connect_one(spec)
            except asyncio.CancelledError:
                # Spec 038: a refused sign-in fails inside the transport's own
                # task group, which cancels this task rather than raising. That
                # cancelled the whole connect and every other server with it,
                # so no agent could be built. Only that cancellation is
                # absorbed; any other one (Waku closing) still propagates.
                if name not in self.needs_sign_in:
                    raise
                asyncio.current_task().uncancel()
                print(f"MCP server '{name}' needs a sign-in; left out of this turn")
                continue
            except Exception as first_exc:  # one bad server shouldn't stop the rest
                # Bound to a name of our own: Python unbinds an `except … as`
                # variable at the end of the block, so the retry below cannot
                # reassign it.
                error = first_exc
                # A first sign-in spends human time in the browser — longer
                # than the connection that triggered it is willing to wait. By
                # the time the token is written the attempt has already failed,
                # so the very run that signs you in is the one that appears not
                # to work. Retry once, and only when a token exists now that
                # did not before: that condition is true exactly after a
                # sign-in, and false for every other failure.
                if not had_token and self._token_exists(spec):
                    print(f"  signed in — reconnecting to '{name}'")
                    try:
                        listed[name] = await self._connect_one(spec)
                        continue
                    except Exception as retry_exc:
                        error = retry_exc

                if name in self.needs_sign_in:
                    print(f"MCP server '{name}' needs a sign-in; left out of this turn")
                    continue
                print(f"MCP server '{name}' failed to connect: {error}")
                # ValueError is this module's own config refusal above; it
                # already says exactly what is wrong, and adding an auth hint
                # to it would point at the wrong thing.
                if spec.get("url") and not isinstance(error, ValueError):
                    print(_auth_hint(spec, self.config_path.parent / "mcp-auth"))
        return listed

    def connected(self, server: str) -> bool:
        """Whether `server` has a live session (it connected at start)."""
        return server in self._sessions

    def call(self, server: str, tool: str, args: dict) -> str:
        try:
            fut = asyncio.run_coroutine_threadsafe(self._acall(server, tool, args), self._loop)
            return fut.result(self.call_timeout)
        except concurrent.futures.TimeoutError:
            # Said in full, because the bare exception prints as nothing: the
            # server may still finish the call, and a paid one may be charged.
            return (f"MCP call {server}_{tool} timed out after "
                    f"{self.call_timeout:g}s. The server may still finish it, "
                    "and a paid call may still be charged.")
        except Exception as exc:
            return f"MCP call {server}_{tool} failed: {exc}"

    def call_json(self, server: str, tool: str, args: dict,
                  timeout: float) -> tuple[dict | None, bool, str]:
        """One call for a hook (spec 021): (the result as JSON, whether it
        failed, its text). A hook needs the tool's own answer and its
        `isError`, which `call` flattens into text for the model, and it
        waits `timeout` seconds rather than a paid tool's two minutes."""
        if server not in self._sessions:
            return None, True, f"MCP server '{server}' is not connected."
        fut = asyncio.run_coroutine_threadsafe(self._acall_raw(server, tool, args), self._loop)
        try:
            result = fut.result(timeout)
        except concurrent.futures.TimeoutError:
            fut.cancel()
            return None, True, f"timed out after {timeout:g}s"
        except Exception as exc:
            return None, True, str(exc) or type(exc).__name__
        text = "\n".join(getattr(b, "text", None) or "" for b in result.content)
        failed = bool(getattr(result, "is_error", None) or getattr(result, "isError", False))
        data = getattr(result, "structured_content", None) or getattr(result, "structuredContent", None)
        if not isinstance(data, dict):
            try:
                data = json.loads(text) if text.strip() else {}
            except ValueError:
                data = None
        return (data if isinstance(data, dict) else None), failed, text

    async def _acall_raw(self, server: str, tool: str, args: dict):
        """The tool's own result, with the same one retry `_acall` makes
        when the server forgot the session."""
        session = self._sessions[server]
        try:
            return await session.call_tool(tool, args)
        except Exception as exc:
            if not _session_expired(exc):
                raise
            session = await self._reopen(server, session)
            return await session.call_tool(tool, args)

    async def _acall(self, server: str, tool: str, args: dict) -> str:
        session = self._sessions.get(server)
        if session is None:
            return f"MCP server '{server}' is not connected."
        try:
            result = await session.call_tool(tool, args)
        except Exception as exc:
            # 2026-10-04: api.waku.one was redeployed during a research turn,
            # forgot the agent's session, and answered every later call
            # "Session not found". The agent kept sending the dead session's
            # id until its container restarted, so no search ran and no fact
            # or report reached Waku Memory. The server refused the call
            # before running it, so sending it again cannot run it twice.
            if not _session_expired(exc):
                raise
            log.info("MCP server '%s' no longer knows this session (%s); "
                     "opening a new one", server, exc)
            session = await self._reopen(server, session)
            result = await session.call_tool(tool, args)
        parts = []
        for block in result.content:
            parts.append(getattr(block, "text", None) or "[non-text content]")
        return "\n".join(parts) or "(no output)"

    async def _reopen(self, server: str, expired):
        """A new session for `server`, opened once however many calls ask.

        The first call to find `expired` dead opens the new session; a call
        that was waiting on the lock finds it already replaced and uses it.
        The expired session's streams stay on the exit stack and close with
        the bridge: closing them here would exit their task group from a
        different task than the one that entered it, which anyio refuses.
        """
        lock = self._reopening.setdefault(server, asyncio.Lock())
        async with lock:
            current = self._sessions.get(server)
            if current is not None and current is not expired:
                return current
            await self._connect_one(self._specs[server])
            return self._sessions[server]

    def close(self) -> None:
        if self._stack is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._stack.aclose(), self._loop).result(10)
            except Exception:
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
