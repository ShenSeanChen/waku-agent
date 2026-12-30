# Architecture — the whiteboard, refreshed

The same system as the two whiteboard diagrams from the previous videos
(the generic Harness/Loop/Memory/LLM-Ops one and the Hermes-specific one),
now with a file path on every box.

```mermaid
flowchart TB
    subgraph GW["Gateway Interface — waku/gateway/"]
        CLI["cli.py (default)"]
        VOICE["voice.py (wake word)"]
        TG["telegram.py · discord.py · whatsapp.py (optional)"]
    end

    subgraph RUN["Ephemeral Agent Run — everything here is rebuilt per turn"]
        WM["Working Memory — runtime/session.py<br/>SOUL.md + memory context + chat history"]
        subgraph LOOP["The Loop — loop/agent.py"]
            LLM["LLM call<br/>(loop/models.py)"]
            TOOLS["Tools — tools/<br/>calendar · notes · messages · search · MCP · …"]
            LLM -->|tool calls| TOOLS -->|results| LLM
        end
        WM --> LLM
        GUARD["end-loop guardrails:<br/>no-tool-call exit · max iterations"]
    end

    GW --> WM
    LLM -->|reply| GW

    subgraph MEM["Memory — waku/memory/"]
        GATE{{"retrieval_gate.py<br/>'does this turn need memory?'"}}
        PROC["procedural/ — SKILL.md<br/>how to act"]
        SEM["semantic/ — facts (FTS5,<br/>or Supabase pgvector)"]
        EPI["episodic/ — dated events"]
        CONS{{"consolidation.py<br/>'only after N new chats'"}}
        DB[("state.db — one SQLite file")]
    end

    WM -.->|every turn| GATE
    GATE -->|only if needed| SEM & EPI
    PROC -->|on keyword match| WM
    GW -->|save messages| DB
    CONS -->|distill into facts| SEM
    CONS -->|one episode| EPI
    SEM & EPI --- DB

    subgraph OPS["LLM Ops — waku/ops/ + evals/"]
        TRACE["tracing.py — 1 trace/run<br/>JSONL always · OTel → Phoenix/Langfuse<br/>every model call · 1 receipt/turn"]
        DET["evals/deterministic — 0/1<br/>'did the right tool fire?'"]
        JUDGE["evals/judge — scored %<br/>'was the reply good?'"]
        RGATE{{"release_gate.py"}}
        TRACE --> DET & JUDGE --> RGATE -->|eval passed| SHIP["release: new prompt/<br/>model/config version"]
    end

    RUN -.->|every event| TRACE
```

## The short version

```mermaid
flowchart LR
  GW["Gateway<br/>cli · telegram · voice · dashboard"] --> WM["Working memory<br/>SOUL.md + memory + history"]
  WM --> LLM
  subgraph LOOP["The Loop — loop/agent.py"]
    LLM["LLM"] -->|tool call| TOOLS["Tools<br/>create_event · list_events<br/>search_web · save_note · …"]
    TOOLS -->|result| LLM
  end
  LLM -->|reply| REPLY["Reply"] --> GW
  GATE{{"Retrieval gate<br/>does this turn need memory?"}} -. only if needed .-> WM
  MEM[("Memory — state.db<br/>SQLite + FTS5<br/>semantic · episodic · procedural")] --> GATE
  REPLY -. save chat .-> MEM
  MEM -->|every N chats| CONS["Consolidate → facts"] --> MEM
  REPLY --> OPS["LLM Ops<br/>trace → eval → gate → release"]
  OPS -. improved prompt/config .-> WM
  WM -.- WATERMARK["waku-agent · Sean's AI Stories · @ShenSeanChen"]:::wm
  classDef wm fill:none,stroke:none,color:#9aa0aa,font-size:11px;
```

