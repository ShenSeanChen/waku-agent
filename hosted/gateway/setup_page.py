"""GET /setup on the apex: the three steps, and which are done (spec 026 C4).

  1. Sign in          done when the browser holds an active tenant's session
  2. Add to Slack     done when that tenant connected a workspace. It goes
                      back to "to do", with "Reconnect Slack", when the
                      gateway cannot open the workspace's stored token
  3. Mention @Waku    done with step 2: nothing is left to set up

The gateway renders the page for the person asking, so the page has no
script and its policy allows none. Each step's state is a `data-state` on its
list item and a word beside it: done, todo, or off when this server has no
Slack app configured.

Under the steps the page lists the connectors a person can sign in to (spec
029): Notion, Linear and, when this server holds its GitHub App, GitHub.
Gmail is listed when this server holds its Google client (spec 031).
Each has "Connect", or "Connected" once the gateway holds that person's
tokens. The Connections page (spec 030) replaces this list.

When this server offers Gmail, a signed-in person also sees the file names a
mail draft may carry, and can add or remove one (spec 031, task G8). This is
the fallback until hosted Waku can ask its person for a yes (spec 029, group
C): the agent's own `mail_attachable` parks for that yes, which nobody can give
here yet. Only that part of the page runs a script, setup.js from this origin,
because a change must be a JSON POST: the gateway's CSRF pair (JSON and this
host's Origin) then guards it like every other POST, and native form posts
stay off. Without Gmail the page runs no script at all.

EVERYTHING THAT IS NOT THIS FILE'S OWN TEXT IS ESCAPED. The workspace's name
comes from Slack, and the outcome in `?slack=` comes from a URL anybody can
write, so the outcome is looked up in a closed set and never shown itself.
"""

from __future__ import annotations

import html
from pathlib import Path

from aiohttp import web

from hosted.core.connectors import VENDORS
from hosted.gateway import answers, connect, slack
from hosted.gateway.mail import MAX_ALLOWED_NAMES
from hosted.ports.control import SlackInstall

TEMPLATE = Path(__file__).resolve().parent.parent / "templates" / "setup.html"

# The way in from waku.one (waku.one's Integrations page links here). waku.one's
# server asks the bearer route for a one-time URL with the person's Supabase
# token, the same way it asks /v1/embed for the chat, and the browser opens it:
#
#     POST https://<apex>/v1/setup-link        (bearer, server to server)
#         -> {"url": "https://<apex>/auth/setup?code=<code>",
#             "expires_at": <unix seconds>}
#     GET  https://<apex>/auth/setup?code=<code>   (a new tab, same-site)
#         -> Set-Cookie: __Host-waku_session=...   (the apex's own session)
#         -> 302 /setup
#
# Without it a person already signed in to waku.one met "Sign in" here and a
# second email link. The code is sixty seconds and single use, from its own
# HandoffCodes, so a sign-in code or an embed code cannot be spent here.
LINK_API_PATH = "/v1/setup-link"
AUTH_PATH = "/auth/setup"
LINK_POST_ONLY = "Ask for a setup link with a POST."

# How an install ended, as the callback reports it in /setup?slack=<outcome>.
OUTCOMES = {
    slack.CONNECTED: "Slack is connected.",
    slack.DENIED: "Slack was not connected, because the request was cancelled in Slack.",
    slack.EXPIRED: "That link expired before Slack answered. Press Add to Slack again.",
    slack.FAILED: "Slack did not finish the install. Press Add to Slack again.",
    slack.TAKEN: "That workspace is already connected to another Waku account.",
}
# How a connector's sign-in ended, as /setup?connect=<outcome>&server=<name>.
# `{title}` is the vendor's name from this code's own list, never the query's.
CONNECT_OUTCOMES = {
    connect.CONNECTED: "{title} is connected. Its tools are there in your agent's next answer.",
    connect.DENIED: "{title} was not connected, because the request was cancelled there.",
    connect.EXPIRED: "That link expired before the sign-in finished. Press Connect again.",
    connect.FAILED: "{title} did not finish the sign-in. Press Connect again.",
}
CONNECTORS_HEAD = "Connect your tools"
CONNECTOR_WORDS = {"connected": "Connected", "reconnect": "To do", "todo": "To do"}
DIRECT_READY = ("You can also write to Waku in a private chat in Slack. It answers only "
                "you there.")
DIRECT_NEEDS_UPDATE = ("To write to Waku in a private chat in Slack, press Update "
                       "permissions once.")
SLACK_OFF = "Slack is not available on this server yet."
STATE_WORDS = {"done": "Done", "todo": "To do", "off": "Not available"}

