// The LLM page (spec 046; the code keeps the name "model"): how a model works, on your own Mac. Overview
// draws how the harness runs; this page draws how the model inside it runs.
// Two tabs, both from the model file Ollama keeps and the Ollama on this
// machine, through /api/weights/* (waku/ops/weights.py):
//
//   #model/file   the file, as a map: the whole model (way in, every block,
//                 way out), then the clicked part's tables by what they do,
//                 then a 16 x 16 corner of one table as real values or as
//                 the 4-bit codes it is stored as; the full list of tables
//                 and the vocabulary are folded below
//   #model/run    run: one row saying whether the model is in memory, with
//                 a bar of this computer's memory and the model's share of
//                 it, then one prompt, and for every token of the answer five
//                 boxes light in order (text, tokens, blocks, top 5
//                 candidates, chosen), played back slow, live or step by step
//
// Ported from the open-models video's standalone page. The page keeps its own
// state in the mw* globals below, so the 5s refresh does not redraw it (see
// render() in main.js): it is built once, then each tab is shown or hidden.

const MW_GIB = 1073741824;
const MW_TOKENS_PER_PAGE = 40;
let mwModel = null, mwCurrent = null, mwTensor = null, mwAsCodes = false, mwReq = 0;
let mwTab = "run", mwLastTps = null, mwMachine = null, mwModels = null, mwWanted = "";
let mwPs = null, mwPsErr = "", mwPsTimer = null, mwMemTimer = null;