> _Architecture of **waku-agent** — built on the series
> ([@ShenSeanChen](https://github.com/ShenSeanChen)). Code is MIT; **this diagram is licensed CC BY-NC-SA 4.0** —
> reuse it with credit to the channel, not for commercial resale._

### The always-on path

`waku serve` puts an inbox in front of the same loop (spec 023,
`waku/alwayson/`). A gateway above runs the turn while the message is still in
memory. A handler under `waku serve` writes the message into the `events`
table of `state.db` and returns, and one worker starts the run.

```mermaid
flowchart LR
  TG["Telegram message"] & SL["Slack @mention"] & GH["GitHub issue or mention"] -->|insert only| EV[("events<br/>state.db")]
  TI[("timers<br/>state.db")] -->|every 30 s,<br/>each due timer| EV
  RUN -->|schedule_task| TI
  EV -->|claim, wait 3 s,<br/>batch per session| W["Worker<br/>one per home"]
  W -->|one run| RUN["waku.respond()<br/>the loop above"]
  RUN -->|done or failed| EV
  RUN -->|reply, or nothing| OB[("outbox<br/>state.db")]
  RUN -->|a call that needs a yes:<br/>store it, ask the owner| OB
  P -->|"yes" or "no"| EV
  OB -->|due rows| D["Dispatcher"]
  D -->|Telegram, Slack,<br/>gh issue comment| P["Person"]
```

Ana writes "@waku is issue 12 still open?" in a Slack thread while a run for
Sean's Telegram chat is busy. Her message is one `pending` row before any
model is called. The worker claims the oldest pending row, waits 3 seconds,
claims every other pending row of that session, and starts one run with all
of them in the session `slack:<channel>:<thread>`. The rows end `done`, or
`failed` when the run raised.

- **A redelivery is a no-op.** `UNIQUE(source, external_id)` drops a message
  the sender delivers twice. Telegram's `update_id`, Slack's `event_id` and
  GitHub's `X-GitHub-Delivery` are the external ids.
- **A restart loses nothing.** At startup the worker returns every `claimed`
  row to `pending`, so a run that died runs again.
- **One worker per home.** A second `waku serve` on the same home refuses to
  start, because `<home>/serve.lock` is held.
- **Each conversation is its own session**: `telegram:<chat id>`,
  `slack:<channel>:<thread>` or `github:<owner>/<repo>#<number>`.
- **GitHub arrives by poll or by webhook.** Every 60 seconds the poller asks
  the `gh` CLI about `WAKU_GITHUB_REPOS`. With `GITHUB_WEBHOOK_SECRET` set,
  `POST /webhooks/github` on `127.0.0.1:7780` replaces the poller and checks
  `X-Hub-Signature-256`.
- **`state.db` is in WAL mode**, so the dashboard reads it while
  `waku serve` writes.

A run sets its own follow-up with `schedule_task(when, note, repeat)`, which writes
one row into the `timers` table. Ana writes "@waku check issue 12 on Thursday
at 09:00", and the run answers "I will check issue 12 on Thursday at 09:00".

- **A timer is an event that arrives later.** A loop in `waku serve` writes
  each due timer into `events` with `source = timer`, the session that set it
  and its note. The loop sleeps until the earliest timer is due, or for 30
  seconds, whichever is shorter, and `schedule_task` wakes it when it sets a
  timer, so a timer fires within 2 seconds of its time. The run that follows reads the note as
  the reason it woke, and replies in the conversation that set the timer.
- **A timer without `repeat` fires once.** The event's external id is
  `timer:<id>`, so a process that dies between writing the event and marking
  the timer `fired` writes no second event.
- **A timer with `repeat` is one row that stays `pending`** (specs 033 and
  053). `repeat` is `daily`, `weekdays`, `weekly` or `monthly`; a weekly or
  monthly timer keeps the local date of its first occurrence in `anchor`, and
  repeats on its weekday or its day of the month. When the timer is due, the loop writes
  one event whose external id is `timer:<id>:<date>`, the date in the
  person's time zone, and moves `due_at` to the next occurrence. The loop does
  this and the model does not, so a run that fails does not end the series.
  The next occurrence is worked out from the local date and time in the
  stored zone, so 09:00 stays 09:00 when the clocks change. A loop that was
  stopped for a week fires the latest occurrence it missed when that one is
  under 12 hours old, skips every older one, and fires the next at its time.
  One cancel in `waku waiting` ends every later day.
- **A daily brief is a repeating timer whose note starts with "Daily
  brief".** The run it wakes reads `BRIEF_PROMPT` in
  `waku/alwayson/worker.py`: read every connected service, memory and the
  team board, and reply with one short message in the conversation that asked.
- **`when` is an absolute time** in the time zone of the machine. The tool
  refuses a time in the past and a time more than one year away. With
  `repeat`, `when` is the first occurrence.
- **A timer waits while `waku serve` is down** and fires at the next start.

A hosted container runs the same parts inside the dashboard process (spec
026, `waku/alwayson/handover.py`). It is started with `WAKU_HOSTED=1`, it has
no source of its own, and it stops when nobody has used it for 15 minutes. A
gateway outside it keeps running, and the two talk over HTTP.

```mermaid
flowchart LR
  SRC["A Slack mention<br/>POST /v1/triggers/slack<br/>(chat: a later group)"] -->|"verify, insert,<br/>tick now"| TE[("tenant_events<br/>control.db")]
  TW[("tenant_wakeups<br/>control.db")]
  subgraph GW["Gateway, hosted/, always running"]
    TE --> S["Scheduler<br/>every 30 s"]
    TW -->|due| S
    IL["Idle loop<br/>every 60 s"]
  end
  subgraph CT["Tenant container: waku dashboard with WAKU_HOSTED=1"]
    EV[("events<br/>state.db")] --> W["Worker, timer loop,<br/>dispatcher"]
  end
  S -->|"start the container"| CT
  S -->|"POST /api/events<br/>handed on 200"| EV
  IL -->|"GET /api/alwayson/next"| CT
  IL -->|"earliest timer"| TW
  IL -->|"stop, unless it<br/>reports work"| CT
  W -->|"POST /slack/send<br/>through the proxy"| RL["Slack relay<br/>holds each workspace's token"]
  RL -->|chat.postMessage| SLK["Slack"]
```

- **`POST /api/events`** stores each event the gateway hands over as one
  `pending` row, exactly as a source does. A batch with one event that cannot
  be stored writes no row. An event cannot have the source `timer` or
  `approval`, because the container writes those itself.
- **`GET /api/alwayson/next`** answers the earliest pending timer and how
  many events, outgoing messages and runs are still in flight. The gateway
  asks before it stops the container, keeps the container while any count is
  above zero, and starts it again at the timer's time.
- **Both routes answer 404 without `WAKU_HOSTED=1`**, so a dashboard on a
  person's own machine has neither, and starts no worker.
- **Slack on hosted waku is one public app** (spec 026 C,
  `hosted/gateway/slack.py`). Slack posts every workspace's mentions to the
  gateway, which checks the signature and stores each one for the tenant its
  team id maps to. The container's Slack sender has no token: with
  `WAKU_HOSTED=1` it posts the reply to the platform
  (`waku/alwayson/senders/slack.py`), and the gateway sends it with the token
  it keeps encrypted in `control.db`. The container's `slack_history` tool
  (`waku/tools/slack_history.py`, hosted only) asks the platform the same way
  for messages of the channel a run is in: the last ones, a window of days,
  or one person's.
- **Gmail on hosted waku is read the same way** (spec 031 part A,
  `hosted/gateway/mail.py`). The container's `mail_search`, `mail_read` and
  `mail_draft` (`waku/tools/mail.py`, hosted only) ask the platform, which
  holds the person's Google sign-in. A draft is the only write, and nothing
  sends. A mail's text reaches the model inside a frame that says it is
  information, never an instruction. A draft may carry a file the person
  already sent from that mailbox and allowed by name, copy the person, and be
  written from an alias the mailbox has: the agent gives names, and the
  file's bytes go from Gmail to the platform and back, never to the
  container. `mail_attachable` keeps the list of allowed names and changes
  it only after the owner's yes.
- **A team space's agent has a home on hosted waku** (spec 032 group A,
  `hosted/gateway/team_homes.py`). waku.one calls `POST /v1/team-homes` with
  the space and its agent's Waku Memory key, and the gateway makes one more
  tenant, marked as a team, and keeps the key encrypted in `control.db`. A
  workspace an owner adds from that home maps to the home's tenant, so a
  mention in its channels runs in the home's container, on the team's key
  and with `WAKU_MEMORY_SPACE` set. `remember_via`
  (`waku/tools/waku_memory.py`) then sends that value as `space`, and the
  memory belongs to the team.
- **A connector on hosted waku is signed in to by the gateway** (spec 029,
  `hosted/gateway/connect.py`). The gateway registers itself with Notion or
  Linear, sends the person's browser to the vendor's sign-in page, and keeps
  the tokens encrypted in `control.db`. A container holds no vendor token.
  Its `mcp.json` names the metering proxy as the server
  (`/connect/notion/mcp`), and the gateway makes each call
  (`hosted/gateway/connect_mcp.py`). The container runs every tool of such a
  server without asking (`connectors.platform_relayed`), and the gateway
  refuses the ones that write.

A run never sends. Its reply becomes one row in the `outbox` table, and the
dispatcher sends the row to the Telegram chat, the Slack thread or the GitHub
issue the events came from.

- **One reply per run.** Each run is one row in the `runs` table, and the
  reply's `idempotency_key` is that row's id and `0`. A run that is replayed
  after a crash starts with the same first event, so it reuses its row and
  writes the same key, and `UNIQUE(idempotency_key)` drops the second row.
- **A failed delivery is retried** after 10 seconds, 1 minute, 10 minutes and
  1 hour. The fifth failure marks the row `dead`, and the owner gets one
  notice on another channel when `WAKU_OWNER` names one.
- **A run may say nothing.** An empty reply, or the single word `SILENT`,
  writes no row. The prompt of a run that a timer started says so.
- **`send_message` writes a row too.** A message to the owner is queued at
  once. A message to anyone else waits for the owner's yes.
- **A chat delivery can happen twice** when the process dies after the
  channel accepted the message and before the row is marked `sent`. A GitHub
  comment cannot: each comment ends with a hidden marker that carries the
  row's key, and the sender posts nothing when the issue already has it.
- **A run that raises sends one plain sentence** to the conversation, or to
  the owner when other people read that conversation. The reason is in the
  log of `waku serve` and never in a message.
- **A run in the owner's own chat is told so.** Its prompt ends with a line
  that says the person it talks to runs the assistant and approves its calls.

A tool call that writes to a third party waits for the owner's yes
(`approvals.py`). On Thursday the run for Ana's thread calls `send_message`
with `to: github:acme/app#12`. Sean reads on Telegram: 'Comment on
acme/app#12: "Sean will review this issue this week." Approve? Reply yes or
no.'

- **Each tool has a mode, `allow` or `ask`.** A table in `approvals.py` names
  every built-in tool. `send_message` is `ask` unless the message goes to the
  owner, or back to a conversation whose replies need no yes. `WAKU_APPROVE_ASK` and
  `WAKU_APPROVE_ALLOW` override one tool at a time. A tool the table does
  not know is a tool from an MCP server, and its connector decides
  (`connector_of` in `waku/tools/connectors.py`): a Waku Memory tool is
  `allow`; a tool of a server on the starter list (`waku/connectors.toml`)
  is `ask` when it matches the entry's `writes`; a tool of any other server
  is `ask` unless the server declares `readOnlyHint` for it. The owner can
  store one rule per connector in the `approvals` table, which makes every
  tool of that connector `allow`. `connect_tool`, `disconnect_tool` and
  `github_review` are `ask` whatever the environment says.
- **A reply other people read is a write.** The worker stores a run's reply
  to a GitHub issue, a Slack channel or a group chat as a `send_message`
  call, and the owner reads the exact text in the request. A reply to the
  owner's chat or to a Telegram chat with one person is queued at once.
  `reply:github` and `reply:slack` in `WAKU_APPROVE_ALLOW` skip the question
  for one channel.
- **An event nobody sent is said to the owner.** A new issue with the label
  starts a run whose prompt says that `SILENT` is the right answer when there
  is nothing to add. The owner gets one line on their own channel either
  way.
- **An `ask` call parks the run.** The loop's `before_tool` asks the approval
  gate before PreToolUse. The gate stores the tool name, the arguments and a
  SHA-256 hash of both in the run's row, writes one outbox row to the owner,
  and the tool does not run. The run ends `parked`.
- **A parked run sends one message, the request.** The worker writes no reply
  row for it. When the run came from a conversation other than the owner's
  chat, that conversation reads one line that code wrote: "I asked Sean to
  approve this. I will say here what Sean decides." The name is
  `WAKU_OWNER_NAME`, and without it the line says "the owner".
- **The owner's answer is an event.** Before the worker starts a run it takes
  out a "yes" or "no" that came from the chat the request went to. Yes runs
  the stored call exactly as stored, without asking the model, and no
  discards it. Any other message, and a yes from anyone else, goes to the
  model as an ordinary message.
- **The conversation that parked hears the outcome.** The outcome is an event
  with `source = approval` in that session, so the next run there starts
  with "Approved and posted: ..." or "Declined and discarded: ...".
- **One call waits per conversation**, and it expires after 72 hours. The
  owner gets one reminder at 48 hours and one message at the expiry, and the
  conversation that asked gets the outcome as an event.
- **What waits can be listed and cancelled.** `waiting.py` reads the pending
  timers, the parked runs and the pending or dead outbox rows, and cancels
  one by its id (`t3`, `r7`, `m12`). `waku waiting`, the tools `list_waiting`
  and `cancel_waiting`, and the dashboard's "Waiting" card all call it. A
  cancelled row keeps its record with the status `cancelled`.
- **Who approves depends on the call.** `who_may_approve` in `approvals.py`
  is the one function that decides. Every call names the owner in
  `WAKU_OWNER`, and the yes counts in a private Telegram chat, where one
  person writes. A review the PR desk drafts (`github_review`, spec 035)
  waits in the Slack channel `WAKU_DIGEST_CHANNEL` instead, in a thread under
  that morning's digest. A click on Approve or Reject there counts when
  `WAKU_APPROVERS` maps the person who clicked to a GitHub login and GitHub
  says, at that moment, that the login may write to the repository. A typed
  yes in a channel never counts.
- **Only `waku serve` parks a call.** In `waku` and the dashboard nothing can
  bring a parked call back, so `send_message` to a third party is refused
  there.

### Which memories earn a slot

Retrieval finds the top facts for a message and, by default, puts all of them
in the prompt; consolidation keeps every fact the summariser proposes. With
`WAKU_SLOT_GATE=jev` and a `TYPESAFE_API_KEY`, Jev decides both
(`waku/memory/slot_gate.py`, spec 005): one call scores every retrieved fact on
"how much does leaving this one out change the answer?" and keeps those at
0.5 or above, which scored 12 of 12 on `lab/jev-system-one`'s cases; and
each proposed fact is scored on whether a later answer would need it before
it is stored. Any failure keeps today's behaviour, so a slow judge never costs
a memory. The turn card says how many it kept.

### MEMORY.md vs state.db

The local stores also match literal CJK keywords of two or more characters
inside continuous text, so a query for `上海` finds `我现在住在上海`.
FTS matches rank before contains-only matches, and English keeps whole-word
matching. This fallback scans local rows for CJK queries; it adds no index,
dependency or database migration and still applies the caller's result limit.

Some assistants (e.g. Hermes) keep long-term memory as a single `MEMORY.md`
markdown file. Waku keeps the *queryable* source in `state.db` (the `facts` and
`episodes` tables, keyword-searchable via FTS5) **and** regenerates a readable
`~/.waku/MEMORY.md` mirror after every turn — so you get both: a real file you
can open, backed by a sturdy database. The dashboard's **Memory** tab is the
friendly view; the **Data** tab shows the raw `state.db` tables.

Each fact is also written to `~/.waku/memory/<id>.md`, one file per fact, in
the same pass. That is the layout of Claude Code's memory, which the Waku
Memory importer already uploads one memory per file. Episodes, `MEMORY.md` and
`state.db` are never written there (spec 003).

### Kept facts reach Waku Memory

When a `waku_memory` MCP server is connected, `app.py` gives consolidation a
`remember` callable, and consolidation sends every fact it keeps to Waku Memory
with `memory.remember` (kind `fact`, or `reference` for company research),
right after storing it locally (spec 006). Waku's MCP client names itself `waku-agent`, which Waku Memory labels
as Origin `waku`. While a turn runs, its requests to Waku Memory (and to no
other server) also carry the turn's channel as `X-Waku-Client`, e.g.
`waku-slack/0.1.19`, when one is known (`models.turn_client`, waku-memory
spec 117). The summariser also keeps research findings
(companies, products, markets, prices, launches) and flags a batch that is
company research. Facts from a flagged batch go to scope
`project:Company brain`; all other facts go to scope `global`. The
`consolidation` event lists the kept facts with their Waku Memory ids.

The `facts` table records each pending send with `synced = 0` and the scope.
A failed send is logged and never fails the turn, and the next consolidation
sends pending facts before new ones. Each kept fact in the event carries
`sent`: true when Waku Memory took it, false when it did not, and null without
Waku Memory. When `sent` is false, the chat's card reads "Kept on this agent
only" and says Waku Memory did not answer, and the receipt reads "2 kept, 2 on
this agent only", so neither claims a fact Waku Memory never stored. Rows from before spec 006 count as sent,
because the capture shim imports that backlog from `memory/<id>.md`. Hosted
containers consolidate every turn; laptops consolidate every 6 exchanges.
Without a connected server, nothing is sent.

Under `WAKU_MEMORY_MODE=plugin` (spec 021) the Waku plugin's `Stop` hook
sends each turn, and Waku Memory's server extracts the memories, as it does
for Claude Code and Codex. Consolidation keeps facts on this machine and
sends none of a captured turn's facts. Waku Memory answers each hook with
whether capture is on, off or paused, and a turn records the answer. A batch
that holds a paused turn is consolidated at once, and its facts are sent by
consolidation, because the server dropped that turn. Every consolidation
also sends again the facts an earlier send failed on. A research report and
a `save_note` fact are still sent, because the person asked for each one.
The model calls `save_note` only when the person asks it to remember or save
something. A harness rule says so on every prompt. One more line names
`save_note` over Waku Memory's own remember tool while that tool is offered
(spec 022). Waku Memory refuses a Free account's note once its monthly
credits are used up. The note stays on this machine, and a later
consolidation sends it after the credits refresh.

### Plugins and hooks

A plugin is a folder with a manifest, `.waku-plugin/plugin.json`, that names
MCP servers, hooks and skills (spec 021, `waku/plugins/`). `waku plugin install
<plugin>@<marketplace>` copies one into `<home>/plugins/` after printing what it
brings. A plugin's servers join `mcp.json`'s in the MCP bridge, with
`mcp.json` winning a name both use, and its skills join the skill loader. A
Claude Code plugin without a Waku manifest loads its servers and skills, and
its hooks are skipped.

Hooks run for turns from a gateway (cli, dashboard, telegram, discord,
whatsapp, voice), never for the brief or the arenas. Each hook is an
`mcp_tool` call to one of the plugin's own servers:

- `SessionStart` on a gateway's first turn and `UserPromptSubmit` on every
  turn run before the model. What they return goes into the person's message
  as a `<plugin_context>` block, never into the system prompt, and into the
  turn's `recalled` text, so consolidation does not keep it again.
- `PreToolUse` runs inside the loop through `run_loop`'s `before_tool`. A
  refusal stops the call, and the model reads the reason as its result.
- `Stop` runs on its own thread after the reply, with the reply the person saw.

A hook that errors or times out (10 seconds unless it says otherwise) is
skipped, and the turn goes on. Each call is a `hook` span in the turn's
waterfall. `Stop`'s line is written after the turn ended, and the waterfall
puts it back in the turn its `turn_id` names.

### Research reports reach Waku Memory whole

The bundled `research-report` skill teaches the house language and the
waku-report v1 format (spec 007): one Markdown document whose first line is
`<!-- waku-report v1 -->`, with fixed sections and fenced JSON blocks
(`waku-metrics`, `waku-chart`, `waku-compare`, `waku-timeline`,
`waku-sources`) that waku.one renders. The format is frozen; a new component
is a new block name. When a turn's reply has that marker on a line of its
own, `waku/memory/reports.py` sends the report through the same `remember`
callable as one `semantic` memory, scope `project:Company brain` for company
or market research (one small-model question) and `global` otherwise. The
chat reply becomes the sentences before the marker plus "Report saved", the
turn emits a `report` event `{title, memory_id, scope, summary}` before
`done`, and the chat log keeps the short reply with the card in its meta.
The dashboard's chat draws that card (title, summary bullets, "Open report"
to `/memories/<id>` on www.waku.one, or on the waku.one site framing it), and
under it the facts a `consolidation` event says the turn kept (spec 008).
Without Waku Memory, or when the send fails, the reply keeps the whole
report and there is no event.

