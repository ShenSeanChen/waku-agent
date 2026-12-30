// waku dashboard — escaping, markdown, core globals (D/editing), the
// postJSON helper, reveal.
// Split out of app.js: classic <script>, shared global scope (no build
// step, no modules). Load order + rules: static/README.md.

// Escapes quotes too, not just &<>. Text nodes never needed it, and for a long
// time nothing put model output inside an ATTRIBUTE — so the gap was invisible.
// The copy buttons (#58) are the first place that happens, and a reply
// containing one double quote was enough to close data-text="..." and attach
// its own event handler. The model's output is not fully ours: search_web and
// browse_web pull text off the open web, and this dashboard holds the memory,
// the traces and the settings. Escape at the helper, once, for every caller.
const esc = s => (s??"").toString().replace(/[&<>"']/g,
  c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));

// Translation lookup populated by lang.js. English stays the zero-cost default,
// and node-only evals that load util.js without lang.js fall through unchanged.
let _LANG_DICT = {};
function tr(text, vars){
  const key = String(text ?? "");
  const raw = Object.prototype.hasOwnProperty.call(_LANG_DICT, key) ? _LANG_DICT[key] : key;
  if (!vars) return raw;
  return String(raw).replace(/\{(\w+)\}/g, (_, k) => vars[k] !== undefined ? String(vars[k]) : "{" + k + "}");
}

