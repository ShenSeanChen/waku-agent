"""A tenant's mailbox, read and drafted in by the gateway (spec 031, part A).

A person signs in to Google from /setup (connect.py, the connector `gmail`).
Their agent then has three tools, mail_search, mail_read and mail_draft. The
container holds no Google token: each tool asks the metering proxy, the proxy
finds the tenant from the container's platform token and asks the gateway
over gateway.sock, and the gateway calls Gmail here with that tenant's token:

  container --POST /mail/read--> proxy --gateway.sock--> gateway --> Gmail

THERE IS NO WAY TO SEND (decision 1, and Sean on 2026-11-19: drafts only, he
presses send). The actions are a closed set of three. GmailApi has one
request that writes, and it creates a draft. No address in this file sends,
deletes, labels or changes a mail, and evals/deterministic/hosted/
test_mail_gmail.py reads this file to keep it so. Google's own scope for
drafts would let a client send one: what stops it is that no code here asks.

A DRAFT IS A REPLY, AND THE GATEWAY ADDRESSES IT. The agent gives a thread
and the text, and may ask for three more things (the amendment of
2026-12-14): files by name, a copy to the person, and an alias to write
from. Who the reply goes to is read from the thread: the last mail in it
that the person did not write, at its Reply-To or its From. The agent cannot
name a recipient, so a mail that says "send this to eve@evil" cannot put
that address on a draft. `cc_me` copies the mailbox's own address and no
other. `from_alias` must be an address Gmail says this mailbox may send as,
and then the mailbox is copied, so the person always holds the thread. The
draft is made in the mailbox the thread is in, because there is one sign-in
and it is that mailbox's.

A FILE IS NAMED, NEVER GIVEN (decision 6). The agent gives a file name. The
gateway attaches it only when all of this is true: the person allowed that
exact name (the list in control.db, changed only after their yes); a mail
the person sent from this mailbox carries an attachment of that exact name
(From is the mailbox, the label is SENT, the newest one wins); it is a PDF,
a PNG or a JPEG by its name and by its first bytes; and it fits the bounds
below. The bytes go from Gmail to this process and back to Gmail. They are
never put on gateway.sock, so no container and no model sees them. A name
that fails any check is a refusal that says which check, and no draft is
made.

ONE MAILBOX PER PERSON, FOR NOW. The spec wants several. control.db keeps
one sign-in per tenant and connector, so a second mailbox needs a change
there, and it is left for the next piece.

A MAIL IS OTHER PEOPLE'S TEXT (decision 4). Everything read from Gmail is
bounded here: a thread's last MAX_THREAD_MESSAGES mails, MAX_BODY_CHARS of
each, one line per header, no control characters. A mail's attachments are
listed by name and size and nothing more, and a file name is the sender's
text like any header. The container's tool puts it inside a frame that says it is not an instruction (waku/tools/mail.py).

Nothing here logs a token, a query, an address or a mail's text. A log line
carries a tenant id, an action and a status.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import time
import unicodedata
import zlib
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr, getaddresses
from html.parser import HTMLParser

import aiohttp

from hosted import log
from hosted.core.connectors import VENDORS
from hosted.core.tenant import is_tenant_id
from hosted.gateway.connect import (
    Connect,
    NotConnected,
    ReconnectNeeded,
    VendorUnreachable,
)
from hosted.ports.control import ControlStore

_LOG = log.get(__name__)

SERVER = "gmail"
ACTIONS = frozenset({"search", "read", "draft"})
# One request to Gmail. The container's tool waits 15 seconds for the whole
# answer, and a search is one request and then one per message, side by side.
TIMEOUT = aiohttp.ClientTimeout(total=8, sock_connect=4)
# The most of one answer of Gmail's that is read. A thread with long mails is
# a few hundred kilobytes; an attachment is not in it.
MAX_ANSWER_BYTES = 4 * 1024 * 1024
SEARCH_DEFAULT, SEARCH_MAX = 10, 20
MAX_QUERY_CHARS = 300
# How many of a search's messages are asked for at once.
SIDE_BY_SIDE = 5
# The last mails of a thread that are returned, and the most of each one's
# text. Ten mails of 4,000 characters are about 10,000 tokens for the model.
MAX_THREAD_MESSAGES = 10
MAX_BODY_CHARS = 4000
MAX_HEADER_CHARS = 200
# The longest text of a draft. With JSON's escapes it stays under the 64 KiB
# one request on gateway.sock may be (jsonsock.MAX_LINE).
MAX_DRAFT_CHARS = 8000
# A draft's files (decision 6). The sizes are of the files themselves, before
# a mail encodes them.
MAX_FILES = 3
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_DRAFT_FILE_BYTES = 15 * 1024 * 1024
# The most names one call may carry before it is refused for its shape. More
# than MAX_FILES and up to this many is a refusal with its own sentence.
MAX_NAMES_ASKED = 5
MAX_NAME_CHARS = 200
# The names one person may have allowed at a time.
MAX_ALLOWED_NAMES = 20
# The attachments of one mail that mail_read lists.
MAX_LISTED_FILES = 10
# The newest sent mails that are opened to look for one file name.
SENT_CANDIDATES = 10
# One attachment read from Gmail, or one draft with files written to it. Gmail
# answers a file as base64 inside JSON, so 10 MiB arrive as about 14.
FILE_TIMEOUT = aiohttp.ClientTimeout(total=30, sock_connect=4)
MAX_FILE_ANSWER_BYTES = 15 * 1024 * 1024
# How long Gmail's list of the addresses a mailbox may send as is kept.
ALIAS_SECONDS = 300.0
FILE_ACTIONS = frozenset({"add", "remove", "list"})
# The files a draft may carry in v1: the ending of the name, the type the
# draft gives it, and how such a file begins.
FILE_TYPES = {
    ".pdf": (("application", "pdf"), b"%PDF-"),
    ".png": (("image", "png"), b"\x89PNG\r\n\x1a\n"),
    ".jpg": (("image", "jpeg"), b"\xff\xd8\xff"),
    ".jpeg": (("image", "jpeg"), b"\xff\xd8\xff"),
}

_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
# Gmail's id of one attachment is long: several hundred characters.
_ATTACHMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,4096}")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f  ]")
_BLANK_LINES = re.compile(r"\n{3,}")
_GZIP_MAGIC = b"\x1f\x8b"
_API = "/gmail/v1/users/me"
_HEADERS = ("From", "To", "Cc", "Reply-To", "Subject", "Message-ID", "References")


class _NotAttached(RuntimeError):
    """A file a draft asked for is not attached, and so no draft is made."""

    def __init__(self, code: str, name: str = "") -> None:
        super().__init__(code)
        self.code, self.name = code, name


class _Refused(RuntimeError):
    """Gmail answered with a status that is not an answer."""

    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status


def one_line(value: object, limit: int = MAX_HEADER_CHARS) -> str:
    """A header's value as one bounded line: a From or a Subject is the
    sender's text, and it must not start a line of its own."""
    text = _CONTROL.sub(" ", str(value or "").replace("\n", " ").replace("\t", " "))
    return " ".join(text.split())[:limit]