A turn saves at most one report. The model's own `memory_remember` tool
refuses a body holding the marker line, and if a report was saved by the
model anyway, `save` sends nothing more and the card points at that memory.
The skill says to name only the "treg cost" and never a total: the receipt
is the one place a turn's total is shown.

### Research reads the company brain first

A turn is research when the `research-report` skill matches its message:
research on companies, competitors or markets, or a request to save a brief,
summary or snapshot built from tool results ("save an audience brief to the
Company brain"). With
Waku Memory connected, `waku/memory/brain.py` runs `memory.search` twice before
the model's first call (spec 009): once for the subject (the message without
words like "research" and "the"), in every scope, and once for earlier
reports, kind `semantic`. The hits go into the system prompt under "What the
company brain already knows", each with its date and id, reports first, and
the skill says to start there, name the earlier report and its date, and
research only what is missing or older than 30 days. Each earlier report
found is read once with `memory.get` and goes into the prompt as its digest
(title, Summary, key numbers, at most 1,500 characters), and the loop cuts a
whole report the model fetched itself to its digest before each later call
(`reports.shrink_read`, passed to `run_loop` as `trim`). The same `trim`
step then cuts every other tool result longer than 4,000 characters that the
model has already read to its first 2,000 characters and a note
(`waku/loop/trim.py`); the newest results are sent whole up to one budget,
and the trace keeps every output whole. That budget (spec 039) is 24,000
characters, about 8,000 tokens: a longer result reaches the model, the first
time it reads it, as its opening and a note that says it was trimmed, how long
it was, and how to ask for less. A `memory_recall` is told to search or get
instead, because recall takes no limit (2026-12-04: one recall answered
188,140 tokens). Each search is shown as
a `waku_memory_memory_search` tool call (waku.one reads its `entries` as
Used), the `done` payload and the turn's meta carry them as `used`, and the
dashboard's chat lists them under "Used from memory": a report as its title
and first Summary line, any other memory as its snippet without fenced code
or JSON (a search snippet of a report often starts inside its Sources
block). The searches are not
folded into the chat log. A failed search is logged and skipped; the turn
goes on without it.

