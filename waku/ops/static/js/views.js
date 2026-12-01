// waku dashboard — subtab/db helpers, SQL console, Memory/Tools sub-views, VIEWS.
// Split out of app.js: classic <script>, shared global scope (no build
// step, no modules). Load order + rules: static/README.md.

// --- sub-tabs: keep long pages short by splitting them into hash-routed tabs
// (#memory/semantic, #tools/hooks). Each tab is a plain link, so it's
// bookmarkable and the architecture cards can deep-link straight to one.
function subtabBar(view, tabs, active){
  return uiTabs(tabs.map(([key,label,n]) =>
    ({label: esc(label), href: `#${view}/${key}`, on: key===active, count: n})));
}

// A raw SQLite table, scrollable, with the column names AS the sticky headers
// so the schema lines up over its data instead of floating above it.
function dbTable(t){
  if (!t.sample.length) return uiCard(`<span class="empty">${esc(tr("empty — no rows yet"))}</span>`);
  const cols = t.columns.map(c => `${esc(c)}${
    t.types&&t.types[c]?`<small>${esc(t.types[c].toLowerCase())}</small>`:""}`);
  const rows = t.sample.map(r => t.columns.map(c =>
    `<span class="dbcell">${esc(String(r[c]??"").slice(0,120))}</span>`));
  return `<div class="scrolly">${uiTable(cols, rows, {rawCols: true})}</div>
    <div class="meta" style="margin-top:calc(var(--spacing) * 1.5)">${esc(tr(t.count === 1 ? "showing {shown} of {total} row (newest first)" : "showing {shown} of {total} rows (newest first)", {shown: t.sample.length, total: t.count}))}</div>`;
}
// The raw SQLite rows behind a page, closed until asked for. Each page that
// lists a table's rows carries its own raw view, so no page exists only to
// show the same rows a second time (the old Database page). `rawOpen` keeps
// a view open across the 5-second refresh, which rebuilds the page.
const rawOpen = {};
function rawToggle(name, el){ rawOpen[name] = el.open; }
function rawRows(d, name, note = ""){
  const t = ((d.db || {}).tables || []).find(x => x.name === name);
  if (!t) return "";
  return `<details class="raw" ${rawOpen[name] ? "open" : ""} ontoggle="rawToggle('${esc(name)}', this)">
    <summary>${tr("Raw rows · {name} table · {count}", {name: `<code>${esc(name)}</code>`, count: t.count})}</summary>
    <div class="meta" style="margin:var(--space-2) 0">${note || tr("These are the same rows as above, as SQLite stores them in {db}.", {db: "<code>state.db</code>"})}
      ${tr("Ask your own question in the {link}.", {link: uiLink("SQL console", "#sql")})}</div>${dbTable(t)}</details>`;
}
const DB_DESC = {
  calendar_events: "events the create_event tool wrote (the flagship task)",
  facts: "semantic memory — durable facts",
  episodes: "episodic memory — dated summaries",
  chat_log: "every message, tagged by session_id — consolidation reads from here",
};
// The page that shows each table's rows, with their raw view at its foot.
const DB_HOME = {
  calendar_events: ["Tools ▸ Results", "#tools/results"],
  facts: ["Memory ▸ Semantic", "#memory/semantic"],
  episodes: ["Memory ▸ Episodic", "#memory/episodic"],
  chat_log: ["Gateway", "#gateway"],
};
const QUERY_EXAMPLES = [
  "SELECT role, content FROM chat_log ORDER BY id DESC LIMIT 10",
  "SELECT subject, content FROM facts",
  "SELECT session_id, COUNT(*) FROM chat_log GROUP BY session_id",
];
function dbQueryView(){
  return `<div class="meta" style="margin-bottom:var(--space-2)">${tr("A read-only SQL console over {db} (the Supabase-editor idea, scoped down). Only {sel} runs — the file is opened read-only, so nothing here can change your data.", {db: "<code>state.db</code>", sel: "<code>SELECT</code>"})}</div>
    <textarea class="sqlbox" id="sqlbox" spellcheck="false" onfocus="markEditing()" oninput="markEditing()">${esc(QUERY_EXAMPLES[0])}</textarea>
    <div style="margin:var(--space-2) 0">${uiButton("Run", {level: "primary", onclick: "runQuery()"})}
      <span class="meta" style="margin-left:var(--space-3)">${esc(tr("try:"))} ${QUERY_EXAMPLES.map(q=>`<span class="qexample" onclick="qFill(this.textContent)">${esc(q)}</span>`).join(" &nbsp; ")}</span></div>
    <div id="qout"></div>`;
}

// --- read-only SQL console (item: "a simple query editor like Supabase")
function qFill(sql){ const b=document.getElementById("sqlbox"); if(b){ b.value=sql; runQuery(); } }
async function runQuery(){
  editing = true;   // keep the 5s refresh from wiping the query + results
  const sql = (document.getElementById("sqlbox")||{}).value || "";
  const out = document.getElementById("qout");
  out.innerHTML = `<div class="meta">${esc(tr("running…"))}</div>`;
  const r = await postJSON("/api/query", {sql});
  if (r.error){ out.innerHTML = uiCard(`<span class="empty" style="color:var(--bad)">${esc(r.error)}</span>`); return; }
  if (!r.rows.length){ out.innerHTML = uiCard(`<span class="empty">${esc(tr("0 rows"))}</span>`); return; }
  out.innerHTML = `<div class="scrolly">${uiTable(r.columns.map(esc),
    r.rows.map(row => row.map(v => `<span class="dbcell">${esc(String(v).slice(0,120))}</span>`)), {rawCols: true})}</div>
    <div class="meta" style="margin-top:calc(var(--spacing) * 1.5)">${esc(tr("{n} row(s)", {n: r.rows.length}))}</div>`;
}

