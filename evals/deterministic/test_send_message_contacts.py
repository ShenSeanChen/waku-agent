"""DETERMINISTIC EVAL: send_message resolves contact aliases from contacts.json."""

from __future__ import annotations

import json

from waku.alwayson import approvals, outbox
from waku.db import connect
from waku.tools import messages


def test_resolve_address_reads_contacts_case_insensitively(tmp_path):
    (tmp_path / "contacts.json").write_text(
        json.dumps({"Alex": "telegram:77", "Team": "slack:C0123ABC"}),
        encoding="utf-8",
    )
    assert outbox.resolve_address("alex", tmp_path) == ("telegram", {"chat_id": 77})
    assert outbox.resolve_address("TEAM", tmp_path) == ("slack", {"channel": "C0123ABC"})
    assert outbox.resolve_address("unknown", tmp_path) is None


def test_invalid_contacts_json_or_bad_target_fails_closed(tmp_path):
    (tmp_path / "contacts.json").write_text("{not json", encoding="utf-8")
    assert outbox.resolve_address("alex", tmp_path) is None

    (tmp_path / "contacts.json").write_text(
        json.dumps({"alex": "not-an-address", "list": [1, 2]}),
        encoding="utf-8",
    )
    assert outbox.resolve_address("alex", tmp_path) is None
    assert outbox.resolve_address("list", tmp_path) is None


def test_send_message_to_contact_still_requires_approval_outside_serve(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKU_OWNER", "telegram:42")
    (tmp_path / "contacts.json").write_text(json.dumps({"alex": "telegram:77"}), encoding="utf-8")

    said = messages.make_tool(tmp_path).fn(to="Alex", body="Meet at 3.")
    assert "approv" in said.lower()

    conn = connect(tmp_path)
    try:
        rows = conn.execute("SELECT * FROM outbox").fetchall()
    finally:
        conn.close()
    assert rows == []


def test_send_message_to_contact_succeeds_when_run_is_approved(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKU_OWNER", "telegram:42")
    (tmp_path / "contacts.json").write_text(json.dumps({"alex": "telegram:77"}), encoding="utf-8")

    with outbox.running(tmp_path, "r1", ("telegram", {"chat_id": 42}), approved_key="k1"):
        said = messages.make_tool(tmp_path).fn(to="Alex", body="Meet at 3.")
    assert "telegram:77" in said

    conn = connect(tmp_path)
    try:
        row = conn.execute("SELECT channel, target, body, status FROM outbox").fetchone()
    finally:
        conn.close()
    assert tuple(row) == ("telegram", '{"chat_id": 77}', "Meet at 3.", "pending")


def test_approval_card_shows_resolved_address_for_contact(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKU_HOME", str(tmp_path))
    (tmp_path / "contacts.json").write_text(
        json.dumps({"Alex": "telegram:77", "Bug": "github:acme/app#12"}),
        encoding="utf-8",
    )

    assert (
        approvals.describe("send_message", {"to": "Alex", "body": "Meet at 3."})
        == 'Send to Alex (telegram:77): "Meet at 3."'
    )
    assert (
        approvals.describe("send_message", {"to": "Bug", "body": "Looking into it."})
        == 'Comment on acme/app#12: "Looking into it."'
    )
    assert (
        approvals.describe("send_message", {"to": "telegram:77", "body": "Hi."})
        == 'Send to telegram:77: "Hi."'
    )
