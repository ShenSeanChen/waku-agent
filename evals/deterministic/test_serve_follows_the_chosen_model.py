"""DETERMINISTIC EVAL — a long-running listener answers with the model chosen now.

`waku serve`, and the listeners the dashboard starts, build their agent once
and keep it. A person who then picked another model in the chat still got
Slack replies from the old one: on 2026-11-29 the chat was moved to a Bedrock
model and Slack went on answering with local qwen3:8b. Before each run the
holder now compares the provider and model in the settings with the ones its
agent was built with, and builds the agent again when they differ.
"""

from __future__ import annotations

from types import SimpleNamespace

from waku.alwayson import worker
from waku.tools import connectors


def _run(monkeypatch, tmp_path, chosen: dict):
    built: list[tuple[str, str]] = []
    closed: list[int] = []

    def factory():
        built.append((chosen["provider"], chosen["model"]))
        return SimpleNamespace(settings=SimpleNamespace(home=tmp_path, provider=chosen["provider"],
                                                        model=chosen["model"]),
                               close=lambda: closed.append(1))

    monkeypatch.setattr(connectors, "ready", lambda home: frozenset())
    monkeypatch.setattr("waku.config.load_settings",
                        lambda: SimpleNamespace(provider=chosen["provider"], model=chosen["model"]))
    return worker.AgentRun(factory, log=lambda line: None), built


def test_the_agent_is_kept_while_the_choice_stays(monkeypatch, tmp_path):
    chosen = {"provider": "local", "model": "qwen3:8b"}
    run, built = _run(monkeypatch, tmp_path, chosen)
    run._build()
    run._build()
    assert built == [("local", "qwen3:8b")], "one agent, built once"


def test_another_model_means_another_agent(monkeypatch, tmp_path):
    chosen = {"provider": "local", "model": "qwen3:8b"}
    run, built = _run(monkeypatch, tmp_path, chosen)
    run._build()
    chosen.update(provider="bedrock", model="nvidia.nemotron-super-3-120b")
    run._build()
    assert built == [("local", "qwen3:8b"), ("bedrock", "nvidia.nemotron-super-3-120b")]


def test_settings_that_cannot_be_read_never_stop_an_answer(monkeypatch, tmp_path):
    chosen = {"provider": "local", "model": "qwen3:8b"}
    run, built = _run(monkeypatch, tmp_path, chosen)
    run._build()

    def broken():
        raise OSError("the settings file is being written")

    monkeypatch.setattr("waku.config.load_settings", broken)
    run._build()
    assert built == [("local", "qwen3:8b")], "the agent it has goes on answering"


def test_a_factory_with_fixed_settings_is_rebuilt_once_not_on_every_run(monkeypatch, tmp_path):
    """`waku serve` builds its agent from the settings it started with. After
    the choice changes its agent can never match, so the comparison is with
    the choice read at build time: one rebuild, then the agent is kept."""
    chosen = {"provider": "local", "model": "qwen3:8b"}
    built: list[int] = []
    monkeypatch.setattr(connectors, "ready", lambda home: frozenset())
    monkeypatch.setattr("waku.config.load_settings",
                        lambda: SimpleNamespace(provider=chosen["provider"], model=chosen["model"]))

    def fixed():
        built.append(1)
        return SimpleNamespace(settings=SimpleNamespace(home=tmp_path, provider="local", model="qwen3:8b"),
                               close=lambda: None)

    run = worker.AgentRun(fixed, log=lambda line: None)
    run._build()
    chosen.update(provider="bedrock", model="deepseek.v3.2")
    run._build()
    run._build()
    run._build()
    assert len(built) == 2