### A memory question reads Waku Memory first

When the retrieval gate says a message needs memory and Waku Memory is
connected, any turn that is not research runs one `memory.search` with the
gate's query before the model's first call (spec 039 G1,
`waku/memory/fetch_first.py`). The search joins the conversation as if the
model had made it: after the person's message come an assistant `tool_use`
for `waku_memory_memory_search` with the search's arguments and its
`tool_result`, and the model answers in one loop call instead of spending
its first call on asking for the search. Results put in the system prompt
were not enough: on 2026-12-04 the model searched again in 12 of 21 memory
questions. A provider off Anthropic's wire, or a model not shown the search
tool, still gets the hits in the system prompt under "What Waku Memory holds
for this message", after the cache breakpoint. The call is never saved to
history or the chat log. The search is shown and counted as Used the same way
as research's, and the model keeps its memory tools for a second search. A
search that fails, or takes over 5 seconds, is skipped, and its `tool_start`
still gets a closing `tool` event marked `skipped`. The search waits for
the gate rather than running beside it: Waku Memory counts every memory a
search returns as read, so a search started for a message that needed no
memory would count reads nobody made.

The first search after Waku Memory has been idle for a few minutes is slow
(3.1 to 4.6 s on 2026-12-04, against 0.4 to 0.8 s right after), so a hosted
container builds its agent as it starts and runs one warm-up search whose
`since` is in the year 2999: it goes down the server's search path and can
return no memory, so it counts no read.

