// Dashboard interface language — zero-dependency i18n mirroring theme.js.
//
// English is the source of truth and requires zero extra fetches. Selecting
// another locale lazy-loads /static/locales/<id>.json once, caches it in
// memory, and re-renders the current view. Choice persists under "waku-lang"
// in localStorage; the first visit matches navigator.language when supported.
//
// Add a new locale by adding one JSON file under waku/ops/static/locales/ and
// one entry in LANGS below.

const LANGS = [
  {id: "en", label: "English", short: "EN"},
  {id: "zh-CN", label: "简体中文", short: "中文"},
  {id: "ja", label: "日本語", short: "JA"},
];

const _LANG_CACHE = {en: {}};
let _LANG_ID = "en";
let _LANG_REQ = 0;

function langEntry(id){
  return LANGS.find(l => l.id === id) || LANGS[0];
}

// Match a BCP-47 browser tag ("zh-CN", "zh-Hans-SG", "ja-JP", "en-US") to one
// of LANGS, falling back to "en".
function matchBrowserLang(tag){
  if (!tag || typeof tag !== "string") return "en";
  const norm = tag.trim().toLowerCase().replace(/_/g, "-");
  if (!norm) return "en";
  const exact = LANGS.find(l => l.id.toLowerCase() === norm);
  if (exact) return exact.id;
  if (norm === "zh" || norm.startsWith("zh-cn") || norm.startsWith("zh-sg") || norm.startsWith("zh-hans")) return "zh-CN";
  if (norm === "ja" || norm.startsWith("ja-")) return "ja";
  return "en";
}

function queryLang(){
  try {
    const q = new URLSearchParams(window.location.search || "").get("lang");
    if (q && LANGS.some(l => l.id === q)) return q;
  } catch (_){}
  return null;
}

function currentLang(){
  const fromQuery = queryLang();
  if (fromQuery) return fromQuery;
  try {
    const saved = localStorage.getItem("waku-lang");
    if (saved && LANGS.some(l => l.id === saved)) return saved;
  } catch (_){}
  try {
    const nav = (navigator.languages && navigator.languages[0]) || navigator.language || "";
    return matchBrowserLang(nav);
  } catch (_){}
  return "en";
}

async function loadLocale(id){
  if (Object.prototype.hasOwnProperty.call(_LANG_CACHE, id)) return _LANG_CACHE[id];
  try {
    const res = await fetch("/static/locales/" + encodeURIComponent(id) + ".json");
    if (!res.ok) return {};
    const data = await res.json();
    if (data && typeof data === "object" && !Array.isArray(data)){
      _LANG_CACHE[id] = data;
      return data;
    }
  } catch (_){}
  return {};
}

// Translate a static DOM element's text or attribute while stashing the
// original English value so switching languages round-trips cleanly.
function _trElText(el){
  if (!el) return;
  if (el.dataset.i18nText === undefined) el.dataset.i18nText = el.textContent;
  el.textContent = tr(el.dataset.i18nText);
}

function _trElAttr(el, attr){
  if (!el) return;
  const key = "i18nAttr" + attr.replace(/[^a-zA-Z0-9]/g, "");
  if (el.dataset[key] === undefined){
    const cur = el.getAttribute(attr);
    if (cur === null) return;
    el.dataset[key] = cur;
  }
  el.setAttribute(attr, tr(el.dataset[key]));
}

function applyStaticLang(){
  document.documentElement.lang = _LANG_ID;
  document.querySelectorAll(".r-grp").forEach(_trElText);
  document.querySelectorAll("nav a[data-v]").forEach(a => {
    _trElText(a.querySelector(".lbl"));
    _trElAttr(a, "aria-label");
  });
  document.querySelectorAll(".r-bottom a.r-store").forEach(a => {
    _trElAttr(a, "aria-label");
    _trElAttr(a, "title");
  });
  const navClose = document.getElementById("nav-close");
  if (navClose){ _trElAttr(navClose, "aria-label"); _trElAttr(navClose, "title"); }
  const navOpen = document.getElementById("nav-open");
  if (navOpen){
    const rail = document.getElementById("nav");
    const narrow = window.matchMedia && window.matchMedia("(max-width:767px)").matches;
    const shown = rail ? (narrow ? rail.classList.contains("open") : !rail.classList.contains("collapsed")) : true;
    navOpen.setAttribute("aria-label", shown ? tr("Hide the menu") : tr("Show the menu"));
  }
  const dockResizer = document.getElementById("dock-resizer");
  if (dockResizer) _trElAttr(dockResizer, "title");
  _trElText(document.querySelector("#dock .dockhead .dt"));
  const dockClose = document.getElementById("dock-close");
  if (dockClose) _trElAttr(dockClose, "title");
  const dockReopen = document.getElementById("dock-reopen");
  if (dockReopen){ _trElAttr(dockReopen, "title"); _trElAttr(dockReopen, "aria-label"); }
  document.querySelectorAll(".sesshead .sessbtn").forEach(btn => {
    _trElText(btn);
    _trElAttr(btn, "title");
  });
  const chip = document.getElementById("modelchip");
  if (chip) _trElAttr(chip, "title");
  const more = document.getElementById("moremenu");
  if (more){ _trElAttr(more, "aria-label"); _trElAttr(more, "title"); }
  _trElText(document.getElementById("thinksw-l"));
  const dmsg = document.getElementById("dmsg");
  if (dmsg) _trElAttr(dmsg, "placeholder");
  const mic = document.getElementById("mic");
  if (mic) _trElAttr(mic, "title");
  _trElText(document.getElementById("dsend"));
  const langBtn = document.getElementById("lang-toggle");
  if (langBtn){
    const cur = langEntry(_LANG_ID);
    const label = tr("Language: {lang}", {lang: cur.label});
    langBtn.textContent = cur.short;
    langBtn.setAttribute("aria-label", label);
    langBtn.title = label;
  }
  if (typeof applyTheme === "function" && typeof currentTheme === "function") applyTheme(currentTheme());
}

