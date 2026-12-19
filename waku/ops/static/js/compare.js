// waku dashboard — Model arena: race ONE message through several models at once.
// Split out of app.js: classic <script>, shared global scope (no build step,
// no modules). Loads after views.js so it can hang a page onto VIEWS.
//
// Each contestant runs server-side in its own throwaway home (see
// compare_models in dashboard.py) — this is a benchmark, not a conversation, so
// nothing here touches your real memory or calendar.

// State survives the 5s refresh redraw (the view rebuilds from here) AND — via
// localStorage — tab switches and full reloads, so a finished race isn't lost.
// Kept out of the chat log on purpose: a benchmark isn't a conversation.
let compareState = { message: "Build a Kanto team around Pikachu — search current picks, remember it, and schedule two training sessions this week.",
                     picked: null, running: false, results: null, order: null, sortBy: "latency",
                     // grade every race by default, with a neutral (non-racing) referee
                     judge: true, judgeModel: "openai:gpt-5.6-sol" };
try {
  const saved = JSON.parse(localStorage.getItem("waku_compare") || "null");
  if (saved){ compareState.message = saved.message ?? compareState.message;
              compareState.results = saved.results || null;
              compareState.judgeModel = saved.judgeModel || compareState.judgeModel;
              // only restore columns that actually finished (drop any stale racing… ones)
              compareState.order = (saved.order || []).filter(s => saved.results && saved.results[s]); }
} catch(e){}
// Which model is picked out in the race strip (a "provider:model" spec), and how
// far the strip is scrolled sideways. Both live here, not in the DOM: render()
// rebuilds the page every few seconds, which would drop the selection and snap
// the strip back to its first card.
let compareSelected = null;
let compareStripX = 0;
let compareShown = [];   // specs in the order the cards are drawn, for the chips
function cmpSel(spec){ return spec && spec === compareSelected ? " sel" : ""; }
// Runs after a redraw (queued by modelArenaView): put the strip back where it was.
function restoreCompareStrip(){
  const el = document.querySelector(".cmp-strip");
  if (el && compareStripX) el.scrollLeft = compareStripX;
}
// Pick a model (from its chip or its mark on the chart): outline its card and
// bring it into view in the strip.
function selectCompareModel(spec){
  compareSelected = spec;
  editing = false; render();
  const el = document.querySelector(".cmp-strip");
  const card = el && el.children[compareShown.indexOf(spec)];
  if (!card) return;   // on the scoreboard, but not in the race on screen
  card.scrollIntoView({inline: "center", block: "nearest"});
  compareStripX = el.scrollLeft;
}
function saveCompare(){
  try { localStorage.setItem("waku_compare", JSON.stringify({
    message: compareState.message, order: compareState.order, results: compareState.results,
    judgeModel: compareState.judgeModel})); } catch(e){}
}

// --- Compare history: past races + a cumulative per-model scoreboard, from the
// server's own compare/history.jsonl (never the agent's real state). Loaded once
// when the tab opens and refreshed after each race.
async function loadCompareHistory(background = false){
  try {
    const h = await (await fetch("/api/compare/history", background ? {headers: BG} : undefined)).json();
    compareState.history = h.runs || [];
    compareState.aggregate = h.aggregate || [];
  } catch(e){ compareState.history = []; compareState.aggregate = []; }
  editing = false;   // ensure the scoreboard redraw isn't skipped by the edit-guard
  render();
}
// Sort the scoreboard by a column: same column flips asc<->desc, a new column
// starts ascending (lowest/best first for time/tokens/cost).
function setBoardSort(key){
  const b = compareState.boardSort || {key: "total_cost_usd", dir: "asc"};
  compareState.boardSort = (b.key === key) ? {key, dir: b.dir === "asc" ? "desc" : "asc"} : {key, dir: "asc"};
  editing = false; render();
}
async function clearCompareHistory(){
  if (!confirm("Clear the compare scoreboard and race history? (Only the arena's own log — your real data is untouched.)")) return;
  const r = await postJSON("/api/compare/clear", {});
  compareState.history = r.runs || []; compareState.aggregate = r.aggregate || [];
  editing = false; render();
}
// Re-run the referee on the most recent race for any models it skipped (429'd).
// Updates the stored history + the visible cards. only_missing keeps already-
// graded models untouched.
async function regradeCompare(){
  if (compareState.regrading) return;
  compareState.regrading = true; editing = false; render();
  try {
    const r = await postJSON("/api/compare/regrade",
      {judge_model: compareState.judgeModel || "openai:gpt-5.6-sol", only_missing: false});
    compareState.history = r.runs || []; compareState.aggregate = r.aggregate || [];
    const last = (r.runs || [])[0];
    if (last && compareState.results){
      last.results.forEach(x => { if (compareState.results[x.spec]) compareState.results[x.spec].quality = x.quality; });
    }
  } catch(e){ compareState.raceError = "re-grade failed: " + e; }
  compareState.regrading = false; editing = false; render();
}
// Grade ONE card — the referee sometimes 429-skips a single model. Grades just
// this spec in the latest run, updates its badge + the scoreboard.
async function gradeCard(spec){
  const R = compareState.results || {};
  if (!R[spec] || R[spec]._grading) return;
  R[spec]._grading = true; editing = false; render();
  try {
    const r = await postJSON("/api/compare/regrade",
      {spec, judge_model: compareState.judgeModel || "openai:gpt-5.6-sol"});
    compareState.history = r.runs || []; compareState.aggregate = r.aggregate || [];
    const row = ((r.runs || [])[0] || {}).results?.find(x => x.spec === spec);
    if (row && R[spec]) R[spec].quality = row.quality;
  } catch(e){ compareState.raceError = "grade failed: " + e; }
  if (R[spec]) R[spec]._grading = false;
  editing = false; render();
}
// Delete ONE race from the scoreboard (its models leave the totals), leaving
// every other race intact — vs "clear all" which wipes the whole history.
async function deleteCompareRun(ts){
  if (!ts || !confirm("Delete just this run from the scoreboard? (Other races stay.)")) return;
  try {
    const r = await postJSON("/api/compare/delete_run", {ts});
    compareState.history = r.runs || []; compareState.aggregate = r.aggregate || [];
  } catch(e){ compareState.raceError = "delete failed: " + e; }
  editing = false; render();
}
// Dismiss the race CARDS (the per-model columns) only — the cumulative
// scoreboard/history is left alone. Handy for a clean slate before the next race.
function clearCards(){
  if (compareState.running) return;   // don't yank cards mid-race
  compareState.order = []; compareState.results = {}; compareState.raceError = null;
  compareStripX = 0;
  saveCompare(); editing = false; render();
}
// A stored (slimmed) result -> the shape compareCol expects (gate object, tool
// objects), so a past race renders identically to a live one.
function adaptHistResult(r){
  return {...r, gate: r.gate ? {decision: r.gate} : null,
          tools: (r.tools || []).map(t => ({tool: t}))};
}
// Reopen a past race into the columns (read-only view of that run).
function openCompareRun(idx){
  const run = (compareState.history || [])[idx];
  if (!run) return;
  compareState.order = run.results.map(r => r.spec);
  compareState.results = {}; run.results.forEach(r => { compareState.results[r.spec] = adaptHistResult(r); });
  compareState.message = run.message;
  compareStripX = 0;
  render();
}

// Which models are offered: your pinned shortlist (models.json). Default-pick
// ALL of them, so a fresh Compare tab races the whole field (uncheck to narrow).
function compareModels(d){
  const pinned = ((d.settings && d.settings.pinned) || []);
  if (compareState.picked === null){
    compareState.picked = new Set(pinned.map(p => `${p.provider}:${p.model}`));
  }
  return pinned;
}

