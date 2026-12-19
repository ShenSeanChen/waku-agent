"""DETERMINISTIC EVAL — dashboard i18n locale packs and runtime translation.

Guards the lightweight, zero-dependency frontend i18n layer:
  1. dashboard.py serves `.json` files under `/static/` with UTF-8 JSON MIME type.
  2. Every non-English locale declared in `js/lang.js` has a valid JSON pack
     under `waku/ops/static/locales/<id>.json`.
  3. All locale packs share the exact same key set, contain non-empty strings,
     contain no colour emoji, and preserve every `{var}` placeholder from the
     English key.
  4. Every literal `tr("...")` / `tr('...')` string in `js/*.js` (including
     ternary branches) exists in every locale pack so new UI strings cannot
     silently ship untranslated.
  5. In Node (`util.js` + `lang.js`), `tr()`, `matchBrowserLang()`,
     `applyStaticLang()` round-trip switching (`en -> zh-CN -> ja -> en`),
     and `applyDiagramLang()` behave as specified.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from waku.ops import dashboard

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "waku" / "ops" / "static"
JS_DIR = STATIC / "js"
LOCALES_DIR = STATIC / "locales"

HAS_NODE = shutil.which("node") is not None
needs_node = pytest.mark.skipif(not HAS_NODE, reason="node not on PATH")

# Same emoji definition as test_rulebook.py: no colour emoji in dashboard UI.
EMOJI = re.compile(
    "[\U0001F300-\U0001FAFF]"
    "|[☀-➿⬀-⯿]️"
    "|[⌚⌛⏩-⏳☔☕⚡⚪⚫⚽⚾"
    "⛄⛅⛔⛪⛲⛳⛵⛺⛽✅✊✋"
    "✨❌❎❓-❕❗➕-➗➰➿⬛⬜"
    "⭐⭕]"
)
PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _unescape_js(s: str) -> str:
    out: list[str] = []
    i = 0
    mapping = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"', "'": "'"}
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if nxt == "u" and i + 6 <= len(s):
                out.append(chr(int(s[i + 2 : i + 6], 16)))
                i += 6
                continue
            out.append(nxt)
            i += 2
            continue
        out.append(s[i])
        i += 1
    return "".join(out)


def _declared_locales() -> list[str]:
    src = (JS_DIR / "lang.js").read_text(encoding="utf-8")
    m = re.search(r"const LANGS = \[(.*?)\];", src, re.DOTALL)
    assert m, "LANGS array not found in js/lang.js"
    return re.findall(r'id:\s*"([^"]+)"', m.group(1))


def _load_locale(locale_id: str) -> dict[str, str]:
    path = LOCALES_DIR / f"{locale_id}.json"
    assert path.is_file(), f"missing locale file: {path.relative_to(ROOT)}"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path.name} must be a JSON object"
    return data


def _extract_tr_literals() -> dict[str, list[str]]:
    """Every literal English key passed directly to `tr(...)` in js/*.js,
    including both branches of `tr(cond ? "a" : "b", ...)`."""
    found: dict[str, list[str]] = {}
    literal_re = re.compile(r"""\btr\(\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')""")
    ternary_re = re.compile(
        r"""\btr\(\s*[^?)\n]+\?\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')\s*:\s*(?:"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)')"""
    )
    for path in sorted(JS_DIR.glob("*.js")):
        src = path.read_text(encoding="utf-8")
        for m in literal_re.finditer(src):
            text = _unescape_js(m.group(1) if m.group(1) is not None else m.group(2))
            if text:
                found.setdefault(text, []).append(path.name)
        for m in ternary_re.finditer(src):
            a = _unescape_js(m.group(1) if m.group(1) is not None else m.group(2))
            b = _unescape_js(m.group(3) if m.group(3) is not None else m.group(4))
            for text in (a, b):
                if text:
                    found.setdefault(text, []).append(path.name)
    return found


def test_dashboard_serves_locale_json_as_utf8_json():
    assert dashboard.STATIC_TYPES[".json"] == "application/json; charset=utf-8"

    sent: list[tuple[bytes, str]] = []
    handler = dashboard.Handler.__new__(dashboard.Handler)
    handler._send = lambda body, ctype, **kw: sent.append((body, ctype))
    handler.send_response = lambda code: sent.append((b"", str(code)))
    handler.end_headers = lambda: None

    for locale_id in _declared_locales():
        if locale_id == "en":
            continue
        sent.clear()
        handler._serve_static(f"/static/locales/{locale_id}.json")
        assert len(sent) == 1
        body, ctype = sent[0]
        assert ctype == "application/json; charset=utf-8"
        parsed = json.loads(body.decode("utf-8"))
        assert isinstance(parsed, dict) and parsed


def test_shells_load_lang_script_and_expose_language_toggle():
    index_html = (STATIC / "index.html").read_text(encoding="utf-8")
    embed_html = (STATIC / "embed.html").read_text(encoding="utf-8")
    index_scripts = re.findall(r'<script src="/static/js/([a-z]+\.js)"></script>', index_html)
    embed_scripts = re.findall(r'<script src="/static/js/([a-z]+\.js)"></script>', embed_html)
    assert "lang.js" in index_scripts
    assert "lang.js" in embed_scripts
    assert 'id="lang-toggle"' in index_html
    # lang.js must load after util.js (which defines _LANG_DICT and tr) and before theme.js.
    assert index_scripts.index("util.js") < index_scripts.index("lang.js") < index_scripts.index("theme.js")
    assert embed_scripts.index("util.js") < embed_scripts.index("lang.js") < embed_scripts.index("theme.js")


def test_all_declared_locales_exist_and_match_in_structure():
    locales = _declared_locales()
    assert locales[0] == "en", "English must remain the zero-fetch default locale"
    non_en = [loc for loc in locales if loc != "en"]
    assert non_en, "expected at least one non-English locale"

    packs = {loc: _load_locale(loc) for loc in non_en}
    # Every JSON file on disk must also be wired into LANGS.
    on_disk = sorted(p.stem for p in LOCALES_DIR.glob("*.json"))
    assert sorted(non_en) == on_disk, f"LANGS {sorted(non_en)} != locales/ {on_disk}"

    key_sets = {loc: set(pack.keys()) for loc, pack in packs.items()}
    base_loc = non_en[0]
    base_keys = key_sets[base_loc]
    for loc, keys in key_sets.items():
        assert keys == base_keys, (
            f"locale {loc} key mismatch vs {base_loc}: "
            f"missing={sorted(base_keys - keys)[:5]}, extra={sorted(keys - base_keys)[:5]}"
        )


def test_locale_values_are_non_empty_emoji_free_and_preserve_placeholders():
    non_en = [loc for loc in _declared_locales() if loc != "en"]
    for loc in non_en:
        pack = _load_locale(loc)
        empty = [k for k, v in pack.items() if not isinstance(v, str) or not v.strip()]
        assert not empty, f"{loc}.json has empty values: {empty[:5]}"

        emojis = [k for k, v in pack.items() if EMOJI.search(v)]
        assert not emojis, f"{loc}.json contains colour emoji in values for: {emojis[:5]}"

        bad_vars = [
            (k, sorted(PLACEHOLDER.findall(k)), sorted(PLACEHOLDER.findall(v)))
            for k, v in pack.items()
            if sorted(PLACEHOLDER.findall(k)) != sorted(PLACEHOLDER.findall(v))
        ]
        assert not bad_vars, f"{loc}.json placeholder mismatch: {bad_vars[:5]}"


def test_every_js_tr_literal_exists_in_every_locale_pack():
    used = _extract_tr_literals()
    assert used, "expected tr() calls in js/"
    non_en = [loc for loc in _declared_locales() if loc != "en"]
    for loc in non_en:
        pack = _load_locale(loc)
        missing = sorted(k for k in used if k not in pack)
        assert not missing, f"{loc}.json is missing tr() keys: {missing[:10]}"


@needs_node
def test_lang_runtime_lookup_detection_and_roundtrip_in_node():
    script = r"""
const fs = require("fs");
const vm = require("vm");
const path = require("path");

const staticDir = process.argv[1];
const zh = JSON.parse(fs.readFileSync(path.join(staticDir, "locales/zh-CN.json"), "utf8"));
const ja = JSON.parse(fs.readFileSync(path.join(staticDir, "locales/ja.json"), "utf8"));

function makeEl(tag, text = "", attrs = {}) {
  const el = {
    tagName: tag.toUpperCase(),
    textContent: text,
    dataset: {},
    _attrs: {...attrs},
    classList: { contains: () => false },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(this._attrs, k) ? this._attrs[k] : null; },
    setAttribute(k, v) { this._attrs[k] = String(v); },
    querySelector(sel) { return sel === ".lbl" ? (this._lbl || null) : null; },
  };
  return el;
}

const navLink = makeEl("a", "", {"aria-label": "Overview"});
navLink._lbl = makeEl("span", "Overview");
const grp = makeEl("div", "System");
const sendBtn = makeEl("button", "Send");
const dmsg = makeEl("textarea", "", {placeholder: "Message Waku…"});
const langBtn = makeEl("button", "EN", {"aria-label": "Language: English", title: "Language: English"});
const storage = {};

const svgNodes = [
  makeEl("text", "Retrieval gate"),
  makeEl("text", "3 skip · 2 retrieve"),
  makeEl("text", "Consolidation · every 10 exchanges"),
  makeEl("text", "4/20 queued → distilled into facts"),
  makeEl("tspan", "Turns"),
];

const ctx = {
  URLSearchParams,
  window: { location: { search: "" }, matchMedia: () => ({ matches: false }) },
  navigator: { language: "en-US", languages: ["en-US"] },
  localStorage: {
    getItem: k => (k in storage ? storage[k] : null),
    setItem: (k, v) => { storage[k] = String(v); },
  },
  document: {
    documentElement: { lang: "en" },
    querySelectorAll(sel) {
      if (sel === ".r-grp") return [grp];
      if (sel === "nav a[data-v]") return [navLink];
      return [];
    },
    querySelector() { return null; },
    getElementById(id) {
      if (id === "dsend") return sendBtn;
      if (id === "dmsg") return dmsg;
      if (id === "lang-toggle") return langBtn;
      return null;
    },
  },
  fetch: async url => {
    const data = url.includes("zh-CN") ? zh : url.includes("ja") ? ja : null;
    return { ok: !!data, json: async () => data };
  },
};

vm.createContext(ctx);
vm.runInContext(fs.readFileSync(path.join(staticDir, "js/util.js"), "utf8"), ctx);
vm.runInContext(fs.readFileSync(path.join(staticDir, "js/lang.js"), "utf8"), ctx);

(async () => {
  const browserMap = {
    zh_cn: ctx.matchBrowserLang("zh-CN"),
    zh_sg: ctx.matchBrowserLang("zh-Hans-SG"),
    ja_jp: ctx.matchBrowserLang("ja-JP"),
    en_us: ctx.matchBrowserLang("en-US"),
    fr_fr: ctx.matchBrowserLang("fr-FR"),
  };

  // Switch en -> zh-CN -> ja -> en and check static DOM round-trip.
  await ctx.applyLang("zh-CN", {save: true, rerender: false});
  const inZh = {
    docLang: ctx.document.documentElement.lang,
    saved: storage["waku-lang"],
    grp: grp.textContent,
    navText: navLink._lbl.textContent,
    navAria: navLink.getAttribute("aria-label"),
    send: sendBtn.textContent,
    placeholder: dmsg.getAttribute("placeholder"),
    btnShort: langBtn.textContent,
    interp: ctx.tr("Updated: {n} facts", {n: 5}),
    knownInterp: ctx.tr("{n} facts", {n: 5}),
    fallback: ctx.tr("User custom text untouched"),
  };

  const fakeRoot = { querySelectorAll: () => svgNodes };
  ctx.applyDiagramLang(fakeRoot);
  const svgZh = svgNodes.map(n => n.textContent);

  await ctx.applyLang("ja", {save: true, rerender: false});
  const inJa = {
    docLang: ctx.document.documentElement.lang,
    grp: grp.textContent,
    send: sendBtn.textContent,
    btnShort: langBtn.textContent,
  };

  await ctx.applyLang("en", {save: true, rerender: false});
  const backEn = {
    docLang: ctx.document.documentElement.lang,
    grp: grp.textContent,
    navText: navLink._lbl.textContent,
    navAria: navLink.getAttribute("aria-label"),
    send: sendBtn.textContent,
    placeholder: dmsg.getAttribute("placeholder"),
    btnShort: langBtn.textContent,
  };

  process.stdout.write(JSON.stringify({browserMap, inZh, svgZh, inJa, backEn}));
})().catch(e => { console.error(e); process.exit(1); });
"""
    proc = subprocess.run(
        ["node", "-e", script, str(STATIC)],
        check=True,
        capture_output=True,
        text=True,
    )
    out = json.loads(proc.stdout)
    assert out["browserMap"] == {
        "zh_cn": "zh-CN",
        "zh_sg": "zh-CN",
        "ja_jp": "ja",
        "en_us": "en",
        "fr_fr": "en",
    }
    zh = _load_locale("zh-CN")
    ja = _load_locale("ja")
    assert out["inZh"]["docLang"] == "zh-CN"
    assert out["inZh"]["saved"] == "zh-CN"
    assert out["inZh"]["grp"] == zh["System"]
    assert out["inZh"]["navText"] == zh["Overview"]
    assert out["inZh"]["navAria"] == zh["Overview"]
    assert out["inZh"]["send"] == zh["Send"]
    assert out["inZh"]["placeholder"] == zh["Message Waku…"]
    assert out["inZh"]["btnShort"] == "中文"
    assert out["inZh"]["interp"] == "Updated: 5 facts"
    assert out["inZh"]["knownInterp"] == zh["{n} facts"].replace("{n}", "5")
    assert out["inZh"]["fallback"] == "User custom text untouched"

    assert out["svgZh"] == [
        zh["Retrieval gate"],
        zh["{a} skip · {b} retrieve"].replace("{a}", "3").replace("{b}", "2"),
        zh["Consolidation · every {n} exchanges"].replace("{n}", "10"),
        zh["{a}/{b} queued → distilled into facts"].replace("{a}", "4").replace("{b}", "20"),
        zh["Turns"],
    ]

    assert out["inJa"]["docLang"] == "ja"
    assert out["inJa"]["grp"] == ja["System"]
    assert out["inJa"]["send"] == ja["Send"]
    assert out["inJa"]["btnShort"] == "JA"

    assert out["backEn"] == {
        "docLang": "en",
        "grp": "System",
        "navText": "Overview",
        "navAria": "Overview",
        "send": "Send",
        "placeholder": "Message Waku…",
        "btnShort": "EN",
    }