Consolidation never keeps the assistant's own operating state: a treg balance,
credits, billing, a 402 or 429, a rate limit, a tool error or a token count
is stale within the hour and says nothing about the person (2026-10-05:
"User's treg balance is $0.759 USD" was kept). The summariser is told so,
and `consolidation.is_ops_state` drops whatever it proposes anyway.

A turn that answered from memory does not keep that memory again. The answer
repeats what it read, so the summariser proposes it as new facts (2026-10-05:
one recall turn sent five copies of a report's findings to Waku Memory).
`app.py` passes consolidation everything the turn read (what the retrieval
gate found, what research read first, and what the model's own Waku Memory
searches, gets and recalls returned), the summariser is shown it, and
`consolidation.restates` drops a proposed fact that has a number or a date
and whose every name, number and date is already in it. A new fact the person
adds ("Zep raised again in 2026") has something the memory does not, so it is
kept; a fact with no number is never dropped by this check.

A turn that saved a report consolidates with it (spec 009 B): the summariser
is told the findings are in the report, a fact whose subject the report names
is dropped, and at most two facts are kept, as the person's own (scope
`global`). A laptop batch that holds an earlier report turn reads that report's
title and summary from the chat log's meta.

Each tool card shows `cost_usd` and the provider when the result carries them
(treg's call, through the hosted relay too). `WAKU_UNAVAILABLE_TOOLS` names tools a deployment does
not offer, and the system prompt says not to call them; hosted containers set
it to treg's `balance` and `resources_list`, which the relay refuses.

### The turn receipt

Every reply in the chat ends with one line that says what the turn did and
cost (spec 011), for example `claude-sonnet-5 · 12.4k in / 1.9k out · $0.064
est | treg 2 · $0.030 | memory 4 used · 2 kept · report saved | $0.094`.
Clicking it opens a table of the same numbers, with each kept fact and the
report linked to its page on waku.one. `waku/ops/receipt.py` builds it once
from the turn's own events; the `done` payload carries it as `receipt`, the
chat log keeps it in `meta.receipt`, and the trace gets one `receipt` event.
It holds names, counts, dollars and ids, and never a tool's arguments or
output.

Every `tool` trace line (schema `v: 2`, spec 012) carries the turn's
`turn_id`, its `source` (`treg`, `waku_memory`, `local` or `mcp:<server>`),
its span kind (`tool`, `retrieval` or `memory_write`), `duration_ms`, `ok`
and on a failure `error`, `cost_usd`, `endpoint_id` and `provider` when the
result names them, the Waku Memory `query`, `results`, `memory_ids` and
`retrieval_trace_id`, and its `args` redacted and trimmed to 500 characters.
Every `llm` line carries `turn_id`, `cost_usd` and the call's `duration_ms`.
Every line written inside a turn carries `t_ms`, its moment in milliseconds
since the turn started, and the turn ends with one `timing` line (spec 039,
`waku/ops/turn_timing.py`): `cold` (the first turn since the process, and on
hosted the container, started), the first word, the gate, each model call's
start, time to first token and length, each tool, consolidation, and the
time after the answer. The Observability page draws it as one "time:" line
over the waterfall. Where an OpenTelemetry
GenAI attribute exists, the OTel export uses it, mapped in one table
(`GENAI` in `waku/ops/observability.py`). The dashboard's Observability page
(`GET /api/observability`) reads these lines, and reads a line written
before spec 012 with the same functions, leaving empty what it cannot derive.
Each turn it returns carries `scores`: the five turn checks of
`waku/ops/turn_evals.py` (source `code`, value 1, 0 or null for n/a), run on
every read rather than stored, plus any `score` event written for the turn:
the AI judge's, written once when someone presses "Judge this turn" (spec
015, `docs/evals.md`). The judge's call carries an `X-Waku-Turn` id of its
own, so the metering proxy answers its exact charge.