function setCompareSort(key){
  compareState.sortBy = key;
  editing = false;   // release the textarea lock so the re-sort redraw shows
  render();
}
function toggleCompareModel(spec){
  const s = compareState.picked;
  s.has(spec) ? s.delete(spec) : s.add(spec);
  editing = false;   // release the textarea edit-lock so this redraw isn't
  render();          // skipped by the guard (else the count/chips go stale)
}
// Grade-with-K3 toggle: when on, each column's reply is judged 0-10 by kimi-k3
// (an extra API call per column, so it's opt-in).
function toggleJudge(){
  compareState.judge = !compareState.judge;
  editing = false;
  render();
}
// Coding-mode toggle: register the delegate_task tool for the race, so the loop
// can hand real coding work to a pi sub-agent (running on each card's own model)
// — the FULL harness runs (gate, memory, tools), delegate_task is just one tool.
function toggleCoding(){
  compareState.coding = !compareState.coding;
  editing = false;
  render();
}
// Write to the real Apple Calendar ('Waku' calendar), opt-in. OFF by default so
// a race doesn't spam duplicates — when ON, EVERY racing model writes its own
// event (one per model). Use with 1-2 models to demo the real integration.
function toggleApple(){
  compareState.apple = !compareState.apple;
  editing = false;
  render();
}
// Who grades quality. Deliberately NOT a racing model by default — a contestant
// can't fairly judge its own round. gpt-5.6-sol is a strong text judge that
// makes a poor tool-calling contestant, so it's the natural neutral referee.
const JUDGES = [
  {spec:"openai:gpt-5.6-sol",            label:"GPT-5.6 Sol"},
  {spec:"anthropic:claude-opus-4-8",     label:"Claude Opus 4.8"},
  {spec:"gemini:gemini-3.1-pro-preview", label:"Gemini 3.1 Pro"},
  {spec:"kimi:kimi-k3",                  label:"Kimi K3 (contestant)"},
];
function judgeOptions(pinned){
  const options = new Map(JUDGES.map(judge => [judge.spec, judge.label]));
  for (const {provider, model} of pinned){
    const spec = `${provider}:${model}`;
    if (!options.has(spec)) options.set(spec, `${model} (${provider})`);
  }
  return options;
}

function setJudgeModel(spec){
  compareState.judgeModel = spec;
  saveCompare();
  editing = false;
  render();
}

// Race over SSE so each column fills the MOMENT its model finishes — a slow or
// broken contestant (e.g. a keyless provider) never blocks the others. Results
// are keyed by spec into compareState.results; the grid redraws per event.
async function runCompare(){
  const specs = [...compareState.picked];
  if (!compareState.message.trim() || !specs.length || compareState.running) return;
  editing = false;   // release the typing lock so the racing/results redraws show
  compareState.running = true;
  compareState.order = specs;      // columns to show, in picked order
  compareState.results = {};       // spec -> result, filled as they land
  compareState.raceError = null;
  compareState.grading = null;      // set during the post-race referee pass
  compareStripX = 0;
  render();
  const R = compareState.results;
  try {
    const res = await fetch("/api/compare/stream", {method:"POST",
      headers:{"Content-Type":"application/json"},
      body: JSON.stringify({message: compareState.message, models: specs, judge: !!compareState.judge,
        judge_model: compareState.judgeModel || "openai:gpt-5.6-sol", coding: !!compareState.coding,
        apple: !!compareState.apple})});
    const reader = res.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for(;;){
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream:true});
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0){
        const line = buf.slice(0, i); buf = buf.slice(i+2);
        if (!line.startsWith("data:")) continue;
        let ev; try { ev = JSON.parse(line.slice(5).trim()); } catch(e){ continue; }
        const s = ev.spec;
        // The harness plays out live: start -> gate -> tools, then the final
        // result with receipts. (We don't token-stream the reply — see
        // compare_stream in dashboard.py for why.)
        if (ev.kind === "start"){ R[s] = {spec:s, provider:ev.provider, model:ev.model, streaming:true, tools:[], gate:null}; render(); }
        else if (ev.kind === "gate" && R[s]){ R[s].gate = {decision:ev.decision, reason:ev.reason}; render(); }
        else if (ev.kind === "tool" && R[s]){ (R[s].tools = R[s].tools||[]).push({tool:ev.tool}); render(); }
        // The sub-agent (pi) streams its own events through delegate_task —
        // accumulate them per card so the contractor's work is watchable live
        // instead of a black box that returns a summary.
        else if (ev.kind === "subagent" && R[s]){
          const sub = R[s].sub = R[s].sub || {text:"", tools:[], tokens_in:0, tokens_out:0};
          if (ev.type === "text" && ev.delta) sub.text = (sub.text + ev.delta).slice(-4000);
          else if (ev.type === "tool") sub.tools.push(ev.tool);
          else if (ev.type === "turn_end"){ sub.tokens_in = ev.tokens_in||0; sub.tokens_out = ev.tokens_out||0; }
          render();
        }
        else if (ev.kind === "result" && s){ const sub = R[s] && R[s].sub; R[s] = ev; if (sub) R[s].sub = sub; saveCompare(); render(); }
        else if (ev.kind === "grading"){ compareState.grading = ev; render(); }   // post-race referee pass begins
        else if (ev.kind === "grade" && R[s]){ R[s].quality = ev.quality; if (compareState.grading) compareState.grading.done = (compareState.grading.done||0)+1; saveCompare(); render(); }
        else if (ev.kind === "done"){ compareState.grading = null; if (ev.error) compareState.raceError = ev.error; }
      }
    }
  } catch(e){ compareState.raceError = String(e); }
  compareState.running = false; saveCompare();
  // The server just logged this race; loadCompareHistory re-renders with the
  // fresh (race-inclusive) totals. No intermediate render(), so the live-folded
  // rows hand off to the server totals without a flicker.
  loadCompareHistory();
}

