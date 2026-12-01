// waku dashboard — chat sessions/history (loadThreadInto), model chip, stats toggle.
// Split out of app.js: classic <script>, shared global scope (no build
// step, no modules). Load order + rules: static/README.md.

// --- chat sessions (the "New chat" + history picker, like a chat app)
let SESSION = "default";
// The column empties at once, before the server answers: through the hosted
// gateway that answer takes 0.3-0.5 s, and the old conversation sitting there
// meanwhile reads as a slow open. `sessionChange` (render.js) holds the request
// until it settles, and sendChat waits on it, so a message typed in that gap
// goes to the new conversation and never to the old one. If the server says
// no, the old conversation comes back with an error card under it, the way a
// failed turn shows, and anything typed meanwhile follows it.
function newChat(){
  closeSessMenu();
  if (sessionChange) return sessionChange;   // a second click while the first is out
  const before = {chat: CHAT.slice(), session: SESSION, liveView};
  liveView = null; CHAT.length = 0; syncChatLogs();
  sessionChange = (async () => {
    let r = null, why = "";
    try { r = await postJSON("/api/session", {action:"new"}); }
    catch(e){ why = String(e); }
    if (r && r.session_id){ SESSION = r.session_id; return; }
    SESSION = before.session; liveView = before.liveView;
    const failed = {role:"waku", reply:tr("Error: could not start a new chat. ")
      + ((r && r.error) || why || tr("The server did not answer."))};
    CHAT.splice(0, 0, ...before.chat, failed);   // typed-meanwhile rows stay last
    syncChatLogs();
  })().finally(() => { sessionChange = null; });
  return sessionChange;
}
// The ONE way to pull a thread's rows into the dock, so the paths can't drift
// (they used to: some dropped meta, some added a length-guard, some didn't).
//   mode 'switch'  -> action:switch, also moves the agent's active thread
//   mode 'history' -> action:history, read-only ('__all__' = full timeline)
// Replaces CHAT + repaints, unless `guard` is set and the length is unchanged
// (the live-poll case, to avoid a needless redraw). Returns the items or null.
async function loadThreadInto(id, {mode = "history", setSession = false, guard = false, background = false} = {}){
  const r = await postJSON("/api/session", {action: mode, id}, background ? BG : {});
  if (!r.ok) return null;
  const fresh = (r.history || []).map(histItem);
  if (guard && fresh.length === CHAT.length) return fresh;   // unchanged -> skip repaint
  if (setSession) SESSION = r.session_id;
  CHAT.length = 0; fresh.forEach(m => CHAT.push(m)); syncChatLogs();
  return fresh;
}
async function switchSession(id){
  await loadThreadInto(id, {mode: "switch", setSession: true});
  closeSessMenu();
}
// Open a conversation from the Gateway inbox: load it into the dock (the active
// thread), keep it live-synced (so new Telegram/voice messages appear), and make
// sure the dock is visible.
let liveView = null;   // a conversation opened from the inbox, kept live-updated
async function openConversation(id){
  document.body.classList.remove("dock-closed");
  localStorage.setItem("dockClosed", "0");
  liveView = id;
  await switchSession(id);   // switch the agent so a reply continues this thread
  render();                  // reflect the active-session highlight in the inbox
}
// Read-only "everything" view: the full cross-thread timeline in the dock, like
// the Loop tab but as chat. Doesn't switch the agent — your next message still
// goes to the active thread; this is purely for reading your whole history.
async function viewAllHistory(){
  closeSessMenu();
  document.body.classList.remove("dock-closed");
  localStorage.setItem("dockClosed", "0");
  liveView = "__all__";
  await loadThreadInto("__all__");
}
// Re-pull the opened conversation each refresh so incoming messages from another
// gateway (your phone) show up live — unless a turn is mid-stream in the dock.
// `background` comes straight from the refresh() call that reached us: this is
// only ever a side effect of that poll, never its own user action.
async function syncLiveView(background = false){
  if (!liveView || CHAT.some(m => m.pending)) return;
  await loadThreadInto(liveView, {guard: true, background});   // guard: repaint only if changed
}
// The history and model menus are both ui.js's one menu (openMenu), which
// closes itself on an outside click or Escape. Only one is open at a time, so
// either close function closes whichever it is.
function closeSessMenu(){ closeMenu(); }
function toggleSessMenu(ev){
  ev.stopPropagation();
  if (document.getElementById("ui-menu") && _menuTrigger === ev.currentTarget){ closeMenu(); return; }
  const sessions = (D && D.sessions) || [];
  // "All messages" shows the full cross-thread timeline (like the Loop tab, but
  // as chat) — so your whole history is one scroll, not split across threads.
  const allItem = uiMenuItem(`<b>${esc(tr("All messages"))}</b>`,
    {sub: "full timeline", on: liveView === "__all__", onclick: "viewAllHistory()",
     title: "every thread together, newest last"});
  const rows = sessions.length
    ? sessions.map(s => uiMenuItem(`${esc(s.title||s.id)} ${gwTags(s)}`,
        {sub: sessionMeta(s), on: s.id === SESSION, onclick: `openConversation('${esc(s.id)}')`, raw: true})).join("")
    : `<div class="menu-empty">${esc(tr("no past conversations yet"))}</div>`;
  openMenu(ev.currentTarget, allItem + uiMenuSep() + rows, {width: "400px"});
}

