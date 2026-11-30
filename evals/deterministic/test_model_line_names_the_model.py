"""DETERMINISTIC EVAL — the system prompt tells a model what to answer when
asked which model it is.

On 2026-11-29 a small local model answered "what model are you?" with
"Waku", the harness's name. The model line now says that Waku is the harness
and names the model to answer with.
"""

from __future__ import annotations

from waku.config import Settings
from waku.runtime.session import Session


def test_the_model_line_names_the_model_to_answer(tmp_path):
    settings = Settings(home=tmp_path, provider="local", model="qwen3:8b")
    settings.ensure_home()
    session = Session(settings, memory=None)
    session.build_system("what model are you?")
    assert "Waku is the harness, not the model" in session.stable_prefix
    assert "answer 'qwen3:8b'" in session.stable_prefix