# No script-src, so default-src 'none' is what a script gets.
POLICY = ("default-src 'none'; style-src 'self'; img-src 'self'; font-src 'self'; "
          "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
# The page with the list of mail files: its one script, from this origin, and
# the one place it sends to. Still no inline script and no native form post.
POLICY_WITH_SCRIPT = POLICY.replace(
    "default-src 'none';", "default-src 'none'; script-src 'self'; connect-src 'self';")

# Spec 031 G8: where the page's script changes the list of file names.
#     POST /setup/mail-files {"action": "add" | "remove", "name": "<file name>"}
#         -> {"ok": true, "names": [...]}
#         or {"ok": false, "error": <code>, "message": <sentence>}
MAIL_FILES_PATH = "/setup/mail-files"
MAIL_FILES_ACTIONS = frozenset({"add", "remove"})
MAIL_FILES_OFF = "Gmail is not available on this server."
MAIL_FILES_BODY = 'Send {"action": "add" or "remove", "name": "<file name>"}.'
MAIL_FILES_HEAD = "Files a mail draft may carry"
MAIL_FILES_DETAIL = (
    "Waku attaches a file to a draft only when you sent it from your Gmail before "
    "and its exact name is on this list. Type the name as it shows in that mail, "
    "with its ending. PDF, PNG and JPEG files only.")
MAIL_FILES_EMPTY = "No file names yet."
# What the person reads when a change is refused, by the code Mail.files gives.
MAIL_FILE_REFUSALS = {
    "bad_name": ("A file is named by its exact name with its ending, such as "
                 "Media Kit.pdf, and without a folder."),
    "file_type": "'{file}' is not a PDF, a PNG or a JPEG, and only those can be attached.",
    "too_many_names": f"The list holds {MAX_ALLOWED_NAMES} names. Remove one first.",
    "not_offered": MAIL_FILES_OFF,
}
MAIL_FILE_REFUSED = "That change was refused."
SCRIPT_TAG = '<script src="/auth/static/setup.js" defer></script>\n'


def _button(href: str, label: str, *, secondary: bool = False) -> str:
    level = ' class="secondary"' if secondary else ""
    return (f'<p><a data-slot="button"{level} href="{html.escape(href, quote=True)}">'
            f"{html.escape(label)}</a></p>")


def _step(number: int, name: str, state: str, title: str, detail: str,
          action: str = "") -> str:
    return (f'    <li data-step="{name}" data-state="{state}">'
            f'<span class="number">{number}</span>'
            f"<div><h2>{html.escape(title)}</h2>"
            f'<p class="detail">{html.escape(detail)}</p>{action}</div>'
            f'<span class="state">{STATE_WORDS[state]}</span></li>\n')


def _connectors(signed_in: bool, connectors: list[tuple[str, str, str]]) -> str:
    """The list of connectors, or nothing when this server offers none. Each
    item is (name, title, state), and the state is `connected`, `reconnect`
    or `todo` (connect.Connect.states)."""
    if not connectors:
        return ""
    items = ""
    for name, title, state in connectors:
        start = f"{connect.START_PATH}?server={name}"
        if not signed_in:
            detail, action = "Sign in first.", ""
        elif state == "connected" and name in VENDORS and not VENDORS[name].mcp:
            # Gmail: what the agent can do there is the vendor's own note.
            detail = f"{title} is connected."
            action = _button(start, f"Sign in to {title} again", secondary=True)
        elif state == "connected":
            detail = (f"Your agent can read {title}. It cannot change anything there "
                      "yet: a change needs your yes, and that is not built here.")
            action = _button(start, f"Sign in to {title} again", secondary=True)
        elif state == "reconnect":
            detail = f"Waku lost its sign-in to {title}. Connect it again."
            action = _button(start, f"Reconnect {title}")
        else:
            detail = f"Sign in on {title}'s own page. Waku never sees your password."
            action = _button(start, f"Connect {title}")
        # What the agent can reach there, for a vendor that has such a
        # sentence (GitHub: the repositories its app is installed on).
        note = VENDORS[name].note if signed_in and name in VENDORS else ""
        detail = f"{detail} {note}".strip()
        done = "done" if signed_in and state == "connected" else "todo"
        items += (f'    <li data-connector="{html.escape(name, quote=True)}" '
                  f'data-state="{done}"><span class="number"></span>'
                  f"<div><h2>{html.escape(title)}</h2>"
                  f'<p class="detail">{html.escape(detail)}</p>{action}</div>'
                  f'<span class="state">{CONNECTOR_WORDS[state] if signed_in else "To do"}'
                  "</span></li>\n")
    return (f'  <h2 id="connectors-head">{html.escape(CONNECTORS_HEAD)}</h2>\n'
            f'  <ol id="connectors">\n{items}  </ol>\n')


def mail_file_refusal(answer: dict) -> str:
    """The sentence for a change Mail.files refused. The file name in it is
    the person's own text, and the page's script shows it as text."""
    sentence = MAIL_FILE_REFUSALS.get(answer.get("error"), MAIL_FILE_REFUSED)
    return sentence.format(file=answer.get("file", ""))


def _mail_files(names: list[str] | None) -> str:
    """The list of file names a draft may carry, with Remove and Allow, or
    nothing when the person is not signed in or Gmail is not offered."""
    if names is None:
        return ""
    items = "".join(
        f'    <li data-file="{html.escape(name, quote=True)}">'
        f'<span class="file">{html.escape(name)}</span>'
        f'<button type="button" data-slot="button" class="secondary" '
        f'data-remove="{html.escape(name, quote=True)}">Remove</button></li>\n'
        for name in names)
    if not items:
        items = f'    <li class="empty">{html.escape(MAIL_FILES_EMPTY)}</li>\n'
    return (f'  <h2 id="mail-files-head">{html.escape(MAIL_FILES_HEAD)}</h2>\n'
            f'  <p class="detail">{html.escape(MAIL_FILES_DETAIL)}</p>\n'
            f'  <ul id="mail-files" data-path="{MAIL_FILES_PATH}">\n{items}  </ul>\n'
            '  <form id="mail-file-add">'
            '<label for="mail-file-name">File name</label>'
            '<input id="mail-file-name" name="name" type="text" maxlength="200" '
            'autocomplete="off" required>'
            '<button type="submit" data-slot="button">Allow</button></form>\n'
            '  <p id="mail-files-status" role="status"></p>\n')


def render(*, signed_in: bool, slack_on: bool, install: SlackInstall | None,
           outcome: str, login_url: str, dashboard_url: str,
           connectors: list[tuple[str, str, str]] | None = None,
           connect_outcome: str = "", connect_server: str = "",
           mail_files: list[str] | None = None) -> web.Response:
    # A workspace whose stored token cannot be opened is not connected: it
    # hears mentions and cannot answer. slack.check_tokens marks it.
    lost = signed_in and install is not None and install.needs_reconnect
    connected = signed_in and install is not None and not lost
    steps = _step(
        1, "sign-in", "done" if signed_in else "todo", "Sign in",
        "You are signed in." if signed_in
        else "Sign in with a link sent to your email.",
        "" if signed_in else _button(login_url, "Sign in"))
    if not slack_on:
        steps += _step(2, "slack", "off", "Add to Slack", SLACK_OFF)
    elif lost:
        steps += _step(
            2, "slack", "todo", "Add to Slack",
            f"Waku lost its connection to {install.team_name}. Reconnect it, and "
            "Waku answers there again.",
            _button(slack.INSTALL_PATH, "Reconnect Slack"))
    elif connected:
        steps += _step(
            2, "slack", "done", "Add to Slack",
            f"Connected to {install.team_name}.",
            # Both open Slack's approval page. "Update permissions" is the
            # same workspace approved again, which is what a person wants
            # when Waku asks for a new permission.
            _button(slack.INSTALL_PATH, "Update permissions")
            + _button(slack.INSTALL_PATH, "Connect a different workspace", secondary=True))
    else:
        steps += _step(
            2, "slack", "todo", "Add to Slack",
            "Choose your workspace and approve Waku. No token is copied."
            if signed_in else "Sign in first.",
            _button(slack.INSTALL_PATH, "Add to Slack") if signed_in else "")
    # A direct message is answered for the person who added the app, and a
    # workspace added before 2026-11-20 has no record of who that was. Slack's
    # approval page records it, so that person is told to go through it once.
    direct = (DIRECT_READY if connected and install.installer_user_id
              else DIRECT_NEEDS_UPDATE)
    steps += _step(
        3, "mention", "done" if connected else "todo", "Mention @Waku",
        f"Invite @Waku to a channel and mention it. It answers in the thread. {direct}"
        if connected else "After Slack is connected, mention @Waku in a channel.",
        _button(dashboard_url, "Open your agent", secondary=True) if connected else "")
    sentence = OUTCOMES.get(outcome, "") if signed_in else ""
    connectors = connectors or []
    # The vendor's title comes from this server's own list: the name in the
    # query only picks one, and a name that is not on the list shows nothing.
    title = next((title for name, title, _ in connectors if name == connect_server), "")
    if (not sentence and signed_in and connect_outcome in CONNECT_OUTCOMES
            and (title or connect_outcome == connect.EXPIRED)):
        sentence = CONNECT_OUTCOMES[connect_outcome].format(title=title)
        outcome = connect_outcome
    notice = (f'  <p id="notice" role="status" data-outcome="{outcome}">'
              f"{html.escape(sentence)}</p>\n" if sentence else "")
    # The list of mail files is the person's own, so only theirs is shown.
    files = mail_files if signed_in else None
    body = (TEMPLATE.read_text(encoding="utf-8")
            .replace("@@NOTICE@@", notice).replace("@@STEPS@@", steps)
            .replace("@@CONNECTORS@@", _connectors(signed_in, connectors))
            .replace("@@MAIL_FILES@@", _mail_files(files))
            .replace("@@SCRIPT@@", SCRIPT_TAG if files is not None else ""))
    response = web.Response(text=body, content_type="text/html", charset="utf-8")
    response.headers["Content-Security-Policy"] = (POLICY if files is None
                                                   else POLICY_WITH_SCRIPT)
    return answers.harden(response)
