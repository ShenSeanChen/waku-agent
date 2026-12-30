# Dashboard frontend — the map

Plain static files served as-is by `waku/ops/dashboard.py` (a stdlib HTTP
server). **No build step, no framework, no bundler, no dependencies.** Edit these
files to change the UI; edit `dashboard.py` to change the server/API.

- `index.html` — the shell (sidebar nav, `<main>`, chat dock) + the ordered
  `<script>` tags.
  One menu button in the page header (`#nav-open`) shows or hides the sidebar:
  beside the page or gone in a wide window, a drawer over the page below 768px
  (spec 048; `wireChrome` in `main.js`).
- `embed.html` — the chat column alone, served at `/embed/chat` for waku.one to
  frame (spec 008). It loads `util`, `lang`, `theme`, `ui`, `blocks`, `render`,
  `dock` and `embed.js`, which stands in for `main.js`.
- `style.css` — one flat file of rules; every value comes from the tokens in
  `design/` (see "Design system" below).
- `design/`, `fonts/` — the Waku Memory design system and its three fonts.
- `locales/` — lazy-loaded JSON translation packs (`zh-CN.json`, `ja.json`).
  English is the zero-fetch default; add a locale by adding one JSON file here
  and one entry in `LANGS` in `js/lang.js`.
- `js/` — the app, split by concern (below).

## The files (`js/`), in load order

They are **classic scripts sharing one global scope** — a `function`/`let`/`const`
in one file is visible to all the others. Order matters only in that **`main.js`
runs the bootstrap and must load last**.