// --- Memory sub-tabs. Memory is the friendly, per-pillar view of what persists;
// the Data tab shows the SAME rows as raw SQLite tables (see the explainer).
// Which memory is which: this agent's own, on this machine, beside the
// outside one every agent of the person's reads.
function memWhich(d){
  const w = d.waku_memory || {};
  const local = uiCard(`<span>${tr("Waku Agent's own memory, in {folder}. {facts}, {episodes}, {skills}. It works offline, and only this agent reads it.", {
      folder: reveal("", tr("the .waku folder")),
      facts: esc(tr(d.facts.length === 1 ? "{n} fact" : "{n} facts", {n: d.facts.length})),
      episodes: esc(tr(d.episodes.length === 1 ? "{n} episode" : "{n} episodes", {n: d.episodes.length})),
      skills: esc(tr(d.skills.length === 1 ? "{n} skill" : "{n} skills", {n: d.skills.length})),
    })}</span>`, {title: "On this machine", cls: "box"});
  const how = w.mode === "plugin" || w.by_plugin
    ? tr("The Waku plugin sends each turn, and Waku Memory picks what to keep.")
    : w.mode === "off" ? tr("Nothing is sent.") : tr("Waku Agent sends each fact it keeps.");
  const shared = uiCard(`<span>${esc(tr("An outside memory that every agent of yours reads: Claude Code, Codex, the phone app."))}
      ${w.connected
        ? `${uiBadge("connected", "ok")} ${w.account ? esc(w.account) + ". " : ""}${esc(how)}`
        : `${uiBadge("not connected", "neutral")} ${esc(tr("Everything stays on this machine."))}`}</span>`,
    {title: "Waku Memory, shared",
     action: w.connected ? `<a class="link" href="https://www.waku.one/memories" target="_blank" rel="noopener noreferrer">${esc(tr("open waku.one"))}</a>`
                         : uiLink("how to connect", "#connections/waku-memory"), cls: "box"});
  return `<div class="tiles" style="grid-template-columns:repeat(auto-fill,minmax(280px,1fr));margin-bottom:var(--space-3)">${local}${shared}</div>`;
}
function memOverview(d){
  const s = d.stats;
  const pillars = [
    ["Semantic","semantic",tr("{n} facts", {n: d.facts.length}),tr("durable, distilled facts about you and your people")],
    ["Episodic","episodic",tr("{n} episodes", {n: d.episodes.length}),tr("one dated summary per consolidation — stays small on purpose")],
    ["Procedural","skills",tr("{n} skills", {n: d.skills.length}),tr("SKILL.md files loaded only when relevant — how to act")],
  ].map(([title,sub,n,desc]) => uiCard(`<span>${esc(desc)}</span>`,
      {title, action: uiLink(n, `#memory/${sub}`), cls: "box"})).join("");
  return memWhich(d) + uiNotice("note", `<b>${esc(tr("One file underneath."))}</b>
      <div class="r">${tr("What Waku remembers is rows in {db}: facts and episodes, searchable by keyword (FTS5). Each tab here is the readable view, and the raw rows are at the foot of {semantic} and {episodic}.", {
        db: "<code>.waku/state.db</code>",
        semantic: uiLink("Semantic", "#memory/semantic"),
        episodic: uiLink("Episodic", "#memory/episodic"),
      })}<br><br>${tr("Some assistants (Hermes) keep memory as a single {mem} file. Waku keeps the queryable source in {db} and writes a human-readable {mirror} mirror after every turn — so you get both: a real file you can open, backed by a sturdy database.", {
        mem: "<code>MEMORY.md</code>",
        db: "<code>state.db</code>",
        mirror: reveal("MEMORY.md","MEMORY.md"),
      })}</div>`) + `
    <h2>${esc(tr("The three pillars"))}</h2>
    <div class="tiles" style="grid-template-columns:repeat(auto-fill,minmax(220px,1fr))">${pillars}</div>
    <h2>${esc(tr("Retrieval gate — does this turn even need memory?"))}</h2>${gateSplit(s)}
    <div class="meta" style="margin-top:var(--space-2)">${esc(tr("A cheap model decides if a turn needs memory at all, before any lookup — this is memory retrieval, the hero decision. (The Observability page charts the same skip/retrieve numbers as an operational metric; the decision itself is memory's.)"))}</div>
    <div class="meta" style="margin-top:var(--space-3)">${esc(tr("Files:"))} ${reveal("state.db","state.db")} · ${reveal("MEMORY.md","MEMORY.md")} · ${reveal("SOUL.md","SOUL.md")} · ${reveal("skills","skills/")}</div>`;
}
function memSemantic(d){
  let h = `<div class="meta" style="margin-bottom:var(--space-3)">${esc(tr("Durable facts distilled from what you tell Waku — the smallest, most-reused store. Edit or forget any of them; changes are live next turn."))}</div>`;
  // editFact (memory.js) finds the row #fact-N, swaps its .fc for a textarea
  // and its last cell for save/cancel, so the row carries the id.
  h += uiTable(["subject", "fact", "source", ""], d.facts.map(f => ({id: `fact-${f.id}`, cells: [
    `<code>${esc(f.subject)}</code>`,
    `<span class="fc">${esc(f.content)}</span>`,
    `<span class="meta">${esc(f.source)}</span>`,
    `<span style="white-space:nowrap">${uiButton("edit", {level: "tertiary", size: "sm", onclick: `editFact(${f.id})`})} · ${uiButton("delete", {level: "tertiary", size: "sm", danger: true, onclick: `delMem('delete_fact',${f.id})`})}</span>`,
  ]})), {empty: "no facts yet"});
  return h + rawRows(d, "facts");
}
function memEpisodic(d){
  const src = d.episodes_source || "sqlite";
  let h = `<div class="meta" style="margin-bottom:var(--space-2)">${esc(tr("backend:"))} ${uiBadge(esc(src), "value")}</div>`;
  if (d.episodes_error) h += uiCard(`<span class="empty">${esc(tr("Could not read episodes from Notion: {err}", {err: d.episodes_error}))}</span>`);
  h += uiNotice("note", `<b>${esc(tr("Why is this small?"))}</b> <span class="r">${tr("Episodic memory holds one distilled summary per consolidation, not every message. The raw, blow-by-blow conversation lives in the {table} (the big one), under Gateway — episodes are its highlights.", {
    table: uiLink("<code>chat_log</code> table", "#gateway"),
  })}</span>`);
  h += uiTable(["date","episode",""], d.episodes.map(e => [
    `<span class="meta">${esc(e.happened_at)}</span>`, esc(e.summary),
    uiButton("delete", {level: "tertiary", size: "sm", danger: true, onclick: `delMem('delete_episode','${e.id}')`}),
  ]), {empty: "no episodes yet"});
  return h + rawRows(d, "episodes", d.episodes_source === "notion"
    ? tr("Episodes live in Notion now. These rows are the old local copy in {db}.", {db: "<code>state.db</code>"}) : "");
}
function memSkills(d){
  let h = `<div class="meta" style="margin-bottom:var(--space-3)">${tr("Procedural memory — markdown instructions loaded only when a message matches. Add your own three ways: teach Waku in chat (it calls {tool}), edit a skill below, or drop a {file} into {folder}.", {
    tool: "<code>create_skill</code>",
    file: "<code>SKILL.md</code>",
    folder: reveal("skills", tr("the skills folder")),
  })}</div>`;
  h += d.skills.map((sk,i) => {
    const full = `---
name: ${sk.name}
description: ${sk.description}
---

${sk.body}`;
    return uiCard(`
      <div class="u"><code>${esc(sk.name)}</code> <span class="meta" style="font-weight:400">· ${esc(sk.description)}</span>
        <span style="margin-left:calc(var(--spacing) * 1.5)">${uiBadge(sk.editable?"home":"built-in")}</span></div>
      <textarea class="editor" id="sk-${i}" style="min-height:150px;margin-top:var(--space-2)" data-path="${esc(sk.path)}"
        oninput="dirty('sksave-${i}')" onfocus="markEditing()">${esc(full)}</textarea>
      <div style="margin-top:var(--space-2)">${uiButton("Save SKILL.md", {level: "primary", onclick: `saveSkill(${i})`, attrs: `id="sksave-${i}" disabled`})}
        <span class="meta" id="skmsg-${i}" style="margin-left:var(--space-2)">${esc(sk.rel)}</span></div>`);
  }).join("") || uiCard(`<span class="empty">${esc(tr("no skills loaded"))}</span>`);
  return h;
}
function memSoul(d){
  return `<div class="meta" style="margin-bottom:var(--space-3)">${esc(tr("SOUL.md is Waku's persona — the system prompt it loads every turn. Editing it changes who your Waku is. Changes are live next turn."))}</div>
    ${uiCard(`<textarea id="soul" class="editor" style="min-height:260px"
      oninput="dirty('soul-save')" onfocus="markEditing()">${esc(d.soul||"")}</textarea>
    <div style="margin-top:var(--space-2)">${uiButton("Save SOUL.md", {level: "primary", onclick: "saveSoul()", attrs: 'id="soul-save" disabled'})}
      <span class="meta" id="soul-msg" style="margin-left:var(--space-2)"></span></div>`)}
    <div class="meta" style="margin-top:var(--space-2)">${reveal("SOUL.md", tr("open SOUL.md in your editor"))}</div>`;
}
function memConsolidation(d){
  const distilled = d.facts.filter(f => f.source==="consolidation");
  let h = uiCard(`<b>${esc(tr("How it works."))}</b> <span class="r prose">${tr("Every {n} exchanges, a cheap model reads the unconsolidated {table} and distills it into durable facts (semantic) plus one episode (episodic). Batching keeps it cheap and gives the summarizer enough context to pick what's worth keeping.", {
    n: d.consolidate_every,
    table: "<code>chat_log</code>",
  })}</span>`);
  h += `<div style="margin-top:var(--space-3)">${uiStatBand([
    {label:"messages queued", value:d.chat_pending},
    {label:"trigger threshold", value:d.consolidate_every*2},
    {label:"facts from consolidation", value:distilled.length},
    {label:"episodes total", value:d.episodes.length},
  ])}</div>`;
  h += `<h2>${esc(tr("Facts it distilled"))}</h2>`;
  h += table(["subject","fact","when"], distilled.map(f =>
    `<tr><td><code>${esc(f.subject)}</code></td><td>${esc(f.content)}</td><td class="meta">${esc((f.created_at||"").slice(0,10))}</td></tr>`));
  h += `<div class="meta" style="margin-top:var(--space-2)">${tr("This is a memory operation, shown here. Each run is also {link} (Observability) and can be scored by the judge evals.", {
    link: uiLink("traced", "#observability/turns"),
  })}</div>`;
  return h;
}