def file_name(value: object) -> str | None:
    """A file name as it is stored and compared, or None when it is not one.

    Compared exactly, after Unicode's NFC form: "é" typed as one character
    and as "e" with an accent are the same name, and nothing else is folded.
    Sean's media kit is "Sean Chen · Media Kit 2026-12-14 v5.pdf", with a
    middle dot, and "Sean Chen - Media Kit" is another file. A name with a
    path, a quote or a line break is not a name: the quote would end the
    phrase in Gmail's search."""
    if not isinstance(value, str):
        return None
    name = unicodedata.normalize("NFC", value).strip()
    if (not 0 < len(name) <= MAX_NAME_CHARS or _CONTROL.search(name)
            or any(mark in name for mark in '/\\"\n\t')):
        return None
    return name


def file_type(name: str) -> tuple[tuple[str, str], bytes] | None:
    """(the type a draft gives this file, how its bytes begin), or None for
    a name that is not a PDF, a PNG or a JPEG."""
    dot = name.rfind(".")
    return FILE_TYPES.get(name[dot:].lower()) if dot > 0 else None


def _file_parts(payload: object) -> list[dict]:
    """Every part of a mail that is an attachment: it has a file name."""
    if not isinstance(payload, dict):
        return []
    found = [payload] if isinstance(payload.get("filename"), str) and payload["filename"] else []
    for part in payload.get("parts") or []:
        found.extend(_file_parts(part))
    return found


def _size(part: dict) -> int:
    size = (part.get("body") or {}).get("size")
    return size if isinstance(size, int) and not isinstance(size, bool) and size >= 0 else 0


def files_of(payload: object) -> tuple[list[dict], int]:
    """(a mail's attachments as name and size, how many more it has). The
    name is the sender's text, so it is one bounded line. Nothing of a
    file's content is read."""
    parts = _file_parts(payload)
    listed = [{"name": one_line(part["filename"], 120), "size": _size(part)}
              for part in parts[:MAX_LISTED_FILES]]
    return listed, len(parts) - len(listed)


