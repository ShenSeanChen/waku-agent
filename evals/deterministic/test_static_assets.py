"""DETERMINISTIC EVAL — the dashboard's static assets hang together.

There is no JS test runner (no build step, on purpose), so these cheap checks
guard the two ways the split frontend silently breaks:
  1. index.html references a <script>/<link> that doesn't exist on disk.
  2. an inline onclick=/oninput=/… handler calls a function that no js/ file
     defines (e.g. a handler was renamed or moved and a call site missed).
Both render as a dead button with no error — exactly what a Python-side check
can catch without a browser."""

from __future__ import annotations

import re
from pathlib import Path

from waku.integrations import INTEGRATIONS
from waku.tools import treg

STATIC = Path(__file__).resolve().parents[2] / "waku" / "ops" / "static"
INDEX = (STATIC / "index.html").read_text(encoding="utf-8")
JS_FILES = sorted((STATIC / "js").glob("*.js"))
JS_SRC = "\n".join(f.read_text(encoding="utf-8") for f in JS_FILES)
# The registry's cards, plus the MCP sign-in cards (spec 007 E), which are not
# .env integrations and so are not in the registry.
# GitHub and Linear are starter connectors (waku/connectors.toml), not registry rows.
CONNECTION_LOGOS = ({f"{integration.key}.svg" for integration in INTEGRATIONS}
                    | {f"{treg.NAME}.svg", "github.svg", "linear.svg"})

# JS keywords / builtins / DOM globals an inline handler may call without a js/
# definition. Kept small on purpose — anything else must be a real app function.
ALLOWED = {
    "if", "for", "while", "switch", "return", "typeof", "new", "await", "function",
    "Math", "JSON", "Date", "Number", "String", "Boolean", "Object", "Array",
    "parseInt", "parseFloat", "isNaN", "console", "setTimeout", "setInterval",
    "encodeURIComponent", "decodeURIComponent", "alert", "confirm", "prompt",
    "document", "window", "event", "fetch",
}


def test_referenced_assets_exist():
    """Every /static/... in a src=/href= points to a real file."""
    refs = re.findall(r'(?:src|href)="(/static/[^"]+)"', INDEX)
    assert refs, "expected script/link references in index.html"
    for ref in refs:
        target = STATIC / ref[len("/static/"):]
        assert target.is_file(), f"index.html references missing asset: {ref}"


def test_connection_card_logos_are_local_and_complete():
    """Dynamic card image paths are generated in JS, so index.html cannot pin
    them. Keep every registry-backed logo present and valid."""
    logo_dir = STATIC / "logos" / "connections"
    assert {path.name for path in logo_dir.glob("*.svg")} == CONNECTION_LOGOS
    for name in CONNECTION_LOGOS:
        svg = (logo_dir / name).read_text(encoding="utf-8")
        assert svg.startswith("<svg "), f"{name} is not an SVG"
        assert "<title>" in svg, f"{name} needs an accessible title"


def test_connection_groups_are_decided_in_python_not_in_the_script():
    """Spec 030: the page's groups, their order and each card's place are
    composed in waku/ops/connections_page.py, where an eval can read them
    (test_connections_page.py pins the order and that every registry group
    has a place). The script keeps no group table of its own to drift."""
    assert "CONNECTION_GROUPS" not in JS_SRC and "CONNECTION_GROUP_MAP" not in JS_SRC
    assert "connections_page" in JS_SRC


def _defined_names() -> set[str]:
    names = set()
    names |= set(re.findall(r'^(?:async\s+)?function\s+([A-Za-z_$][\w$]*)', JS_SRC, re.MULTILINE))
    names |= set(re.findall(r'^(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=', JS_SRC, re.MULTILINE))
    return names


def _handler_calls(text: str) -> set[str]:
    """Function names called inside inline on*=... handlers (not method calls)."""
    called = set()
    for body in re.findall(r'\bon\w+="([^"]*)"', text) + re.findall(r"\bon\w+='([^']*)'", text):
        # identifier immediately before '(' that isn't a property access (no leading .)
        called |= set(re.findall(r'(?<![.\w$])([A-Za-z_$][\w$]*)\s*\(', body))
    return called


def test_inline_handlers_are_defined():
    """Every function an inline handler calls is defined in a js/ file (or is an
    allowed builtin). Catches renamed/moved handlers before they ship as dead
    buttons. Scans index.html AND the HTML the js files generate."""
    defined = _defined_names()
    called = _handler_calls(INDEX) | _handler_calls(JS_SRC)
    missing = {n for n in called if n not in defined and n not in ALLOWED}
    assert not missing, f"inline handlers call undefined functions: {sorted(missing)}"


# Browser functions with a camelCase name that the scripts call.
BROWSER_FUNCTIONS = {
    "setTimeout", "setInterval", "clearTimeout", "clearInterval", "encodeURIComponent",
    "decodeURIComponent", "parseFloat", "parseInt", "isNaN", "getComputedStyle",
    "requestAnimationFrame", "cancelAnimationFrame", "queueMicrotask", "structuredClone",
}


def test_every_app_function_a_script_calls_is_defined():
    """A function that one script calls and no script defines is a button
    that throws when it is pressed. `test_inline_handlers_are_defined` reads
    the handlers; this reads the calls made from inside functions.

    It caught nothing until 2026-11-19: spec 030 removed
    `connectionStatusDisplay` with the block around it, `openConnectionModal`
    still called it, and every card's dialog failed to open with every eval
    green. The dashboard's functions are camelCase, so a camelCase name that
    is called and is neither defined here nor a browser function is one."""
    code = re.sub(r"//[^\n]*", "", JS_SRC)
    called = {name for name in re.findall(r"(?<![.\w$])([a-z][a-z0-9]*[A-Z][\w$]*)\s*\(", code)}
    defined = set(re.findall(r"function\s+([A-Za-z_$][\w$]*)", code))
    defined |= set(re.findall(r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)", code))
    for params in (re.findall(r"function\s*[\w$]*\s*\(([^)]*)\)", code)
                   + re.findall(r"\(([^()]*)\)\s*=>", code)):
        defined |= {part.split("=")[0].strip(" {}[].") for part in params.split(",")}
    defined |= set(re.findall(r"([A-Za-z_$][\w$]*)\s*=>", code))
    missing = called - defined - BROWSER_FUNCTIONS
    assert not missing, f"called and never defined: {sorted(missing)}"


def test_app_js_is_gone():
    """The monolith was split; index.html must not load the old single file."""
    assert not (STATIC / "app.js").exists(), "stale app.js still present"
    assert "/static/app.js" not in INDEX, "index.html still references app.js"