// Tools ▸ Results: the artifacts tool calls produced (kept distinct from the
// tools themselves — the old tab conflated capability with output).
function toolsResults(d){
  let h = `<div class="meta" style="margin-bottom:var(--space-2)">${esc(tr("What tool calls actually wrote. These are results, not the tools."))}</div>`;
  h += `<h2>${esc(tr("Calendar events"))} <span class="meta" style="font-weight:400">· ${esc(tr("from create_event"))}</span></h2>`;
  h += table(["event","start","end","with"], d.calendar.map(e =>
    `<tr><td>${esc(e.title)}</td><td class="meta">${esc(e.start)}</td><td class="meta">${esc(e.end)}</td><td>${esc(e.attendees)}</td></tr>`));
  h += `<div class="meta" style="margin-bottom:var(--space-4)">${tr("also written to {ics} — {reveal} (double-click to import into Calendar.app)", {
    ics: "<code>calendar.ics</code>",
    reveal: reveal("calendar.ics", tr("reveal calendar.ics in Finder")),
  })}</div>`;
  h += `<h2>${esc(tr("Outbox — drafted messages"))} <span style="font-weight:400;text-transform:none;letter-spacing:0">· ${reveal("outbox", tr("open the outbox folder"))}</span></h2>`;
  h += d.outbox.length ? d.outbox.map(o => uiCard(`<span class="u">${esc(o.name)}</span><div class="r">${esc(o.text)}</div>`)).join("")
                       : uiCard(`<span class="empty">${esc(tr("no drafted messages"))}</span>`);
  return h + rawRows(d, "calendar_events");
}
// What each of the four hook moments is, in the words a person would use.
const HOOK_WHEN = {SessionStart: "Session start", UserPromptSubmit: "Each message",
  PreToolUse: "Before a tool runs", Stop: "After each reply"};

