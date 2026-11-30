"""DETERMINISTIC EVAL — the Models page installs a local model with one press.

Under "Model files on this computer" the page offers three models that are
not here yet. A press asks Ollama on this machine to download one and shows
how far it is. The page still needs Ollama itself, which is a download a
person makes; the row links to it.

A press writes gigabytes to a disk, so the route is narrow: only a name on
the page's own short list, never on the hosted product, and never from
another site.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from waku.ops import weights

ROOT = Path(__file__).resolve().parents[2]
JS = (ROOT / "waku/ops/static/js/model.js").read_text(encoding="utf-8")
DASH = (ROOT / "waku/ops/dashboard.py").read_text(encoding="utf-8")


def _post() -> str:
    return DASH[DASH.index("def _weights_post"):DASH.index("def do_POST")]


def test_the_page_and_the_server_offer_the_same_models():
    listed = re.search(r"^const MW_INSTALLABLE = (\{.*?\});$", JS, re.MULTILINE)
    assert listed, "model.js names the models it offers in one constant"
    assert json.loads(listed.group(1)) == weights.INSTALLABLE


def test_every_offered_model_is_one_the_llm_page_can_open():
    assert "qwen3.5:9b" not in weights.INSTALLABLE, \
        "on Apple chips Ollama stores it as MLX safetensors, which the page cannot list"
    assert all(re.fullmatch(r"[a-z0-9.-]+:[a-z0-9.-]+", name) for name in weights.INSTALLABLE)


def test_only_a_listed_name_is_pulled_and_never_hosted():
    post = _post()
    pull = post[post.index('body.get("action") == "pull"'):post.index("if name not in {m[\"name\"]")]
    refuse = pull.index("name not in weights.INSTALLABLE or handover.enabled()")
    assert refuse < pull.index('weights.ollama("POST", "/api/pull"'), "refused before Ollama is asked"
    assert '{"model": name, "stream": True}' in pull, "the name is the only thing from the request that reaches Ollama"


def test_a_closed_tab_does_not_leave_the_connection_open():
    post = _post()
    pull = post[post.index('body.get("action") == "pull"'):post.index("if name not in {m[\"name\"]")]
    assert "except (BrokenPipeError, ConnectionResetError):" in pull and "conn.close()" in pull


def test_a_request_from_another_site_never_reaches_the_pull():
    do_post = DASH[DASH.index("def do_POST"):]
    at = do_post.index('self.path.startswith("/api/weights/")')
    assert do_post.index("self._foreign_host()") < at and do_post.index("same_origin(") < at


def test_the_row_offers_only_what_is_missing_and_links_to_ollama():
    row = JS[JS.index("const have = (mwModels || []).map(m => m.name);"):JS.index("function mwFillPicker(){")]
    assert "Object.keys(MW_INSTALLABLE).filter(n => !have.includes(n))" in row
    assert 'href="https://ollama.com/download"' in row and "noopener" in row
    assert "if (mwInstalling) return;" in row, "one download at a time"
    assert '"Could not install: " + esc(err)' in row, "a failure is said on the page"


def test_a_press_asks_before_anything_downloads():
    ask = JS[JS.index("function mwInstall(name){"):JS.index("function mwInstallNotNow(){")]
    assert "fetch(" not in ask, "the first press only asks"
    assert "MW_INSTALLABLE[name]" in ask, "the question names the size"
    assert 'uiButton("Download"' in ask and 'uiButton("Not now"' in ask


def test_a_download_can_be_stopped_from_the_page():
    go = JS[JS.index("async function mwInstallGo(name){"):JS.index("function mwFillPicker(){")]
    assert "signal: mwInstallStop.signal" in go
    assert 'uiButton("Cancel"' in go
    assert 'e.name === "AbortError"' in go, "a stop is said as a stop, not as an error"
