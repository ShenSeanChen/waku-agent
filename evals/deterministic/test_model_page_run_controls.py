"""DETERMINISTIC EVAL — the Run tab's settings row, and the one route that starts a program.

The Ollama button opens the Mac's Terminal and runs ``ollama run`` on the same
prompt, so a person can watch the raw speed beside the page. That makes
``/api/weights/do`` the first dashboard route to put text from a web request
into a shell. These tests hold the three things that keep it safe: the text is
quoted for the shell and again for AppleScript, the route refuses anywhere but
a person's own Mac, and a request from another site never reaches it.

The Thinking switch is a setting a person controls, except where the model
leaves no choice: a model that cannot think is off and fixed, and one that
writes its thinking whatever it is asked is on and fixed.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

from waku.ops import weights

ROOT = Path(__file__).resolve().parents[2]
JS = (ROOT / "waku/ops/static/js/model.js").read_text(encoding="utf-8")
MAIN = (ROOT / "waku/ops/static/js/main.js").read_text(encoding="utf-8")
HTML = (ROOT / "waku/ops/static/index.html").read_text(encoding="utf-8")
CSS = (ROOT / "waku/ops/static/style.css").read_text(encoding="utf-8")
DASH = (ROOT / "waku/ops/dashboard.py").read_text(encoding="utf-8")


def _caps(monkeypatch, capabilities):
    monkeypatch.setattr(weights, "ollama_json",
                        lambda *a, **k: (200, {"capabilities": list(capabilities)}))


def test_a_hostile_prompt_stays_one_shell_word(monkeypatch):
    _caps(monkeypatch, ["completion"])
    prompt = "x'; rm -rf ~ #\" $(whoami) `id`\nsecond line"
    cmd = weights.terminal_command("qwen3:8b", prompt)
    words = shlex.split(cmd)
    assert words[:4] == ["ollama", "run", "qwen3:8b", "--verbose"]
    assert len(words) == 5, "the whole prompt is the last word, whatever it holds"
    assert "\n" not in cmd, "a newline would end the line in Terminal and start another"
    assert words[4] == prompt.replace("\n", "")


def test_the_prompt_stops_at_500_characters(monkeypatch):
    _caps(monkeypatch, [])
    assert shlex.split(weights.terminal_command("m:1", "a" * 5000))[-1] == "a" * 500


def test_applescript_sees_its_two_special_characters_escaped():
    script = weights.terminal_script('ollama run m --verbose \'say "hi" \\ there\'')
    assert script[0] == "-e" and script[2] == "-e"
    inner = script[3][len('tell application "Terminal" to do script "'):-1]
    assert not re.search(r'(?<!\\)"', inner), "an unescaped quote would end the AppleScript string"
    assert inner.replace('\\"', '"').replace("\\\\", "\\") == 'ollama run m --verbose \'say "hi" \\ there\''


def test_the_think_flag_follows_the_model_and_the_switch(monkeypatch):
    _caps(monkeypatch, ["completion"])
    assert "--think" not in weights.terminal_command("llama3:latest", "hi", think=True), \
        "a model that cannot think gets no flag"
    _caps(monkeypatch, ["completion", "thinking"])
    assert "--think=false" in weights.terminal_command("qwen3:8b", "hi")
    assert "--think=true" in weights.terminal_command("qwen3:8b", "hi", think=True)
    assert "--think=true" in weights.terminal_command("deepseek-r1:8b", "hi", think=False), \
        "a model that always thinks is never asked not to"


def test_thinking_says_what_the_switch_may_do(monkeypatch):
    _caps(monkeypatch, ["completion"])
    assert weights.thinking("llama3:latest") == {"can": False, "locked": False}
    _caps(monkeypatch, ["completion", "thinking"])
    assert weights.thinking("qwen3:8b") == {"can": True, "locked": False}
    assert weights.thinking("deepseek-r1:8b") == {"can": True, "locked": True}

    def down(*a, **k):
        raise OSError("refused")
    monkeypatch.setattr(weights, "ollama_json", down)
    assert weights.thinking("qwen3:8b") == {"can": False, "locked": False}, \
        "Ollama not answering reads as cannot think, not as an error"


def test_a_run_thinks_only_when_asked():
    assert weights.run_request("m", "p")["think"] is False
    assert weights.run_request("m", "p", think=True)["think"] is True


def test_terminal_only_on_a_persons_own_mac_and_only_for_an_installed_model():
    post = DASH[DASH.index("def _weights_post"):DASH.index("def do_POST")]
    installed = post.index("not in {m[\"name\"] for m in weights.list_models()}")
    terminal = post.index('body.get("action") == "terminal"')
    assert installed < terminal, "the model name is checked against Ollama's manifests first"
    assert 'sys.platform != "darwin" or handover.enabled()' in post, \
        "refused off macOS and refused hosted, where the Mac is a container"
    assert post.index("handover.enabled()") < post.index("subprocess.run"), "refused before anything starts"
    assert "shell=True" not in post


def test_a_request_from_another_site_never_reaches_the_weights_routes():
    do_post = DASH[DASH.index("def do_POST"):]
    weights_at = do_post.index('self.path.startswith("/api/weights/")')
    assert do_post.index("self._foreign_host()") < weights_at, "a rebound host name is turned away first"
    assert do_post.index("same_origin(") < weights_at, "then a page on another site"


def test_the_run_tab_has_one_settings_row_before_the_stations():
    row = JS[JS.index('<div class="mw-set">'):JS.index('<div class="mw-stations"')]
    for piece in ("mwPickSpeed('live')", "mwPickSpeed('slow')", 'id="mw-speed"', 'id="mw-think"',
                  'role="switch"', "mwStartRun()", "mwOpenTerminal()", 'class="mw-ctl"'):
        assert piece in row, piece
    assert JS.count('class="mw-ctl"') == 1, "the transport controls sit in one place"
    assert "alert(" not in JS, "a failure shows in the page's own notice"


def test_the_sidebar_hides_from_inside_and_the_outer_button_shows_only_when_hidden():
    assert 'id="nav-close"' in HTML and 'aria-label="Hide the menu"' in HTML
    assert 'document.getElementById("nav-close")' in MAIN
    assert ".rail:not(.collapsed) ~ main #nav-open{display:none}" in CSS


def test_the_star_count_is_one_cached_read_that_fails_silently():
    fn = MAIN[MAIN.index("function loadGithubStars(){"):MAIN.index("function wireChrome(){")]
    assert fn.count("fetch(") == 1 and "https://api.github.com/repos/ShenSeanChen/waku-agent" in fn
    assert "6 * 3600 * 1000" in fn and "localStorage" in fn
    assert ".catch(() => {})" in fn, "offline, the number is simply absent"
    assert MAIN.count("api.github.com") == 2, "the comment and the one call"