function toolsHooks(t){
  const k = t.hooks || {rows: [], skipped: []};
  let h = uiNotice("note", `<b>${esc(tr("Hooks — calls Waku makes by itself."))}</b>
    <div class="r">${tr("A tool is called when the model decides to. A hook is called at a fixed moment of every turn, whatever the model decides. Plugins declare them. This tab lists the hooks that exist; {link} shows each time one ran.", {
      link: uiLink("Observability ▸ Turns", "#observability/turns"),
    })}</div>`);
  h += uiTable(["When", "Plugin", "Calls", "Last run"], (k.rows || []).map(r => {
    const when = `${esc(tr(HOOK_WHEN[r.event] || r.event))}<div class="meta"><code>${esc(r.event)}</code></div>`;
    if (!r.plugin) return [when, `<span class="meta">${esc(tr("no plugin uses this yet"))}</span>`, "", ""];
    const last = r.last
      ? (r.last.ok ? uiBadge("ok", "ok") : uiBadge("failed", "bad"))
        + ` <span class="meta">${Math.round(r.last.duration_ms || 0)} ms · ${esc(String(r.last.ts || "").replace("T", " ").slice(0, 16))}</span>`
        + (r.last.error ? `<div class="meta">${esc(r.last.error)}</div>` : "")
      : `<span class="meta">${esc(tr("not yet"))}</span>`;
    return [when, esc(r.plugin),
      `<code>${esc(r.tool)}</code><div class="meta">${esc(tr("on {server}", {server: r.server || "?"}))}${r.kind && r.kind !== "mcp_tool" ? ` · ${esc(tr("type {kind} is not run", {kind: r.kind}))}` : ""}</div>`,
      last];
  }));
  if ((k.skipped || []).length)
    h += `<div class="meta" style="margin-top:var(--space-2)">${tr("Loaded without their hooks, because they were written for Claude Code: {list}.", {
      list: k.skipped.map(n => `<code>${esc(n)}</code>`).join(" "),
    })}</div>`;
  return h;
}

function connectionField(key, field, prefix="connection"){
  const id = `${prefix}-${key}-${field.name}`;
  const label = `${esc(field.label)}${field.required?" *":""}`;
  const help = field.help ? `<div class="conn-field-help">${esc(field.help)}</div>` : "";
  if (field.kind === "bool") return `<div class="conn-field">
    <label class="conn-check" for="${id}"><input id="${id}" data-field="${esc(field.name)}" type="checkbox" ${field.value?"checked":""}>
      <span>${label}</span></label>${help}</div>`;
  if (field.kind === "choice") return `<div class="conn-field"><label class="fld" for="${id}"><span>${label}</span>
    <select id="${id}" data-field="${esc(field.name)}">${field.options.map(o=>`<option value="${esc(o)}" ${o===field.value?"selected":""}>${esc(o)}</option>`).join("")}</select>
    </label>${help}</div>`;
  const configured = field.secret && field.configured
    ? ` ${uiBadge(`${tr("set")} ····${esc(field.last4)}`, "ok")}` : "";
  const clear = field.secret && field.configured
    ? `<label class="conn-clear"><input type="checkbox" data-clear="${esc(field.name)}"> ${esc(tr("Clear saved value"))}</label>` : "";
  return `<div class="conn-field"><label class="fld" for="${id}"><span>${label}${configured}</span>
    <input id="${id}" data-field="${esc(field.name)}" type="${field.secret?"password":"text"}"
      value="${field.secret?"":esc(field.value)}" placeholder="${esc(field.secret?(field.configured?tr("Blank keeps the saved value"):tr("Not configured")):"")}">
    </label>${clear}${help}</div>`;
}
async function saveConnection(key, force){
  const modal = document.querySelector(`dialog [data-connection="${key}"]`), values = {}, clear = [];
  if (!modal) return;
  modal.querySelectorAll("[data-field]").forEach(el => values[el.dataset.field] = el.type === "checkbox" ? (el.checked ? "1" : "") : el.value);
  modal.querySelectorAll("[data-clear]").forEach(el => { if (el.checked) clear.push(el.dataset.clear); });
  const msg = document.getElementById(`connection-msg-${key}`);
  msg.textContent = force ? tr("saving without a successful test…") : tr("saving…");
  const r = await postJSON("/api/connections", {key, values, clear, force:!!force});
  if (!r.ok && r.can_force) {
    msg.innerHTML = `${esc(r.error)} ${uiButton("Save anyway", {level: "secondary", cls: "conn-force", onclick: `saveConnection('${esc(key)}',true)`})}`;
  } else if (!r.ok) {
    msg.textContent = r.error || tr("failed");
  } else {
    closeConnectionModal();
    await refresh();
  }
}
async function testConnection(key){
  const msg = document.getElementById(`connection-msg-${key}`);
  if (msg) msg.textContent = tr("testing…");
  const r = await postJSON("/api/connections/test", {key});
  if (!r.status) {
    if (msg) msg.textContent = r.error || tr("failed");
    return;
  }
  const display = connectionStatusDisplay(r.status);
  const status = document.getElementById("connection-modal-status");
  if (status) {
    status.className = `connstatus ${display.className}`;
    status.innerHTML = `<span class="conndot"></span>${esc(tr(display.label))}`;
  }
  const detail = document.getElementById("connection-modal-status-detail");
  if (detail) detail.textContent = r.status.message || "";
  const checked = document.getElementById("connection-modal-checked");
  if (checked) checked.textContent = r.status.checked_at ? tr("Last checked {at}", {at: r.status.checked_at}) : "";
  if (msg) msg.textContent = r.status.message || tr(display.label);
  await refresh();
}
async function saveProvider(provider){
  const info = (D.providers || []).find(x => x.key === provider);
  const field = info && info.fields[0] && document.getElementById(`provider-${provider}-${info.fields[0].name}`);
  const payload = {provider};
  if (field && field.value) payload.key = field.value;
  // Models are global fields for the *current* provider. Switching cards must
  // omit them so apply_provider selects the new provider's own default.
  if (provider === stProvider()) {
    const model = document.getElementById("provider-model"), small = document.getElementById("provider-small-model"), base = document.getElementById("provider-base-url"), custom = document.getElementById("provider-custom-key");
    if (model) payload.model = model.value;
    if (small) payload.small_model = small.value;
    if (base) payload.base_url = base.value;
    if (custom && custom.value) payload.custom_key = custom.value;
    if (document.getElementById("provider-clear-custom-key")?.checked) payload.custom_key = "";
  }
  const r = await postJSON("/api/providers", payload);
  if (!r.ok) alert(r.error || "Provider update failed"); else refresh();
}
function stProvider(){ return (D.settings || {}).provider || "anthropic"; }