// --- tiny markdown renderer for chat replies (no dependency, XSS-safe: we
// escape first, then apply a small set of transforms the LLM actually uses:
// bold/italic/code, links, ordered/unordered lists, and tables).
// A bare address the model wrote without markdown: https://..., www..., or a
// domain with a path such as linkedin.com/in/someone. Not after "@" (an
// email) or inside another word. 2026-12-15: a list of LinkedIn profiles
// came back as plain text nobody could click.
const BARE_URL = /(^|[^@\w.\/-])((?:https?:\/\/|www\.)[^\s<]+|(?:[a-z0-9-]+\.)+(?:com|io|ai|org|net|one|co|dev|app|me|so|xyz|gg|us|uk)\/[^\s<]*)/gi;
function autolink(s){
  return s.replace(BARE_URL, (m, lead, raw) => {
    const url = raw.replace(/[.,;:!?)\]]+$/, "");
    const rest = raw.slice(url.length);
    const href = /^https?:\/\//i.test(url) ? url : `https://${url}`;
    return `${lead}<a href="${href}" target="_blank" rel="noopener">${url}</a>${rest}`;
  });
}
function mdInline(s){   // s is already HTML-escaped
  // Links first, then parked behind a marker, so the emphasis rules below
  // never reach the "_" or "*" inside an address.
  const links = [];
  const park = html => `\u0000${links.push(html) - 1}\u0000`;
  return autolink(s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+|message:\/\/[^\s)]+)\)/g,
             (m, text, url) => park(`<a href="${url}" target="_blank" rel="noopener">${text}</a>`)))
    .replace(/<a [^>]*>[^<]*<\/a>/g, park)
    .replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>")
    .replace(/(^|[^*_`])[*_]([^*_`\s][^*_`]*?)[*_](?![\w*])/g, "$1<em>$2</em>")
    .replace(/`([^`]+?)`/g, "<code>$1</code>")
    .replace(/\u0000(\d+)\u0000/g, (m, n) => links[+n]);
}
function renderMarkdown(text){
  const lines = esc(text).split(/\r?\n/);
  // The same lines unescaped, for the JSON in a report's fenced blocks. esc()
  // never adds or removes a line break, so the two line up index for index.
  const rawLines = (text??"").toString().split(/\r?\n/);
  const row = l => /^\s*\|.*\|\s*$/.test(l);
  const sep = l => /^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$/.test(l);
  const cells = l => l.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());
  const out = [];
  let i = 0;
  while (i < lines.length){
    const l = lines[i];
    if (row(l) && i+1 < lines.length && sep(lines[i+1])){          // table
      const head = cells(l); i += 2; const body = [];
      while (i < lines.length && row(lines[i])){ body.push(cells(lines[i])); i++; }
      out.push(`<table class="mdtable"><thead><tr>${head.map(h=>`<th>${mdInline(h)}</th>`).join("")}</tr></thead><tbody>${
        body.map(r=>`<tr>${r.map(c=>`<td>${mdInline(c)}</td>`).join("")}</tr>`).join("")}</tbody></table>`);
      continue;
    }
    const h = l.match(/^\s*#{1,6}\s+(.*)$/);
    if (h){ out.push(`<div class="mdh">${mdInline(h[1])}</div>`); i++; continue; }
    if (/^\s*[-*]\s+/.test(l)){                                     // unordered list
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])){ items.push(mdInline(lines[i].replace(/^\s*[-*]\s+/,""))); i++; }
      out.push(`<ul class="mdlist">${items.map(x=>`<li>${x}</li>`).join("")}</ul>`); continue;
    }
    if (/^\s*\d+\.\s+/.test(l)){                                    // ordered list
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])){ items.push(mdInline(lines[i].replace(/^\s*\d+\.\s+/,""))); i++; }
      out.push(`<ol class="mdlist">${items.map(x=>`<li>${x}</li>`).join("")}</ol>`); continue;
    }
    if (/^\s*`{3,}/.test(l)){                                       // fenced code block
      const lang = l.replace(/^\s*`{3,}/, "").trim();
      i++;
      const start = i;
      const codeLines = [];
      while (i < lines.length && !/^\s*`{3,}\s*$/.test(lines[i])){ codeLines.push(lines[i]); i++; }
      const closed = i < lines.length;
      if (closed) i++;   // skip closing ```
      // A closed waku-* fence of a research report (blocks.js) is drawn as
      // its UI; one still streaming, unknown or unreadable stays code.
      const block = closed && /^waku-/.test(lang) ? reportBlock(lang, rawLines.slice(start, start + codeLines.length).join("\n")) : null;
      if (block){ out.push(block); continue; }
      const langLabel = lang ? `<span class="mdcode-lang">${lang}</span>` : "";
      out.push(`<div class="mdcode"><div class="mdcode-head">${langLabel}${uiButton("Copy", {level: "tertiary", size: "sm", cls: "mdcode-copy", onclick: "copyCode(this)"})}</div><pre><code>${codeLines.join("\n")}</code></pre></div>`);
      continue;
    }
    if (/^\s*[-*_]{3,}\s*$/.test(l)){ out.push("<hr class='mdhr'>"); i++; continue; } // hr
    if (/^\s*$/.test(l)){ i++; continue; }
    const para = [];                                                // paragraph
    while (i < lines.length && lines[i].trim() && !/^\s*[-*]\s|^\s*\d+\.\s|^\s*#{1,6}\s|^\s*`{3,}/.test(lines[i])
           && !(row(lines[i]) && i+1<lines.length && sep(lines[i+1]))){
      para.push(mdInline(lines[i])); i++;
    }
    out.push(`<div class="mdp">${para.join("<br>")}</div>`);
  }
  return out.join("");
}
function copyCode(btn){
  const code = btn.closest(".mdcode").querySelector("pre code");
  navigator.clipboard.writeText(code.textContent).then(() => {
    const orig = btn.textContent;
    btn.textContent = tr("Copied!"); btn.classList.add("copied");
    setTimeout(() => { btn.textContent = orig; btn.classList.remove("copied"); }, 2000);
  });
}
function copyMsg(btn){
  const text = btn.getAttribute("data-text") || "";
  navigator.clipboard.writeText(text).then(() => {
    const orig = btn.textContent;
    btn.textContent = tr("Copied!"); btn.classList.add("copied");
    setTimeout(() => { btn.textContent = orig; btn.classList.remove("copied"); }, 2000);
  });
}
let D = null;

// Click a section's data to open the real local file/folder (editor or Finder).
function revealFile(p){ fetch("/api/reveal?path=" + encodeURIComponent(p)); }
const reveal = (path, label) => uiButton(esc(label), {level: "tertiary", size: "sm", onclick: `revealFile('${path}')`});