function mwEl(id){ return document.getElementById(id); }
const mwCommas = n => Number(n).toLocaleString("en-US");
const mwShort = n => n >= 1e9 ? (n/1e9).toFixed(2)+"B" : n >= 1e6 ? (n/1e6).toFixed(1)+"M" : n >= 1e3 ? (n/1e3).toFixed(1)+"K" : String(n);
async function mwGet(route, params, background){
  const r = await fetch("/api/weights/read?" + new URLSearchParams({what: route, ...(params || {})}),
                        background ? {headers: BG} : undefined);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

/* ------------------------------------------------------------ the page */
// Run is first and is what a bare #model opens: watch it work, then look inside.
const MW_TABS = [["run", "Run"], ["file", "Open weights"]];
// "Where it lives" was a third tab until Sean folded it into Run; its old link still opens Run.
function mwTabOf(sub){ return sub === "lives" ? "run" : MW_TABS.some(t => t[0] === sub) ? sub : "run"; }
const mwArrow = `<div class="mw-arr" aria-hidden="true"><svg class="mw-ic" viewBox="0 0 34 34"><path d="M4 17h24M20 9l8 8-8 8"/></svg></div>`;

VIEWS.model = function(d, sub){
  if (d && d.hosted) return uiNotice("note", esc(tr("Looking inside a model only works on your own machine, with Ollama installed.")));
  mwTab = mwTabOf(sub);
  setTimeout(mwMount, 0);
  const tabs = uiTabs(MW_TABS.map(([k, label]) => ({label, href: "#model/" + k, on: k === mwTab})));
  return `<div class="mw" id="mw">
  <div class="mw-top">${tabs}<div class="mw-facts" id="mw-facts" title="${esc(tr("The model that is selected, as a file on this computer"))}">
      <span class="mw-fact"><b id="mw-f-size">&ndash;</b><span>${esc(tr("file"))}</span></span>
      <span class="mw-fact"><b id="mw-f-total">&ndash;</b><span>${esc(tr("numbers (the weights)"))}</span></span>
      <span class="mw-fact"><b id="mw-f-tables">&ndash;</b><span>${esc(tr("tables"))}</span></span>
      <span class="mw-fact"><b id="mw-f-bits">&ndash;</b><span id="mw-f-bits-l">${esc(tr("bits per number"))}</span></span>
    </div><label class="mw-pick"><span class="lbl-mono">${esc(tr("model"))}</span><select id="mw-model" aria-label="${esc(tr("Local model"))}" onchange="mwChooseModel(this.value)"></select></label></div>
  <div id="mw-none"></div>

  <section class="mw-pane" id="mw-p-file">
    <div class="mw-map" id="mw-map"></div>
    <div class="mw-block" id="mw-block"></div>
    <div class="mw-panel"><div id="mw-tensor"><p class="mw-soft">${esc(tr("Reading the file header…"))}</p></div></div>
    <details class="mw-all"><summary>${tr("All {n} tables, by name", {n: '<span id="mw-all-n"></span>'})}</summary>
      <input id="mw-q" type="text" placeholder="${esc(tr("Search tables, e.g. attn_q or blk.12"))}" autocomplete="off" spellcheck="false" oninput="mwRenderList()">
      <div class="mw-hint" id="mw-hint"></div>
      <div class="mw-list" id="mw-list" onclick="mwListClick(event)"></div>
    </details>
    <details class="mw-vocab" id="mw-vocab"><summary>${esc(tr("The vocabulary: every token this model knows"))}</summary>
          <div class="mw-vocab-head"><span class="mw-soft" id="mw-vocab-l"></span>
            <span class="mw-grow"></span><span class="mw-soft">${esc(tr("from id"))}</span>
            <input id="mw-tstart" type="number" min="0" value="1000" onchange="mwLoadTokens()">
            ${uiButton("&larr;", {size: "sm", onclick: "mwPageTokens(-1)", title: "Previous page"})}${uiButton("&rarr;", {size: "sm", onclick: "mwPageTokens(1)", title: "Next page"})}</div>
          <div class="mw-vocab-ex" id="mw-vocab-ex"></div>
          <div class="mw-tokens" id="mw-tokens"></div>
        </details>
  </section>

  <section class="mw-pane" id="mw-p-run">
    <div class="mw-status">
      <div class="mw-status-t" id="mw-status-t"></div>
      <div class="mw-membar" id="mw-membar" role="img" aria-label="${esc(tr("memory in use by the model"))}"><i></i></div>
      <span class="mw-status-r" id="mw-memtotal"></span>
    </div>
    <div class="mw-prompt">
      <input id="mw-prompt" type="text" value="The capital of France is" autocomplete="off" spellcheck="false" aria-label="${esc(tr("Prompt"))}"
        onkeydown="if(event.key==='Enter'){event.preventDefault();mwStartRun()}" oninput="mwPromptInput()">
    </div>
    <div class="mw-set">
      <div class="mw-set-g"><span class="lbl-mono">${esc(tr("Speed"))}</span>
        <div class="mw-seg" role="group" aria-label="${esc(tr("Speed"))}">
          <button type="button" class="mw-m-live" aria-pressed="false" onclick="mwPickSpeed('live')" title="${esc(tr("As fast as the model really writes"))}">${esc(tr("Live"))}</button>
          <button type="button" class="mw-m-slow on" aria-pressed="true" onclick="mwPickSpeed('slow')" title="${esc(tr("Slow motion, one token at a time"))}">${esc(tr("Slow"))}</button>
        </div>
        <select id="mw-speed" aria-label="${esc(tr("Slow motion speed"))}" onchange="if(mwMode==='slow')mwSchedule()">
          <option value="3000">${esc(tr("3 s / token"))}</option><option value="1500" selected>${esc(tr("1.5 s / token"))}</option><option value="700">${esc(tr("0.7 s / token"))}</option><option value="300">${esc(tr("0.3 s / token"))}</option></select>
      </div>
      <div class="mw-set-g"><span class="lbl-mono">${esc(tr("Thinking"))}</span>
        <button type="button" id="mw-think" class="mw-sw" role="switch" aria-checked="false" aria-label="${esc(tr("Thinking"))}" onclick="mwToggleThink()"><i></i></button>
        <span class="mw-soft" id="mw-think-l">${esc(tr("off"))}</span>
      </div>
      <div class="mw-set-run">
        ${uiButton(`<span id="mw-run-l">${esc(tr("Run"))}</span>`, {level: "primary", onclick: "mwStartRun()", title: "Run (Enter)"})}
        ${uiButton(`<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor" aria-hidden="true"><path d="M16.361 10.26a.894.894 0 0 0-.558.47l-.072.148.001.207c0 .193.004.217.059.353.076.193.152.312.291.448.24.238.51.3.872.205a.86.86 0 0 0 .517-.436.752.752 0 0 0 .08-.498c-.064-.453-.33-.782-.724-.897a1.06 1.06 0 0 0-.466 0zm-9.203.005c-.305.096-.533.32-.65.639a1.187 1.187 0 0 0-.06.52c.057.309.31.59.598.667.362.095.632.033.872-.205.14-.136.215-.255.291-.448.055-.136.059-.16.059-.353l.001-.207-.072-.148a.894.894 0 0 0-.565-.472 1.02 1.02 0 0 0-.474.007Zm4.184 2c-.131.071-.223.25-.195.383.031.143.157.288.353.407.105.063.112.072.117.136.004.038-.01.146-.029.243-.02.094-.036.194-.036.222.002.074.07.195.143.253.064.052.076.054.255.059.164.005.198.001.264-.03.169-.082.212-.234.15-.525-.052-.243-.042-.28.087-.355.137-.08.281-.219.324-.314a.365.365 0 0 0-.175-.48.394.394 0 0 0-.181-.033c-.126 0-.207.03-.355.124l-.085.053-.053-.032c-.219-.13-.259-.145-.391-.143a.396.396 0 0 0-.193.032zm.39-2.195c-.373.036-.475.05-.654.086-.291.06-.68.195-.951.328-.94.46-1.589 1.226-1.787 2.114-.04.176-.045.234-.045.53 0 .294.005.357.043.524.264 1.16 1.332 2.017 2.714 2.173.3.033 1.596.033 1.896 0 1.11-.125 2.064-.727 2.493-1.571.114-.226.169-.372.22-.602.039-.167.044-.23.044-.523 0-.297-.005-.355-.045-.531-.288-1.29-1.539-2.304-3.072-2.497a6.873 6.873 0 0 0-.855-.031zm.645.937a3.283 3.283 0 0 1 1.44.514c.223.148.537.458.671.662.166.251.26.508.303.82.02.143.01.251-.043.482-.08.345-.332.705-.672.957a3.115 3.115 0 0 1-.689.348c-.382.122-.632.144-1.525.138-.582-.006-.686-.01-.853-.042-.57-.107-1.022-.334-1.35-.68-.264-.28-.385-.535-.45-.946-.03-.192.025-.509.137-.776.136-.326.488-.73.836-.963.403-.269.934-.46 1.422-.512.187-.02.586-.02.773-.002zm-5.503-11a1.653 1.653 0 0 0-.683.298C5.617.74 5.173 1.666 4.985 2.819c-.07.436-.119 1.04-.119 1.503 0 .544.064 1.24.155 1.721.02.107.031.202.023.208a8.12 8.12 0 0 1-.187.152 5.324 5.324 0 0 0-.949 1.02 5.49 5.49 0 0 0-.94 2.339 6.625 6.625 0 0 0-.023 1.357c.091.78.325 1.438.727 2.04l.13.195-.037.064c-.269.452-.498 1.105-.605 1.732-.084.496-.095.629-.095 1.294 0 .67.009.803.088 1.266.095.555.288 1.143.503 1.534.071.128.243.393.264.407.007.003-.014.067-.046.141a7.405 7.405 0 0 0-.548 1.873c-.062.417-.071.552-.071.991 0 .56.031.832.148 1.279L3.42 24h1.478l-.05-.091c-.297-.552-.325-1.575-.068-2.597.117-.472.25-.819.498-1.296l.148-.29v-.177c0-.165-.003-.184-.057-.293a.915.915 0 0 0-.194-.25 1.74 1.74 0 0 1-.385-.543c-.424-.92-.506-2.286-.208-3.451.124-.486.329-.918.544-1.154a.787.787 0 0 0 .223-.531c0-.195-.07-.355-.224-.522a3.136 3.136 0 0 1-.817-1.729c-.14-.96.114-2.005.69-2.834.563-.814 1.353-1.336 2.237-1.475.199-.033.57-.028.776.01.226.04.367.028.512-.041.179-.085.268-.19.374-.431.093-.215.165-.333.36-.576.234-.29.46-.489.822-.729.413-.27.884-.467 1.352-.561.17-.035.25-.04.569-.04.319 0 .398.005.569.04a4.07 4.07 0 0 1 1.914.997c.117.109.398.457.488.602.034.057.095.177.132.267.105.241.195.346.374.43.14.068.286.082.503.045.343-.058.607-.053.943.016 1.144.23 2.14 1.173 2.581 2.437.385 1.108.276 2.267-.296 3.153-.097.15-.193.27-.333.419-.301.322-.301.722-.001 1.053.493.539.801 1.866.708 3.036-.062.772-.26 1.463-.533 1.854a2.096 2.096 0 0 1-.224.258.916.916 0 0 0-.194.25c-.054.109-.057.128-.057.293v.178l.148.29c.248.476.38.823.498 1.295.253 1.008.231 2.01-.059 2.581a.845.845 0 0 0-.044.098c0 .006.329.009.732.009h.73l.02-.074.036-.134c.019-.076.057-.3.088-.516.029-.217.029-1.016 0-1.258-.11-.875-.295-1.57-.597-2.226-.032-.074-.053-.138-.046-.141.008-.005.057-.074.108-.152.376-.569.607-1.284.724-2.228.031-.26.031-1.378 0-1.628-.083-.645-.182-1.082-.348-1.525a6.083 6.083 0 0 0-.329-.7l-.038-.064.131-.194c.402-.604.636-1.262.727-2.04a6.625 6.625 0 0 0-.024-1.358 5.512 5.512 0 0 0-.939-2.339 5.325 5.325 0 0 0-.95-1.02 8.097 8.097 0 0 1-.186-.152.692.692 0 0 1 .023-.208c.208-1.087.201-2.443-.017-3.503-.19-.924-.535-1.658-.98-2.082-.354-.338-.716-.482-1.15-.455-.996.059-1.8 1.205-2.116 3.01a6.805 6.805 0 0 0-.097.726c0 .036-.007.066-.015.066a.96.96 0 0 1-.149-.078A4.857 4.857 0 0 0 12 3.03c-.832 0-1.687.243-2.456.698a.958.958 0 0 1-.148.078c-.008 0-.015-.03-.015-.066a6.71 6.71 0 0 0-.097-.725C8.997 1.392 8.337.319 7.46.048a2.096 2.096 0 0 0-.585-.041Zm.293 1.402c.248.197.523.759.682 1.388.03.113.06.244.069.292.007.047.026.152.041.233.067.365.098.76.102 1.24l.002.475-.12.175-.118.178h-.278c-.324 0-.646.041-.954.124l-.238.06c-.033.007-.038-.003-.057-.144a8.438 8.438 0 0 1 .016-2.323c.124-.788.413-1.501.696-1.711.067-.05.079-.049.157.013zm9.825-.012c.17.126.358.46.498.888.28.854.36 2.028.212 3.145-.019.14-.024.151-.057.144l-.238-.06a3.693 3.693 0 0 0-.954-.124h-.278l-.119-.178-.119-.175.002-.474c.004-.669.066-1.19.214-1.772.157-.623.434-1.185.68-1.382.078-.062.09-.063.159-.012z"/></svg><span>Ollama</span>`, {onclick: "mwOpenTerminal()", title: "Run the same prompt with Ollama in the Mac's Terminal", cls: "mw-ollama"})}
      </div>
    </div>
    <div class="mw-ctl">
      ${uiButton("pause", {size: "sm", onclick: "mwTogglePause()", title: "Pause (space)", cls: "mw-m-pause"})}
      ${uiButton("&larr;", {size: "sm", onclick: "mwStep(-1)", title: "Step back (left arrow)"})}
      ${uiButton("&rarr;", {size: "sm", onclick: "mwStep(1)", title: "Step forward (right arrow)"})}
      <input id="mw-scrub" type="range" min="0" max="0" value="0" aria-label="${esc(tr("Position"))}" oninput="mwScrub(this.value)">
      <span class="mw-pos" id="mw-pos">0 / 0</span>
    </div>
    <div class="mw-stations" id="mw-stations" onclick="mwStationClick(event)">
      <div class="mw-st"><header><svg class="mw-ic" viewBox="0 0 40 40"><path d="M6 8h28v18H18l-8 7v-7H6z"/><path d="M12 14h16M12 20h10"/></svg><h4>${esc(tr("1 · text"))}</h4></header>
        <div class="mw-body"><div id="mw-s-text" class="mw-s-text"></div></div></div>
      ${mwArrow}
      <div class="mw-st"><header><svg class="mw-ic" viewBox="0 0 40 40"><rect x="4" y="14" width="9" height="12" rx="2"/><rect x="15.5" y="14" width="9" height="12" rx="2"/><rect x="27" y="14" width="9" height="12" rx="2"/></svg><h4>${esc(tr("2 · tokens"))}</h4></header>
        <div class="mw-body"><b class="mw-big" id="mw-s-pieces">&ndash;</b><div class="mw-sq" id="mw-s-sq"></div><span class="mw-soft">${esc(tr("tokens in: your words, plus the chat format around them"))}</span>${uiButton("see the vocabulary", {level: "tertiary", size: "sm", onclick: "mwOpenVocab(event)", title: "Every token this model knows"})}</div></div>
      ${mwArrow}
      <div class="mw-st"><header><svg class="mw-ic" viewBox="0 0 40 40"><rect x="7" y="6" width="26" height="7" rx="1.5"/><rect x="7" y="16.5" width="26" height="7" rx="1.5"/><rect x="7" y="27" width="26" height="7" rx="1.5"/></svg><h4 id="mw-s-blocks-l">${esc(tr("3 · blocks"))}</h4></header>
        <div class="mw-body"><svg class="mw-stack" id="mw-stack" viewBox="0 0 120 252"></svg>${uiButton("open a block", {level: "tertiary", size: "sm", onclick: "mwOpenBlock(event)", title: "See the tables inside one block"})}</div></div>
      ${mwArrow}
      <div class="mw-st mw-st-wide"><header><svg class="mw-ic" viewBox="0 0 40 40"><path d="M6 9h28M6 17h18M6 25h10M6 33h5"/></svg><h4>${esc(tr("4 · candidates"))}</h4><span class="mw-soft mw-right">${esc(tr("top 5"))}</span></header>
        <div class="mw-body"><div class="mw-cands" id="mw-cands"></div></div></div>
      ${mwArrow}
      <div class="mw-st"><header><svg class="mw-ic" viewBox="0 0 40 40"><circle cx="20" cy="20" r="14"/><path d="M13 20.5l5 5 9-10"/></svg><h4>${esc(tr("5 · chosen"))}</h4></header>
        <div class="mw-body"><div id="mw-chosen" class="mw-chosen none">&ndash;</div><div class="mw-chosen-p" id="mw-chosen-p">&nbsp;</div></div></div>
      <div class="mw-loop"><span>${esc(tr("again, with one more token"))}</span></div>
    </div>
    <div class="mw-two">
      <div class="mw-two-l">
        <div class="lbl-mono mw-caps-l">${esc(tr("what each of the five boxes does"))}</div>
        <ol class="mw-caps" id="mw-caps"></ol>
      </div>
      <div class="mw-answer" id="mw-answer"></div>
    </div>
    <div class="mw-counters">
      <div><b id="mw-c-loops">0</b><span id="mw-c-loops-l">${esc(tr("loops so far"))}</span></div>
      <div><b id="mw-c-tps">&ndash;</b><span>${esc(tr("tokens per second, measured"))}</span></div>
      <div><b id="mw-c-prompt">&ndash;</b><span>${esc(tr("tokens in the prompt"))}</span></div>
      <div><b id="mw-c-total">&ndash;</b><span>${esc(tr("total time"))}</span></div>
      <div><b id="mw-c-load">&ndash;</b><span>${esc(tr("of it: getting the model ready"))}</span></div>
    </div>
    <div id="mw-run-err"></div>
    <p class="mw-soft mw-foot">${esc(tr("A token is a word or a piece of one. The lighting shows the order of the steps, slowed down."))}</p>
  </section>

</div>`;
};

/* Called after the page's markup is in place, and again on every tab change
   (main.js does not rebuild this view on the 5s refresh). */
// The model this page suggests to someone who has none, and opens first when
// it is there. Small enough for a 16 GB computer, and one GGUF file on every
// system: on Apple chips Ollama stores qwen3.5:9b as MLX safetensors, which
// this page cannot open, so pulling it would leave the page still empty.
const MW_SUGGESTED = "qwen3:8b";

// What a person with no local model sees: the two steps, each one click.
// The link goes to Ollama's own download page; the button copies the command
// to paste into a terminal. Nothing is downloaded or run from here.
function mwNoModelHtml(){
  const cmd = "ollama pull " + MW_SUGGESTED;
  return `${esc(tr("No local model was found in Ollama's folder (~/.ollama/models). Two steps, then open this page again."))}
    <div class="mw-none-step"><span>${esc(tr("1. Install Ollama."))}</span>
      <a class="link" href="https://ollama.com/download" target="_blank" rel="noopener noreferrer">${esc(tr("Download Ollama"))}</a></div>
    <div class="mw-none-step"><span>${esc(tr("2. In a terminal, download a model:"))}</span> <code>${cmd}</code>
      ${uiButton("Copy", {level: "tertiary", size: "sm", onclick: "copyMsg(this)", title: "Copy the command", attrs: `data-text="${cmd}"`})}</div>`;
}

function mwMount(){
  if (!mwEl("mw")) return;
  MW_TABS.forEach(([k]) => mwEl("mw-p-" + k).classList.toggle("on", k === mwTab));
  mwStartPolling();
  if (!mwRun) mwRun = mwNewRun("");
  if (!mwMachine) mwGet("machine").then(m => { mwMachine = m; mwRenderMem(); }).catch(() => {});
  const start = () => {
    mwEl("mw").classList.toggle("mw-empty", !mwModels.length);
    if (!mwModels.length){
      mwEl("mw-none").innerHTML = uiNotice("note", mwNoModelHtml());
      return;
    }
    mwFillPicker();
    const pick = mwModels.find(m => m.name === mwWanted) || mwModels.find(m => m.name === MW_SUGGESTED) || mwModels[0];
    if (mwModel && mwModel.name === pick.name) mwRedrawAll(); else mwLoadModel(pick.name);
  };
  if (mwModels) { start(); return; }
  mwGet("models").then(({models}) => { mwModels = models; start(); })
    .catch(e => { mwEl("mw-none").innerHTML = uiNotice("failed", esc(e.message)); });
}
// Show one tab without rebuilding the page: main.js calls this when only the
// sub-tab of #model changed.
function mwShowTab(sub){
  mwTab = mwTabOf(sub);
  document.querySelectorAll("#mw .tabs .tab").forEach(a => {
    const on = a.getAttribute("href") === "#model/" + mwTab;
    a.classList.toggle("on", on); a.setAttribute("aria-selected", on ? "true" : "false");
  });
  MW_TABS.forEach(([k]) => { const p = mwEl("mw-p-" + k); if (p) p.classList.toggle("on", k === mwTab); });
  if (mwTab === "run") mwPollPs();
  mwLand();
}
// A button on Run that opens a place on Open weights: change the tab, then
// scroll to that place once its pane is on screen.
let mwLandOn = "";
function mwGoFile(id){
  mwLandOn = id;
  if (mwTab === "file") mwLand(); else location.hash = "#model/file";
}
function mwLand(){
  const el = mwTab === "file" && mwLandOn && mwEl(mwLandOn);
  if (!el) return;
  mwLandOn = "";
  requestAnimationFrame(() => el.scrollIntoView({block: "start"}));
}
// From the "tokens" station: the vocabulary, unfolded.
function mwOpenVocab(e){
  if (e) e.stopPropagation();
  mwEl("mw-vocab").open = true;
  mwGoFile("mw-vocab");
}
// The Models page's "Look inside" link lands here with the model it named.
function mwOpen(name){
  mwWanted = name;
  if (mwModel && mwModel.name !== name && mwModels && mwModels.some(m => m.name === name)) mwLoadModel(name);
  location.hash = "#model/file";
}
// The Models page calls this under "On this computer". It asks once which
// model files Ollama keeps here, then draws one "Look inside" per file.
let mwFilesAsked = false;
function mwLookInsideLine(d){
  if (d && d.hosted) return "";
  if (!mwModels && !mwFilesAsked){
    mwFilesAsked = true;
    deferBg(bg => mwGet("models", null, bg)
      .then(r => { mwModels = r.models; if (activeView === "models" && !editing) render(); })
      .catch(() => {}));
  }
  const have = (mwModels || []).map(m => m.name);
  const inside = have.length ? `<div class="mw-inside"><span class="meta">${esc(tr("Model files on this computer:"))}</span>${mwModels.map(m =>
    `<code>${esc(m.name)}</code>${uiButton("Look inside", {level: "tertiary", size: "sm", onclick: "mwOpen(this.dataset.model)",
      attrs: `data-model="${esc(m.name)}"`, title: "See the numbers in this model's file"})}`).join("")}</div>` : "";
  if (!mwModels) return inside;
  // One press installs a model through Ollama. Ollama itself is a download.
  const offer = Object.keys(MW_INSTALLABLE).filter(n => !have.includes(n));
  const install = `<div class="mw-install"><span class="meta">${esc(tr("Install a model:"))}</span>${offer.map(n =>
    uiButton(`${esc(n)} <span class="mw-soft">${MW_INSTALLABLE[n]}</span>`, {size: "sm", onclick: "mwInstall(this.dataset.model)",
      attrs: `data-model="${esc(n)}"`, title: "Download this model with Ollama"})).join("")}
    <a class="meta" href="https://ollama.com/download" target="_blank" rel="noopener noreferrer">${esc(tr("No Ollama yet? Download it first"))}</a>
    <span class="meta" id="mw-install-msg"></span></div>`;
  return inside + install;
}
const MW_INSTALLABLE = {"qwen3:8b": "5.2 GB", "deepseek-r1:8b": "5.2 GB", "llama3.2:3b": "2.0 GB"};
let mwInstalling = false, mwInstallStop = null;
// A press asks first: the download is gigabytes on this computer's disk. The
// question and the Cancel button sit where the progress is shown.
function mwInstallSay(html){ const e = document.getElementById("mw-install-msg"); if (e) e.innerHTML = html; }
function mwInstall(name){
  if (mwInstalling || !MW_INSTALLABLE[name]) return;
  editing = true;   // hold the page's own refresh while the question is open
  mwInstallSay(esc(tr("Download {name}, {size}, to this computer with Ollama?", {name, size: MW_INSTALLABLE[name]})) + " "
    + uiButton("Download", {size: "sm", onclick: "mwInstallGo(this.dataset.model)", attrs: `data-model="${esc(name)}"`})
    + " " + uiButton("Not now", {level: "tertiary", size: "sm", onclick: "mwInstallNotNow()"}));
}
function mwInstallNotNow(){ editing = false; mwInstallSay(""); }
function mwInstallCancel(){ if (mwInstallStop) mwInstallStop.abort(); }
async function mwInstallGo(name){
  if (mwInstalling) return;
  mwInstalling = true; editing = true;   // hold the page's own refresh while it downloads
  mwInstallStop = new AbortController();
  const cancel = " " + uiButton("Cancel", {level: "tertiary", size: "sm", onclick: "mwInstallCancel()"});
  const say = t => mwInstallSay(esc(t) + cancel);
  say(`Starting ${name}...`);
  let err = "", stopped = false;
  try {
    const r = await fetch("/api/weights/do", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action: "pull", model: name}), signal: mwInstallStop.signal});
    if (!r.ok && !r.body){ throw new Error(r.statusText); }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;){
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0){
        const line = buf.slice(0, nl).trim(); buf = buf.slice(nl + 1);
        if (!line) continue;
        const j = JSON.parse(line);
        if (j.error){ err = String(j.error); continue; }
        say(j.total ? `${name}: ${Math.floor((j.completed || 0) / j.total * 100)}% of ${(j.total / 1e9).toFixed(1)} GB` : `${name}: ${j.status || ""}`);
      }
    }
  } catch (e){
    if (e.name === "AbortError") stopped = true; else err = e.message || String(e);
  }
  mwInstalling = false; editing = false; mwInstallStop = null;
  if (stopped){ mwInstallSay(`Stopped. Pressing ${esc(name)} again picks up where it stopped.`); return; }
  if (err){ mwInstallSay("Could not install: " + esc(err)); return; }
  mwModels = null; mwFilesAsked = false; render();
}
function mwFillPicker(){
  const s = mwEl("mw-model");
  if (!s || !mwModels) return;
  s.innerHTML = mwModels.map(m => `<option value="${esc(m.name)}">${esc(m.name)}</option>`).join("");
  if (mwModel) s.value = mwModel.name;
}
function mwChooseModel(name){ mwWanted = name; mwLoadModel(name); }
function mwRedrawAll(){
  if (!mwModel) return;
  mwRenderFacts(); mwRenderList(); mwRenderWhere(); mwRenderTensor(); mwLoadTokens(); mwLoadExamples();
  mwBuildStack(); mwResetCaps(); mwRest(); mwRenderMem();
}

/* ------------------------------------------------------------ 1. the file */
function mwDescribe(name, cols){
  const n = name.toLowerCase();
  if (n.startsWith("token_embd")) return "The way in. One row of " + mwCommas(cols) + " numbers for every token the model knows; a token enters the model as its row.";
  if (n === "output.weight") return "The way out. Turns the final numbers into a score for every token the model knows.";
  if (n.includes("norm")) return "Normalisation: keeps the numbers in a steady range before the next step.";
  if (n.includes("attn_q")) return "Attention, the query: what this token is looking for among the earlier ones.";
  if (n.includes("attn_k")) return "Attention, the key: what each token offers to be found by.";
  if (n.includes("attn_v")) return "Attention, the value: what a token passes on once it is found.";
  if (n.includes("attn_output")) return "Attention, the result: mixes what was gathered back into the token.";
  if (/ffn_(up|down|gate)/.test(n)) return "Feed-forward: after attention, reworks each token's numbers on their own.";
  if (n.endsWith(".bias")) return "Offsets added after a table is applied.";
  return "One of the model's tables of numbers.";
}
function mwGroupOf(name){
  const m = /^blk\.(\d+)\./.exec(name);
  if (m) return {key: "blk." + m[1], order: 1 + Number(m[1])};
  if (name.startsWith("token_embd")) return {key: "embedding", order: 0};
  if (name.startsWith("output")) return {key: "output", order: 1e6};
  return {key: "other", order: 1e6 + 1};
}
// Which part of the model a table belongs to: only what its name states.
function mwPartOf(name){
  const m = /^blk\.(\d+)\.(.*)$/.exec(name);
  if (m) return {blk: Number(m[1]), part: /^attn/.test(m[2]) ? "attn" : /^ffn/.test(m[2]) ? "ffn" : "blk"};
  if (name.startsWith("token_embd")) return {part: "emb"};
  if (name.startsWith("output")) return {part: "out"};
  return {part: ""};
}
function mwRenderFacts(){
  const t = mwModel.totals, m = mwModel.metadata;
  mwEl("mw-f-size").innerHTML = (t.file_size / 1e9).toFixed(2) + "<small>GB</small>";
  mwEl("mw-f-total").textContent = mwCommas(t.total_weights);
  mwEl("mw-f-tables").textContent = mwCommas(t.tensor_count);
  mwEl("mw-f-bits").textContent = t.bits_per_weight ? t.bits_per_weight.toFixed(2) : "–";
  mwEl("mw-f-bits-l").textContent = "bits per number" + (m.quantization ? " (" + m.quantization + ")" : "");
}
// What one table does, as a short name and one line. Read from the table's
// own name; "norm" is checked first because attn_q_norm also contains attn_q.
function mwRole(name){
  const n = name.toLowerCase();
  if (n.startsWith("token_embd")) return ["token rows", "one row of numbers for every token"];
  if (n === "output.weight") return ["scores", "a score for every token it knows"];
  if (n.includes("norm")) return [MW_STEADY, "keeps the numbers in range"];
  if (n.includes("attn_q")) return ["query", "what am I looking for?"];
  if (n.includes("attn_k")) return ["key", "what do I offer?"];
  if (n.includes("attn_v")) return ["value", "what I pass on"];
  if (n.includes("attn_output")) return ["result", "mix it back in"];
  if (n.includes("ffn_up")) return ["widen", "spread into more numbers"];
  if (n.includes("ffn_gate")) return ["gate", "decide what matters"];
  if (n.includes("ffn_down")) return ["narrow", "fold back down"];
  return ["table", "one of the model's tables"];
}
// The part of the model on screen: "emb", "out", or a block's number.
function mwPartKey(name){
  const p = name ? mwPartOf(name) : {part: "emb"};
  return p.blk !== undefined ? p.blk : p.part === "out" ? "out" : p.part === "emb" ? "emb" : "other";
}
// Inside a block the file lists tables by name; a person reads them in the
// order they are used.
const MW_ORDER = ["attn_norm", "attn_q.", "attn_q_norm", "attn_k.", "attn_k_norm", "attn_v", "attn_output",
                  "ffn_norm", "ffn_gate", "ffn_up", "ffn_down", "token_embd", "output_norm", "output."];
function mwOrder(name){ const i = MW_ORDER.findIndex(k => name.includes(k)); return i < 0 ? MW_ORDER.length : i; }
function mwTablesOf(key){
  return mwModel.tensors.filter(t => mwPartKey(t.name) === key).sort((a, b) => mwOrder(a.name) - mwOrder(b.name));
}
// A click on the map: open that part on its most telling table.
function mwPickPart(key){
  const k = /^\d+$/.test(String(key)) ? Number(key) : key;
  const tables = mwTablesOf(k);
  if (!tables.length) return;
  const want = k === "emb" ? /^token_embd\.weight$/ : k === "out" ? /^output\.weight$/ : /attn_q\.weight$/;
  mwSelectTensor((tables.find(t => want.test(t.name)) || tables[0]).name);
}
// From the "36 blocks" station: the map, opened on a block.
function mwOpenBlock(e){
  if (e) e.stopPropagation();
  if (typeof mwPartKey(mwCurrent) !== "number") mwPickPart(0);
  mwGoFile("mw-map");
}
// A norm table only keeps numbers in range. It is drawn with a dashed edge
// so the eye can tell it from the tables that carry what the model learned.
const MW_STEADY = "steady (normalise)";
const MW_STEADY_HINT = "keeps the numbers in range; it does not learn a meaning";
const mwIsSteady = name => /norm/.test(name);
// One table as a card. A table's own steadying (norm) table rides on its
// card as a small second button: two tables, drawn as one step.
function mwCard(t, norm){
  const [short, line] = mwRole(t.name);
  const on = t.name === mwCurrent, non = norm && norm.name === mwCurrent, steady = mwIsSteady(t.name);
  return `<div class="mw-card${on ? " on" : ""}${steady ? " mw-card-n" : ""}"><button type="button" class="mw-card-b" data-name="${esc(t.name)}" title="${esc(t.name + (steady ? ": " + MW_STEADY_HINT : ""))}" onclick="mwSelectTensor(this.dataset.name)">
    <b>${esc(short)}</b><span>${esc(line)}</span></button>${norm ? `<button type="button" class="mw-card-x${non ? " on" : ""}" data-name="${esc(norm.name)}" title="${esc(norm.name + ": " + MW_STEADY_HINT)}" onclick="mwSelectTensor(this.dataset.name)">+ ${MW_STEADY}</button>` : ""}</div>`;
}
// One row of a block, read left to right: steady the numbers, then the tables
// that run at the same time (stacked), then the one that follows, then the
// result is added back. `stack` is a list of [table, its own norm table].
// The name the Transformer paper (Attention Is All You Need, 2017) uses.
function mwPaper(name){ return name ? `<span class="mw-paper" title="What the Transformer paper calls this">${esc(name)}</span>` : ""; }
function mwFlow(title, about, first, stack, last, paper){
  const arrow = `<svg class="mw-ic mw-map-arr" viewBox="0 0 34 34" aria-hidden="true"><path d="M4 17h24M20 9l8 8-8 8"/></svg>`;
  const cols = [];
  if (first) cols.push(mwCard(first));
  if (stack.length) cols.push(`<div class="mw-stack-c">${stack.length > 1 ? `<span class="lbl-mono">at the same time${paper ? " " + mwPaper([paper.row, paper.stack].filter(Boolean).join(", ")) : ""}</span>` : ""}${stack.map(([t, norm]) => mwCard(t, norm)).join("")}</div>`);
  if (last) cols.push(mwCard(last));
  if (!cols.length) return "";
  cols.push(`<div class="mw-back">added back to the token's numbers ${mwPaper("Add")}</div>`);
  return `<div class="mw-flow"><div class="mw-flow-h"><b>${title}</b><span class="mw-soft">${about}</span></div><div class="mw-flow-r">${cols.join(arrow)}</div></div>`;
}
// "11 tables in this block: 7 big ones and 4 that only steady the numbers",
// counted from the block's own tables.
function mwCountLine(tables){
  const steady = tables.filter(t => mwIsSteady(t.name)).length, big = tables.length - steady;
  const s = n => n === 1 ? "one" : "ones";
  return `<p class="mw-count"><b>${tables.length} tables in this block</b>: ${big} big ${s(big)}` +
    (steady ? ` and ${steady} that only steady the numbers <i class="mw-count-n" aria-hidden="true"></i> <span class="mw-soft">Steady ${MW_STEADY_HINT.replace(";", ":")}.</span>` : "") + `</p>`;
}
// Level 1 is the whole model: the way in, every block, the way out. Level 2
// is the part that was clicked, as its tables grouped by what they do.
let mwBlockShown = 0;
function mwRenderWhere(){
  if (!mwModel || !mwEl("mw-map")) return;
  const n = mwModel.metadata.block_count || 0, cur = mwPartKey(mwCurrent);
  // The panel under the map always shows a block (the first one to start
  // with). The way in and the way out are three tables in all, so they sit
  // in the map itself, each as its own small button.
  if (typeof cur === "number") mwBlockShown = cur;
  if (!(mwBlockShown < n)) mwBlockShown = 0;
  const sel = n ? mwBlockShown : cur;
  const arrow = `<svg class="mw-ic mw-map-arr" viewBox="0 0 34 34" aria-hidden="true"><path d="M4 17h24M20 9l8 8-8 8"/></svg>`;
  let blks = "";
  for (let i = 0; i < n; i++) blks += `<button type="button" class="mw-blk${sel === i ? " on" : ""}" title="block ${i + 1} of ${n}" aria-label="block ${i + 1} of ${n}" onclick="mwPickPart(${i})">${sel === i ? i + 1 : ""}</button>`;
  const mini = key => mwTablesOf(key).map(t => { const [short] = mwRole(t.name), steady = mwIsSteady(t.name);
    const paper = t.name.startsWith("token_embd") ? "Embedding" : steady ? "Norm" : t.name === "output.weight" ? "Linear" : "";
    return `<button type="button" class="mw-mini${t.name === mwCurrent ? " on" : ""}${steady ? " mw-mini-n" : ""}" data-name="${esc(t.name)}" title="${esc(t.name + (steady ? ": " + MW_STEADY_HINT : ""))}" onclick="mwSelectTensor(this.dataset.name)">${esc(steady ? "steady" : short)}${paper ? ` <i>${paper}</i>` : ""}</button>`; }).join("");
  // `paper` is the name the 2017 Transformer paper gives the same part.
  const end = (key, title, line, paper, after) => `<div class="mw-end mw-end-box${cur === key ? " on" : ""}"><div class="mw-end-h"><b>${title}</b><span>${line}</span></div><div class="mw-minis">${mini(key)}${after || ""}</div></div>`;
  mwEl("mw-map").innerHTML = `<div class="lbl-mono">the whole model. Click a part.</div>
  <div class="mw-maprow">
    ${end("emb", "the way in", "tokens become numbers", "Embedding")}
    ${arrow}
    <div class="mw-mid"><div class="mw-blks">${blks}</div><div class="mw-blk-ends"><span>1</span><span class="mw-soft">${n} blocks, one after another. Every block does the same two steps with its own tables.</span><span>${n}</span></div></div>
    ${arrow}
    ${end("out", "the way out", "numbers become scores", "Norm, Linear, Softmax", `<span class="mw-calc" title="Softmax: turns the scores into chances that add up to 1. A calculation, not a table, so there is nothing to open.">&rarr; chances <i>Softmax</i></span>`)}
  </div>`;
  const tables = mwTablesOf(sel);
  const step = (title, about, cards) => cards
    ? `<div class="mw-step"><div class="mw-step-h"><b>${title}</b><span class="mw-soft">${about}</span></div><div class="mw-cards">${cards}</div></div>` : "";
  const plain = rows => rows.map(t => mwCard(t)).join("");
  let h;
  if (typeof sel === "number"){
    // Every table is placed once. What is left over (a table this page has
    // no place for) is listed under "Other", so the count always adds up.
    const used = new Set();
    const take = re => { const t = tables.find(x => re.test(x.name) && !used.has(x.name)); if (t) used.add(t.name); return t; };
    const pair = (re, normRe) => { const t = take(re); return t ? [[t, normRe ? take(normRe) : null]] : []; };
    const attnNorm = take(/attn_norm/), ffnNorm = take(/ffn_norm/);
    const attn = [...pair(/attn_q\./, /attn_q_norm/), ...pair(/attn_k\./, /attn_k_norm/), ...pair(/attn_v\./)];
    const ffn = [...pair(/ffn_gate\./), ...pair(/ffn_up\./)];
    const attnOut = take(/attn_output\./), ffnDown = take(/ffn_down\./);
    h = `<div class="mw-block-h"><h3>Block ${sel + 1} of ${n}</h3>${mwCountLine(tables)}</div>` +
      mwFlow("Attention", "each token looks back at the earlier ones", attnNorm, attn, attnOut,
        {row: "Multi-head attention", stack: mwModel.metadata.head_count ? mwModel.metadata.head_count + " heads" : "many heads"}) +
      mwFlow("Feed-forward", "then each token is reworked on its own", ffnNorm, ffn, ffnDown, {row: "Feed forward"}) +
      step("Other", "", plain(tables.filter(t => !used.has(t.name))));
  } else if (sel === "emb"){
    h = `<h3>The way in</h3>` + step("Embedding", "each token is swapped for its row of numbers", plain(tables));
  } else if (sel === "out"){
    h = `<h3>The way out</h3>` + step("Output", "the final numbers become a score for every token", plain(tables));
  } else {
    h = `<h3>Other tables</h3>` + step("", "", plain(tables));
  }
  mwEl("mw-block").innerHTML = h;
}
function mwRenderList(){
  if (!mwModel) return;
  const q = mwEl("mw-q").value.trim().toLowerCase();
  const max = Math.max(...mwModel.tensors.map(t => t.count));
  const groups = new Map();
  let shown = 0;
  for (const t of mwModel.tensors){
    if (q && !t.name.toLowerCase().includes(q) && !t.type.toLowerCase().includes(q)) continue;
    const g = mwGroupOf(t.name);
    if (!groups.has(g.key)) groups.set(g.key, {...g, items: [], count: 0});
    const G = groups.get(g.key); G.items.push(t); G.count += t.count; shown++;
  }
  const curGroup = mwCurrent ? mwGroupOf(mwCurrent).key : "embedding";
  const html = [...groups.values()].sort((a, b) => a.order - b.order).map(G => {
    const open = q || G.key === curGroup || G.key === "embedding" || G.key === "blk.0";
    return `<details ${open ? "open" : ""}><summary>${esc(mwGroupLabel(G.key))}<span class="mw-meta">${G.items.length} tables, ${mwShort(G.count)}</span></summary>` +
      G.items.map(t => `<button type="button" class="mw-row${t.name === mwCurrent ? " on" : ""}" data-name="${esc(t.name)}">
        <span class="nm">${esc(t.name)}</span><span class="ct">${mwCommas(t.count)}</span>
        <span class="sh">${t.shape.join(" × ")}, ${esc(t.type)}</span><span></span>
        <span class="bar"><i style="width:${(100 * t.count / max).toFixed(2)}%"></i></span></button>`).join("") +
      `</details>`;
  }).join("");
  mwEl("mw-list").innerHTML = html || `<p class="mw-soft">No table matches.</p>`;
  mwEl("mw-all-n").textContent = mwModel.tensors.length;
  mwEl("mw-hint").textContent = q ? shown + " of " + mwModel.tensors.length + " tables" :
    "Search by name or type. " + mwModel.tensors.length + " tables in all.";
}
// "blk.7" is the file's name for the eighth of the model's identical blocks.
function mwGroupLabel(key){
  const n = mwModel && mwModel.metadata.block_count, m = /^blk\.(\d+)$/.exec(key);
  if (m) return "block " + (Number(m[1]) + 1) + (n ? " of " + n : "") + " (" + key + ")";
  return {embedding: "the way in (embedding)", output: "the way out (output)"}[key] || key;
}
function mwListClick(e){ const b = e.target.closest(".mw-row"); if (b) mwSelectTensor(b.dataset.name); }

// Heatmap: blue for negative, red for positive, stronger for larger. Codes
// shade from paper (0) to ink (the top level). All from tokens.
function mwCellStyle(v, max){
  if (v === null) return "";
  const a = max ? Math.min(1, Math.abs(v) / max) : 0;
  const tone = v < 0 ? "var(--kind-search)" : "var(--bad)";
  const pct = Math.round(6 + 84 * Math.pow(a, 0.8));
  return `background:color-mix(in srgb, ${tone} ${pct}%, transparent);color:${a > 0.55 ? "var(--surface-bg)" : "var(--text-ink)"}`;
}
function mwCodeStyle(c, levels){
  const a = c / (levels - 1);
  return `background:color-mix(in srgb, var(--text-ink) ${Math.round(4 + 80 * a)}%, transparent);color:${a > 0.5 ? "var(--surface-bg)" : "var(--text-ink)"}`;
}
function mwRenderTensor(){
  const d = mwTensor;
  if (!d || !mwModel) return;
  const R = d.total_rows, C = d.total_cols;
  const oneD = d.shape.length < 2;
  const shapeLine = oneD
    ? `1 row &times; ${mwCommas(C)} columns = <b>${mwCommas(d.count)}</b> numbers`
    : `${mwCommas(R)} rows &times; ${mwCommas(C)} columns = <b>${mwCommas(d.count)}</b> numbers` +
      (d.shape.length > 2 ? ` <span class="mw-soft">(first slice of ${d.shape.join(" × ")})</span>` : "");
  let h = `<h3 class="mw-tname">${esc(d.name)}</h3><div class="mw-desc">${esc(mwDescribe(d.name, C))}</div>`;
  const hasCodes = !!d.codes;
  if (!hasCodes) mwAsCodes = false;
  const showCodes = hasCodes && (mwAsCodes || !d.values);
  h += `<div class="mw-bar2"><span class="mw-shape">${shapeLine}</span>${uiBadge("stored as " + esc(d.type), "value")}`;
  if (hasCodes) h += `<label class="mw-toggle"><input type="checkbox" ${showCodes ? "checked" : ""} ${d.values ? "" : "disabled"} onchange="mwAsCodes=this.checked;mwRenderTensor()">show the codes the file really stores</label>`;
  if (showCodes) h += `<span class="mw-legend">0 <i class="codes"></i> ${d.code_levels - 1}</span>`;
  else if (d.values) h += `<span class="mw-legend">negative <i class="signs"></i> positive</span>`;
  h += `</div>`;
  const grid = showCodes ? d.codes : d.values;
  if (grid){
    let max = 0;
    if (!showCodes) for (const row of grid) for (const v of row) if (v !== null && Math.abs(v) > max) max = Math.abs(v);
    // The corner, a gap, then the far edge: the last rows and columns of the
    // whole table, so the page shows how far the table really goes.
    const rid = d.row_ids || grid.map((_, i) => i), cid = d.col_ids || grid[0].map((_, i) => i);
    const cgap = cid.findIndex((c, i) => i > 0 && c !== cid[i - 1] + 1), rgap = rid.findIndex((r, i) => i > 0 && r !== rid[i - 1] + 1);
    const cell = v => showCodes ? `<td style="${mwCodeStyle(v, d.code_levels)}">${v}</td>`
      : `<td style="${mwCellStyle(v, max)}">${v === null ? "n/a" : v.toFixed(4)}</td>`;
    const gapTd = `<td class="mw-gap" aria-hidden="true">&hellip;</td>`;
    const line = (cells, lead) => `<tr>${lead}` + cells.map((x, i) => (i === cgap ? gapTd : "") + x).join("") + `</tr>`;
    h += `<div class="mw-grid-wrap"><table class="mw-grid${showCodes ? " codes" : ""}"><thead>` +
      line(cid.map(c => `<th>${mwCommas(c)}</th>`), `<th class="r"></th>`) + `</thead><tbody>` +
      grid.map((row, i) => (i === rgap ? line(cid.map(() => `<td class="mw-gap" aria-hidden="true">&#8942;</td>`), `<th class="r mw-gap">&#8942;</th>`) : "") +
        line(row.map(cell), `<th class="r">${mwCommas(rid[i])}</th>`)).join("") +
      `</tbody></table></div>`;
    h += `<p class="mw-meaning">One table is one grid of numbers. This model is <b>${mwCommas(mwModel.totals.tensor_count)}</b> of them.</p>`;
    if (!showCodes) h += `<p>${uiLink("Watch these tables run a prompt &rarr;", "#model/run")}</p>`;
    h += `<p class="mw-soft">Showing the top-left corner and the last rows and columns of <b>${mwCommas(R)} &times; ${mwCommas(C)}</b>. The dots stand for everything in between.</p>`;
    if (showCodes && !d.values) h += uiNotice("warn", "These are the raw stored codes, not decoded numbers.");
    else if (showCodes) h += `<p class="mw-soft">To save space the file keeps each number as one of only <b>${d.code_levels} levels</b> (0 to ${d.code_levels - 1}), plus a scale for each small group. That is how a ${(mwModel.totals.file_size / 1e9).toFixed(1)} GB file holds ${mwShort(mwModel.totals.total_weights)} numbers.</p>`;
  } else {
    h += uiNotice("note", esc(d.note || "No numbers available for this table."));
  }
  mwEl("mw-tensor").innerHTML = h;
}
async function mwSelectTensor(name){
  mwCurrent = name;
  document.querySelectorAll("#mw-list .mw-row").forEach(b => b.classList.toggle("on", b.dataset.name === name));
  mwRenderWhere();
  const id = ++mwReq;
  try {
    const d = await mwGet("tensor", {name: mwModel.name, tensor: name, rows: 9, cols: 9, tail: 2});
    if (id !== mwReq) return;
    mwTensor = d; mwRenderTensor();
  } catch (e){ if (id === mwReq) mwEl("mw-tensor").innerHTML = uiNotice("failed", esc(e.message)); }
}
// The file keeps each token's bytes in the GPT-2 display alphabet: a byte
// that prints is itself, and the 68 that do not (controls, the space, 127 to
// 160, 173) are drawn as U+0100 onwards, so a space reads "Ġ" and Chinese
// reads as accented Latin letters. This turns a token back into its bytes;
// null means the token is not in that alphabet and is shown as it is stored.
const MW_GPT2_HIDDEN = [...Array(33).keys(), ...Array.from({length: 34}, (_, i) => 127 + i), 173];
function mwTokBytes(text){
  const out = [];
  for (const ch of text){
    const c = ch.codePointAt(0);
    if (c < 256) out.push(c);
    else if (c - 256 < MW_GPT2_HIDDEN.length) out.push(MW_GPT2_HIDDEN[c - 256]);
    else return null;
  }
  return out;
}
// One token as a chip: its id, then its real text. A token that is only a
// piece of a multi-byte character has no text of its own, so its bytes show.
function mwTokChip(t){
  const bytes = mwModel.metadata.tokenizer === "gpt2" ? mwTokBytes(t.text) : null;
  let p = bytes ? mwPieceLabel(bytes, t.text) : {text: mwVisible(t.text), hex: false}, why = "part of a character";
  // A control byte has nothing to draw either: show its number, not a blank.
  if (bytes && !p.hex && /[\x00-\x1f\x7f]/.test(mwStrict.decode(new Uint8Array(bytes)).replace(/[\n\t\r]/g, ""))){
    p = {text: bytes.map(b => b.toString(16).toUpperCase().padStart(2, "0")).join(" "), hex: true}; why = "a control byte, not text";
  }
  return `<span class="mw-tok${p.hex ? " mw-tok-hex" : ""}${t.id === mwTokMark ? " on" : ""}"${p.hex ? ` title="${why}"` : ""}><i>${t.id}</i>${esc(p.hex ? p.text.replace(/^bytes /, "") : p.text)}</span>`;
}
let mwTokMark = -1;
async function mwLoadTokens(){
  if (!mwModel || !mwEl("mw-tstart")) return;
  const start = Math.max(0, parseInt(mwEl("mw-tstart").value, 10) || 0);
  try {
    const d = await mwGet("tokens", {name: mwModel.name, start, count: MW_TOKENS_PER_PAGE});
    mwEl("mw-tstart").value = d.start;
    mwEl("mw-vocab-l").textContent = mwCommas(d.total) + " tokens. The number is the token's id: its row in the way-in table. A token can be a word, a piece of a word, a Chinese character or word, punctuation or a bit of code. ␣ is a space, ↵ is a new line.";
    mwEl("mw-tokens").innerHTML = d.tokens.map(mwTokChip).join("") ||
      `<span class="mw-soft">This file has no token list.</span>`;
  } catch (e){ mwEl("mw-tokens").innerHTML = `<span class="mw-soft">${esc(e.message)}</span>`; }
}
// Three real tokens to jump to, looked up in this model's own vocabulary:
// for each kind, the first text on its list that is one whole token here.
const MW_EXAMPLES = [["an English word", [" Paris", " the"]], ["Chinese", ["你好", "中国", "的"]], ["code", ["();\n", " def", " return"]]];
async function mwLoadExamples(){
  const box = mwEl("mw-vocab-ex"), name = mwModel && mwModel.name;
  if (!box || !name) return;
  box.innerHTML = "";
  const first = async texts => {
    for (const text of texts){
      const r = await mwGet("token_find", {name, text}).catch(() => null);
      if (r && r.id !== null && r.id !== undefined) return r;
    }
    return null;
  };
  const found = await Promise.all(MW_EXAMPLES.map(([, texts]) => first(texts)));
  if (!mwModel || mwModel.name !== name || !found.some(Boolean)) return;
  box.innerHTML = `<span class="lbl-mono">examples</span>` + found.map((r, i) => r
    ? uiButton(`${MW_EXAMPLES[i][0]}: <code>${esc(mwVisible(r.text))}</code>`, {size: "sm", onclick: `mwJumpToken(${r.id})`, title: "Jump to token " + r.id}) : "").join("");
}
// Show the page of the vocabulary that holds this token, and mark it.
function mwJumpToken(id){
  mwTokMark = id;
  mwEl("mw-tstart").value = Math.max(0, id - 4);
  mwLoadTokens();
}
function mwPageTokens(dir){
  const s = mwEl("mw-tstart");
  s.value = Math.max(0, (parseInt(s.value, 10) || 0) + dir * MW_TOKENS_PER_PAGE);
  mwLoadTokens();
}
async function mwLoadModel(name){
  if (!mwEl("mw")) return;
  mwEl("mw-tensor").innerHTML = `<p class="mw-soft">Reading the file header&hellip;</p>`;
  mwEl("mw-list").innerHTML = "";
  try { mwModel = await mwGet("model", {name}); }
  catch (e){ mwEl("mw-tensor").innerHTML = uiNotice("failed", esc(e.message)); return; }
  mwFillPicker();
  mwBlockShown = 0;
  mwCurrent = (mwModel.tensors.find(x => x.name === "blk.0.attn_q.weight") || mwModel.tensors.find(x => x.name === "token_embd.weight") || mwModel.tensors[0] || {}).name || null;
  mwTensor = null; mwAsCodes = false; mwEl("mw-q").value = "";
  mwRenderFacts(); mwRenderList(); mwRenderWhere();
  if (mwCurrent) mwSelectTensor(mwCurrent);
  mwTokMark = -1; mwLoadTokens(); mwLoadExamples();
  mwResetCaps(); mwResetRun(); mwBuildStack(); mwPollPs();
  mwLoadThink(name);
}

/* ------------------------------------------------------------ 2. press enter */
const mwStrict = new TextDecoder("utf-8", {fatal: true});
const MW_WS = {" ": "␣", "\n": "↵", "\t": "⇥", "\r": "␍"};
const mwVisible = s => s.replace(/[ \n\t\r]/g, c => MW_WS[c]);
// A piece as it should be read on screen. A piece that is only part of a
// multi-byte character shows as its raw bytes, not as a guessed letter.
function mwPieceLabel(bytes, fallback){
  if (!bytes || !bytes.length) return {text: fallback ? mwVisible(fallback) : "∅", hex: false};
  try { return {text: mwVisible(mwStrict.decode(new Uint8Array(bytes))), hex: false}; }
  catch (_){ return {text: "bytes " + bytes.map(b => b.toString(16).toUpperCase().padStart(2, "0")).join(" "), hex: true}; }
}
const mwSameBytes = (a, b) => a && b && a.length === b.length && a.every((x, i) => x === b[i]);
function mwPct(logprob){
  const p = Math.exp(logprob) * 100;
  if (p >= 99.995) return "100%";
  if (p >= 10) return p.toFixed(1) + "%";
  if (p >= 0.01) return p.toFixed(2) + "%";
  return "<0.01%";
}

let mwRun = null, mwCursor = -1, mwMode = "slow", mwTimer = null, mwAborter = null, mwLastPlay = "slow";
// One pass is the five stations lighting in order for the piece under the
// cursor. mwPhase 0..4 is the station lit now; candidates show from 3, the
// pick lands at 4.
let mwPhase = 4, mwPassTimers = [];
const mwStations = () => [...document.querySelectorAll("#mw-stations .mw-st")];
// What each station does, in one sentence. All five stay on screen and the
// lit one is marked, so nothing has to be read while it moves.
function mwCaptions(){
  const m = (mwModel && mwModel.metadata) || {}, n = v => typeof v === "number" ? "<b>" + mwCommas(v) + "</b>" : esc(tr("many"));
  return [
    esc(tr("Your sentence is cut into tokens: words and pieces of words.")),
    tr("Each token is swapped for its row of {n} numbers.", {n: n(m.embedding_length)}),
    tr("Those numbers pass through {n} blocks of tables, one after another. This is the model's whole job.", {n: n(m.block_count)}),
    tr("The last table scores every one of the {n} tokens it knows. These are the top five.", {n: n(m.vocab_size)}),
    esc(tr("One is picked and added to the sentence. Then it all runs again for the next token.")),
  ];
}
function mwLight(i){
  mwStations().forEach((el, k) => el.classList.toggle("lit", k === i));
  const c = mwEl("mw-caps");
  if (!c) return;
  if (!c.children.length) c.innerHTML = mwCaptions().map(t => `<li>${t}</li>`).join("");
  [...c.children].forEach((li, k) => li.classList.toggle("on", k === i));
}
// The captions quote the model's own sizes, so a new model redraws them.
function mwResetCaps(){ const c = mwEl("mw-caps"); if (c) c.innerHTML = ""; }
function mwStopPass(){ mwPassTimers.forEach(clearTimeout); mwPassTimers = []; const st = mwEl("mw-stations"); if (st) st.classList.remove("tick"); }
function mwStartPass(dur){
  mwStopPass();
  const st = mwEl("mw-stations");
  if (!st) return;
  const n = (mwModel && mwModel.metadata.block_count) || 36;
  st.style.setProperty("--mw-per", (dur * 0.34 / (n + 8)).toFixed(1) + "ms");
  mwPhase = 0; mwRender2(); mwLight(0);
  const at = (f, fn) => mwPassTimers.push(setTimeout(fn, dur * f));
  at(0.13, () => mwLight(1));
  at(0.26, () => { mwLight(2); void st.offsetWidth; st.classList.add("tick"); });
  at(0.62, () => { mwPhase = 3; mwRender2(); mwLight(3); });
  at(0.82, () => { mwPhase = 4; mwRender2(); mwLight(4); const c = mwEl("mw-chosen"); if (c) c.classList.add("in"); mwPassTimers = []; });
}
function mwRest(){
  mwStopPass(); mwPhase = 4; mwRender2();
  mwLight(mwCursor >= 0 && !(mwMode === "live" && (mwRun.streaming || mwTimer)) ? 4 : -1);
}
function mwNewRun(prompt){ return {prompt, tokens: [], final: null, streaming: false, error: ""}; }
function mwResetRun(){
  if (mwAborter) mwAborter.abort();
  clearTimeout(mwTimer); mwTimer = null;
  mwRun = mwNewRun(""); mwCursor = -1;
  mwRest();
}
function mwBuildStack(){
  const n = (mwModel && mwModel.metadata.block_count) || 0;
  if (!mwEl("mw-stack")) return;
  mwEl("mw-s-blocks-l").textContent = n ? tr("3 · {n} blocks", {n}) : tr("3 · blocks");
  const h = 252, pitch = n ? h / n : h, bh = Math.max(1.5, pitch - 2);
  let s = "";
  for (let i = 0; i < n; i++) s += `<rect style="--i:${i}" x="1" y="${(i * pitch + 1).toFixed(2)}" width="118" height="${bh.toFixed(2)}" rx="1.5"/>`;
  mwEl("mw-stack").innerHTML = s;
}
function mwRender2(){
  if (!mwRun || !mwEl("mw-stations")) return;
  const toks = mwRun.tokens, n = toks.length, f = mwRun.final;
  const live = mwMode === "live" && (mwRun.streaming || mwTimer);
  mwEl("mw-stations").classList.toggle("busy", !!live);
  const shown = mwPhase >= 4 ? mwCursor : mwCursor - 1;   // last piece already in the sentence

  mwEl("mw-s-text").textContent = mwRun.prompt || mwEl("mw-prompt").value;
  mwEl("mw-s-pieces").textContent = f ? mwCommas(f.prompt_eval_count) : "–";
  mwEl("mw-s-sq").innerHTML = f && f.prompt_eval_count <= 120 ? "<i></i>".repeat(f.prompt_eval_count) : "";

  const t = mwCursor >= 0 && mwPhase >= 3 ? toks[mwCursor] : null;
  let rows = [];
  if (t){
    rows = t.top.slice(0, 5).map(c => ({...c, pick: mwPhase >= 4 && mwSameBytes(c.bytes, t.bytes)}));
    if (mwPhase >= 4 && !rows.some(r => r.pick)) rows.push({bytes: t.bytes, token: t.token, logprob: t.logprob, pick: true});
  }
  let h = "";
  for (let i = 0; i < Math.max(5, rows.length); i++){
    const r = rows[i];
    if (!r){ h += `<div class="mw-cand empty"><span class="t">&nbsp;</span><span class="track"></span><span class="p">&ndash;</span></div>`; continue; }
    const L = mwPieceLabel(r.bytes, r.token), has = typeof r.logprob === "number";
    h += `<div class="mw-cand${r.pick ? " pick" : ""}"><span class="t${L.hex ? " hex" : ""}">${esc(L.text)}</span>` +
      `<span class="track"><i style="width:${has ? (Math.exp(r.logprob) * 100).toFixed(3) : 0}%"></i></span>` +
      `<span class="p">${has ? mwPct(r.logprob) : "&ndash;"}</span></div>`;
  }
  mwEl("mw-cands").innerHTML = h;
  const ch = mwEl("mw-chosen");
  if (t && mwPhase >= 4){
    const L = mwPieceLabel(t.bytes, t.token);
    ch.textContent = L.text; ch.className = "mw-chosen" + (L.hex || L.text.length > 9 ? " long" : "");
    mwEl("mw-chosen-p").textContent = typeof t.logprob === "number" ? mwPct(t.logprob) : "";
  } else { ch.innerHTML = "&ndash;"; ch.className = "mw-chosen none"; mwEl("mw-chosen-p").innerHTML = "&nbsp;"; }

  // the answer so far: the picked pieces' bytes, decoded as one stream
  const dec = new TextDecoder("utf-8");
  // Two lines, each named: a chat model often starts its answer by repeating
  // the question, and unlabelled that reads as the page printing it twice.
  let a = mwRun.prompt ? `<span class="who">${esc(tr("you typed"))}</span><span class="pr">${esc(mwRun.prompt)}</span>\n<span class="who">${esc(tr("the model wrote"))}</span>` : "";
  for (let i = 0; i <= shown && i < n; i++){
    const piece = dec.decode(new Uint8Array(toks[i].bytes), {stream: true});
    if (i === shown) a += `<span class="cur">${esc(piece).replace(/\n/g, '<span class="ws">↵</span>\n') || "&nbsp;"}</span>`;
    else a += esc(piece);
  }
  const ans = mwEl("mw-answer");
  ans.innerHTML = a;
  const cur = ans.querySelector(".cur");
  if (cur){ const top = cur.offsetTop - ans.offsetTop; if (top + cur.offsetHeight > ans.scrollTop + ans.clientHeight - 10 || top < ans.scrollTop) ans.scrollTop = top - 20; }

  const sc = mwEl("mw-scrub");
  sc.max = Math.max(0, n - 1); sc.value = Math.max(0, mwCursor); sc.disabled = n < 2;
  mwEl("mw-pos").textContent = (mwCursor + 1) + " / " + n;
  mwEl("mw-c-loops").textContent = mwCommas(shown + 1);
  const extra = f && f.eval_count > n ? " (+" + (f.eval_count - n) + " end token)" : "";
  mwEl("mw-c-loops-l").textContent = "loops so far" + (n ? " of " + mwCommas(n) + extra : "") + (mwRun.streaming ? " …" : "");
  const sec = (ns, d) => (ns / 1e9).toFixed(d) + "<small>s</small>";
  mwEl("mw-c-tps").innerHTML = f && f.eval_duration ? (f.eval_count / f.eval_duration * 1e9).toFixed(1) : "&ndash;";
  mwEl("mw-c-prompt").textContent = f ? mwCommas(f.prompt_eval_count) : "–";
  mwEl("mw-c-total").innerHTML = f ? sec(f.total_duration, 2) : "&ndash;";
  mwEl("mw-c-load").innerHTML = f ? sec(f.load_duration || 0, 2) : "&ndash;";
  mwEl("mw-run-err").innerHTML = mwRun.error ? uiNotice("failed", esc(mwRun.error)) : "";
  const play = mwMode === "pause" ? mwLastPlay : mwMode;
  document.querySelectorAll(".mw-m-live").forEach(b => { b.classList.toggle("on", play === "live"); b.setAttribute("aria-pressed", String(play === "live")); });
  document.querySelectorAll(".mw-m-slow").forEach(b => { b.classList.toggle("on", play === "slow"); b.setAttribute("aria-pressed", String(play === "slow")); });
  if (mwEl("mw-speed")) mwEl("mw-speed").disabled = play !== "slow";
  document.querySelectorAll(".mw-m-pause").forEach(b => b.classList.toggle("on", mwMode === "pause"));
  mwEl("mw-run-l").textContent = mwRun.streaming ? tr("Stop") : tr("Run");
}

// Playback: the whole stream is recorded, and the cursor says which loop is on screen.
function mwSpeed(){ return Number((mwEl("mw-speed") || {}).value || 1500); }
function mwSlowTick(){
  mwTimer = null;
  if (mwCursor < mwRun.tokens.length - 1){ mwCursor++; mwStartPass(mwSpeed() * 0.9); }
  mwSchedule();
}
function mwLiveTick(){ mwTimer = null; mwCursor++; mwSchedule(); mwRest(); }
function mwSchedule(){
  clearTimeout(mwTimer); mwTimer = null;
  const toks = mwRun.tokens;
  if (mwMode === "slow"){
    if (mwCursor >= toks.length - 1 && !mwRun.streaming) return;
    mwTimer = setTimeout(mwSlowTick, mwCursor < 0 ? 150 : mwSpeed());
  } else if (mwMode === "live" && !mwRun.streaming && mwCursor < toks.length - 1){
    // replay at the speed it really arrived
    const gap = mwCursor >= 0 ? toks[mwCursor + 1].at - toks[mwCursor].at : 0;
    mwTimer = setTimeout(mwLiveTick, gap > 0 ? gap : 0);
  }
}
function mwSetMode(m){
  mwMode = m;
  const end = mwRun.tokens.length - 1;
  if (m !== "pause" && !mwRun.streaming && mwCursor >= end && end >= 0) mwCursor = -1;   // replay from the start
  if (m === "live" && mwRun.streaming) mwCursor = end;
  mwSchedule(); mwRest();
}
function mwTogglePause(){ if (mwMode === "pause") mwSetMode(mwLastPlay); else { mwLastPlay = mwMode; mwSetMode("pause"); } }
function mwStep(d){
  if (mwMode !== "pause") mwLastPlay = mwMode;
  mwMode = "pause"; clearTimeout(mwTimer); mwTimer = null;
  const c = Math.max(-1, Math.min(mwRun.tokens.length - 1, mwCursor + d));
  const moved = c !== mwCursor; mwCursor = c;
  if (moved && d > 0) mwStartPass(650); else mwRest();
}
function mwScrub(v){
  if (mwMode !== "pause") mwLastPlay = mwMode;
  mwMode = "pause"; clearTimeout(mwTimer); mwTimer = null; mwCursor = Number(v); mwRest();
}
function mwStationClick(e){ const el = e.target.closest(".mw-st"); if (el && !mwPassTimers.length) mwLight(mwStations().indexOf(el)); }
function mwPromptInput(){ if (mwRun && !mwRun.tokens.length && !mwRun.streaming) mwEl("mw-s-text").textContent = mwEl("mw-prompt").value; }

async function mwStartRun(){
  if (mwRun && mwRun.streaming){ mwAborter.abort(); return; }
  const prompt = mwEl("mw-prompt").value;
  if (!prompt.trim() || !mwModel) return;
  mwEl("mw-prompt").blur();
  clearTimeout(mwTimer); mwTimer = null;
  const me = mwRun = mwNewRun(prompt); mwCursor = -1; mwRun.streaming = true;
  mwLoadShowStart();
  if (mwMode === "pause") mwMode = mwLastPlay;
  mwAborter = new AbortController();
  mwRest(); mwSchedule();
  try {
    const r = await fetch("/api/weights/do", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action: "run", model: mwModel.name, prompt, think: mwThinkOn()}), signal: mwAborter.signal});
    if (!r.ok){ let m = r.statusText; try { m = (await r.json()).error || m; } catch (_){} throw new Error(m); }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;){
      const {value, done} = await reader.read();
      if (done) break;
      buf += dec.decode(value, {stream: true});
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0){
        const line = buf.slice(0, nl).trim(); buf = buf.slice(nl + 1);
        if (line) mwOnChunk(me, JSON.parse(line));
      }
    }
    if (buf.trim()) mwOnChunk(me, JSON.parse(buf));
  } catch (e){
    if (e.name !== "AbortError") me.error = "Could not run: " + e.message;
  }
  me.streaming = false;
  if (mwLoadShow) mwLoadShowEnd(false);
  if (mwRun === me){ if (mwMode === "live"){ mwCursor = me.tokens.length - 1; mwRest(); } else mwRender2(); mwSchedule(); }
}
function mwOnChunk(me, j){
  if (mwLoadShow) mwLoadShowEnd(true);
  if (j.done && j.load_duration && j.model) try { localStorage.setItem("mwLoadMs:" + j.model, String(Math.round(j.load_duration / 1e6))); } catch (_){}
  if (j.error){ me.error = String(j.error); return; }
  const at = performance.now();
  const lps = j.logprobs || [];
  if (lps.length){
    for (const lp of lps) me.tokens.push({token: lp.token, bytes: lp.bytes || Array.from(new TextEncoder().encode(lp.token || "")),
      logprob: lp.logprob, top: lp.top_logprobs || [], at});
  } else if (j.response){   // a model that reports no candidates: the text only
    me.tokens.push({token: j.response, bytes: Array.from(new TextEncoder().encode(j.response)), logprob: null, top: [], at});
  }
  if (j.done){
    me.final = j;
    if (j.eval_count && j.eval_duration){ mwLastTps = {tps: j.eval_count / j.eval_duration * 1e9, n: j.eval_count, model: j.model}; mwRenderMem(); }
  }
  if (mwRun !== me || !mwEl("mw-stations")) return;
  if (mwMode === "live") mwCursor = me.tokens.length - 1;
  if (mwMode === "live" || j.done) mwRender2();
  else { mwEl("mw-pos").textContent = (mwCursor + 1) + " / " + me.tokens.length; mwEl("mw-scrub").max = me.tokens.length - 1; mwEl("mw-scrub").disabled = false; }
}