// --- mini model switcher in the chat dock: a pill showing the current brain,
// clicking it drops the live catalog to swap without leaving the conversation.
// Posts to /api/providers (the same endpoint the Models page uses).
function syncModelChip(){
  const el = document.getElementById("modelchip");
  if (!el || !D || !D.settings) return;
  const st = D.settings;
  el.innerHTML = `<span class="mc-dot"></span><span class="mc-name">${esc(st.model || st.provider || "model")}</span><span class="mc-caret">&#9662;</span>`;
  syncThinkSwitch();
}
// --- the Thinking switch beside the chip, for a local model only. Off by
// default: a model that thinks first (qwen3) is slow on a laptop. A model that
// cannot stop thinking shows it on and locked; one that never thinks, off and
// locked. What a model can do is asked of Ollama once per model.
const thinkCaps = {};   // model -> {can, locked}, or a pending Promise
function syncThinkSwitch(){
  const wrap = document.getElementById("thinksw"), b = document.getElementById("thinksw-b");
  const st = (D && D.settings) || {};
  if (!wrap || !b) return;
  const local = st.provider === "local" && !!st.model;
  wrap.hidden = !local;
  if (!local) return;
  const caps = thinkCaps[st.model];
  if (!caps){
    thinkCaps[st.model] = fetch("/api/weights/read?" + new URLSearchParams({what: "thinking", name: st.model}))
      .then(r => r.ok ? r.json() : null).catch(() => null)
      .then(c => { thinkCaps[st.model] = c || {can: true, locked: false}; syncThinkSwitch(); });
  }
  const known = caps && typeof caps.then !== "function" ? caps : null;
  const on = known && known.locked ? true : known && !known.can ? false : !!st.local_thinking;
  b.setAttribute("aria-checked", String(on));
  b.disabled = !known || known.locked || !known.can;
  wrap.title = !known ? tr("Checking whether this model can think")
    : known.locked ? tr("This model always thinks before it answers")
    : !known.can ? tr("This model does not think before it answers")
    : on ? tr("The model thinks before it answers: slower") : tr("The model answers straight away: faster");
}
async function toggleLocalThinking(){
  if (!D || !D.settings) return;
  const on = !D.settings.local_thinking;
  D.settings.local_thinking = on;          // show it at once
  syncThinkSwitch();
  const r = await postJSON("/api/settings", {local_thinking: on ? "1" : ""}).catch(() => null);
  if (!r || r.error || r.local_thinking !== on) D.settings.local_thinking = !on;   // not saved: put it back
  syncThinkSwitch();
}
function closeModelMenu(){ closeMenu(); }

// --- per-turn stats toggle (gate / seconds / iterations / tools). On by
// default; the choice persists in localStorage. Hides the .tele blocks via a
// body class so it applies to already-rendered turns too.
function applyTele(){
  const off = localStorage.getItem("waku_tele") === "0";
  document.body.classList.toggle("no-tele", off);
  const b = document.getElementById("teletoggle");
  if (b) b.classList.toggle("on", !off);
}
function toggleTele(){
  const off = localStorage.getItem("waku_tele") === "0";
  localStorage.setItem("waku_tele", off ? "1" : "0");   // flip
  applyTele();
}
// --- the embedded chat's "..." menu: the two controls that used to be buttons
// in the toolbar. They are rarely used and their old labels ("stats",
// "Dashboard") did not say what they did, so each is a sentence here, with the
// per-turn stats' on/off shown beside it. Choosing either closes the menu.
function toggleMoreMenu(ev){
  ev.stopPropagation();
  if (document.getElementById("ui-menu") && _menuTrigger === ev.currentTarget){ closeMenu(); return; }
  const on = localStorage.getItem("waku_tele") !== "0";
  openMenu(ev.currentTarget,
    uiMenuItem("Show how it answered",
      {sub: on ? "on" : "off", on,
       title: "Under each reply: the memory check, seconds, steps and tools used",
       onclick: "closeMenu();toggleTele()"})
    + uiMenuSep()
    + uiMenuItem("Open full dashboard",
      {sub: "new tab",
       title: "Your agent's models, memory and settings, signed in",
       onclick: "closeMenu();openDashboard()"}),
    {width: "min(300px, 92vw)"});
}
function toggleModelMenu(ev){
  ev.stopPropagation();
  if (document.getElementById("ui-menu") && _menuTrigger === ev.currentTarget){ closeMenu(); return; }
  const st = (D && D.settings) || {};
  // Disabled providers leave the switcher (the Models grid's disable button);
  // their pins stay on file and reappear when re-enabled.
  const disabled = st.disabled_providers || [];
  const pinned = (st.pinned || []).filter(p => !disabled.includes(p.provider));
  const items = pinned.length ? pinned.map(p =>
    uiMenuItem(`<code>${esc(p.model)}</code>${p.default ? " " + uiBadge(tr("default"), "value") : ""}`,
      {sub: esc(p.provider), on: p.provider === st.provider && p.model === st.model,
       onclick: `switchTo('${esc(p.provider)}','${esc(p.model)}')`, raw: true})
  ).join("") : `<div class="menu-empty">${esc(tr("No models pinned yet."))}</div>`;
  // The embedded chat has no Models page to manage them on (spec 008).
  const manage = document.body.classList.contains("embed") ? ""
    : uiMenuSep() + uiMenuItem("Manage models…", {onclick: "location.hash='models';closeMenu()"});
  openMenu(ev.currentTarget, uiMenuLabel("Your models") + items + manage);
}
// Switch BOTH provider and model in one click (a pinned model can be any
// provider). Same-provider switch keeps the gate model; cross-provider lets the
// new provider's default gate model take over.
async function switchTo(provider, model){
  const st = (D && D.settings) || {};
  const chip = document.getElementById("modelchip");
  const name = chip && chip.querySelector(".mc-name");
  closeModelMenu();
  if (name) name.textContent = tr("switching…");
  await postJSON("/api/providers", {provider, model,
    small_model: provider === st.provider ? st.small_model : ""});
  await refresh();
}