// One contestant's column. While the model runs (res.streaming) it plays out
// live like the chat dock — gate badge, tool chips light up, reply types in with
// a caret. When it finishes (res.result) it flips to the full receipts card.
// Reuses the shared formatters (renderMarkdown/secs/money).
// Plain-English reason for the common, expected failure modes — so the arena
// reads honestly on camera (the raw error stays below, muted).
function compareErrorReason(err){
  const e = (err || "").toLowerCase();
  if (e.includes("reasoning_effort") || e.includes("/v1/responses")) return "can't call tools — reasoning model, needs the /v1/responses API";
  if (e.includes("not a chat model") || e.includes("v1/completions")) return "not a chat model — needs the completions/responses API, not chat";
  if (e.includes("thought_signature")) return "can't call tools — missing thought_signature echo";
  if (e.includes("credit") || e.includes("permission-denied") || e.includes("license")) return "no credits/licenses on this provider";
  if (e.includes("max_tokens")) return "token-parameter mismatch";
  if (e.includes("not found") || e.includes("no longer available")) return "model id not available";
  return null;
}
// "knows to 2026-01" next to the model name — each brain's knowledge cutoff,
// so a confidently-wrong answer about recent events reads as stale knowledge,
// not low capability (a model can't know about releases after its cutoff).
// Server-supplied (MODEL_CUTOFF in dashboard.py); absent = vendor unpublished.
function cutoffTag(cutoff){
  return cutoff ? ` <span class="meta" style="font-size:var(--text-xs);white-space:nowrap"
    title="knowledge cutoff — this model's world knowledge ends here; it cannot know releases after this date">knows to ${esc(cutoff)}</span>` : "";
}
// The sub-agent's receipt: pi working inside this card. Live = a small
// terminal window (last lines, cleaned of markdown fences). Finished = one
// quiet summary row that expands on click — the reply below already shows the
// final code, so the pane must not repeat it. Full stream: pi-transcript-events.jsonl.
function subPane(sub, live, spec){
  const seq = [];   // collapse repeats: write, bash, bash -> write · bash ×2
  for (const t of sub.tools||[]){
    const last = seq[seq.length-1];
    if (last && last.t === t) last.n++; else seq.push({t, n:1});
  }
  const toolStr = seq.map(x => x.n>1 ? `${x.t} ×${x.n}` : x.t).join(" · ");
  const tok = sub.tokens_in ? `${(sub.tokens_in/1000).toFixed(1)}k tok` : "";
  const clean = (sub.text||"").replace(/```[a-zA-Z]*\n?/g, "").trim();
  const tail = clean.split("\n").filter(Boolean).slice(-4).map(esc).join("\n");
  const head = `<span class="mm-prov">pi</span><span class="subterm-t">${esc(toolStr)||"…"}</span>` +
    (tok ? `<span class="meta" title="the sub-agent's tokens — billed to this card's cost">${tok}</span>` : "");
  if (live) return `<div class="subterm live"><div class="subterm-h">${head}<span class="live-dot"></span></div><pre>${tail||"spawning…"}</pre></div>`;
  // remember open/closed across re-renders — render() rebuilds the DOM every
  // refresh tick, which would otherwise snap an expanded pane shut mid-read
  return `<details class="subterm"${sub.open?" open":""} ontoggle="const r=compareState.results['${esc(spec)}']; if(r&&r.sub) r.sub.open=this.open">
    <summary class="subterm-h">${head}</summary><pre>${tail}</pre></details>`;
}
// Long replies are the cards' vertical hog (a coding answer pastes whole
// programs). Clamp past a threshold with a fade + toggle; open state lives on
// the card's state so the refresh tick doesn't snap it shut.
function replyBlock(res){
  const r = res.reply||"";
  // height comes from LINES, not characters — 20 short code lines are taller
  // than a 400-char paragraph
  const long = r.length > 400 || (r.match(/\n/g)||[]).length > 8;
  if (!long) return `<div class="r cmp-reply">${renderMarkdown(res.reply||"")}</div>`;
  return `<div class="r cmp-reply ${res.replyOpen?"":"clamped"}">${renderMarkdown(res.reply||"")}</div>
    ${uiButton(res.replyOpen?"show less":"show full reply", {level: "tertiary", size: "sm", cls: "cmp-more",
      onclick: `const r=compareState.results['${esc(res.spec)}']; if(r){r.replyOpen=!r.replyOpen; render();}`})}`;
}
function compareCol(res){
  if (res.error){
    const why = compareErrorReason(res.error);
    return uiCard(`<div class="cmp-h"><span class="mm-prov">${esc(res.provider)}</span> <code>${esc(res.model)}</code>${cutoffTag(res.cutoff)}
      ${uiBadge("error", "bad")}</div>
      ${why?`<div class="meta" style="color:var(--bad)"><b>${esc(why)}</b></div>`:""}
      <div class="meta" style="opacity:.7">${esc(res.error)}</div>`, {cls: "cmp-col err" + cmpSel(res.spec), size: "sm"});
  }
  // One chip per tool, with how many times it ran: a model that searched
  // nineteen times used to draw nineteen identical chips.
  const toolRuns = new Map();
  for (const t of (res.tools||[])) toolRuns.set(t.tool, (toolRuns.get(t.tool) || 0) + 1);
  const tools = [...toolRuns].map(([name, n]) => name === "delegate_task"
    ? `<span class="stage done subagent" title="the loop spawned a pi sub-agent on ${esc(res.model)} to write &amp; run the code">delegate_task → pi · ${esc(res.model)}${n > 1 ? " ×" + n : ""}</span>`
    : uiBadge("tool · " + esc(name) + (n > 1 ? " ×" + n : ""), "ok", `tool · ${name}${n > 1 ? ", ran " + n + " times" : ""}`)).join("");
  const decision = res.gate ? res.gate.decision : "…";
  const gateBadgeHtml = uiBadge("gate · " + esc(decision), decision === "retrieve" ? "live" : "neutral");
  if (res.streaming){
    return uiCard(`
      <div class="cmp-h"><span class="mm-prov">${esc(res.provider)}</span> <code>${esc(res.model)}</code>${cutoffTag(res.cutoff)}
        <span class="live-dot"></span></div>
      <div class="cmp-stats">${gateBadgeHtml}</div>
      ${tools?`<div class="stages" style="flex-wrap:wrap">${tools}</div>`:""}
      ${res.sub?subPane(res.sub, true):""}
      <div class="meta">${(res.tools||[]).length?"running tools…":"thinking…"} <span class="caret"></span></div>`,
      {cls: "cmp-col" + cmpSel(res.spec), size: "sm"});
  }
  const c = res.completion;
  const completionBadge = c ? (c.passed
    ? uiBadge("solved", "ok", c.why || "")
    : uiBadge("failed · " + esc(c.why || ""), "bad", c.why || "")) : "";
  const q = res.quality;
  const qualityBadge = q && q.score!=null
    ? uiBadge(`${q.score} / 10`, "value", `graded ${q.score}/10 by ${q.judge||"referee"} — ${q.reason||""}`) : "";
  // per-card grade button — grade just this card if the referee skipped it (429)
  const gradeBtn = uiButton(res._grading?"grading…":(q&&q.score!=null?"re-grade":"grade"), {level: "tertiary", size: "sm",
    cls: "cmp-grade1", title: "grade this card with the referee", onclick: `gradeCard('${esc(res.spec)}')`});
  return uiCard(`
    <div class="cmp-h"><span class="mm-prov">${esc(res.provider)}</span> <code>${esc(res.model)}</code>${cutoffTag(res.cutoff)}${completionBadge}${qualityBadge}${gradeBtn}</div>
    <div class="cmp-stats">
      ${gateBadgeHtml}
      ${uiBadge(secs(res.latency_ms), "value")}
      ${uiBadge(`${res.iterations??"?"} iter`, "value")}
      ${uiBadge(money(res.cost_usd||0), "value")}
      ${uiBadge(`${(res.tokens_in||0)+(res.tokens_out||0)} tok`, "value")}
    </div>
    ${tools?`<div class="stages" style="flex-wrap:wrap">${tools}</div>`:""}
    ${res.sub?subPane(res.sub, false, res.spec):""}
    ${replyBlock(res)}`, {cls: "cmp-col" + (c ? (c.passed ? " solved" : " failed") : "") + cmpSel(res.spec), size: "sm"});
}

// The Arena runs two races, and they are the same machine with a different
// dial: Models holds the harness constant and varies the brain; Memory holds
// the harness AND the brain constant and varies where facts live. Sub-tabs
// rather than two sidebar rows, so "Models" doesn't appear twice in the nav
// (once as a race, once as configuration) — the same reason Memory keeps
// semantic / episodic / skills behind tabs instead of four sidebar entries.
VIEWS.compare = function(d, sub){
  // No sub-tab bar any more: the sidebar names both races directly, and a row
  // of tabs repeating what the highlighted nav entry already says is furniture.
  sub = sub === "memory" ? "memory" : "models";
  return sub === "memory" ? memoryArenaView() : modelArenaView(d);
};

function modelArenaView(d){
  const pinned = compareModels(d);
  const referees = judgeOptions(pinned);
  if (!referees.has(compareState.judgeModel)) compareState.judgeModel = JUDGES[0].spec;
  const chips = pinned.length ? pinned.map(p => {
    const spec = `${p.provider}:${p.model}`, on = compareState.picked.has(spec);
    return `<label class="cmp-pick ${on?"on":""}"><input type="checkbox" ${on?"checked":""}
      onchange="toggleCompareModel('${esc(spec)}')"> <span class="mm-prov">${esc(p.provider)}</span> ${esc(p.model)}</label>`;
  }).join("") : `<div class="meta">No models pinned yet — star some in ${uiLink("Models", "#models")}.</div>`;
  const n = compareState.picked ? compareState.picked.size : 0;

  // One column per raced model, in order. Each shows "racing…" until its result
  // arrives over the stream, then flips to the receipts card.
  let grid = "";
  const order = compareState.order || [];
  if (order.length){
    const results = compareState.results || {};
    // "done" = finished successfully (not streaming, not errored) — only these
    // have latency/cost for the fastest/cheapest summary.
    const done = order.map(s => results[s]).filter(Boolean).filter(r => !r.error && !r.streaming);
    // Sort key: the finished cards rank ascending by the chosen metric (least is
    // best — fastest / cheapest / fewest tokens), winner to the top-left.
    const metric = { latency: r => r.latency_ms || 0,
                     cost:    r => r.cost_usd || 0,
                     tokens:  r => (r.tokens_in || 0) + (r.tokens_out || 0) };
    const key = metric[compareState.sortBy] || metric.latency;
    const sorters = [["latency", "seconds"], ["tokens", "tokens"], ["cost", "money"]];
    // Right of the sort tabs, above the cards: "re-grade run" re-runs the referee
    // on every model in THIS run (the cards below); "clear cards" just dismisses
    // the columns. Both act on the current run.
    const regradeBtn = (done.length && !compareState.running)
      ? uiButton(compareState.regrading?"re-grading…":"re-grade run", {level: "tertiary", size: "sm", onclick: "regradeCompare()",
          title: "Re-run the referee on every model in this run (fills a skipped/429'd grade, or re-scores)",
          attrs: `style="margin-left:auto"`}) : "";
    const clearBtn = (order.length && !compareState.running)
      ? uiButton("clear cards", {level: "tertiary", size: "sm", onclick: "clearCards()",
          attrs: regradeBtn ? "" : `style="margin-left:auto"`}) : "";
    // Prominent, tab-like sort buttons — the selected one is highlighted.
    const sortBar = (done.length || clearBtn) ? `<div class="cmp-sortbar">${done.length
      ? `sort by ${sorters.map(([k, label]) => uiButton(label, {level: "secondary", size: "sm",
          cls: compareState.sortBy === k ? "cmp-sortbtn on" : "cmp-sortbtn", onclick: `setCompareSort('${k}')`})).join("")}`
      : ""}${regradeBtn}${clearBtn}</div>` : "";
    // Only a progress line while the race is still running; once every column is
    // in, the sort tabs + cards + scoreboard say it all (no redundant summary).
    const g = compareState.grading;
    const summary = done.length < order.length
      ? `Racing ${order.length} models — ${done.length}/${order.length} done`
      : (g ? `Referee ${esc(g.judge||"")} grading — ${g.done||0}/${g.n} scored` : "");
    // Rank finished models first (by the chosen metric), then still-running,
    // then errors — so as the race resolves, the best rises to the top-left.
    const rank = s => {
      const r = results[s];
      if (!r) return [2, 0];                       // not started
      if (r.error) return [3, 0];                  // failed -> end
      if (r.streaming) return [1, 0];              // running -> middle
      return [0, key(r)];                          // done -> front, best-of-metric first
    };
    const shown = [...order].sort((a, b) => { const ra = rank(a), rb = rank(b); return ra[0] - rb[0] || ra[1] - rb[1]; });
    const cols = shown.map(s => {
      const r = results[s];
      if (r) return compareCol(r);
      return uiCard(`<div class="cmp-h"><span class="mm-prov">${esc(s.split(":")[0])}</span> <code>${esc(s.split(":").slice(1).join(":"))}</code></div>
        <div class="meta">racing… <span class="caret"></span></div>`, {cls: "cmp-col" + cmpSel(s), size: "sm"});
    }).join("");
    // One chip per model, in the cards' order: click to bring that card into
    // view. The dot says where the model is in the race; the words are in the
    // chip's label for a screen reader and on hover.
    compareShown = shown;
    const chipRow = shown.map(s => {
      const r = results[s];
      const state = !r ? ["wait", "waiting"] : r.error ? ["bad", "error"] : r.streaming ? ["run", "running"] : ["ok", "done"];
      const prov = r && r.provider ? r.provider : s.split(":")[0];
      const model = r && r.model ? r.model : s.split(":").slice(1).join(":");
      const on = s === compareSelected;
      return uiButton(`<span class="mm-prov">${esc(prov)}</span> ${esc(model)}<span class="cmp-chip-mark ${state[0]}"></span>`,
        {level: "secondary", size: "sm", cls: "cmp-chip" + (on ? " on" : ""), onclick: `selectCompareModel('${esc(s)}')`,
         title: `${prov} ${model} — ${state[1]}`,
         attrs: `aria-pressed="${on ? "true" : "false"}" aria-label="${esc(`${prov} ${model}, ${state[1]}`)}"`});
    }).join("");
    queueMicrotask(restoreCompareStrip);
    grid = `${summary ? `<div class="meta" style="margin:calc(var(--spacing) * 0.5) 0 calc(var(--spacing) * 1.5)">${summary}</div>` : ""}${sortBar}<div class="cmp-chips" role="group" aria-label="Models in this race">${chipRow}</div><div class="cmp-grid cmp-strip" onscroll="compareStripX=this.scrollLeft">${cols}</div>`
      + (compareState.raceError ? `<div class="meta" style="color:var(--bad)">${esc(compareState.raceError)}</div>` : "");
  }

  // Load the history once when the tab first opens (setting [] first stops the
  // 5s refresh from re-triggering); loadCompareHistory re-renders when it lands.
  // deferBg carries this render's provenance to the load: background only if
  // this very render was itself a timer's, not a person opening the tab.
  if (compareState.history === undefined){ compareState.history = []; deferBg(loadCompareHistory); }

  return uiCard(`
    <div class="cmp-controls">
      <span class="meta cmp-blurb">One message, every brain at once — same harness, isolated homes, real receipts (gate · latency · cost · tools). Compare, don't guess.</span>
      <label class="cmp-judge ${compareState.apple?"on":""}" style="margin-left:auto" title="Write create_event results to your REAL Apple Calendar (the 'Waku' calendar). Off by default so a race doesn't spam duplicates — when on, EACH model writes its own event (use 1-2 models).">
        <input type="checkbox" ${compareState.apple?"checked":""} onchange="toggleApple()"> write to calendar</label>
      <label class="cmp-judge ${compareState.coding?"on":""}" title="Coding task: enables the delegate_task tool so the loop can hand real coding work to a pi sub-agent on this card's own model — the full harness runs (gate, tools), delegate_task is one of them">
        <input type="checkbox" ${compareState.coding?"checked":""} onchange="toggleCoding()"> coding (pi)</label>
      <label class="cmp-judge ${compareState.judge?"on":""}" title="Grade each reply 0-10 for how well it serves the request (correctness, honesty, concision). One extra API call per column. Choose a referee outside the race to avoid self-grading.">
        <input type="checkbox" ${compareState.judge?"checked":""} onchange="toggleJudge()"> grade &mdash; referee
        <select onchange="setJudgeModel(this.value)" onclick="event.stopPropagation()" ${compareState.judge?"":"disabled"}>
          ${Array.from(referees, ([spec, label]) => `<option value="${esc(spec)}" ${compareState.judgeModel===spec?"selected":""}>${esc(label)}</option>`).join("")}
        </select></label>
      ${d.hosted ? "" : uiButton("Batch evaluation", {level: "secondary", onclick: "openBatchEvaluation()"})}
      ${uiButton(compareState.running?"Racing…":`Race ${n} model${n===1?"":"s"}`, {level: "primary", cls: "cmp-race",
        onclick: "runCompare()", attrs: (!n||compareState.running) ? "disabled" : ""})}
    </div>
    <textarea id="cmp-msg" class="cmp-input" rows="2" onfocus="markEditing()"
      oninput="compareState.message=this.value">${esc(compareState.message)}</textarea>
    <div class="cmp-picks">${chips}</div>`) + grid + compareHistoryHtml();
}

// --- Memory arena -----------------------------------------------------------
// Same four tests, two tracks. Until a runner exists this tab shows the
// FIXTURE: what every contestant is told and what it is then asked. That is
// deliberately not a placeholder — a benchmark whose questions you cannot read
// is a benchmark you have to take on faith, and the whole point of this one is
// that the numbers are checkable.
let memoryArenaFixture;   // undefined = not fetched, null = unavailable here
let maFile = null, maTrack = null;   // chosen probe set; null = whatever loaded
let maModel = null;                  // "provider:model"; null = cheapest offered
function pickArenaModel(spec){ maModel = spec; render(); }
function maModels(){ return (memoryArenaFixture && memoryArenaFixture.models) || []; }
// Cheapest FIRST from the server, so "no choice made" costs the least. The
// arena holds the model constant and varies only the store, so the expensive
// default was buying nothing: a measured dinner race cost ~$4.36 on fable-5
// ($10/$50 per M) against ~$0.55 on grok-4.3 ($1.25/$2.50), same finding.
function maModelSpec(){ const m = maModels(); return maModel || (m[0] && m[0].spec) || ""; }

async function pickProbeFile(id){
  maFile = id;
  maTrack = (id.split("::")[1]) || null;   // the id carries its own track
  maPicked = null;
  memoryArenaFixture = undefined;   // refetch so the questions match the choice
  maRun = {running:false, rows:[], board:null, log:"", error:null};
  editing = false; render();
}
function pickTrack(name){ maTrack = name; editing = false; render(); }

async function loadMemoryArena(background = false){
  try {
    const r = await fetch("/api/memory-arena" + (maFile ? `?probes=${encodeURIComponent(maFile)}` : ""),
      background ? {headers: BG} : undefined);
    const j = await r.json();
    memoryArenaFixture = j && j.available ? j : null;
  } catch { memoryArenaFixture = null; }
  render();
}

const OUTCOME_HELP = [
  ["pass", "the expected answer is there"],
  ["stale", "the expected answer is missing and a SUPERSEDED one is asserted"],
  ["invented", "a refusal was correct and it answered anyway — the fact was never given"],
  ["miss", "the expected answer is missing and nothing wrong was asserted"],
];

function probeRow(p){
  const expect = p.expect_refusal
    ? `<span class="ma-expect">must decline</span>`
    : `<span class="ma-expect">${esc((p.expect_any||[]).join(" / "))}</span>`
      + ((p.expect_all||[]).length ? ` <span class="meta">+ ${esc(p.expect_all.join(", "))}</span>` : "");
  const forbid = (p.stale_any||[]).length
    ? `<span class="ma-forbid">${esc(p.stale_any.join(" / "))}</span>` : '<span class="meta">—</span>';
  return `<tr>
    <td><code>${esc(p.test)}</code></td>
    <td>${esc(p.question)}</td>
    <td>${expect}</td>
    <td>${forbid}</td>
    <td class="meta">${esc(p.note||"")}</td></tr>`;
}

// --- running it -------------------------------------------------------------
let maRun = {running:false, rows:[], board:null, log:"", error:null};

async function seedMemoryArena(){ return runMemoryArena(true); }

async function runMemoryArena(seedOnly){
  if (maRun.running) return;
  const fx = memoryArenaFixture;
  const track = (maTrack && fx.tracks[maTrack]) ? maTrack : Object.keys(fx.tracks)[0];
  // Record the grid UP FRONT. Seeding is five real turns per contestant, so the
  // first result is ~40s away — and a table built only from rows that have
  // landed renders an empty header for that whole first minute, which reads as
  // broken rather than busy. Columns and rows are both known before we start;
  // only the cells are pending.
  maRun = {running:true, rows:[], board:null, log:"telling…", error:null,
           backends: maPicks(), probes: fx.tracks[track].probes.map(p=>p.id),
           seedTotal: (fx.tracks[track].seed || []).length,
           seeded: {}, seedOnly: !!seedOnly};
  editing = false; render();
  try {
    const res = await fetch("/api/memory-arena/stream", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({backends: maPicks(), track, probes: maFile || "",
                            model: maModelSpec(), seed_only: !!seedOnly})});
    const reader = res.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for(;;){
      const {done, value} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream:true});
      const chunks = buf.split("\n\n"); buf = chunks.pop();
      for (const c of chunks){
        if (!c.startsWith("data: ")) continue;
        const ev = JSON.parse(c.slice(6));
        if (ev.kind === "start"){ maRun.log = `${ev.contestant}: telling…`;
                                  maRun.seeded[ev.contestant] = 0; }
        // Told in an earlier race — nothing to re-tell, so jump straight to
        // asking rather than animating a telling phase that is not happening.
        if (ev.kind === "cached"){ maRun.seeded[ev.contestant] = maRun.seedTotal;
                                   maRun.log = `${ev.contestant}: already told ${ev.facts}`; }
        if (ev.kind === "seed-done"){ maRun.log = `${ev.contestant}: ${
                                        ev.reused ? "already told" : "told"} ${ev.facts}`; }
        if (ev.kind === "seeded"){ maRun.log = `${ev.contestant}: ${ev.line}`;
                                   maRun.seeded[ev.contestant] = (maRun.seeded[ev.contestant]||0) + 1; }
        if (ev.kind === "probe"){ maRun.rows.push(ev); maRun.log = `${ev.contestant}: ${ev.probe}`; }
        if (ev.kind === "failed") maRun.error = `${ev.contestant} — ${ev.error}`;
        if (ev.kind === "done"){ maRun.board = ev.scoreboard || null;
                                 maRun.leaked = ev.leaked || [];
                                 if (ev.error) maRun.error = ev.error; }
        editing = false; render();
      }
    }
  } catch(e){ maRun.error = String(e); }
  maRun.running = false; maRun.log = ""; editing = false; render();
}

// Which stores to race — asked of the SERVER, not decided here.
// This used to be a hardcoded ["mem0", "supabase"] filtered against the
// connections list, written before Zep and LangMem existed. Both were
// configured, both were silently dropped from every race, and the button
// cheerfully said "Race 2 stores" as though that were the whole field. A list
// of backends maintained in two languages drifts the moment one is added;
// waku/ops/memory_arena.py::_available_backends is now the only one.
function maBackends(){
  return (memoryArenaFixture && memoryArenaFixture.backends) || ["sqlite"];
}

// Which of them actually race. Zep starts UNCHECKED: it waits for graph
// ingestion on every write, which took 16 minutes for ten operations against a
// live account. Racing it by default turned a four-minute experiment into a
// forty-minute one and made the whole tab feel broken. It is one click away,
// deliberately, rather than one click away from being avoided.
const MA_NOTE = {control: "Told nothing, asked everything. It should fail every probe — one it passes is a probe the model can answer without memory."};
const MA_SLOW = {zep: "waits for graph ingestion — minutes per fact"};
let maPicked = null;

function maPickedSet(){
  if (maPicked === null) maPicked = new Set(maBackends().filter(k => !MA_SLOW[k]));
  return maPicked;
}
function maTogglePick(key){
  const s = maPickedSet();
  s.has(key) ? s.delete(key) : s.add(key);
  editing = false; render();
}
function maPicks(){
  return maBackends().filter(k => maPickedSet().has(k));
}


function maProbe(id){
  const tracks = (memoryArenaFixture && memoryArenaFixture.tracks) || {};
  for (const t of Object.values(tracks)){
    const hit = (t.probes || []).find(p => p.id === id);
    if (hit) return hit;
  }
  return null;
}

// The badge variant each outcome takes — the same four words as OUTCOME_HELP.
const OUTCOME_VARIANT = {pass: "ok", stale: "warn", invented: "bad", miss: "miss"};
// A grade says what it means on hover, then why this answer got it: the
// page has no legend, so the chip itself is where the reader asks.
const OUTCOME_MEANING = Object.fromEntries(OUTCOME_HELP);
const OUTCOME_CELL = (r) => uiBadge(esc(r.outcome), OUTCOME_VARIANT[r.outcome] || "neutral",
  [OUTCOME_MEANING[r.outcome], r.why].filter(Boolean).join(" — "));

function maResultsHtml(){
  if (!maRun.rows.length && !maRun.running && !maRun.error) return "";
  // The grid comes from what was ASKED, not from what has answered — so every
  // column and row is on screen from the first second, and each cell says
  // whether it is seeding, queued, or done. An empty table under a "running"
  // heading is indistinguishable from a broken one.
  // From the track being RACED, recorded when the race started. It used to read
  // Object.values(tracks)[0] — always the first track in the file, whichever one
  // you picked. Racing the 6-fact business track against the 8-fact dinner
  // track's total stuck the cell at "told 6 of 8" and it never reached "asking".
  const seedTotal = maRun.seedTotal || 0;
  const names = maRun.backends || [...new Set(maRun.rows.map(r => r.contestant))];
  const probes = maRun.probes || [...new Set(maRun.rows.map(r => r.probe))];
  // `first` because telling is per CONTESTANT, not per question. Repeating
  // "told 2 of 8" down every probe row made it look like all four questions
  // were already being asked in parallel — they are not; the contestant has
  // not been asked anything yet.
  const cell = (p, n, first) => {
    const r = maRun.rows.find(x => x.probe === p && x.contestant === n);
    if (r) return `${OUTCOME_CELL(r)}
      <div class="ma-facts-meta">${(r.ms/1000).toFixed(1)}s &middot; ${r.tokens} tok${
        r.calls ? " in " + r.calls + (r.calls === 1 ? " call" : " calls") : ""} &middot; ${
        r.retrieved === true ? "searched memory" : r.retrieved === false ? "no lookup" : "gate unknown"}</div>
      <div class="ma-ans">${esc((r.answer||"").slice(0,140))}</div>`;
    if (!maRun.running) return `<span class="meta">—</span>`;
    const seeded = (maRun.seeded || {})[n];
    if (seeded === undefined) return `<span class="meta">queued</span>`;
    // "seeding 4/8" reads like a progress bar for something the viewer has not
    // been shown. "told 4 of 8" names the actual event: this store has now been
    // told four of the eight facts it is about to be questioned on.
    if (seeded < seedTotal) return first
      ? `<span class="meta">being told ${seeded} of ${seedTotal}<span class="caret"></span></span>`
      : "";
    return first ? `<span class="meta">asking<span class="caret"></span></span>`
                 : `<span class="meta">waiting</span>`;
  };
  const board = maRun.board ? uiTable(
    ["store", ...["pass", "stale", "invented", "miss"].map(o => `<span title="${esc(OUTCOME_MEANING[o])}">${o}</span>`), "tokens"],
    maRun.board.map(b => [`<code>${esc(b.contestant)}</code>`, b.pass, b.stale, b.invented, b.miss,
                          `<span class="meta">${b.tokens}</span>`])) : "";
  const grid = uiTable(["probe", ...names.map(n => esc(n))], probes.map((p, i) => {
    const any = maRun.rows.find(x => x.probe === p);
    const fx = maProbe(p);
    const leaked = (maRun.leaked || []).includes(p);
    const probeCell = `${uiBadge(esc((any && any.test) || (fx && fx.test) || ""), "neutral")}${
        leaked ? " " + uiBadge("leaked", "bad", "The no-memory control answered this correctly, so this question did not require the store in this run.") : ""}
      <div class="ma-q">${esc((any && any.question) || (fx && fx.question) || p)}</div>
      <div class="ma-facts-meta">${fx ? (fx.expect_refusal
          ? "must decline" : "wants: " + esc((fx.expect_any||[]).join(" / "))) : ""}${
        fx && (fx.stale_any||[]).length ? " &middot; not: " + esc(fx.stale_any.join(" / ")) : ""}</div>`;
    return [probeCell, ...names.map(n => cell(p, n, i === 0))];
  }));
  return `<h2 style="margin-top:var(--space-6)">Results${maRun.running?' <span class="meta" style="font-weight:400">— running…</span>':""}</h2>
    ${maRun.error?uiCard(`<div style="color:var(--bad)">${esc(maRun.error)}</div>`):""}
    ${board}
    ${grid}`;
}

async function maSeeAll(store){
  // Expand THIS store in place. Never navigate — the Memory page is sqlite's
  // and sending mem0's "see all" there showed the wrong store's facts.
  const cards = Array.isArray(maStores) ? maStores : null;   // "loading" is a string
  const i = cards ? cards.findIndex(c => c.store === store) : -1;
  if (i < 0) return;
  cards[i] = Object.assign({}, cards[i], {loading: true}); render();
  try {
    const r = await fetch(`/api/memory-arena/stores?store=${encodeURIComponent(store)}&${maStoreQuery()}`);
    const full = (await r.json())[0];
    if (full) cards[i] = full;
  } catch (e){ cards[i].error = String(e); }
  cards[i].loading = false; render();
}

function memoryArenaView(){
  if (memoryArenaFixture === undefined){
    // deferBg: see the comment on the Compare history load above.
    deferBg(loadMemoryArena);
    return uiCard("loading…", {cls: "empty"});
  }
  if (memoryArenaFixture === null){
    return uiCard(`The probe file lives in <code>evals/memory_arena.json</code>,
      which a packaged install does not ship. Run Waku from a clone to see it.`, {cls: "empty"});
  }
  const track = memoryArenaFixture.tracks[(maTrack && memoryArenaFixture.tracks[maTrack])
    ? maTrack : Object.keys(memoryArenaFixture.tracks)[0]];
  const picks = maPicks();
  const chips = maBackends().map(k => {
    const on = maPickedSet().has(k);
    const tip = MA_SLOW[k] || MA_NOTE[k];
    return `<label class="cmp-pick ${on?"on":""}" ${tip?`title="${esc(tip)}"`:""}>
      <input type="checkbox" ${on?"checked":""} onchange="maTogglePick('${esc(k)}')"> ${esc(k)}${
      MA_SLOW[k] ? ' <span class="meta">slow</span>' : ""}${
      k === "control" ? ' <span class="meta">no memory</span>' : ""}</label>`;
  }).join("");
  // ONE dropdown. A file is a container, not a choice — picking "which file"
  // and then "which track inside it" made you answer one question twice, and
  // the filename told you less than the track label already did.
  const sets = (memoryArenaFixture.sets || []);
  const chosen = maFile || memoryArenaFixture.chosen || (sets[0] && sets[0].id);
  // Three rows, no prose. Every sentence that used to sit here has moved into
  // a title= on the control it was describing: the reader who needs it hovers,
  // and the reader who does not gets the vertical space back for store cards.
  // On this page that space is the scarcest thing there is.
  const picker = `<div class="ma-race ma-pickers" style="margin-bottom:var(--space-2)">
      <label class="fld" style="margin:0">Questions
        <select onchange="pickProbeFile(this.value)"
                title="Drop a JSON file in .waku/probes/ to add your own question sets.">
          ${sets.map(s=>`<option value="${esc(s.id)}" ${s.id===chosen?"selected":""}>${
            esc(s.label)} — ${s.facts} facts, ${s.probes} questions</option>`).join("")}
        </select></label>
      ${maModels().length ? `<label class="fld" style="margin:0">Model
        <select onchange="pickArenaModel(this.value)">
          ${maModels().map(m=>`<option value="${esc(m.spec)}" ${
            m.spec===maModelSpec()?"selected":""}>${esc(m.spec)} — $${m.price_in}/$${m.price_out} per M</option>`).join("")}
        </select></label>` : ""}
    </div>`;
  const busy = (maRun.running || !picks.length) ? "disabled" : "";
  const race = uiCard(`
    ${picker}
    <div class="cmp-picks" style="margin-bottom:var(--space-2)">${chips}</div>
    <div class="ma-race">
      ${uiButton(maRun.running && maRun.seedOnly ? "Telling…"
          : `Tell ${picks.length} store${picks.length===1?"":"s"}`, {level: "secondary", onclick: "seedMemoryArena()",
        title: "Telling never changes, so it is its own button — do it once and ask as many times as you like.",
        attrs: busy})}
      ${uiButton(maRun.running && !maRun.seedOnly ? "Asking…"
          : `Ask ${picks.length} store${picks.length===1?"":"s"}`, {level: "primary", onclick: "runMemoryArena()",
        title: "Asks the same questions of every store and scores the answers. Tells anything not yet told. Each store runs in its own copy; your real memory is never touched.",
        attrs: busy})}
      ${maRun.running ? `<span class="meta">${esc(maRun.log)}</span>` : ""}
    </div>`);
  // ORDER MATTERS, and it used to be wrong: race, results, stores, asks. The
  // questions were dead last, so you could start a race — and film one —
  // without ever having seen what the stores get told or asked. A benchmark
  // whose questions arrive after its verdict is asking you to take the verdict
  // on trust, which is the one thing this page exists not to do.
  //
  // Pick, then see what they'll be told and asked, then the verdict, then the
  // contents. Store cards go last on purpose: they are the slowest to read and
  // the only part that needs a button press.
  return race + maAsksHtml(track) + maResultsHtml() + maStoresHtml();
}

// --- what each store is holding, right now ----------------------------------
// This is the screen the tab should have opened with from the start: not an
// essay about a benchmark, but the contents of every store you have connected.
// Fetched on demand, never on the 5s poll.
let maStores;   // undefined = not fetched, [] = fetched and empty

// Which seeding the cards should describe. Without this the server has no way
// to know which .waku-arena home to open, and falls back to the live agent's
// store — which is exactly the incomparable card this panel used to apologise
// for in a paragraph above itself.
// Same fallback chain the picker uses. maFile is empty until you CHANGE the
// dropdown, so reading it raw sends "" for the default set — and the server,
// given no probe set, can name neither a home nor a partition. Reads would
// quietly fall back to the live store and Clean would refuse. The bug would
// only appear for people who never touched the dropdown, which is most of them.
function maChosenSet(){
  const fx = memoryArenaFixture || {};
  const sets = fx.sets || [];
  return maFile || fx.chosen || (sets[0] && sets[0].id) || "";
}

function maStoreQuery(){
  return `probes=${encodeURIComponent(maChosenSet())}&model=${encodeURIComponent(maModelSpec())}`;
}

let maClean = "";   // what the last clean did, shown where the hint normally sits

// Deliberately NOT behind a confirm dialog: it can only reach this race's own
// scratch. The dangerous version of this button was the one that existed
// before per-race partitions, when "the stores" included the live agent's.
async function cleanMemoryStores(){
  maClean = "cleaning…"; editing = false; render();
  try {
    const r = await fetch("/api/memory-arena/clean", {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({probes: maChosenSet(), model: maModelSpec()})});
    const out = await r.json();
    maClean = out.error ? `clean failed — ${out.error}`
      : `cleaned ${(out.removed||[]).length} — ${(out.removed||[]).join(", ") || "nothing to remove"}`
        + ((out.errors||[]).length ? ` &middot; ${out.errors.length} failed` : "");
    maStores = undefined;              // the cards on screen now describe deleted data
  } catch(e){ maClean = `clean failed — ${e}`; }
  editing = false; render();
}

async function loadMemoryStores(){
  maStores = "loading";
  editing = false; render();
  try { maStores = await (await fetch(`/api/memory-arena/stores?${maStoreQuery()}`)).json(); }
  catch(e){ maStores = [{store:"?", error:String(e)}]; }
  editing = false; render();
}

function maStoresHtml(){
  const btn = uiButton(maStores === "loading" ? "reading…" : "Read stores", {level: "secondary", size: "sm",
    onclick: "loadMemoryStores()", attrs: maStores === "loading" ? "disabled" : ""});
  // The heading carries the button. This used to be a whole card wrapping one
  // control and a paragraph — a card's worth of vertical space to say "press
  // this". On a page where the useful content is five store cards further
  // down, that is the most expensive furniture on screen.
  const head = `<h2 class="ma-head">What each store is holding ${btn}
    ${uiButton("Clean", {level: "secondary", size: "sm", onclick: "cleanMemoryStores()",
      title: "Deletes only what this race wrote: its .waku-arena copies and its waku-arena partition. Your own memory and the waku partition are never named, so they cannot be reached."})}
    <span class="meta">${maClean || "what each made of the SAME facts &middot; live call, on demand"}</span></h2>`;
  if (!Array.isArray(maStores)) return head;
  const cards = maStores.map(s => uiCard(`
      <div class="ma-store-h"><code>${esc(s.store)}</code>
        ${s.error ? uiBadge("error", "bad", s.error)
                  : `<span class="meta">${s.count} fact${s.count===1?"":"s"}</span>`}</div>
      <div class="ma-prov">${s.kind === "arena"
        ? `this race's own copy &middot; <code>.waku-arena/</code>`
        : s.kind === "live"
        ? `your live agent &middot; <code>.waku/state.db</code>`
        : s.kind === "control"
        ? `not a store &middot; the integrity check`
        : `connected account &middot; only what waku wrote`}${
        s.span ? ` &middot; ${esc(s.span)}` : ""}</div>
      ${s.error ? `<div class="ma-ans">${esc(s.error)}</div>`
        : s.note ? `<div class="ma-ans">${esc(s.note)}</div>`
        : (s.facts||[]).length
          ? `<ul class="ma-facts">${s.facts.map(f=>`<li>${f.subject
              ? `<b>${esc(f.subject)}</b> — ` : ""}${esc(f.content)}</li>`).join("")}</ul>${
              s.count > s.facts.length
                ? `<div class="meta" style="margin-top:calc(var(--spacing) * 1.5)">showing ${s.facts.length} of ${s.count}
                     &middot; ${uiButton("see all", {level: "tertiary", size: "sm", onclick: `maSeeAll('${esc(s.store)}')`})}</div>`
                : ""}`
          : `<div class="meta">empty</div>`}`, {cls: "ma-store"})).join("");
  // This used to carry a warning that the counts were NOT a comparison —
  // because sqlite was the live agent, with weeks of real use, sitting beside
  // stores that had only ever seen one benchmark run. The warning was correct
  // and the design was wrong: a panel under a benchmark should not need a
  // paragraph explaining why its first card does not count.
  //
  // sqlite now reads the race's OWN copy, so every card describes the same
  // seeding and the comparison is real. What is left to say is the one thing
  // still worth saying — this is a live read, and it costs a round trip.
  return head + `<div class="ma-stores">${cards}</div>`;
}

// --- what they get asked ----------------------------------------------------
// Trimmed hard. The full note on every probe was three lines of prose each and
// buried the thing anyone actually wants: the question, and what counts as
// right. Hover a row for the reasoning.
function maAsksHtml(track){
  return `<h2 style="margin-top:var(--space-6)">What they get asked
      <span class="meta" style="font-weight:400">— ${track.seed.length} facts in, ${track.probes.length} questions</span></h2>
    ${/* Two tables, back to back with no card between them: what is told,
          then what is asked. They were two cards once, which read as two
          unrelated lists — and the second only means anything BECAUSE of the
          first. The note on each probe is its question's hover title. */""}
    ${uiTable(["told"], track.seed.map(s => [`<span class="meta">${esc(s)}</span>`]))}
    ${uiTable(["then asked", "right answer", "wrong answer"], track.probes.map(p => [
      `<span title="${esc(p.note||"")}">${esc(p.question)}</span>`,
      `<span class="ma-expect">${p.expect_refusal ? "must decline"
          : esc((p.expect_any||[]).join(" / "))}</span>`,
      (p.stale_any||[]).length ? `<span class="ma-forbid">${esc(p.stale_any.join(" / "))}</span>`
          : p.expect_refusal ? `<span class="ma-forbid">any specific answer</span>`
          : '<span class="meta">—</span>']))}
    <div class="meta" style="margin-top:var(--space-2)">${memoryArenaFixture.is_example
      ? `Example probes. Point <code>WAKU_MEMORY_PROBES</code> at your own file.`
      : `From <code>${esc(memoryArenaFixture.source)}</code>`}</div>`;
}


// The cumulative view under the current race: a per-model scoreboard averaged
// across every logged race, then the list of recent races (click to reopen).
// Data comes from GET /api/compare/history (the arena's own JSONL, never the
// agent's real state).
// The scoreboard the board shows = the server's totals (finished races) PLUS,
// while a race is still running, its already-finished columns folded in — so a
// model's numbers land the moment ITS column finishes, instead of waiting for
// the slowest model in the race. No double count: the running race isn't in the
// server totals yet, and once it completes running=false so we stop folding it.
function boardAggregate(){
  const map = {};
  (compareState.aggregate || []).forEach(a => { map[a.spec] = {...a}; });
  if (compareState.running){
    (compareState.order || []).forEach(spec => {
      const r = (compareState.results || {})[spec];
      if (!r || r.streaming) return;   // column not finished yet
      const a = map[spec] || (map[spec] = {spec, provider: r.provider, model: r.model,
        cutoff: r.cutoff, runs: 0, ok: 0, total_latency_ms: 0, total_tokens_in: 0, total_tokens_out: 0,
        total_tokens: 0, total_cost_usd: 0, cases_passed: 0, cases_scored: 0,
        _qsum: 0, quality_n: 0, quality_avg: null});
      a.runs += 1;
      if (!r.error){
        a.ok += 1;
        a.total_latency_ms += r.latency_ms || 0;
        a.total_tokens_in += r.tokens_in || 0;
        a.total_tokens_out += r.tokens_out || 0;
        a.total_tokens = a.total_tokens_in + a.total_tokens_out;
        a.total_cost_usd = Math.round((a.total_cost_usd + (r.cost_usd || 0)) * 10000) / 10000;
      }
      if (r.completion){ a.cases_scored += 1; a.cases_passed += r.completion.passed ? 1 : 0; }
      if (r.quality && r.quality.score!=null){
        // reconstruct the running sum from the server row's avg on first fold
        if (a._qsum===undefined){ a._qsum = (a.quality_avg||0) * (a.quality_n||0); }
        a._qsum += r.quality.score; a.quality_n = (a.quality_n||0) + 1;
        a.quality_avg = Math.round(a._qsum / a.quality_n * 10) / 10;
      }
    });
  }
  return Object.values(map);
}
// A small styled tooltip for the scatter's hover zones (instant + reliable,
// unlike a native SVG <title>). One element, reused; follows the cursor.
function _scTip(){
  let el = document.getElementById("sc-tip");
  if (!el){ el = document.createElement("div"); el.id = "sc-tip"; el.className = "sc-tip"; document.body.appendChild(el); }
  return el;
}
function showScatterTip(e){ const el = _scTip(); el.textContent = e.currentTarget.getAttribute("data-tip") || ""; el.style.display = "block"; moveScatterTip(e); }
function moveScatterTip(e){ const el = _scTip(); el.style.left = (e.clientX + 14) + "px"; el.style.top = (e.clientY + 12) + "px"; }
function hideScatterTip(){ const el = document.getElementById("sc-tip"); if (el) el.style.display = "none"; }
// The reveal: total cost (x) vs how good (y). Y is K3's grade when we have it,
// else the completion pass-rate — so "cheap AND good" sits top-LEFT. This is the
// picture the whole arena is built to draw ("is opus 20x the price 20x better?").
function costQualityScatter(agg){
  const useQ = agg.some(a => a.quality_avg != null);
  const pts = agg.map(a => {
    let y = null;
    if (useQ && a.quality_avg != null) y = a.quality_avg;                       // 0-10
    else if (!useQ && a.cases_scored) y = a.cases_passed / a.cases_scored * 10; // 0-10
    return {a, x: a.total_cost_usd || 0, y};
  }).filter(p => p.y != null && p.x > 0);
  if (pts.length < 2) return "";
  const W = 640, H = 180, L = 46, R = 150, T = 10, B = 28;
  const xmax = Math.max(...pts.map(p => p.x)) * 1.08 || 1;
  const px = x => L + (x / xmax) * (W - L - R);
  const py = y => H - B - (y / 10) * (H - T - B);
  const gr = [0,2,4,6,8,10].map(v => `<line x1="${L}" y1="${py(v)}" x2="${W-R}" y2="${py(v)}" class="sc-grid"/>
    <text x="${L-6}" y="${py(v)+3}" class="sc-tick" text-anchor="end">${v}</text>`).join("");
  // One hue, stepped by grade (Memory's chart rule): the colour only ranks, so
  // the label says the number outright — grade (or completion %) and cost.
  const fill = y => y >= 8 ? "var(--chart-1)" : y >= 6 ? "var(--chart-2)" : y >= 4 ? "var(--chart-3)" : "var(--chart-4)";
  // The selected model is drawn last, so its mark sits on top of its neighbours.
  const isSel = p => p.a.spec === compareSelected;
  const dots = pts.sort((a,b)=> (isSel(a) - isSel(b)) || a.x-b.x).map(p => {
    const score = useQ ? p.y.toFixed(1) : `${Math.round(p.y * 10)}%`;
    const sel = isSel(p);
    return `<circle cx="${px(p.x).toFixed(1)}" cy="${py(p.y).toFixed(1)}" r="${sel ? 7.5 : 5}" class="sc-dot${sel ? " sel" : ""}" style="fill:${fill(p.y)}"
        onclick="selectCompareModel('${esc(p.a.spec)}')"/>
      <text x="${(px(p.x)+(sel ? 12 : 9)).toFixed(1)}" y="${(py(p.y)+3).toFixed(1)}" class="sc-lbl${sel ? " sel" : ""}">${esc(p.a.model)} · ${score} · ${money(p.x)}</text>`;
  }).join("");
  // Hover the y-axis label to read the criteria (native SVG <title> tooltip).
  const yCriteria = useQ
    ? "Referee grade — 0-10, scored by a model that isn't racing, given the tools that actually fired:\n"
      + "9-10  fully addresses the request — correct, concise, honest\n"
      + "5-8   mostly there — minor gaps, padding, or small errors\n"
      + "1-4   partial, vague, or partly wrong\n"
      + "0     ignores it, or claims an action it didn't take"
    : "Completion — fraction of the task's checklist met (right tool, right args, enough calls). Deterministic, no judge.";
  const yLabel = useQ ? "referee grade" : "completion";
  return uiCard(`
    <div class="meta" style="margin-bottom:var(--spacing)">Cost vs ${useQ?"quality (referee grade)":"completion"} — cheap &amp; good is top-left</div>
    <svg viewBox="0 0 ${W} ${H}" class="scatter" preserveAspectRatio="xMidYMid meet">
      <line x1="${L}" y1="${T}" x2="${L}" y2="${H-B}" class="sc-axis"/>
      <line x1="${L}" y1="${H-B}" x2="${W-R}" y2="${H-B}" class="sc-axis"/>
      ${gr}${dots}
      <text x="${(L+(W-R-L)/2).toFixed(0)}" y="${H-6}" class="sc-tick" text-anchor="middle">total cost →</text>
      <text x="14" y="${(T+(H-B-T)/2).toFixed(0)}" class="sc-tick sc-ylabel" text-anchor="middle" transform="rotate(-90 14 ${(T+(H-B-T)/2).toFixed(0)})">${yLabel} →</text>
      <rect class="sc-yhit" x="0" y="${T}" width="26" height="${H-B-T}" data-tip="${esc(yCriteria)}"
        onmouseenter="showScatterTip(event)" onmousemove="moveScatterTip(event)" onmouseleave="hideScatterTip()"/>
    </svg>`, {size: "sm", cls: "cmp-chartcard"});
}
function compareHistoryHtml(){
  const agg = boardAggregate();
  const hist = compareState.history || [];
  const raceCount = hist.length + (compareState.running ? 1 : 0);
  if (!agg.length && !hist.length) return "";
  // Cumulative totals across all races. Click a column header to sort by it —
  // ascending first, click again to flip (arrow shows the active column + dir).
  const bs = compareState.boardSort || (compareState.boardSort = {key: "total_cost_usd", dir: "asc"});
  const arrow = k => bs.key === k ? (bs.dir === "asc" ? " ▲" : " ▼") : "";
  // uiTable wraps each label in its own <th>, so a sortable label is a span
  // carrying the click and the cmp-th look.
  const th = (k, label, title = "") => `<span class="cmp-th ${bs.key===k?"on":""}" onclick="setBoardSort('${k}')"${title ? ` title="${esc(title)}"` : ""}>${label}${arrow(k)}</span>`;
  const meta = v => `<span class="meta">${v}</span>`;
  const rows = [...agg].sort((x, y) => ((x[bs.key] ?? 0) - (y[bs.key] ?? 0)) * (bs.dir === "asc" ? 1 : -1));
  const columns = ["model",
    `<span title="knowledge cutoff — when each model's world knowledge ends; it cannot know releases after this date">cutoff</span>`,
    th("cases_passed", "solved"),
    th("quality_avg", "grade", "referee's mean 0-10 grade on the replies (correctness, honesty, concision) — referee is not a racing model"),
    th("runs", "races"), "ok", th("total_latency_ms", "total time"), th("total_tokens_in", "in tok"),
    th("total_tokens_out", "out tok"), th("total_tokens", "total tok"),
    `<span title="list price per million tokens, input / output">rate $/M</span>`, th("total_cost_usd", "total cost")];
  const scoreboard = agg.length ? `
    <h2 style="margin-top:var(--space-4);display:flex;align-items:center;gap:var(--space-2)">Scoreboard
      <span class="meta" style="font-weight:400">— totals across ${raceCount} race${raceCount===1?"":"s"}</span>
      ${uiButton("clear all", {level: "tertiary", size: "sm", onclick: "clearCompareHistory()", attrs: `style="margin-left:auto"`})}</h2>
    ${costQualityScatter(agg)}
    ${uiTable(columns, rows.map(a => [
      `<span class="mm-prov">${esc(a.provider)}</span> <code>${esc(a.model)}</code>`,
      meta(a.cutoff ? esc(a.cutoff) : "—"),
      a.cases_scored ? uiBadge(`${a.cases_passed}/${a.cases_scored}`,
        a.cases_passed === a.cases_scored ? "ok" : a.cases_passed ? "warn" : "bad") : meta("—"),
      a.quality_avg != null ? uiBadge(a.quality_avg, "value") : meta("—"),
      meta(a.runs), meta(`${a.ok}/${a.runs}`), meta(secs(a.total_latency_ms)),
      meta(a.total_tokens_in), meta(a.total_tokens_out), meta(a.total_tokens),
      meta(a.rate_in != null ? `$${a.rate_in}/$${a.rate_out}` : "—"),
      `<span class="meta" style="color:var(--ok)">${money(a.total_cost_usd)}</span>`]))}` : "";
  const recent = hist.length ? `
    <h2 style="margin-top:var(--space-4)">Recent races <span class="meta" style="font-weight:400">— click to reopen</span></h2>
    ${uiCard(`<div class="cmp-recent">` + hist.map((run, i) => uiRow(
      esc((run.ts||"").slice(0,16).replace("T"," ")),
      `<code style="word-break:break-all">${esc((run.message||"").slice(0,90))}</code>`,
      `${(run.results||[]).length} models ${uiButton("×", {level: "tertiary", size: "sm", danger: true, title: "delete just this run",
        onclick: `event.stopPropagation(); deleteCompareRun('${esc(run.ts||"")}')`,
        attrs: `aria-label="delete just this run" style="margin-left:var(--space-2)"`})}`,
      {onclick: `openCompareRun(${i})`})).join("") + `</div>`)}` : "";
  return scoreboard + recent;
}
