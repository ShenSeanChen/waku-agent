"""Which first-party app a chat turn came from, for attribution only.

The iPhone app, the Android app and waku.one name themselves with
`X-Waku-Client: <client>/<version>` (waku-memory spec 108). The agent names
two channels itself: `waku-slack` for a turn that came from Slack, and
`waku-web` for the chat waku.one frames (waku-memory spec 117). `waku-watch`
is the watch app's. Waku Memory's `POST /agent-usage` records that as the
usage row's harness, and falls back to `waku` without it. The hosted path
is gateway -> tenant container -> proxy -> Waku Memory, and each hop passes
the header on only when it has this exact shape. It is never trusted for anything else: not identity, not
limits, not price. A tenant container could set any value it likes, and the
worst it can do is mislabel its own owner's usage.
"""

from __future__ import annotations

import re

HEADER = "X-Waku-Client"
_SHAPE = re.compile(r"waku-(ios|android|web|slack|watch)/[\w.\-]{1,40}", re.ASCII)


def client_name(value: str | None) -> str:
    """The header's value when it is well-formed, else ""."""
    return value if value and _SHAPE.fullmatch(value) else ""