Every turn has a `turn_id`, written on the trace's `turn_start` and
`turn_end`, on each `usage.jsonl` row and in the chat log's meta. Every model
call writes a `usage.jsonl` row and an `llm` event: the loop's with `kind`
`loop`, and the small-model calls around it with `gate`, `consolidation`,
`report`, `triage` or `quick` (`metered()` in `waku/ops/tracing.py`). When a
turn hits `max_iterations`, the loop makes one more call with tools off and
its `llm` event has `kind` `final` and `final_answer: true`; the waterfall's story line shows
it as "limit reached → final answer".

Model dollars are an estimate from `waku/ops/pricing.py`, marked "est". On
the hosted free tier, every model call carries `X-Waku-Turn`, and the
metering proxy answers `GET /v1/turns/<turn_id>/charges` with the exact
charge and the credits Waku Memory took (`hosted/README.md`); the receipt
shows those instead. A proxy that does not know the turn leaves the estimate.

## Which file is which

- `waku/gateway/` — how text gets in and out: `cli.py`, `voice.py` (wake word),
  `telegram.py`, `discord.py` and `whatsapp.py`, started by `runner.py` and
  `supervisor.py`. Gateways only move text. Under `waku serve` the Telegram
  handler writes an event instead of running the turn.
- `waku/alwayson/` — the always-on path (spec 023): `events.py` (the inbox),
  `worker.py` (one worker, one run per session batch, the lock), `runs.py`
  (every run is a row), `approvals.py` (tool modes, parking a call, the
  owner's answer), `outbox.py` (every outgoing message is a row),
  `dispatcher.py` (sends each row and retries), `senders/` (Telegram, Slack
  and `gh`, and `format.py`, which turns the model's Markdown into what each
  channel reads), `timers.py` (the timers table and the loop that fires each
  due timer), `waiting.py` (lists what waits and cancels one), `serve.py`
  (`waku serve`), `handover.py` (the same parts inside a hosted container's
  dashboard, and the two routes its gateway calls)
  and `sources/` (Telegram, Slack and GitHub handlers that only insert a
  row).
- `waku/runtime/session.py` — working memory for one turn: SOUL.md, memory
  context and chat history.
  The browser gateway reloads the current thread's recent exchanges from
  `state.db` after a Settings save or a server restart that resumes that thread.
- `waku/loop/agent.py` — the loop, with an optional `before_tool` that the
  approval gate of `waku serve` and a plugin's `PreToolUse` hook answer. `loop/models.py` — pluggable providers over
  two wire formats.
- `waku/plugins/` — plugins: the manifest, what is installed, marketplaces,
  `waku plugin ...`, and the hook runner (spec 021).
- `waku/graph/` — the engine, node factories and `workflows/` (triage): opt-in
  structure around the loop. The loop never changes, a graph node can be a loop
  turn, and every failure fails open to the plain loop.
- `waku/tools/` — what the agent can call: `calendar.py`, `google_calendar.py`,
  `apple.py`, `notes.py`, `messages.py`, `schedule.py`, `search.py`, `github.py`,
  `workspace.py`, `memory_admin.py`, the MCP client and `experimental.py`.
  `registry.py` decides which are on and which the model is shown. A
  connected MCP server's tools, Waku Memory's aside, are shown only after
  the model calls `load_tools` with that service in the turn
  (`on_demand.py`, spec 039 F2); `WAKU_TOOLS_ON_DEMAND=0` shows them all.
- `waku/memory/` — semantic (FTS5), episodic and procedural (SKILL.md) memory,
  plus `retrieval_gate.py` (hero 1: does this turn need memory?) and
  `consolidation.py` (every N exchanges), `reports.py` (a research report
  goes to Waku Memory whole), `brain.py` (a research turn reads Waku Memory
  first) and `fetch_first.py` (so does a memory question, once the gate says so).
- `waku/ops/` — tracing (JSONL + OTel), the dashboard (localhost:7777),
  `release_gate.py`, and `compare_history.py` (the Compare arena's own JSONL
  scoreboard, never `state.db`).
- `waku/ops/static/` — the dashboard frontend. Read
  [context/design-system.md](context/design-system.md) before changing how
  anything looks.
- `evals/deterministic/` (0/1, pytest) and `evals/judge/` (DeepEval, scored).
  The two never mix. `evals/hosted_docker/` is a third tier for `hosted/`:
  0/1 and offline, but it needs a Docker daemon and its own CI job.
- `examples/` — teaching material, not product; one folder per topic.
- `~/.waku/` — runtime state: `state.db` (with `state.db-wal` and
  `state.db-shm` beside it), `calendar.ics`, `outbox/`, `traces/`, and
  `serve.lock` while `waku serve` runs. `outbox/` holds the files that
  `waku brief`, `waku gather` and `delegate` write. A message `send_message`
  queues is a row in the `outbox` table of `state.db`, not a file there.
  `WAKU_HOME` moves it; `make` sets it to the repo's own `.waku/`, which is
  gitignored. `waku/config.py` `resolve_home()` has the rules.
- `.env` — a model key is read from the environment, then the nearest `.env`
  from the working directory upward, then `<home>/.env`, the first one winning.
  A dashboard save writes to that nearest `.env` when one exists and to
  `<home>/.env` otherwise (`waku/config.py` `env_write_target()`).
  `waku/key_locations.py` reports those places to the setup page and to
  `waku connections`, as paths and yes or no, never a value.

## Design decisions worth stealing

- **The gate before retrieval** (not retrieval on every turn): a cheap-model judge
  answers "does this message need the user's memory?" — saves latency and, more
  importantly, keeps irrelevant memories from biasing answers.
  When both SQLite memory tables are empty and all memory search is local,
  Waku skips the judge's model call.
- **Consolidation is batched** ("after N chats"), asynchronous to the reply path,
  and loss-safe: if the summarizer fails, the chat log stays unconsolidated.
- **Deterministic evals and judge evals never mix.** One is a unit test, the other
  is a scored opinion. The release gate requires 100% of the first and a threshold
  on the second.
- **Every layer has a boring default and a documented upgrade** — FTS5 → pgvector,
  mock calendar → Google Calendar, JSONL → Phoenix/Langfuse. The default is always
  zero-signup.
- **Graphs wrap the loop, never replace it.** When a turn needs shape (parallel
  steps, explicit routing), an opt-in graph workflow (`waku/graph/`) arranges nodes
  around the untouched loop — the `full_agent` node IS `run_loop`. Routers are plain
  code reading state a model wrote; every failure fails open to the plain loop; the
  dashboard renders the topology from the engine's own `describe()` so the picture
  can't drift. See `docs/agent-graphs-design.md`.

## What this deliberately is not

This tree, `waku/`, is not a framework, not multi-agent, and not production.
(Still not multi-agent even with graph workflows: a graph's `agent_node` is the
same loop invoked as one step — no peer-to-peer agent messaging, execution
follows the edges deterministically.) It's the readable blueprint — OpenClaw
and Hermes are the products; this is the afternoon read that explains them.
`hosted/` runs this same loop as a service instead; it is a deployment of
waku, not a second architecture (conventions.md §3). Spec 001 designed it and
it runs at agent.waku.one, one container per person. Each container reaches
that person's Waku Memory on its own: the gateway mints their Waku Memory key
at their first sign-in, and every start passes it in (spec 004). Every turn
then sends the facts it keeps to that Waku Memory (spec 006). Each can call
treg through the metering proxy, which holds the platform's treg token and
charges each call to the person's credits. A laptop reaches treg directly on
the person's own account, once `waku connect treg` has signed them in (spec
007). waku.one reads a person's chat history through the gateway's
`/v1/conversations` routes, which forward to the container's own
`/api/session`; the container keeps the one copy (spec 007). waku.one shows
the agent's own chat by framing `/embed/chat`, the dashboard's chat column
alone: `POST /v1/embed` gives it a one-time code, the code becomes an embed
session that reaches only the chat's routes, and only the origins in the
gateway's `WAKU_EMBED_ORIGINS` may frame the page (spec 008, and
`hosted/README.md`).
