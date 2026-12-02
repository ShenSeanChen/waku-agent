"""DETERMINISTIC EVAL — asking the agent to connect treg names the doors that work.

On 2026-11-29 Sean asked his dashboard chat to "sign in treg for me". The
model called connect_tool("treg") and was told treg was not on the starter
list, so it asked Sean for treg's address. treg, Waku Memory and Google sign
in on their own page in a browser, and a reply never opens one: the
dashboard's Sign in button and `/connect treg` do. connect_tool now names
those doors, and opens nothing.
"""

from __future__ import annotations

import pytest

from waku.tools import connectors


@pytest.mark.parametrize("name, key", [("treg", "treg"), ("TREG ", "treg"),
                                       ("waku-memory", "waku-memory"),
                                       ("waku_memory", "waku-memory"),
                                       ("google", "google")])
def test_a_service_with_its_own_page_gets_its_doors(tmp_path, monkeypatch, name, key):
    monkeypatch.delenv("WAKU_HOSTED", raising=False)
    started = []
    tool = next(t for t in connectors.make_tools(tmp_path, sign_in=lambda *a, **k: started.append(a))
                if t.name == "connect_tool")
    answer = tool.fn(name_or_url=name)
    assert f"/connect {key}" in answer and f"waku connect {key}" in answer
    assert "Connections page" in answer
    assert "starter list" not in answer
    assert started == [], "a reply never starts a sign-in that opens a browser"
    assert not (tmp_path / "mcp.json").exists(), "nothing is written"


def test_a_starter_name_still_goes_the_usual_way(tmp_path, monkeypatch):
    monkeypatch.delenv("WAKU_HOSTED", raising=False)
    tool = next(t for t in connectors.make_tools(tmp_path) if t.name == "connect_tool")
    assert "owner's yes" in tool.fn(name_or_url="linear")


def test_the_description_names_them():
    tool = next(t for t in connectors.make_tools(__import__("pathlib").Path("/nonexistent"))
                if t.name == "connect_tool")
    assert "treg, waku-memory or google" in tool.description