// --- memory CRUD (dashboard side). `editing` pauses the 5s rebuild so an
// in-progress edit isn't wiped (same idea as the animation guard).
let editing = false;
async function postJSON(url, body, headers = {}){
  const res = await fetch(url,{method:"POST",headers:{"Content-Type":"application/json",...headers},body:JSON.stringify(body)});
  noteStatus(res.status);
  return res.json();
}
// Every chat call reports its HTTP status here (the helper above, sendChat and
// the embedded chat's state read). Nobody listens on the dashboard; the
// embedded chat (embed.js) listens for 401, an ended session, to tell
// waku.one.
const statusWatchers = [];
function noteStatus(status){ statusWatchers.forEach(w => { try { w(status); } catch(e){} }); }

// --- Shared row atoms.
//
// Deliberately three tiny FRAGMENTS, not one big sessionRow()/pinnedRow().
// The session inbox (views.js) and the dock's thread menu (dock.js) draw
// genuinely different things — a card in a tab versus an item in a dropdown —
// so a shared row component would need a parameter for every difference and
// would be worse than the duplication. What they actually share is these three
// facts about a session, and those are the parts that drift: add a gateway and
// the tag strip changes in two places; change the date format and the meta line
// changes in two places. That has already happened once in this repo.

// The channel tags on a conversation (web / telegram / voice / cli / discord).
const gwTags = s => (s.sources||[]).map(src =>
  `<span class="gwtag ${esc(src)}">${esc(src)}</span>`).join("");

// "12 msg · 2026-07-26 21:56" — a session's size and when it last moved.
const sessionMeta = s =>
  `${tr("{n} msg", {n: s.messages})} · ${esc((s.last_at||"").slice(0,16).replace("T"," "))}`;

// One tool in a stage strip. Shared by the chat dock's harness strip
// (render.js) and the arena's per-card strip (compare.js) — those two strips
// are otherwise different on purpose (the arena has no gate/reply stage and
// wraps), but the chip itself must look identical in both or the same tool
// call appears to be two different things.
// Tool names run long (waku_memory_memory_search), and in a narrow chat dock the
// badge is cut to fit, so the full name rides along as the hover title.
const toolChip = name => uiBadge(tr("tool") + " · " + esc(name), "ok", tr("tool") + " · " + name);

// --- data-slot: how Waku Memory's controls.css finds a control.
//
// controls.css styles controls by data-slot, not by class: the shape, the
// focus ring, pressed and disabled. The views build their controls as HTML
// strings, so rather than adding the attribute to every string (and every
// future one), stamp it on native controls as they appear. An element that
// already has a data-slot is left alone.
const SLOT_FOR = [
  ["button", "button"],
  ["textarea", "textarea"],
  ["select", "select-trigger"],
  ['input[type="checkbox"]', "checkbox"],
  ['input[type="radio"]', "radio-group-item"],
  ['input:not([type]), input[type="text"], input[type="search"], input[type="password"], input[type="email"], input[type="url"], input[type="number"]', "input"],
  [".tab", "tabs-trigger"],
  [".badge, .pill, .chip, .chip-c, .srcpill, .gwtag, .stage, .cmp-score, .cmp-q, .ma-o, .ma-test", "badge"],
];
function stampSlots(root){
  for (const [sel, slot] of SLOT_FOR){
    if (root.matches && root.matches(sel) && !root.dataset.slot) root.dataset.slot = slot;
    if (root.querySelectorAll) root.querySelectorAll(sel).forEach(el => { if (!el.dataset.slot) el.dataset.slot = slot; });
  }
}
// Views are rebuilt every 5 s and modals are appended to <body>, so watch the
// whole body rather than stamping once.
function watchSlots(){
  stampSlots(document.body);
  new MutationObserver(records => {
    for (const r of records) for (const n of r.addedNodes) if (n.nodeType === 1) stampSlots(n);
  }).observe(document.body, {childList: true, subtree: true});
}
