"""DETERMINISTIC EVAL — a model server running on this computer counts as set up.

On 2026-11-29 a fresh install with Ollama running showed the Local card as not
set up and offered no local model in the chat, until someone typed the
address and pinned models by hand. A key_optional row is now ready when a
server answers `GET /models` at its default address. Only this computer is
ever asked, never in a hosted container, and at most every 30 seconds.
"""

from __future__ import annotations

import http.server
import threading

import pytest

from waku.loop import models


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    models._answers_cache.clear()
    for name in ("WAKU_HOSTED", "WAKU_PROVIDER", "WAKU_LOCAL_BASE_URL", "WAKU_LOCAL_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("WAKU_LOCAL_PROBE", "1")   # evals/conftest.py turns it off for the rest
    yield
    models._answers_cache.clear()


@pytest.fixture
def server():
    hits = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"data": []}')

        def log_message(self, *args):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1", hits
    httpd.shutdown()


def test_a_running_server_makes_local_ready(server, monkeypatch):
    base, hits = server
    import dataclasses

    local = dataclasses.replace(models.PROVIDERS["local"], base_url=base)
    assert local.has_credentials("local") is True
    assert hits == ["/v1/models"]


def test_the_answer_is_kept_for_a_while(server):
    base, hits = server
    assert models.local_server_answers(base) and models.local_server_answers(base)
    assert len(hits) == 1


def test_nothing_listening_means_not_ready(monkeypatch):
    import dataclasses

    local = dataclasses.replace(models.PROVIDERS["local"], base_url="http://127.0.0.1:9/v1")
    assert local.has_credentials("local") is False


def test_another_host_is_never_asked():
    assert models.local_server_answers("https://api.example.com/v1") is False


def test_a_hosted_container_never_asks(server, monkeypatch):
    base, hits = server
    monkeypatch.setenv("WAKU_HOSTED", "1")
    assert models.local_server_answers(base) is False
    assert hits == []


def test_a_row_with_a_key_never_asks(monkeypatch):
    called = []
    monkeypatch.setattr(models, "local_server_answers", lambda url: called.append(url) or False)
    assert models.PROVIDERS["anthropic"].has_credentials("anthropic") in (True, False)
    assert called == []


def test_it_can_be_turned_off(server, monkeypatch):
    base, hits = server
    monkeypatch.setenv("WAKU_LOCAL_PROBE", "0")
    assert models.local_server_answers(base) is False
    assert hits == []