| file | what lives here |
|------|-----------------|
| `util.js`    | `esc`, `tr` (translation lookup), markdown renderer, core globals (`D`, `editing`), `postJSON`, `reveal`, `stampSlots` |
| `lang.js`    | interface language switcher (`openLangMenu`, `setLang`, `applyStaticLang`, `applyDiagramLang`), stored as `waku-lang` and matched against `navigator.language` on first visit; lazy-loads `/static/locales/<id>.json` |
| `theme.js`   | the system / light / dark toggle (`cycleTheme`), stored as `waku-theme` like the Memory console |
| `memory.js`  | inline Memory / SOUL / skill editing actions |
| `models.js`  | `applyModel` (the one `/api/settings` writer), model picker / catalog / pins |
| `blocks.js`  | a research report's five fenced blocks (`waku-metrics`, `-chart`, `-compare`, `-timeline`, `-sources`) drawn as UI, with no label of their own (the report's heading names them) and a Copy for the raw JSON; `renderMarkdown` calls `reportBlock`, and anything it cannot read stays a code block. The bodies are model output: everything through `esc`, links only to http(s) |
| `render.js`  | formatters + chat card renderers (`stagesRow`/`teleFooter`, the turn receipt `receiptBlock`/`toggleReceipt`) + chatlog + streaming + `sendChat` (its `chatHeaders` sends embed.html's `data-waku-client` as `X-Waku-Client`, spec 117) |
| `diagram.js` | `archSVG` (the architecture chart) **and** its live animation (`STAGE`/`hot`/`pollEvents`) |
| `graph.js`   | graph workflows: data-driven topology chart (`graphSVG` from `d.graph.workflows`), the Overview panel (`graphPanel`), and `animateGraphStage` for `graph_*`/`route` events |
| `views.js`   | subtab/db helpers, SQL console, Memory/Tools sub-views, the Connections page (`connectionsGrid` draws `connections_page` from `/api/data`: `waku/ops/connections_page.py` decides every card's group, name, state and button, and the script decides none of it), the Tools page (read-only: its first row, `toolsConnected`, shows the logos of the connections that are set up, from `tools.connected`; each tool's `from` in `/api/data` names the connection it comes from, and each connection's group links to its card), the `VIEWS` router object |
| `observe.js` | the Observability page (spec 012): four cards that match and open its four tabs, Turns (a waterfall per turn: a story line, failures, then one grid on one time axis with a closed row per loop; `obsTurnBadges` is the slot for a turn's badges), Tools (by source; treg endpoints first, then the actions around them), Memory, Spend; and the Evals page (`#evals`). Both read `GET /api/observability` through `loadObservability`; `#ops` still opens Observability and `#observability/evals` lands on Evals |
| `compare.js` | the Model arena (`Arena` tab; internals keep the `compare` name) — race one message through several models at once |
| `model.js` | the LLM page (spec 046; the hash and the code keep the name `model`): how a model works, on your own computer. Two tabs from `/api/weights/` (`waku/ops/weights.py`): the model file as a map (`mwRenderWhere`: the whole model, then the clicked block's tables by what they do) and a 16 x 16 corner of one table (`mwRenderTensor`), and Run: one row saying whether the model is in memory, with a bar of the model's share (`mwRenderMem`), then one prompt with five boxes lit per token and its playback (`mwStartRun`, `mwSchedule`). It keeps its own state in `mw*` globals, so `render()` in `main.js` never rebuilds it on the 5s refresh; `mwLookInsideLine` is the Models page's "Look inside" line |
| `memorychoice.js` | the first-run Waku Memory question on Overview (spec 020): `memoryChoiceCard` and `chooseMemory`, which posts `{memory_mode}` to `/api/settings` once. Its own file because `setup.js` never posts |
| `waiting.js` | the "Waiting" card on Overview (spec 024): timers that have not fired, calls that wait for a yes, and messages that are queued or could not be sent, from `waiting` in `/api/data`; `cancelWaiting` posts one id to `/api/waiting/cancel` |
| `connectors.js` | the parts of the Connections page for a server a person connected (spec 025, moved from Tools by spec 030): the sign-in link while one waits, the dialog a card's Manage button opens (`openConnectorManage`: account, tool count, the writes switch, Remove), and the "Add a server by address" form under "For developers" (`addConnector` posts to `/api/connectors/add`, `removeConnector` to `/api/connectors/remove`); from `connectors` in `/api/data` |
| `hosted.js` | hosted Waku only (spec 030): `loadHostedSlack` asks the gateway's own `GET /hosted/slack` whether the person connected a workspace, `hostedSlackCard` turns the answer into the Slack card on Connections, and `hostedSlackLine` is the "Add Waku to Slack" line on Overview. Nothing here runs unless `/api/data` says `hosted` |
| `dock.js`    | chat sessions/history (`loadThreadInto`), model chip, stats toggle, the embedded chat's "..." menu |
| `main.js`    | `render`/`refresh` loop, resizers, voice, and the bootstrap (**loads last**) |
| `embed.js`   | `embed.html`'s bootstrap instead of `main.js`: the header's state from `/api/session?action=state`, the `postMessage` to the page that framed it, and the three messages it accepts back (`new-chat`; `theme`, applied but never stored; `ask`, a prompt id mapped to the frame's own fixed sentence, never free text) (**loads last there**) |

Data flows one way: `refresh()` (main.js) fetches `/api/data` into the global
`D`, then `render()` writes `VIEWS[hash](D)` into `#view`. Every mutation
(`applyModel`, `pinModel`, `saveFact`, …) calls `refresh()` when it's done.

## Rules that bite (read before editing)

- **Inline handlers need global names.** Buttons use `onclick="fn()"` in the
  HTML strings the JS generates. `fn` must stay a top-level name in some `js/`
  file. Rename/move a handler and forget its call sites → the button silently
  breaks. `test_static_assets.py` guards this.
- **`archSVG` is byte-frozen — do not rewrite the architecture chart.** It emits
  `data-node="…"`/`data-edge="…"` ids that the `STAGE` map (same file) drives the
  live animation from. If you ever change a node/edge id, change it in both
  places. (Both are in `diagram.js` precisely so they stay together.) Spec 016
  is the one change this rule has allowed: it redrew the LLM Ops panel only
  (Trace, Observability, Evals, Release, and the `e-release-loop` arrow back to
  the LOOP box), and `test_observability.py` pins a hash of everything before
  that panel.
- **The graph chart is data-driven — never hand-edit a topology.** `graphSVG`
  renders `Graph.describe()` served in `/api/data`, so the picture is provably
  what the engine runs (`test_graph_topology_payload.py` pins it). To change the
  chart's shape, change the workflow in `waku/graph/workflows/`. Graph ids are
  namespaced `g-<node>` / `g-<src>-<dst>` so they can never collide with archSVG's.
- **No build step / no framework / no new dependencies.** If you reach for one,
  stop — the whole point is that this reads and runs with nothing installed.
- **No emojis in UI** (project rule). Known pre-existing exception: the `★`/`☆`
  pin stars in `models.js` (typographic dingbats, not colour emoji) — left as-is.

## Design system

How the dashboard looks, the token rules and the `js/ui.js` primitives are in
[docs/context/design-system.md](../../../docs/context/design-system.md). Read it
before changing how anything looks.

## Verifying a change (no JS test runner exists)

Frontend logic is not unit-tested; verify in the browser preview:
`make dashboard` (or the preview tool) → hard-reload `localhost:7777` → click the
sidebar tabs and the chat dock → check the console shows **zero errors**. The
Python side (`dashboard.py` endpoints, `_thread_history`, pins, session resume)
*is* covered by `evals/deterministic/`.

**A running server does not pick up Python changes.** Static files here (`.js`,
`.css`, `index.html`) are read from disk on every request, so a hard-reload shows
them. But `dashboard.py` and everything it imports are held in memory — after
pulling or editing backend code, **restart `make dashboard`**, or the page renders
new markup against stale data (e.g. a new Settings panel that shows nothing because
the old route isn't sending its fields).