/* ------------------------------------------------------------ 3. where it lives */
// One line at the top of Run: is the model in memory, how much it holds,
// when Ollama will unload it, and the last measured speed.
function mwRenderMem(){
  const el = mwEl("mw-status-t");
  if (!el || !mwModel) return;
  const total = mwMachine && mwMachine.memory_bytes;
  const m = mwPs ? (mwPs.models || []).find(x => x.name === mwModel.name || x.model === mwModel.name) : null;
  const parts = [];
  const ld = mwLoadShow && !m ? mwLoadShowNow() : null;
  if (mwPsErr) parts.push(tr("Ollama is not running"));
  else if (ld) parts.push(tr("loading into memory: {cur} of {total} GB", {cur: (ld.bytes / MW_GIB).toFixed(1), total: (ld.target / MW_GIB).toFixed(1)}));
  else if (!m) parts.push(tr("not in memory: a run loads it, which takes a few seconds"));
  else {
    parts.push(total
      ? tr("in memory: {cur} of {total} GB", {cur: (m.size / MW_GIB).toFixed(1), total: (total / MW_GIB).toFixed(0)})
      : tr("in memory: {cur} GB", {cur: (m.size / MW_GIB).toFixed(1)}));
    const left = Date.parse(m.expires_at) - Date.now();
    if (Number.isFinite(left)){
      if (left > 864e5) parts.push(tr("stays loaded"));
      else if (left > 0){ const sec = Math.ceil(left / 1000); parts.push(tr("unloads in {time}", {time: Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0")})); }
      else parts.push(tr("unloading…"));
    }
  }
  if (mwLastTps) parts.push(tr("{tps} tokens/s", {tps: mwLastTps.tps.toFixed(1)}));
  el.innerHTML = `<b>${esc(mwModel.name)}</b>` + parts.map(t => `<span>${esc(t)}</span>`).join("");
  // the bar is this computer's memory, one segment per sixteenth; the amber part is the model
  const bar = mwEl("mw-membar");
  if (bar){
    bar.classList.toggle("loading", !!ld);
    bar.firstElementChild.style.width = ld && total ? Math.min(100, 100 * ld.bytes / total).toFixed(2) + "%"
      : m && total ? Math.min(100, 100 * m.size / total).toFixed(2) + "%" : "0";
  }
  if (mwEl("mw-memtotal")) mwEl("mw-memtotal").textContent = total ? (total / MW_GIB).toFixed(0) + " GB" : "";
}
async function mwPollPs(background){
  if (!mwEl("mw")) return;
  try { mwPs = await mwGet("ps", null, background); mwPsErr = ""; } catch (e){ mwPsErr = e.message; }
  mwRenderMem();
}
// The two timers' callbacks. A timer's request is a poll, not a person, so it
// is marked as background; leaving the page stops both.
function mwPsTick(){ if (mwEl("mw")) mwPollPs(true); else mwStopPolling(); }
function mwMemTick(){ if (mwTab === "run" && mwEl("mw")) mwRenderMem(); }
// Polls only while this page is open: Ollama every 2s for what is loaded,
// and the countdown four times a second while "Where it lives" shows.
function mwStartPolling(){
  if (mwPsTimer) return;
  mwPollPs();
  mwPsTimer = setInterval(mwPsTick, 2000);
  mwMemTimer = setInterval(mwMemTick, 250);
}
function mwStopPolling(){ clearInterval(mwPsTimer); clearInterval(mwMemTimer); mwPsTimer = mwMemTimer = null; }

// Keys while the Model page is open: 1 2 3 switch tabs; on Press Enter the
// arrows step, space pauses and Enter runs.
document.addEventListener("keydown", e => {
  if (!mwEl("mw") || e.metaKey || e.ctrlKey || e.altKey) return;
  const t = e.target;
  if (/^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName) && t.type !== "range") return;
  if (t.closest && t.closest("#dock")) return;
  if (e.key === "1" || e.key === "2"){ location.hash = "#model/" + MW_TABS[Number(e.key) - 1][0]; e.preventDefault(); return; }
  if (mwTab !== "run") return;
  if (e.key === "ArrowRight"){ mwStep(1); e.preventDefault(); }
  else if (e.key === "ArrowLeft"){ mwStep(-1); e.preventDefault(); }
  else if (e.key === " "){ mwTogglePause(); e.preventDefault(); }
  else if (e.key === "Enter"){ mwStartRun(); e.preventDefault(); }
});

// Open the Mac's Terminal on the same prompt, run by Ollama itself.
async function mwOpenTerminal(){
  if (!mwModel) return;
  try {
    const r = await fetch("/api/weights/do", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({action: "terminal", model: mwModel.name, prompt: mwEl("mw-prompt").value, think: mwThinkOn()})});
    if (!r.ok){ let m = r.statusText; try { m = (await r.json()).error || m; } catch (_){} throw new Error(m); }
  } catch (e){ mwEl("mw-run-err").innerHTML = uiNotice("failed", esc("Could not open Terminal: " + (e.message || String(e)))); }
}

// Thinking: a switch beside Run. Off by default; on and fixed for a model that
// thinks whatever it is asked; off and fixed for a model that cannot think.
let mwThinkCaps = null, mwThinkWant = false;
function mwThinkOn(){ return !!(mwThinkCaps && mwThinkCaps.can && (mwThinkCaps.locked || mwThinkWant)); }
function mwRenderThink(){
  const b = mwEl("mw-think"); if (!b) return;
  const c = mwThinkCaps || {can: false, locked: false}, on = mwThinkOn();
  b.setAttribute("aria-checked", String(on));
  b.disabled = !c.can || c.locked;
  mwEl("mw-think-l").textContent = !c.can ? tr("off: this model cannot think") : c.locked ? tr("on: this model always thinks") : on ? tr("on") : tr("off");
  b.title = !c.can ? tr("This model cannot think before it answers")
    : c.locked ? tr("This model always thinks before it answers; it cannot be turned off")
    : tr("Let the model think before it answers");
}
async function mwLoadThink(name){
  mwThinkCaps = null; mwThinkWant = false; mwRenderThink();
  try { const c = await mwGet("thinking", {name}); if (mwModel && mwModel.name === name){ mwThinkCaps = c; mwRenderThink(); } } catch (_){}
}
function mwToggleThink(){ mwThinkWant = !mwThinkWant; mwRenderThink(); }

// Speed is a setting chosen before Run. Changing it mid-run takes effect at
// once; changing it after a run has finished does not replay the run.
function mwPickSpeed(m){
  const end = mwRun.tokens.length - 1;
  if (mwRun.streaming || (mwCursor < end && mwMode !== "pause")) return mwSetMode(m);
  mwLastPlay = m; if (mwMode !== "pause" || mwCursor >= end) mwMode = m;
  clearTimeout(mwTimer); mwTimer = null; mwRest();
}

// Loading show. A run on a model that is not in memory first reads the whole
// file into memory; Ollama reports no progress for that, so the bar fills on
// an estimate (the last measured load time for this model, else about a
// second per gigabyte) and stops short until the first token proves it is in.
let mwLoadShow = null, mwLoadRaf = 0;
function mwLoadShowStart(){
  const inMem = mwPs && (mwPs.models || []).some(x => x.name === mwModel.name || x.model === mwModel.name);
  if (inMem || !mwModel || !mwModel.totals) return;
  const target = mwModel.totals.file_size;
  let est = 0; try { est = parseInt(localStorage.getItem("mwLoadMs:" + mwModel.name) || "0", 10) || 0; } catch (_){}
  mwLoadShow = {start: performance.now(), target, est: Math.max(1500, est || target / 1e9 * 1000)};
  const tick = () => { if (!mwLoadShow) return; mwRenderMem(); mwLoadRaf = requestAnimationFrame(tick); };
  tick();
}
function mwLoadShowNow(){
  const t = (performance.now() - mwLoadShow.start) / mwLoadShow.est;
  // straight to 90% over the estimate, then creeping, never reaching the end by itself
  const f = t < 1 ? 0.9 * t : 0.9 + 0.09 * (1 - Math.exp(-(t - 1)));
  return {bytes: mwLoadShow.target * f, target: mwLoadShow.target};
}
function mwLoadShowEnd(loaded){
  mwLoadShow = null; cancelAnimationFrame(mwLoadRaf);
  if (loaded) mwPollPs(); else mwRenderMem();
}
