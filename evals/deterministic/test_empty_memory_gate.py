"""The retrieval gate spends a model call only when a store can have memories."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from evals.helpers import ScriptedClient, make_waku, response, text_block
from waku.config import Settings
from waku.db import connect
from waku.memory import Memory


@pytest.fixture
def memory(tmp_path):
    settings = Settings(home=tmp_path, semantic_store="sqlite", episodic_store="sqlite")
    client = SimpleNamespace(messages=SimpleNamespace(create=Mock(return_value=response([
        text_block('{"retrieve": true, "query": "Alex", "reason": "asks about Alex"}')
    ]))))
    conn = connect(tmp_path)
    try:
        yield Memory(conn, settings, client)
    finally:
        conn.close()


def test_an_empty_sqlite_memory_skips_the_model_call(memory):
    memory.gate_query = "a previous turn's query"
    notify = Mock()

    assert memory.gated_retrieve("Who is Alex?", notify=notify) == ""

    memory.client.messages.create.assert_not_called()
    assert memory.gate_query == ""
    notify.assert_called_once_with("gate", {"decision": "skip", "reason": "No saved memories."})


@pytest.mark.parametrize("store", ["facts", "episodes"])
def test_either_sqlite_store_can_enable_retrieval(memory, store):
    assert memory.gated_retrieve("Who is Alex?") == ""
    memory.client.messages.create.assert_not_called()
    if store == "facts":
        memory.facts.add("alex", "Alex takes morning meetings.")
    else:
        memory.episodes.add("Alex planned a demo.", happened_at="2026-01-01")

    assert "Alex" in memory.gated_retrieve("Who is Alex?")

    memory.client.messages.create.assert_called_once()


@pytest.mark.parametrize("store", ["facts", "episodes"])
def test_external_stores_can_supply_memories_when_sqlite_is_empty(memory, monkeypatch, store):
    search = Mock(return_value=["Alex takes morning meetings."])
    monkeypatch.setattr(memory, store, SimpleNamespace(search=search))

    assert memory.gated_retrieve("Who is Alex?") == "Alex takes morning meetings."

    search.assert_called_once()
    memory.client.messages.create.assert_called_once()


def test_first_reply_on_an_empty_home_takes_one_model_call(tmp_path):
    client = ScriptedClient([response([text_block("Hi!")])])
    client.messages.create = Mock(wraps=client.messages.create)
    app = make_waku(tmp_path, client=client, semantic_store="sqlite", episodic_store="sqlite",
                    consolidate_every=6)
    try:
        assert app.respond("Hello").reply == "Hi!"
        client.messages.create.assert_called_once()
    finally:
        app.close()
