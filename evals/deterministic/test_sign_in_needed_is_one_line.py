"""DETERMINISTIC EVAL — a lapsed sign-in is one line, not a traceback per turn.

The MCP library logs every exception in its sign-in flow with
`logger.exception("OAuth flow error")`. Waku raises SignInNeeded there on
purpose (spec 038): the server is left out of the turn and Waku says so in
one line. On 2026-11-29 a lapsed treg sign-in printed a full traceback on
every turn of the dashboard. That record is now dropped; any other error in
the flow still logs with its traceback.
"""

from __future__ import annotations

import logging

from waku.tools.mcp_oauth import SignInNeeded

SDK = logging.getLogger("mcp.client.auth.oauth2")


def _log(error: Exception, caplog) -> list[logging.LogRecord]:
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=SDK.name):
        try:
            raise error
        except Exception:
            SDK.exception("OAuth flow error")
    return [r for r in caplog.records if r.name == SDK.name]


def test_sign_in_needed_logs_nothing(caplog):
    assert _log(SignInNeeded("'treg' needs a sign-in"), caplog) == []


def test_any_other_flow_error_still_logs_its_traceback(caplog):
    records = _log(RuntimeError("the token endpoint answered 500"), caplog)
    assert len(records) == 1 and records[0].exc_info is not None


def test_the_filter_is_added_once():
    from waku.tools import mcp_oauth

    count = sum(isinstance(f, mcp_oauth._QuietSignIn) for f in SDK.filters)
    assert count == 1
