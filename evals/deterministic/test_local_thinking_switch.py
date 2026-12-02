"""DETERMINISTIC EVAL — the chat's Thinking switch for a local model.

A local model that thinks before it answers (qwen3) spends most of a turn on
the thinking: on a 16 GB laptop a two-sentence answer took 15.8 seconds with
it and 2.4 without. So a call to the local provider asks for no thinking
unless the person turns the switch on. Only the local row is asked: every
other provider's request is byte for byte what it was.

Ollama's OpenAI-compatible endpoint skips the thinking for
``reasoning_effort: "none"``. A local server that does not know the field
answers 400 naming it, and the call is made once more without it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from waku.config import Settings, load_settings
from waku.loop.models import OpenAICompatClient

STATIC = Path(__file__).resolve().parents[2] / "waku" / "ops" / "static"
MESSAGES = [{"role": "user", "content": "hello"}]


def _kwargs(client: OpenAICompatClient) -> dict:
    return client._to_openai(model="qwen3:8b", messages=MESSAGES, max_tokens=100)


def test_a_local_call_asks_for_no_thinking_by_default(monkeypatch):
    monkeypatch.delenv("WAKU_LOCAL_THINKING", raising=False)
    client = OpenAICompatClient(api_key="no-key-needed", base_url="http://localhost:11434/v1", local=True)
    assert _kwargs(client)["reasoning_effort"] == "none"


def test_the_switch_lets_a_local_model_think_on_the_next_call(monkeypatch):
    client = OpenAICompatClient(api_key="no-key-needed", base_url="http://localhost:11434/v1", local=True)
    monkeypatch.setenv("WAKU_LOCAL_THINKING", "1")
    assert "reasoning_effort" not in _kwargs(client), "read on every call, not when the client was built"
    monkeypatch.setenv("WAKU_LOCAL_THINKING", "")
    assert _kwargs(client)["reasoning_effort"] == "none"


def test_no_other_provider_is_told_anything(monkeypatch):
    monkeypatch.delenv("WAKU_LOCAL_THINKING", raising=False)
    client = OpenAICompatClient(api_key="sk-x", base_url="https://example.invalid/v1")
    assert "reasoning_effort" not in _kwargs(client)


def test_a_server_that_does_not_know_the_field_is_asked_again_without_it(monkeypatch):
    monkeypatch.delenv("WAKU_LOCAL_THINKING", raising=False)
    client = OpenAICompatClient(api_key="no-key-needed", base_url="http://localhost:1234/v1", local=True)
    seen: list[dict] = []

    class Refused(Exception):
        status_code = 400

    def create(**kwargs):
        seen.append(kwargs)
        if "reasoning_effort" in kwargs:
            raise Refused("Unrecognized request argument supplied: reasoning_effort")
        return "answer"

    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    assert client._call(_kwargs(client)) == "answer"
    assert len(seen) == 2 and "reasoning_effort" not in seen[1]
    assert seen[1]["messages"] == seen[0]["messages"], "nothing else about the call changes"


def test_another_400_is_not_retried(monkeypatch):
    monkeypatch.delenv("WAKU_LOCAL_THINKING", raising=False)
    client = OpenAICompatClient(api_key="no-key-needed", base_url="http://localhost:1234/v1", local=True)
    calls = []

    class Refused(Exception):
        status_code = 400

    def create(**kwargs):
        calls.append(1)
        raise Refused("model 'qwen3:8b' not found")

    client._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    try:
        client._call(_kwargs(client))
    except Refused:
        pass
    assert len(calls) == 1, "the real error is shown, not buried under a second try"


def test_settings_expose_the_switch_and_the_env_var_drives_it(monkeypatch):
    from waku.ops import settings_api

    monkeypatch.delenv("WAKU_LOCAL_THINKING", raising=False)
    assert settings_api.settings_info()["local_thinking"] is False
    assert load_settings().local_thinking is False
    monkeypatch.setenv("WAKU_LOCAL_THINKING", "1")
    assert settings_api.settings_info()["local_thinking"] is True
    assert load_settings().local_thinking is True


def test_an_explicit_setting_beats_the_env(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKU_LOCAL_THINKING", "1")
    assert Settings(home=tmp_path, local_thinking=False).local_thinking is False


def test_the_switch_can_be_turned_off_again():
    src = (Path(__file__).resolve().parents[2] / "waku/ops/settings_api.py").read_text(encoding="utf-8")
    assert '("local_thinking", "WAKU_LOCAL_THINKING")' in src, \
        "written by the same loop as the other toggles, where \"\" means off and absent means leave it"


def test_the_switch_shows_for_a_local_model_only():
    dock = (STATIC / "js" / "dock.js").read_text(encoding="utf-8")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="thinksw" hidden' in html and 'role="switch"' in html
    assert 'const local = st.provider === "local" && !!st.model;' in dock
    assert "wrap.hidden = !local;" in dock
    assert 'postJSON("/api/settings", {local_thinking: on ? "1" : ""})' in dock