// Dynamic patterns inside the byte-frozen archSVG (diagram.js). Translating
// them on the rendered SVG DOM preserves diagram.js's exact source hash.
const _ARCH_PATTERNS = [
  [/^(\d+) skip · (\d+) retrieve$/, (_, a, b) => tr("{a} skip · {b} retrieve", {a, b})],
  [/^how to act · SKILL\.md · (\d+) skill\(s\)$/, (_, n) => tr("how to act · SKILL.md · {n} skill(s)", {n})],
  [/^durable facts · (\d+) facts$/, (_, n) => tr("durable facts · {n} facts", {n})],
  [/^(\d+) episodes$/, (_, n) => tr("{n} episodes", {n})],
  [/^Consolidation · every (\d+) exchanges$/, (_, n) => tr("Consolidation · every {n} exchanges", {n})],
  [/^(\d+)\/(\d+) queued → distilled into facts$/, (_, a, b) => tr("{a}/{b} queued → distilled into facts", {a, b})],
  [/^(\d+) file\(s\) · always on$/, (_, n) => tr("{n} file(s) · always on", {n})],
  [/^release gate: det (.+) · judge (.+)$/, (_, d, j) => tr("release gate: det {d} · judge {j}", {d: tr(d), j: tr(j)})],
  [/^your turns (\d+)\/(\d+) · det (.+) · judge (.+)$/, (_, p, s, d, j) => tr("your turns {p}/{s} · det {d} · judge {j}", {p, s, d: tr(d), j: tr(j)})],
  [/^your turns (\d+)\/(\d+) · run make gate$/, (_, p, s) => tr("your turns {p}/{s} · run make gate", {p, s})],
];

function _trArchText(raw){
  if (Object.prototype.hasOwnProperty.call(_LANG_DICT, raw)) return _LANG_DICT[raw];
  for (const [re, fn] of _ARCH_PATTERNS){
    const m = re.exec(raw);
    if (m) return fn(...m);
  }
  return raw;
}

function applyDiagramLang(root){
  if (_LANG_ID === "en" || !root || !root.querySelectorAll) return;
  root.querySelectorAll("svg.arch:not(.graphchart) text, svg.arch:not(.graphchart) tspan").forEach(el => {
    if (el.tagName.toLowerCase() === "text" && el.querySelector("tspan")) return;
    const raw = el.textContent;
    const next = _trArchText(raw);
    if (next !== raw) el.textContent = next;
  });
}

async function applyLang(id, {save = false, rerender = true} = {}){
  const chosen = langEntry(id).id;
  const req = ++_LANG_REQ;
  const dict = chosen === "en" ? {} : await loadLocale(chosen);
  if (req !== _LANG_REQ) return;
  _LANG_ID = chosen;
  _LANG_DICT = dict;
  if (save){
    try { localStorage.setItem("waku-lang", chosen); } catch (_){}
  }
  applyStaticLang();
  if (!rerender) return;
  if (typeof activeView !== "undefined" && activeView === "model") activeView = null;
  if (typeof editing !== "undefined") editing = false;
  if (typeof render === "function") render();
  if (typeof syncChatLogs === "function") syncChatLogs();
  if (typeof tickLive === "function") tickLive();
  if (typeof syncModelChip === "function") syncModelChip();
  if (typeof renderSignInCards === "function" && typeof D !== "undefined" && D) renderSignInCards(D.sign_in);
}

function setLang(id){
  closeMenu();
  applyLang(id, {save: true, rerender: true});
}

function openLangMenu(ev){
  ev.stopPropagation();
  if (document.getElementById("ui-menu") && _menuTrigger === ev.currentTarget){ closeMenu(); return; }
  const items = LANGS.map(l =>
    uiMenuItem(esc(l.label), {sub: l.short, on: l.id === _LANG_ID, onclick: `setLang('${l.id}')`, raw: true})
  ).join("");
  openMenu(ev.currentTarget, uiMenuLabel("Language") + items, {align: "left", width: "180px"});
}

function initLang(){
  const id = currentLang();
  applyStaticLang();
  if (id !== "en") applyLang(id, {save: false, rerender: true});
}