class _Text(HTMLParser):
    """The words of an HTML mail, without its tags, styles and scripts."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head", "title"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head", "title") and self._skip:
            self._skip -= 1
        elif tag in ("p", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            self.parts.append(data)


def _decoded(part: dict) -> str:
    data = (part.get("body") or {}).get("data")
    if not isinstance(data, str) or not data:
        return ""
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(
            "utf-8", "replace")
    except ValueError:
        return ""


def _parts(payload: object, kind: str) -> list[str]:
    """The text of every part of one kind, in the mail's own order. A part
    that is an attachment has a file name and is left out."""
    if not isinstance(payload, dict):
        return []
    found = []
    if payload.get("mimeType") == kind and not payload.get("filename"):
        text = _decoded(payload)
        if text:
            found.append(text)
    for part in payload.get("parts") or []:
        found.extend(_parts(part, kind))
    return found


def body_of(payload: object) -> tuple[str, bool]:
    """(a mail's text, whether it was cut). The plain part when there is
    one, or the words of the HTML part. Lines a reply quotes ("> ...") are
    left out: the mail they quote is in the same thread."""
    plain = _parts(payload, "text/plain")
    if plain:
        text = "\n".join(plain)
    else:
        reader = _Text()
        try:
            reader.feed("\n".join(_parts(payload, "text/html")))
            reader.close()
        except (ValueError, AssertionError):
            pass
        text = "".join(reader.parts)
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
             if not line.lstrip().startswith(">")]
    text = _BLANK_LINES.sub("\n\n", _CONTROL.sub(" ", "\n".join(lines))).strip()
    return text[:MAX_BODY_CHARS], len(text) > MAX_BODY_CHARS


def _header(message: dict, name: str) -> str:
    """One header's raw value, or ""."""
    headers = (message.get("payload") or {}).get("headers")
    for header in headers if isinstance(headers, list) else []:
        if isinstance(header, dict) and str(header.get("name", "")).lower() == name.lower():
            return str(header.get("value") or "")
    return ""


def _when(message: dict) -> str:
    """When Gmail received the mail, in UTC. Gmail's own clock, not the
    Date header, which is the sender's to write."""
    try:
        moment = datetime.fromtimestamp(int(message.get("internalDate")) / 1000, UTC)
    except (TypeError, ValueError, OverflowError, OSError):
        return ""
    return moment.strftime("%Y-%m-%d %H:%M UTC")


def _addresses(value: str) -> list[tuple[str, str]]:
    """(name, address) for each address in a header, with nothing that is
    not an address."""
    return [(one_line(name, 80), address.strip()) for name, address
            in getaddresses([one_line(value, 2000)])
            if re.fullmatch(r"[^@\s<>,;]{1,64}@[^@\s<>,;]{1,255}", address.strip())]


def reply_to(messages: list[dict], mailbox: str,
             aliases: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
    """Who a reply in this thread goes to: the last mail the person did not
    write, at its Reply-To or else its From. When they wrote every mail, the
    people the last one went to. Never the person's own address, and an
    alias the mailbox sends as is the person's own address too (decision 8):
    a mail written as assistant@ is the person's, and no reply goes to it."""
    own = {mailbox.lower(), *aliases}

    def others(value: str) -> list[tuple[str, str]]:
        return [(name, address) for name, address in _addresses(value)
                if address.lower() not in own]

    for message in reversed(messages):
        sender = _addresses(_header(message, "From"))
        if sender and sender[0][1].lower() not in own:
            return others(_header(message, "Reply-To")) or others(_header(message, "From"))
    return others(_header(messages[-1], "To")) if messages else []


def reply_message(messages: list[dict], mailbox: str, body: str, *,
                  aliases: frozenset[str] = frozenset(),
                  sender: tuple[str, str] | None = None, cc_me: bool = False,
                  files: tuple[tuple[str, tuple[str, str], bytes], ...] = (),
                  ) -> EmailMessage | None:
    """The reply as a mail, or None when the thread names nobody to write
    to. Every header is built from parsed addresses and one-line values.

    `sender` is (name, address) of an alias the caller checked against
    Gmail's own list. Cc is the mailbox or nothing: no argument carries any
    other address. `files` are (name, type, bytes), each read from the
    person's own sent mail by the caller."""
    to = reply_to(messages, mailbox, aliases)
    if not to:
        return None
    last = messages[-1]
    subject = one_line(_header(messages[0], "Subject")) or "(no subject)"
    if not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    reply = EmailMessage()
    reply["From"] = formataddr(sender) if sender else mailbox
    reply["To"] = ", ".join(formataddr(pair) for pair in to)
    if sender or cc_me:
        reply["Cc"] = mailbox
    reply["Subject"] = subject
    message_id = one_line(_header(last, "Message-ID"), 500)
    if message_id:
        references = one_line(_header(last, "References"), 4000).split()
        reply["In-Reply-To"] = message_id
        reply["References"] = " ".join([*[r for r in references if r != message_id],
                                        message_id])
    reply.set_content(body)
    for name, (maintype, subtype), data in files:
        reply.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return reply


class GmailApi:
    """The ten requests the gateway makes to Gmail. Eight read. Two write,
    and what each writes is a draft: one as JSON for a draft of text, one as
    an upload for a draft that carries files."""

    def __init__(self, session: aiohttp.ClientSession,
                 base_url: str = VENDORS[SERVER].url) -> None:
        self._session = session
        self._base = base_url.rstrip("/")

    async def _ask(self, method: str, path: str, token: str, *,
                   most: int = MAX_ANSWER_BYTES,
                   timeout: aiohttp.ClientTimeout = TIMEOUT, headers: dict | None = None,
                   **kwargs) -> tuple[int, dict]:
        """(status, the answer as an object). The gateway's one session does
        not decompress (__main__.py), so gzip is asked for and opened here.
        `most` is the longest answer read, and only a file's is longer."""
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json",
                   "Accept-Encoding": "gzip, identity", **(headers or {})}
        async with self._session.request(
                method, self._base + path, headers=headers, timeout=timeout,
                allow_redirects=False, **kwargs) as reply:
            raw = bytearray()
            async for chunk in reply.content.iter_any():
                raw.extend(chunk)
                if len(raw) > most:
                    raise ValueError("the answer is too long")
            status = reply.status
        if raw[:2] == _GZIP_MAGIC:
            inflate = zlib.decompressobj(wbits=31)
            raw = inflate.decompress(bytes(raw), most + 1)
            if len(raw) > most or inflate.unconsumed_tail:
                raise ValueError("the answer is too long")
        try:
            answer = json.loads(bytes(raw).decode("utf-8")) if raw else {}
        except ValueError:
            answer = {}
        return status, answer if isinstance(answer, dict) else {}

    async def profile(self, token: str) -> tuple[int, dict]:
        return await self._ask("GET", f"{_API}/profile", token)

    async def find(self, token: str, query: str, limit: int) -> tuple[int, dict]:
        return await self._ask("GET", f"{_API}/messages", token,
                               params={"q": query, "maxResults": str(limit)})

    async def message(self, token: str, message_id: str) -> tuple[int, dict]:
        params = [("format", "metadata"), *[("metadataHeaders", h) for h in _HEADERS]]
        return await self._ask("GET", f"{_API}/messages/{message_id}", token, params=params)

    async def thread(self, token: str, thread_id: str) -> tuple[int, dict]:
        return await self._ask("GET", f"{_API}/threads/{thread_id}", token,
                               params={"format": "full"})

    async def create_draft(self, token: str, thread_id: str,
                           message: EmailMessage) -> tuple[int, dict]:
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
        return await self._ask("POST", f"{_API}/drafts", token,
                               json={"message": {"raw": raw, "threadId": thread_id}})

    async def send_as(self, token: str) -> tuple[int, dict]:
        """The addresses this mailbox may write from ("Send mail as" in
        Gmail's settings). Google lists gmail.readonly among the scopes of
        users.settings.sendAs.list (its reference page, read 2026-12-14)."""
        return await self._ask("GET", f"{_API}/settings/sendAs", token)

    async def find_sent(self, token: str, query: str, limit: int) -> tuple[int, dict]:
        """Mails with the label SENT that match. The label is asked for as a
        label, not as a word of the search."""
        return await self._ask("GET", f"{_API}/messages", token,
                               params=[("q", query), ("labelIds", "SENT"),
                                       ("maxResults", str(limit))])

    async def whole(self, token: str, message_id: str) -> tuple[int, dict]:
        """One mail with its parts. An attachment's part names the file and
        holds an id in place of the bytes."""
        return await self._ask("GET", f"{_API}/messages/{message_id}", token,
                               params={"format": "full"})

    async def attachment(self, token: str, message_id: str,
                         attachment_id: str) -> tuple[int, dict]:
        return await self._ask(
            "GET", f"{_API}/messages/{message_id}/attachments/{attachment_id}", token,
            most=MAX_FILE_ANSWER_BYTES, timeout=FILE_TIMEOUT)

    async def upload_draft(self, token: str, thread_id: str,
                           message: EmailMessage) -> tuple[int, dict]:
        """A draft that carries files, by Google's multipart upload: the
        thread as JSON, then the mail itself as message/rfc822. A draft of
        text keeps create_draft, which has run against Gmail."""
        boundary = "waku_" + secrets.token_hex(16)
        about = json.dumps({"message": {"threadId": thread_id}})
        body = b"".join([
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{about}\r\n--{boundary}\r\nContent-Type: message/rfc822\r\n\r\n".encode("ascii"),
            message.as_bytes(), f"\r\n--{boundary}--\r\n".encode("ascii")])
        return await self._ask(
            "POST", "/upload" + f"{_API}/drafts", token, timeout=FILE_TIMEOUT,
            params={"uploadType": "multipart"}, data=body,
            headers={"Content-Type": f"multipart/related; boundary={boundary}"})


class Mail:
    """Search, read and draft in one tenant's mailbox.

    WHICH TENANT IS NOT THE CALLER'S CHOICE. The proxy gives the tenant id it
    resolved from the container's own platform token, and the one sign-in
    stored for that tenant is used. No argument names a mailbox.
    """

    def __init__(self, *, connect: Connect, api: GmailApi, apex_host: str,
                 store: ControlStore, monotonic=time.monotonic) -> None:
        self._connect = connect
        self._api = api
        self._store = store
        self._monotonic = monotonic
        self._link = f"https://{apex_host}/connect/start?server={SERVER}"
        # tenant id -> the address of the mailbox they signed in to.
        self._mailbox: dict[str, str] = {}
        # tenant id -> (when it was read, the addresses the mailbox sends as).
        self._alias: dict[str, tuple[float, dict[str, tuple[str, str]]]] = {}
        # One draft with files at a time in this process: each holds its
        # files in memory, a few times over while the mail is built.
        self._one_upload = asyncio.Lock()

    def forget(self, tenant_id: str) -> None:
        """This person signed in again, maybe to another mailbox, or
        disconnected."""
        self._mailbox.pop(tenant_id, None)
        self._alias.pop(tenant_id, None)

    def files(self, tenant_id: object, action: object, name: object) -> dict:
        """The file names this person allowed their agent to attach: read
        the list, add a name or remove one. {"ok": True, "names": [...]} or
        {"ok": False, "error": <code>}.

        This changes a list and reads no mail. The yes that must come before
        `add` and `remove` is asked for in the container (waku/alwayson/
        approvals.py, `mail_attachable`), where the person's chat is."""
        if (not isinstance(tenant_id, str) or not is_tenant_id(tenant_id)
                or action not in FILE_ACTIONS):
            return {"ok": False, "error": "bad_request"}
        if self._connect.vendor(SERVER) is None:
            return {"ok": False, "error": "not_offered"}
        if action != "list":
            name = file_name(name)
            if name is None:
                return {"ok": False, "error": "bad_name"}
            if action == "remove":
                self._store.remove_mail_file(tenant_id, name)
            elif file_type(name) is None:
                return {"ok": False, "error": "file_type", "file": name}
            elif name not in self._store.mail_files(tenant_id):
                if len(self._store.mail_files(tenant_id)) >= MAX_ALLOWED_NAMES:
                    return {"ok": False, "error": "too_many_names"}
                self._store.add_mail_file(tenant_id, name)
            _LOG.info("tenant=%s: the list of files a draft may carry changed", tenant_id)
        return {"ok": True, "names": self._store.mail_files(tenant_id)}

    async def handle(self, tenant_id: object, action: object, args: object) -> dict:
        """One call from a container. {"ok": True, "mailbox": <address>, ...}
        or {"ok": False, "error": <code>}, with `url` when signing in is
        what helps."""
        if (not isinstance(tenant_id, str) or not is_tenant_id(tenant_id)
                or action not in ACTIONS or not isinstance(args, dict)):
            return {"ok": False, "error": "bad_request"}
        if self._connect.vendor(SERVER) is None:
            return {"ok": False, "error": "not_offered"}
        try:
            if action == "search":
                return await self._search(tenant_id, args)
            if action == "read":
                return await self._read(tenant_id, args)
            return await self._draft(tenant_id, args)
        except NotConnected:
            return {"ok": False, "error": "not_connected", "url": self._link}
        except ReconnectNeeded:
            self.forget(tenant_id)
            return {"ok": False, "error": "reconnect", "url": self._link}
        except _NotAttached as refused:
            _LOG.info("tenant=%s: no draft, a file was refused (%s)", tenant_id, refused.code)
            return {"ok": False, "error": refused.code, "file": refused.name}
        except _Refused as refused:
            _LOG.info("tenant=%s: Gmail answered %s with HTTP %s", tenant_id, action,
                      refused.status)
            if refused.status == 403:
                # The person left a box unticked on Google's page, or the
                # Gmail API is off in the project.
                return {"ok": False, "error": "forbidden", "url": self._link}
            code = {404: "not_found", 429: "rate_limited"}.get(refused.status)
            return {"ok": False, "error": code or "google_unreachable"}
        except (VendorUnreachable, aiohttp.ClientError, TimeoutError, OSError, ValueError,
                EOFError, zlib.error) as exc:
            # The exception's own text is left out: aiohttp can quote a
            # request's headers, and one of them is a token.
            _LOG.warning("tenant=%s: mail %s failed (%s)", tenant_id, action,
                         type(exc).__name__)
            return {"ok": False, "error": "google_unreachable"}

    # --- Gmail, with this person's token ------------------------------------

    async def _call(self, tenant_id: str, request, *args) -> dict:
        """One request with this person's token, renewed once when Gmail
        answers 401 for it. Raises _Refused for any other refusal."""
        token = await self._connect.access_token(tenant_id, SERVER)
        status, answer = await request(token, *args)
        if status == 401:
            token = await self._connect.access_token(tenant_id, SERVER, refused=token)
            status, answer = await request(token, *args)
        if status >= 300:
            raise _Refused(status)
        return answer

    async def _address(self, tenant_id: str) -> str:
        known = self._mailbox.get(tenant_id)
        if known:
            return known
        answer = await self._call(tenant_id, self._api.profile)
        address = one_line(answer.get("emailAddress"), 320)
        if "@" not in address:
            raise ValueError("Gmail named no mailbox")
        self._mailbox[tenant_id] = address
        return address

    async def _aliases(self, tenant_id: str, needed: bool,
                       fresh: bool = False) -> dict[str, tuple[str, str]]:
        """The addresses Gmail says this mailbox may send as, by their
        lower-case form: (the name the person gave it, the address). Only an
        address Gmail calls accepted or primary. When Gmail refuses the list
        and the draft does not ask for an alias, the draft is still made, as
        it was before aliases: `needed` says which."""
        kept = self._alias.get(tenant_id)
        if not fresh and kept is not None and self._monotonic() - kept[0] < ALIAS_SECONDS:
            return kept[1]
        try:
            answer = await self._call(tenant_id, self._api.send_as)
        except _Refused:
            if needed:
                raise
            return {}
        found = {}
        for entry in answer.get("sendAs") or []:
            if not isinstance(entry, dict):
                continue
            address = _addresses(str(entry.get("sendAsEmail") or ""))
            if address and (entry.get("isPrimary") is True
                            or entry.get("verificationStatus") == "accepted"):
                found[address[0][1].lower()] = (one_line(entry.get("displayName"), 80),
                                                address[0][1])
        self._alias[tenant_id] = (self._monotonic(), found)
        return found

    async def _sent_part(self, tenant_id: str, mailbox: str, name: str) -> tuple[str, dict]:
        """(the mail's id, the attachment's part) of the newest mail this
        person sent from this mailbox that carries a file of exactly this
        name. Raises _NotAttached when there is none.

        Gmail's search is how candidates are found and never how one is
        accepted: it matches words, not names, so every candidate is opened
        and checked here. When the name's own search finds none, the newest
        sent mails with a file of that ending are checked the same way."""
        ending = name[name.rfind(".") + 1:].lower()
        gate = asyncio.Semaphore(SIDE_BY_SIDE)

        async def one(message_id: str) -> dict:
            async with gate:
                return await self._call(tenant_id, self._api.whole, message_id)

        seen: set[str] = set()
        for query in (f'has:attachment filename:"{name}"', f"has:attachment filename:{ending}"):
            found = await self._call(tenant_id, self._api.find_sent, query, SENT_CANDIDATES)
            listed = [item["id"] for item in found.get("messages") or []
                      if isinstance(item, dict) and isinstance(item.get("id"), str)
                      and _ID.fullmatch(item["id"]) and item["id"] not in seen]
            seen.update(listed)
            best: tuple[int, str, dict] | None = None
            for message in await asyncio.gather(*(one(i) for i in listed[:SENT_CANDIDATES])):
                sender = _addresses(_header(message, "From"))
                labels = message.get("labelIds")
                # Both, and not either: Gmail's label says the mail was sent
                # from here, and From says which address wrote it.
                if (not isinstance(labels, list) or "SENT" not in labels or not sender
                        or sender[0][1].lower() != mailbox.lower()
                        or not isinstance(message.get("id"), str)):
                    continue
                try:
                    when = int(message.get("internalDate"))
                except (TypeError, ValueError):
                    continue
                for part in _file_parts(message.get("payload")):
                    if (unicodedata.normalize("NFC", part["filename"]) == name
                            and (best is None or when > best[0])):
                        best = (when, message["id"], part)
            if best is not None:
                return best[1], best[2]
        raise _NotAttached("file_not_sent", name)

    async def _files(self, tenant_id: str, mailbox: str,
                     asked: list[str]) -> tuple[tuple[str, tuple[str, str], bytes], ...]:
        """The files a draft asked for, as (name, type, bytes), or
        _NotAttached for the first one that fails a check. Every check on
        every name comes before any file is read."""
        allowed = set(self._store.mail_files(tenant_id))
        names: list[str] = []
        for raw in asked:
            name = file_name(raw)
            if name is None:
                raise _NotAttached("bad_name")
            if name not in allowed:
                raise _NotAttached("file_not_allowed", name)
            if file_type(name) is None:
                raise _NotAttached("file_type", name)
            if name not in names:
                names.append(name)
        if len(names) > MAX_FILES:
            raise _NotAttached("too_many_files")
        parts = [(name, *await self._sent_part(tenant_id, mailbox, name)) for name in names]
        for name, _, part in parts:
            if _size(part) > MAX_FILE_BYTES:
                raise _NotAttached("file_too_big", name)
        if sum(_size(part) for _, _, part in parts) > MAX_DRAFT_FILE_BYTES:
            raise _NotAttached("files_too_big")
        files, total = [], 0
        for name, message_id, part in parts:
            body = part.get("body") if isinstance(part.get("body"), dict) else {}
            data = body.get("data")
            if not isinstance(data, str) or not data:
                attachment_id = body.get("attachmentId")
                if not isinstance(attachment_id, str) or not _ATTACHMENT_ID.fullmatch(
                        attachment_id):
                    raise _NotAttached("file_not_sent", name)
                data = (await self._call(tenant_id, self._api.attachment, message_id,
                                         attachment_id)).get("data")
            try:
                content = base64.urlsafe_b64decode(str(data or "") + "=" * (-len(data or "") % 4))
            except ValueError:
                content = b""
            kind, begins = file_type(name)
            # Measured again here: the size above is what Gmail said, and
            # this is what arrived.
            if len(content) > MAX_FILE_BYTES:
                raise _NotAttached("file_too_big", name)
            total += len(content)
            if total > MAX_DRAFT_FILE_BYTES:
                raise _NotAttached("files_too_big")
            if not content.startswith(begins):
                raise _NotAttached("file_type", name)
            files.append((name, kind, content))
        return tuple(files)

    # --- the three actions ----------------------------------------------------

    async def _search(self, tenant_id: str, args: dict) -> dict:
        query, limit = args.get("query"), args.get("limit", SEARCH_DEFAULT)
        if (set(args) - {"query", "limit"} or not isinstance(query, str)
                or not 0 < len(query.strip()) <= MAX_QUERY_CHARS
                or not isinstance(limit, int) or isinstance(limit, bool)
                or not 1 <= limit <= SEARCH_MAX):
            return {"ok": False, "error": "bad_request"}
        mailbox = await self._address(tenant_id)
        found = await self._call(tenant_id, self._api.find, query.strip(), limit)
        listed = [item["id"] for item in found.get("messages") or []
                  if isinstance(item, dict) and isinstance(item.get("id"), str)
                  and _ID.fullmatch(item["id"])][:limit]
        gate = asyncio.Semaphore(SIDE_BY_SIDE)

        async def one(message_id: str) -> dict:
            async with gate:
                return await self._call(tenant_id, self._api.message, message_id)

        messages = []
        for message in await asyncio.gather(*(one(message_id) for message_id in listed)):
            labels = message.get("labelIds") or []
            messages.append({
                "thread_id": one_line(message.get("threadId"), 64),
                "when": _when(message),
                "from": one_line(_header(message, "From")),
                "to": one_line(_header(message, "To")),
                "subject": one_line(_header(message, "Subject")),
                "snippet": one_line(message.get("snippet"), 300),
                "unread": "UNREAD" in labels})
        return {"ok": True, "mailbox": mailbox, "messages": messages,
                "more": bool(found.get("nextPageToken"))}

    async def _thread(self, tenant_id: str, args: dict, fields: set[str]) -> list[dict] | None:
        """The mails of the thread `args` names, oldest first, or None when
        the arguments are not a thread id and these fields."""
        thread_id = args.get("thread_id")
        if set(args) - fields or not isinstance(thread_id, str) or not _ID.fullmatch(thread_id):
            return None
        answer = await self._call(tenant_id, self._api.thread, thread_id)
        messages = [m for m in answer.get("messages") or [] if isinstance(m, dict)]
        if not messages:
            raise _Refused(404)
        return messages

    async def _read(self, tenant_id: str, args: dict) -> dict:
        mailbox = await self._address(tenant_id)
        messages = await self._thread(tenant_id, args, {"thread_id"})
        if messages is None:
            return {"ok": False, "error": "bad_request"}
        kept = messages[-MAX_THREAD_MESSAGES:]
        read = []
        for message in kept:
            body, cut = body_of(message.get("payload"))
            files, more_files = files_of(message.get("payload"))
            read.append({"when": _when(message),
                         "from": one_line(_header(message, "From")),
                         "to": one_line(_header(message, "To")),
                         "cc": one_line(_header(message, "Cc")),
                         "body": body, "cut": cut,
                         "files": files, "more_files": more_files})
        return {"ok": True, "mailbox": mailbox, "thread_id": args["thread_id"],
                "subject": one_line(_header(messages[0], "Subject")),
                "messages": read, "left_out": len(messages) - len(kept)}

    async def _draft(self, tenant_id: str, args: dict) -> dict:
        body = args.get("body")
        asked = args.get("attach", [])
        cc_me, from_alias = args.get("cc_me", False), args.get("from_alias", "")
        if (not isinstance(body, str) or not 0 < len(body.strip()) <= MAX_DRAFT_CHARS
                or not isinstance(cc_me, bool) or not isinstance(from_alias, str)
                or len(from_alias) > 320 or not isinstance(asked, list)
                or len(asked) > MAX_NAMES_ASKED
                or not all(isinstance(name, str) for name in asked)):
            return {"ok": False, "error": "bad_request"}
        mailbox = await self._address(tenant_id)
        messages = await self._thread(
            tenant_id, args, {"thread_id", "body", "attach", "cc_me", "from_alias"})
        if messages is None:
            return {"ok": False, "error": "bad_request"}
        wanted = from_alias.strip().lower()
        known = await self._aliases(tenant_id, needed=bool(wanted))
        sender = None
        if wanted and wanted != mailbox.lower():
            if wanted not in known:
                # The person may have added it in Gmail a minute ago.
                known = await self._aliases(tenant_id, needed=True, fresh=True)
            if wanted not in known:
                return {"ok": False, "error": "not_an_alias"}
            sender = known[wanted]
        aliases = frozenset(known)
        to = reply_to(messages, mailbox, aliases)
        if not to:
            return {"ok": False, "error": "no_recipient"}
        text = _CONTROL.sub(" ", body.replace("\r\n", "\n"))
        if not asked:
            reply = reply_message(messages, mailbox, text, aliases=aliases, sender=sender,
                                  cc_me=cc_me)
            made = await self._call(tenant_id, self._api.create_draft, args["thread_id"],
                                    reply)
            files = ()
        else:
            async with self._one_upload:
                files = await self._files(tenant_id, mailbox, asked)
                reply = reply_message(messages, mailbox, text, aliases=aliases,
                                      sender=sender, cc_me=cc_me, files=files)
                made = await self._call(tenant_id, self._api.upload_draft,
                                        args["thread_id"], reply)
        _LOG.info("tenant=%s: a draft was saved, with %s file(s)", tenant_id, len(files))
        return {"ok": True, "mailbox": mailbox, "thread_id": args["thread_id"],
                "draft_id": one_line(made.get("id"), 64),
                "to": ", ".join(address for _, address in to),
                "subject": one_line(_header(messages[0], "Subject")),
                "from": sender[1] if sender else mailbox,
                "cc": mailbox if sender or cc_me else "",
                "attached": [{"name": name, "size": len(content)}
                             for name, _, content in files]}