// A registry row's state as the connection dialog shows it, in the words the
// cards use (waku/ops/connections_page.py, STATES). The dialog reads the row
// itself, because Test connection answers with a row and not with a card.
function connectionStatusDisplay(status){
  const state = (status && status.state) || "not_configured";
  if (state === "connected") return {label: "connected", className: "connected"};
  if (state === "error") return {label: "error", className: "error"};
  // Every required field is filled and nothing has tried it yet. That is
  // not a warning, so it does not take the colour of one.
  if (state === "configured") return {label: "configured · not tested", className: "configured"};
  if (state === "installed_but_unconfigured") return {label: "needs setup", className: "needs-setup"};
  return {label: "not connected", className: "not-configured"};
}

// The Connections page (spec 030). `connections_page` in /api/data holds
// every card, in its group, with its state and its one button
// (waku/ops/connections_page.py decides all of it). This file draws them.

// A card with no drawing of its own shows the first letter of its name.
function connectionLogo(card){
  return card.logo
    ? `<img class="provlogo connlogo" src="/static/${esc(card.logo)}" alt="">`
    : `<span class="provlogo connmark" aria-hidden="true">${esc(card.name.slice(0, 1).toUpperCase())}</span>`;
}

// A card's button. `kind` says what it does. An address is opened in a new
// tab, and only when it is http(s): the button carries it as data, so no
// address is ever part of a script.
function connectionButton(a, level){
  if (!a) return "";
  const t = esc(a.target);
  if (a.kind === "href")
    return /^https?:\/\//.test(a.target)
      ? uiButton(esc(a.label), {level, onclick: "openHref(this)", attrs: `data-href="${t}"`}) : "";
  const onclick = {dialog: `openConnectionModal('${t}')`, chat: `connectInChat('${t}')`,
                   add: `addConnector('${t}')`, manage: `openConnectorManage('${t}')`}[a.kind];
  return onclick ? uiButton(esc(a.label), {level, onclick}) : "";
}
function openHref(button){
  const href = button.dataset.href || "";
  if (/^https?:\/\//.test(href)) window.open(href, "_blank", "noopener,noreferrer");
}
// A card has one button. The hosted Slack card has a second, quieter one
// (`action2`): the same workspace again, or a different one.
function connectionAction(card){
  return connectionButton(card.action, "secondary") + connectionButton(card.action2, "tertiary");
}

function connectionCard(card){
  const action = connectionAction(card);
  return `<div class="conncell" id="conn-${esc(card.id)}">${uiCard(`
    ${connectionLogo(card)}
    <div class="connstatus ${esc(card.state)}"><span class="conndot"></span>${esc(tr(card.label))}</div>
    ${card.why ? `<div class="connwhy">${esc(tr(card.why))}</div>` : ""}
    <div class="conndesc">${esc(tr(card.what))}</div>
    ${action ? `<div class="provactions connactions">${action}</div>` : ""}`,
    {title: esc(card.name), cls: "provcard conncard"})}</div>`;
}

function connectInChat(key){
  const input = document.getElementById("dmsg");
  if (!input) return;
  document.body.classList.remove("dock-closed");
  input.value = `/connect ${key}`;
  sendChat(input);
}

function connectionsGrid(page, slack){
  // A dashboard that was not restarted after an update still sends the page
  // without this section; draw it empty rather than not at all.
  const dev = page.developers || {title: "For developers", cards: [], add_by_address: !!page.add_by_address};
  const grid = cards => `<div class="provgrid conngrid">${cards.map(connectionCard).join("")}</div>`;
  // Hosted Waku: the gateway knows about Slack, so its card comes from there
  // (hosted.js) and leads the first group.
  const lead = group => group.id === "talk" && slack ? [slack] : [];
  return page.groups.map(group => `<section class="connsection" id="conn-group-${esc(group.id)}">
    <h2>${esc(tr(group.title))}</h2>
    ${group.id === "apps" ? connectorSignIn(page.sign_in) : ""}
    ${grid(lead(group).concat(group.cards))}
    ${group.more ? `<h3 class="connsub">${esc(tr(group.more.title))}</h3>${grid(group.more.cards)}` : ""}
  </section>`).join("") + `<details class="connmore conndev" id="conn-group-developers"${connectionsDevOpen ? " open" : ""}
      ontoggle="connectionsDevOpen = this.open">
    <summary>${esc(tr(dev.title))}</summary>
    <div class="conndev-body">
      ${grid(dev.cards)}
      ${dev.add_by_address ? connectorAddSection() : ""}
    </div>
  </details>` + (page.hidden ? `<details class="connmore connhidden">
    <summary>${esc(tr(page.hidden.title))}</summary>
    <div class="connmore-body meta">${esc(tr(page.hidden.why))}</div>
  </details>` : "");
}

// The first row of the Tools page: the connections that are connected right
// now, each with its logo, then the way to Connections. `tools.connected` in
// /api/data lists them; on hosted Waku a connected Slack workspace joins.
function toolsConnected(d, t){
  const slack = hostedSlackCard(d);
  const items = (slack && slack.state === "connected" ? [slack] : []).concat(t.connected || []);
  const list = items.length
    ? items.map(c => `<a class="toolconn-item" href="#connections/${encodeURIComponent(c.id)}"
        title="${esc(tr("{name} in Connections", {name: c.name}))}">${connectionLogo(c)}<span>${esc(c.name)}</span></a>`).join("")
    : `<span class="meta">${esc(tr("Nothing is connected yet."))}</span>`;
  return `<div class="toolconn"><span class="toolconn-label">${esc(tr("Connected"))}</span>${list}
    ${uiButton("Manage connections", {level: "secondary", size: "sm", cls: "toolconn-go", onclick: "location.hash = '#connections'"})}</div>`;
}

// A link such as #connections/app-notion opens the page at that card and
// marks it, so one click from Tools reaches the card that controls a tool.
function focusConnection(id, scroll){
  const card = document.getElementById("conn-" + id);
  const el = card || document.getElementById("conn-group-" + id);
  if (!el) return;
  // A card under "For developers" is in a closed section: open it first.
  const closed = el.closest("details:not([open])") || (el.matches("details:not([open])") ? el : null);
  if (closed){ closed.open = true; if (closed.classList.contains("conndev")) connectionsDevOpen = true; }
  if (card) card.classList.add("conn-target");
  if (scroll) el.scrollIntoView({block: card ? "center" : "start"});
}

// "No <name> app yet?": a prompt the person copies into their own coding agent,
// which walks them through making the app the tokens come from. It shows for
// any connection whose definition has a setup_prompt (waku/integrations.py);
// today that is Slack. copyMsg (util.js) copies the button's data-text.
function connectionSetupPrompt(item){
  if (!item.setup_prompt) return "";
  return `<div class="conn-setup-prompt">
      <div class="conn-setup-prompt-head">
        <div><strong>${esc(tr("No {name} app yet?", {name: item.name}))}</strong>
          <div class="conn-field-help">${esc(tr("Copy this prompt into your own coding agent, such as Claude Code or Codex. It walks you through making the app and tells you where each value goes. You paste the tokens here yourself, never into the agent."))}</div></div>
        ${uiButton("Copy setup prompt", {level: "secondary", size: "sm", onclick: "copyMsg(this)", attrs: `data-text="${esc(item.setup_prompt)}"`})}
      </div>
      <details><summary>${esc(tr("Read the prompt"))}</summary><pre>${esc(item.setup_prompt)}</pre></details>
    </div>`;
}

// The connection dialog. openDialog (ui.js) owns the <dialog>: Escape and a
// click on the scrim close it natively, and onClose tidies up however it closed.
function openConnectionModal(key){
  const item = ((D && D.connections) || []).find(connection => connection.key === key);
  if (!item) return;
  markEditing();
  const display = connectionStatusDisplay(item.status);
  const status = item.status || {};
  const fields = item.fields.map(field => connectionField(item.key, field)).join("");
  const setup = (item.install_command || item.setup_url) ? uiNotice("note", `
        ${item.install_command?`<code>${esc(item.install_command)}</code>`:""}
        ${item.setup_url?`<a href="${esc(item.setup_url)}" target="_blank" rel="noopener noreferrer">${esc(tr("Setup guide ↗"))}</a>`:""}`) : "";
  const d = openDialog(`<div data-connection="${esc(item.key)}">
      <header class="connmodal-head">
        <img class="provlogo connlogo" src="/static/logos/connections/${esc(item.key)}.svg" alt="">
        <div class="connmodal-title">
          <h3 id="connection-modal-title">${esc(item.name)}</h3>
          <div class="connstatus ${display.className}" id="connection-modal-status"><span class="conndot"></span>${esc(tr(display.label))}</div>
        </div>
        ${uiButton("Close", {level: "tertiary", size: "sm", cls: "connmodal-close", onclick: "closeConnectionModal()", attrs: `aria-label="${esc(tr("Close"))}"`})}
      </header>
      <p class="conndesc connmodal-desc">${esc(tr(item.what))}</p>
      <div class="connmodal-meta">
        <span id="connection-modal-status-detail">${esc(status.message || "")}</span>
        <span id="connection-modal-checked">${status.checked_at?esc(tr("Last checked {at}", {at: status.checked_at})):""}</span>
      </div>
      ${setup}
      ${connectionSetupPrompt(item)}
      <div class="connection-fields">${fields}</div>
      <div class="dialog-foot">
        <span class="connmodal-message" id="connection-msg-${esc(item.key)}" aria-live="polite"></span>
        ${uiButton("Save", {level: "primary", onclick: `saveConnection('${esc(item.key)}')`})}
        ${uiButton("Test connection", {level: "secondary", onclick: `testConnection('${esc(item.key)}')`})}
      </div>
    </div>`, {label: item.name, onClose: () => {
      editing = false;
      if (activeView === "connections") render();
    }});
  // openDialog focuses the first control, which is Close; start on a field instead.
  d.querySelector(".connection-fields input, .connection-fields select")?.focus();
}

function closeConnectionModal(){
  closeDialog();
}

// Escape is native to <dialog> now; kept for anything that still calls it.
function connectionModalKeydown(event){
  if (event.key === "Escape") closeConnectionModal();
}

const VIEWS = {
  models(d){
    // Provider card grid (logo / status dot / edit / enable-disable). Editing
    // happens in a modal opened from a card; both live in js/models.js.
    return modelsGrid(d);
  },
  connections(d){
    const page = d.connections_page;
    return page && page.groups.length ? connectionsGrid(page, hostedSlackCard(d))
      : uiCard(`<span class="empty">${esc(tr("Nothing to connect yet."))}</span>`);
  },
  // Gateway: ONE unified conversation across every channel (dashboard, telegram,
  // voice, cli) — the same loop + memory answer all of them. Each message is
  // tagged with where it came in, Hermes-style. You type in the dock on the right.
  // Gateway = an INBOX of conversations (like Slack/Intercom): one row per
  // conversation, tagged with its channel(s). Click one to open it in the chat
  // dock (the active thread). No longer a flat stream that duplicates the dock.
  gateway(d){
    const sessions = d.sessions || [];
    let h = `<div class="meta" style="margin-bottom:var(--space-3)">${esc(tr("Every conversation across every channel — web, phone (Telegram), voice, terminal — answered by the same brain. Click one to open it in the chat dock →. This is the inbox; the dock is the open thread."))}</div>`;
    if (!sessions.length)
      return h + uiCard(`<span class="empty">${esc(tr("no conversations yet — say something in the chat dock →"))}</span>`);
    h += sessions.map(s => uiRow(gwTags(s),
      `${esc(s.title||s.id)} <span class="meta" style="font-weight:400;white-space:nowrap">· ${sessionMeta(s)}</span>`,
      esc(s.last||""),
      {onclick: `openConversation('${esc(s.id)}')`, cls: s.id === SESSION ? "on" : ""})).join("");
    return h + rawRows(d, "chat_log",
      tr("Every message of every conversation above, one row each, as SQLite stores them in {db}.", {db: "<code>state.db</code>"}));
  },
  overview(d){
    const s = d.stats;
    const u = d.usage || {total_cost:0};
    return `${hostedSlackLine(d)}${memoryChoiceCard(d)}${waitingCard(d)}${uiStatBand([
        {label:"spent", value:money(u.total_cost), sub:"all-time", tone:"ok"},
        {label:"avg turn", value:secs(s.latency_avg)},
        {label:"turns", value:s.turns}, {label:"tool calls", value:s.tool_calls},
        {label:"facts", value:d.facts.length}, {label:"events", value:d.calendar.length},
      ])}
    <h2>${esc(tr("Retrieval gate — the hero decision"))}</h2>${gateSplit(s)}
    <h2 style="margin-top:var(--space-6)">${esc(tr("Architecture — click any box"))} <span class="arch-status"></span></h2>
    ${archSVG(d)}
    <h2>${esc(tr("Graph workflows — when a turn needs shape"))}</h2>
    ${graphPanel(d)}
    <h2>${esc(tr("Latest turn"))}</h2>${d.turns.length?turnCard(d.turns[0]):uiCard(`<span class="empty">${esc(tr("no turns yet — talk to Waku first"))}</span>`)}`;
  },
  loop(d){
    return d.turns.length ? d.turns.map(turnCard).join("") : uiCard(`<span class="empty">${esc(tr("no turns yet"))}</span>`);
  },
  // Graph workflows: the loop's sibling. The chart is rendered from the
  // engine's own describe() (served in d.graph.workflows) so it can never
  // show a shape the engine doesn't run. Nothing here is a mode switch —
  // the harness routes every message itself; this tab just tells the story.
  graph(d){
    const g = d.graph || {enabled:false, workflows:[], stats:{quick:0, full:0}};
    let h = `<div class="meta" style="margin-bottom:var(--space-3)">${tr("The loop is one agent turn: the model picks tools until it stops. Some work has shape — steps that can run at the same time, and explicit \"if this, go there\" routing. A graph workflow makes that shape first-class: nodes (each does one job) connected by edges (what happens next). The loop did not change one line — the {node} node below IS the same loop, running as one step. The harness routes every message itself — and workflows you can also call BY NAME from the chat box: type {cmd} to see them.", {
      node: "<code>full_agent</code>",
      cmd: "<code>/graphs</code>",
    })}</div>`;
    if (!g.enabled)
      h += uiCard(`<b>${esc(tr("Off"))}</b> — ${esc(tr("every turn currently runs the classic loop."))}
        <div class="meta" style="margin-top:calc(var(--spacing) * 1.5)">${tr("Switch on {gw} in {behaviour}, or set {env} in {envfile}. Any failure anywhere fails open to the plain loop — this can never lose a reply, only save time and tokens.", {
          gw: `<b>${esc(tr("graph workflows"))}</b>`,
          behaviour: uiLink("Behaviour", "#settings"),
          env: "<code>WAKU_GRAPH_WORKFLOWS=1</code>",
          envfile: "<code>.env</code>",
        })}</div>`);
    // The two workflows are two different JOBS with different triggers, which is
    // the thing the page has to make obvious — otherwise two stacked charts read
    // like two options you pick between.
    const NOTE = {
      triage: tr("Runs itself, on every message. Gated by the graph-workflows flag. Solid arrows = always, dashed = the router's choice. {node} is the ordinary loop running as one node — a graph does not replace the loop, it arranges calls to it.", {node: "<code>full_agent</code>"}),
      gather: tr("Runs when you start it — {cmd} or the button below — and ignores the flag entirely. The four scans have no dependencies on each other, so the engine runs them in ONE WAVE: together, not in turn. It proposes and never acts; the digest lands in the outbox for you to read.", {cmd: "<code>make gather</code>"}),
    };
    (g.workflows || []).forEach(w => {
      if (!w) return;
      h += `<h2>${esc(tr("{name} — live topology", {name: w.name}))} <span class="arch-status"></span></h2>`;
      const tot = g.stats.quick + g.stats.full;
      const extra = w.name === "triage" && tot
        ? ` · ${esc(tr("{quick} quick / {full} full so far", {quick: g.stats.quick, full: g.stats.full}))}` : "";
      h += uiCard(`${graphSVG(w)}
        <div class="meta" style="margin-top:var(--space-2)">${NOTE[w.name] || ""}${extra} ·
        ${tr("drawn from the engine's own {fn}, so this picture cannot drift from the code", {fn: "<code>describe()</code>"})}</div>`);
      if (w.name === "gather") h += graphRunPanel();
    });
    const gturns = (d.turns||[]).filter(t => t.graph && t.graph.route);
    h += `<h2>${esc(tr("Graph turns"))}</h2>`;
    h += gturns.length
      ? gturns.slice(0,20).map(t => uiCard(`
          <div class="u">${esc(t.user_message)}</div>
          <div class="meta" style="margin-top:var(--spacing)">${uiBadge(`${tr("graph")} · ${esc(tr(t.graph.route))}`, t.graph.route==="quick" ? "neutral" : "value")}
            <span class="meta" style="margin:0">${esc(t.graph.reason||"")}</span></div>
          <div class="r">${renderMarkdown(t.reply||"")}</div>`)).join("")
      : uiCard(`<span class="empty">${esc(g.enabled
          ? tr('no graph turns yet — say "thanks!" in the chat and watch it take the quick door')
          : tr("no graph turns yet — switch the flag on first"))}</span>`);
    return h;
  },
  memory(d, sub){
    sub = sub || "overview";
    const tabs = [["overview","Overview"],["semantic","Semantic",d.facts.length],
      ["episodic","Episodic",d.episodes.length],["skills","Skills",d.skills.length],
      ["soul","SOUL"],["consolidation","Consolidation",d.chat_pending]];
    let h = subtabBar("memory", tabs, sub);
    if (sub==="semantic") return h + memSemantic(d);
    if (sub==="episodic") return h + memEpisodic(d);
    if (sub==="skills") return h + memSkills(d);
    if (sub==="soul") return h + memSoul(d);
    if (sub==="consolidation") return h + memConsolidation(d);
    return h + memOverview(d);
  },
  settings(d){
    const st = d.settings || {providers:[]};
    return `<h2>${esc(tr("Experimental tools"))}</h2>${uiCard(`
      <div class="meta" style="margin-bottom:var(--space-2)">${esc(tr("Opt in to local coding delegation for chat."))}</div>
      <label class="fld">${esc(tr("Sub-agent delegation"))}<select id="set-experimental" onfocus="markEditing()">
        <option value="" ${!st.experimental?"selected":""}>${esc(tr("off"))}</option>
        <option value="1" ${st.experimental?"selected":""}>${esc(tr("on"))}</option>
      </select></label>
      ${uiButton("Save", {level: "primary", onclick: "saveSettings()"})}<span class="meta" id="set-msg"></span>`)}
    <h2>${esc(tr("Graph workflows"))}</h2>${uiCard(`
      <div class="meta" style="margin-bottom:var(--space-2)">${tr("Off by default. When on, every message is triaged through a graph first: a small model classifies it while today's calendar loads in parallel — trivial messages get a fast small-model reply, real tasks run the exact same loop as a node. This flag governs the AUTOMATIC door only — workflows you call by name ({cmd}) run either way. Any failure fails open to the plain loop. Watch it live on the {tab} tab.", {
        cmd: "<code>/gather</code>",
        tab: uiLink("Graph", "#graph"),
      })}</div>
      <label class="fld">${esc(tr("Triage-first turns"))}
        <select id="set-graph-workflows" onfocus="markEditing()">
          <option value="" ${!st.graph_workflows?"selected":""}>${esc(tr("off — every turn runs the classic loop (default)"))}</option>
          <option value="1" ${st.graph_workflows?"selected":""}>${esc(tr("on — triage graph routes each message"))}</option>
        </select></label>
      <div style="margin-top:var(--space-3)">${uiButton(esc(tr("Save & switch")), {level: "primary", onclick: "saveSettings()"})}
        <span class="meta" style="margin-left:var(--space-2)">${esc(tr("rebuilds the agent in-process — no restart"))}</span></div>
    `)}`;
  },
  tools(d, sub){
    const t = d.tools || {catalog:[], mcp:{configured:false,servers:[],live:false}, apple_on:false};
    sub = sub || "available";
    const tabs = [["available","Available",t.catalog.length],["results","Results"],
      ["hooks","Hooks",(t.hooks && t.hooks.count)||null]];
    let h = toolsConnected(d, t) + subtabBar("tools", tabs, sub);
    if (sub === "results") return h + toolsResults(d);
    if (sub === "hooks") return h + toolsHooks(t);
    // Available: what the agent can do right now, grouped by where each
    // ability comes from (spec 030). The page changes nothing: a connection
    // is managed on its card in Connections, one click from its group here.
    h += `<div class="meta" style="margin-bottom:var(--space-3)">${tr("What Waku can do right now. Each tool says where it comes from: Waku itself, or a connection. This page changes nothing: a connection is added and removed in {link}.", {
      link: uiLink("Connections", "#connections"),
    })}</div>`;
    const toolCard = (c, label) => uiCard(`
        <div class="tn"><code>${esc(c.name)}</code> ${uiBadge(esc(label), c.from ? "ok" : "neutral")}</div>
        <div class="td">${esc(c.description)}</div>`, {cls: "toolcard", size: "sm"});
    const builtIn = t.catalog.filter(c => !c.from);
    if (builtIn.length)
      h += `<h2>${esc(tr("Built in"))}</h2>` + builtIn.map(c => toolCard(c, "built in")).join("");
    // One group for each connection, in the order its first tool appears.
    const groups = [];
    t.catalog.filter(c => c.from).forEach(c => {
      let g = groups.find(x => x.name === c.from.name);
      if (!g) groups.push(g = {name: c.from.name, id: c.from.id, items: []});
      g.items.push(c);
    });
    groups.forEach(g => {
      h += `<h2>${esc(g.name)}</h2>` + g.items.map(c => toolCard(c, g.name)).join("");
      if (g.id) h += `<div class="meta toolmanage">${uiLink("Manage in Connections", "#connections/" + encodeURIComponent(g.id))}</div>`;
    });
    // Roadmap: whiteboard boxes not wired in yet — set expectations, don't over-promise.
    if ((t.planned||[]).length){
      h += `<h2>${esc(tr("Coming soon"))} <span class="meta" style="font-weight:400">· ${tr("on the architecture chart, not wired in yet (opt in with {env})", {env: "<code>WAKU_EXPERIMENTAL=1</code>"})}</span></h2>`;
      h += t.planned.map(p => uiCard(`
        <div class="tn"><code>${esc(p.name)}</code> ${uiBadge(`${tr("soon")} · ${esc(p.box)}`)}</div>
        <div class="td">${esc(p.description)}</div>`, {cls: "toolcard toolcard-soon", size: "sm"})).join("");
    }
    // The last line of the page: the starter connections nobody connected,
    // so a person who looks for a missing ability finds the way.
    const missing = t.not_connected || [];
    if (missing.length)
      h += `<div class="meta toolmissing">${esc(tr("Not connected: {list}.", {list: missing.map(m => m.name).join(", ")}))}
        ${uiLink("Connect", "#connections/" + encodeURIComponent(missing[0].id))}</div>`;
    return h;
  },
  sql(d){
    // The one thing the old Database page had that no other page does: a
    // read-only console over state.db. The tables themselves are shown where
    // they belong, each with its raw rows.
    const db = d.db || {tables:[], all_tables:[], fts:[], size:0, path:""};
    const kb = (db.size/1024).toFixed(1);
    let h = uiCard(`
      <div class="u" style="font-family:var(--face-mono);font-size:var(--text-xs);word-break:break-all">${esc(db.path)}</div>
      <div class="meta">${tr("{kb} KB on disk · SQLite + FTS5 · open it yourself: {cmd}", {kb, cmd: "<code>sqlite3 .waku/state.db</code>"})}</div>
      <div class="meta" style="margin-top:var(--space-2)">${reveal("state.db", tr("reveal state.db in Finder"))} &nbsp;·&nbsp; ${reveal("", tr("open the .waku folder"))}</div>`);
    h += dbQueryView();
    h += `<h2>${esc(tr("Tables"))}</h2>` + uiTable(["table", "rows", "what it holds", "shown on"], (db.tables || []).map(t => {
      const home = DB_HOME[t.name];
      return [`<code>${esc(t.name)}</code>`, `<span class="meta">${t.count}</span>`,
        `<span class="meta">${esc(DB_DESC[t.name] ? tr(DB_DESC[t.name]) : "")}</span>`, home ? uiLink(home[0], home[1]) : ""];
    }));
    h += `<h2>${esc(tr("FTS5 — the keyword index"))}</h2>` + uiCard(`${tr("The {fts} virtual tables (and their {shadows} shadows) make memory searchable by keyword — no embeddings, no vector DB. This is the \"keyword top-k\" the retrieval gate queries.", {
      fts: "<code>*_fts</code>",
      shadows: "<code>*_fts_data</code>/<code>*_fts_idx</code>",
    })}
      <div class="meta" style="margin-top:var(--space-2)">${tr("all {n} tables: {list}", {n: db.all_tables.length, list: db.all_tables.map(t=>`<code>${esc(t)}</code>`).join(" ")})}</div>`);
    return h;
  },
};
