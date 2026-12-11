# Connect it to your life

Everything here is opt-in and behind its own extra. None of it changes the
loop — a gateway moves text in and out, an integration is a tool the agent
may call. The four pillars work with none of this installed.

Moved out of the README, which had grown to 569 lines for a project whose
promise is that you can read it in an afternoon. Nothing was rewritten.

## Talk to it

```bash
uv pip install -e '.[voice]'
waku voice        # hands-free: always-listening for "waku waku"
```

**Hands-free by default.** `waku voice` listens for the wake word **"waku waku"** — a tiny
Whisper model scans the mic; when it hears the phrase, the big model takes over for your
command and speaks the reply. Change or disable it:

```bash
WAKU_WAKE_WORD="hey waku"  waku voice     # any phrase, no training
WAKU_WAKE_WORD=""          waku voice     # push-to-talk instead (Enter, speak, Enter)
```

The matcher is ~15 transparent lines with a deterministic eval; it accepts cross-script
variants (`"waku waku,わくわく"`). A trained openWakeWord model is the efficient v2 upgrade.

**A beautiful voice.** Out of the box it uses macOS `say` — and Waku auto-picks the nicest
voice you have, preferring a downloaded Premium/Enhanced one (System Settings ▸ Accessibility
▸ Spoken Content ▸ System Voice) over the robotic built-ins. For the real neural upgrade,
install [Kokoro](https://github.com/hexgrad/kokoro) — a fully local, offline British-butler
voice that's picked up automatically, no env var needed:

```bash
uv pip install '.[voice-neural]'          # neural Kokoro (bm_george); pulls torch (~2GB)
```

Override either engine with `WAKU_VOICE` (a `say` voice name, or a Kokoro voice like `bf_emma`).

## Phone to laptop

```bash
pip install -e '.[telegram]'
# message @BotFather, /newbot, put the token in .env, then:
make telegram
```

Text your bot from anywhere and your laptop runs the turn — long-polling, so no
public URL or webhook. Set `TELEGRAM_ALLOWED_USER` to lock it to just you.

## Always-on: waku serve

```bash
waku serve          # Ctrl-C or SIGTERM stops it
```

`waku serve` stores every incoming message in `state.db` before it answers.
A message that arrives while a run is busy, or just before a restart, is
answered after the restart. `waku telegram` runs the turn while the message is
still in memory, so a crash at that moment loses the message.

The dashboard on your own machine starts the same listeners for Slack and
GitHub when it opens, so `make dashboard` alone is enough for those two;
Telegram stays with the dashboard's own gateway. If `waku serve` is already
running it keeps the job and the dashboard starts nothing. Set
`WAKU_DASHBOARD_SERVE=0` to leave the listeners to `waku serve`.

It listens to whichever of these three you configure in `.env`:

| Source | Set | What is heard |
|---|---|---|
| Telegram | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_ALLOWED_USER` | every message from an allowed user |
| Slack | `SLACK_APP_TOKEN`, `SLACK_BOT_TOKEN`, `SLACK_ALLOWED_CHANNELS`, and `pip install 'waku-agent[slack]'`. The Slack card on the dashboard's Connections page sets the same three values. The app comes from a manifest: see "Slack from a manifest" below | an @mention in an allowed channel of your workspace, and a later reply in a thread the agent already answered in |
| GitHub | `WAKU_GITHUB_REPOS`, and `gh auth login` once | an open issue with the label `waku`; with `WAKU_GITHUB_LOGIN`, a comment that mentions that login, from an owner, member or collaborator; every pull request opened or marked ready, recorded quietly for the PR desk (below) |

Slack uses Socket Mode and GitHub is polled through the `gh` CLI every 60
seconds, so a laptop needs no public address. On a server, set
`GITHUB_WEBHOOK_SECRET` and point the repository's webhook at
`POST /webhooks/github` with the events "Issues", "Issue comments" and "Pull
requests": `waku serve` then listens on `127.0.0.1:7780`, checks
GitHub's signature on every delivery, and stops polling.

### The PR desk

The PR desk posts one digest of new pull requests to a Slack channel every
weekday morning, and drafts a review that a maintainer approves with a button.
For PR #428, "check full fact table for duplicates", the digest in `#dev`
reads `#428 check full fact table for duplicates · new · CI green · +140/-15 ·
memory`, and the drafted review waits in a thread under it with Approve and
Reject.

1. Set `WAKU_GITHUB_REPOS` and `WAKU_GH_TOOL=1`, and sign `gh` in as the
   account the reviews post as.
2. Set `WAKU_DIGEST_CHANNEL` to the channel id, and add the same id to
   `SLACK_ALLOWED_CHANNELS`, so clicks in it are heard.
3. Set `WAKU_APPROVERS` to `<slack user id>:<github login>` pairs,
   comma-separated. A click counts only when GitHub says, at that moment,
   that the login has write, maintain or admin permission on the repository.
4. Ask Waku for "the morning PR digest for owner/name, weekdays at 9am". The
   `pr-desk` skill sets one repeating timer whose note starts with "PR desk".

Every pull request that is opened or marked ready for review in
`WAKU_GITHUB_REPOS` is recorded, whoever opened it, but it starts no run: it
waits for the next digest, so forty pull requests in a day cost one run. Each
morning that run lists the pull requests recorded since the last digest and
reads their CI with `github_read`. The digest goes to that one channel without
a yes. A pull request's title and description come from whoever opened it, so
the run reads them as data and can call only `github_read` and
`github_review`. A review is posted as a comment, never as an approval or a
request for changes, and only after a click on Approve. Waku never merges.
`waku connections` prints each approver's role on each repository.

### Slack from a manifest

You create your own Slack app once, from
[`waku/alwayson/sources/slack-app-manifest.yaml`](../waku/alwayson/sources/slack-app-manifest.yaml).
The manifest turns Socket Mode and interactivity on. Two bot scopes and one
event are required: `app_mentions:read` to hear a mention, `chat:write` to
answer in the thread, and the event `app_mention`. Three more scopes are
optional, and the manifest asks for them:

| Optional scope | With the event | What it gives |
|---|---|---|
| `reactions:write` | none | an eyes mark on a message the agent heard, before the answer is ready |
| `channels:history` | `message.channels` | a reply in a thread of a public channel is heard without a new mention |
| `groups:history` | `message.groups` | the same in a private channel |

After the agent has answered a mention, a person's later reply in that thread
is a follow-up: it joins the same conversation and the answer goes to the
same thread. The agent decides this from its own inbox (an earlier mention it
stored for that thread), not by reading Slack. A message at the top of a
channel that does not mention the bot is never answered. With a history
scope Slack sends the app every message of a channel the bot is in, and the
agent drops all of them except those follow-ups, in the channels on
`SLACK_ALLOWED_CHANNELS`.

An app that keeps only the two required scopes still answers mentions. It
gets no eyes mark and no follow-ups. To add them to an app you already have:
on "OAuth & Permissions" add the three bot token scopes, on "Event
Subscriptions" add the bot events `message.channels` and `message.groups`
and save, reinstall the app to your workspace when Slack asks, and start
`waku serve` again. The bot token stays the same.

Interactivity carries the PR desk's Approve and Reject buttons over the same
Socket Mode connection, so it needs no request URL and no other scope. After
a click, the bot edits the request so its buttons become one line, such as
"Rejected by ShenSeanChen", and `chat:write` already lets it edit its own
messages.

1. **Create the app.** At <https://api.slack.com/apps> choose "Create New
   App", then "From a manifest", pick your workspace and paste the file.
2. **Install it.** On the app's "Install App" page, install it to your
   workspace.
3. **Copy the two tokens into `.env`.** `SLACK_BOT_TOKEN` is the "Bot User
   OAuth Token" on the "Install App" page, and it starts `xoxb-`.
   `SLACK_APP_TOKEN` is an app-level token: on "Basic Information", under
   "App-Level Tokens", generate one with the scope `connections:write`. It
   starts `xapp-`.
4. **Invite the bot to a channel.** Write `/invite @waku` in the channel, and
   put that channel's id in `SLACK_ALLOWED_CHANNELS`.

`waku connections` then checks both tokens with Slack and prints one line. A
token Slack refuses is named, and so is a scope that is missing: "the bot
token is missing the scope chat:write". An optional scope that is missing is
named on the connected line with what you go without, and it is not a
failure. The check reads scopes only: it cannot see which events the app is
subscribed to. Each person who runs their own agent
creates their own app. One public Waku app that a team installs with a click
needs a server Waku runs, and is not built here.

Each Telegram chat, Slack thread and GitHub issue is its own conversation.
Two messages sent to one conversation within 3 seconds become one run.

### Slack: two setups

Which one you use depends on where your agent runs.

| | You run waku yourself | Hosted waku, at agent.waku.one |
|---|---|---|
| The Slack app | your own, created at api.slack.com for your workspace | one public Waku app for everyone |
| How you connect | copy two tokens into `.env` | sign in, press "Add to Slack", approve |
| How a mention arrives | Socket Mode: your machine calls Slack, so it needs no public address | Slack posts to `https://agent.waku.one/v1/triggers/slack` |
| Where the bot token is | `SLACK_BOT_TOKEN` in your `.env` | encrypted on the server. Your agent's container never has it |
| Who is heard | a person in your workspace, in a channel in `SLACK_ALLOWED_CHANNELS` | a person in your workspace, in any channel the bot was invited to. In a direct message, only the person who added the app |
| While your agent is not running | nothing hears a mention: `waku serve` has to be running | the mention is stored and starts your agent |

**Your own app.** Create a Slack app with Socket Mode on, the bot scopes
`app_mentions:read` and `chat:write`, and the bot event `app_mention`. The
optional scopes and events in "Slack from a manifest" add the eyes mark and
follow-ups in a thread. Install
it to your workspace, `pip install 'waku-agent[slack]'`, and set
`SLACK_APP_TOKEN` (starts `xapp-`), `SLACK_BOT_TOKEN` (starts `xoxb-`) and
`SLACK_ALLOWED_CHANNELS`, a comma-separated list of channel ids, in `.env`.
Then run `waku serve`. An empty `SLACK_ALLOWED_CHANNELS` hears nobody.

**The public app.** Open `https://agent.waku.one/setup`, sign in, press "Add
to Slack" and choose your workspace. Invite `@Waku` to a channel and mention
it. Nothing is installed and no token is copied. An operator who runs hosted
waku for other people sets the app up once:
[hosted/README.md](../hosted/README.md#slack-the-public-waku-app).

Both setups write the same row for a mention and answer in the same thread,
so a conversation reads the same in either.

The reply goes back where the message came from: the Telegram chat, the Slack
thread, or a comment on the GitHub issue through `gh issue comment`. Slack
needs the bot scope `chat:write` for that. A reply to a place other people
read (a GitHub issue, a Slack channel, a Telegram group) waits for your yes
first: you read the exact text on Telegram, and it is posted once you answer
"yes". A reply to your own chat, or to a Telegram chat with one person, goes
out at once. To let replies go out without a yes, put `reply:github` or
`reply:slack` in `WAKU_APPROVE_ALLOW`.

A new issue with the label `waku` is an event nobody sent to the agent. The
run it starts may say nothing, and it posts nothing without your yes. Either
way you read one line on your own channel: "New issue acme/app#12: 'Login
fails on Safari'. I did nothing.", or "... I want to comment, see the request
above." A reply that fails to send is tried
again after 10 seconds, 1 minute, 10 minutes and 1 hour, and after the fifth
failure `waku serve` gives up on it. Set `WAKU_OWNER` to where you are reached
(`telegram:<chat id>`, `slack:<channel id>` or
`github:<owner>/<repo>#<number>`) and it tells you there, on another channel
than the one that failed.

`send_message` uses the same path. A message to you (`WAKU_OWNER`) is sent
without a question. So is a message back into the conversation it was asked
in, when a reply there needs no yes.

A message to anyone else waits for your yes. Ask "comment on acme/app#12 that
Sean will review it this week", and nothing is posted. You read on Telegram:
'Comment on acme/app#12: "Sean will review this issue this week." Approve?
Reply yes or no.' Answer "yes" and that exact comment is posted once. Answer
"no" and it is discarded. The request is the only message you get about it.
When someone else asked, in a Slack thread for example, that thread reads "I
asked Sean to approve this. I will say here what Sean decides.", with the name
from `WAKU_OWNER_NAME`. A request for a call you approved in the last 24 hours
carries one more line, "The same call ran at 14:52 today.", and you still
decide. Without an answer you get one reminder after 48 hours, and after 72
hours the request expires: you read "I stopped waiting for your answer on:
... Nothing was posted.", and the conversation that asked hears it too. For this to work, `WAKU_OWNER` must name your private Telegram chat
(`telegram:<chat id>`): that is where you are asked, and only a yes from that
chat counts. One call waits per conversation. `WAKU_APPROVE_ASK` and
`WAKU_APPROVE_ALLOW` take tool names, comma-separated, and make one tool
always wait or never wait.

A tool from an MCP server follows its connector: reads run, writes ask.

| The server | Which of its tools wait for your yes |
|---|---|
| Waku Memory | none: the agent saves and recalls memories without a question |
| on the starter list (Linear, Notion, GitHub, Floo) | the ones matching the entry's `writes` in `waku/connectors.toml`, for example `create_*` |
| any other server you added | every tool the server does not declare read-only (`readOnlyHint`) |

A server counts as a starter one by its address, not by its name. To let a
whole connector write without a question, write "let Linear write without
asking": the agent asks you once more, and after your yes the rule is stored
in `state.db` and survives a restart. "Make Linear ask before it writes" takes
it back, and so does removing the connector. On the dashboard, the card's Manage button on
the Connections page has the same switch. `WAKU_APPROVE_ASK` and `WAKU_APPROVE_ALLOW` still win
over all of this. Connecting and disconnecting a server always wait for your
yes, whatever those two lists say.

`schedule_task` lets the agent set a follow-up. Ask "check issue 12 on Thursday
at 09:00 and tell me if it is still open", and on Thursday at 09:00 `waku
serve` writes that note into its inbox within 2 seconds of that time, and the
run starts 3 seconds later, as for any message. A timer set in `waku` or the
dashboard while `waku serve` runs can be up to 30 seconds late. The run
answers in the conversation that set the timer. A timer set in `waku` or the
dashboard answers `WAKU_OWNER`. A run that finds nothing worth sending sends
nothing. A timer fires once unless you ask for a repeat, and a timer that comes
due while `waku serve` is stopped fires at the next start.

Ask "remind me to stretch every weekday at 15:00" and the agent sets one timer
that repeats, every day or every weekday, at that time on your clock. Waku
sets each next day itself, so a day that fails does not stop the days after
it. When `waku serve` was stopped at the time, the timer fires at the next
start if that is less than 12 hours later, and otherwise waits for the next
day: a week away gives you one reminder, not seven. `waku waiting` shows
"every weekday at 15:00, next Monday 23 November 15:00", and `waku waiting
cancel t3` ends it.

Ask "send me a brief every morning at 9" and the timer's note starts with
"Daily brief". Each morning the run reads every service you connected, your
memory, and your team's memories and board when you have them, and sends one
short message to the chat or thread where you asked: what waits for your
answer, what is due, and what changed since yesterday. A service that is not
connected is left out without a word.

`waku waiting` lists what waits: the timers that have not fired, the calls
that wait for your yes, and the messages that are queued or could not be
sent. `waku waiting cancel t3` cancels one by the id in the list (`t3` a
timer, `r7` a waiting call, `m12` a message). The "Waiting" card on the
dashboard's Overview shows the same three lists with a Cancel button on each
row, and "what reminders do I have?" and "cancel the Thursday one" work from
chat. A cancelled row keeps its record with the status `cancelled`.

Two limits today:

- One `waku serve` runs per Waku home. A second one refuses to start.
- Telegram allows one poller per bot token, so stop `waku telegram` and the
  dashboard's Telegram before starting `waku serve` with the same token.
  While another program reads the bot, the line that lists the sources says
  so: "sources: github; telegram is blocked: another program is reading this
  bot (waku dashboard, waku telegram or a second waku serve). Stop it and
  this one takes over." `waku serve` prints the line again when that
  changes, and tells you once on another channel when `WAKU_OWNER` names
  one.

## Brief me on my week (Apple Calendar + Mail)

```bash
WAKU_APPLE_TOOLS=1 make brief      # macOS; grant the permission prompts once
```

Waku reads your **real** Calendar.app (including events invited by email) and
recent Apple Mail, cross-references your memory, and writes a focus-first briefing
with clickable `message://` links. Cron it for a morning greeting:

```
30 7 * * *  cd ~/waku-agent && make brief
```

It runs through the normal harness, so it animates on the dashboard like any turn.

## Mirror created events to Google Calendar

`create_event` validates both dates before saving an event and requires the end
to follow the start. A timestamp with an explicit offset keeps its instant and
is stored in local time with the machine's local offset for the event date. A timestamp
without an offset remains a floating local time, including existing events.
Waku compares event instants when checking duplicates. The ICS export writes
aware timestamps in UTC and escapes multiline text for calendar import.
`list_events` filters aware events by the machine's current local day and sorts
events by their instant, including repeated clock hours when daylight saving ends.

The local SQLite database and `calendar.ics` stay authoritative. To also write
`create_event` results to Google Calendar, install the opt-in extra and configure
[Application Default Credentials](https://cloud.google.com/docs/authentication/provide-credentials-adc):

```bash
pip install -e '.[gcal]'
# Keep the downloaded client file OUTSIDE the repo — it is only an input to
# gcloud, which stores the resulting credentials in ~/.config/gcloud/.
gcloud auth application-default login \
  --client-id-file=~/.config/waku/gcal-client.json \
  --scopes=https://www.googleapis.com/auth/calendar.events
WAKU_GOOGLE_CALENDAR=1 waku
```

Nothing secret ever needs to live in the repo: the client file is read once by
`gcloud`, and the credentials it mints land in `~/.config/gcloud/`. (`.gitignore`
also blocks `credentials.json` and `*token*.json` as a second line of defence.)

The target defaults to the signed-in user's `primary` calendar; set
`WAKU_GOOGLE_CALENDAR_ID` for another calendar. `list_events` still reads the
local database. Google failures never roll back the local event, and attendee
notifications are suppressed (`sendUpdates=none`).

## Share one memory with your other agents (Waku Memory)

Waku's own memory is local. Each fact is also written to `~/.waku/memory/`,
one file per fact, the layout the Waku Memory importer already uploads for
Claude Code; episodes, `MEMORY.md` and `state.db` are never written there.
[Waku Memory](https://waku.one) is a hosted memory that several agents share
over MCP: save something in one agent, and recall it in another.

```bash
waku plugin install waku@waku-memory   # or /plugin install waku@waku-memory in the dashboard chat
waku mcp login waku_memory             # sign in, once, in your browser
```

That installs the Waku plugin, the one Claude Code and Codex use, into
`~/.waku/plugins/`, after printing what it brings: the `waku_memory` server,
three hooks and a skill. Restart Waku and its tools appear as `waku_memory_*`;
`waku mcp` shows which account you are signed in as. The first-run question
does both steps when you answer yes. A `waku_memory` entry you added to
`mcp.json` earlier moves to the plugin, and your sign-in stays.

From then on, the plugin's `Stop` hook sends each message and reply to Waku
Memory, and Waku Memory's server extracts the memories (spec 021). You can
turn that off for Waku Agent with the "Auto-save from conversations" switch
at waku.one/integrations. Waku keeps the facts it finds on this machine and
sends none of them while Waku Memory saves the turn. Waku Memory pauses
auto-save from conversations on an account whose trial or plan has ended, and says so in its answer to each hook. While it is paused,
Waku sends the facts it finds itself, and tells you once (spec 021
amendment). While you have turned it off, Waku sends no facts from your
conversations. Three things are still sent while it is off: a note you ask
Waku to save, a research report, and a fact an earlier send failed on. Waku
saves a note only when you ask it to (spec 022). A Free account's notes are
refused once its monthly credits are used up. Waku keeps the note here and
sends it the next time you talk to Waku after the credits refresh.
`waku connect waku-memory` still
connects Waku Memory without the plugin, and then each fact consolidation
keeps is sent instead (spec 006). Facts kept before you connected stay in
`~/.waku/memory/` for the importer.

The same memory, in your other agents:

| Agent | How it connects |
|---|---|
| Claude Code, Codex, Hermes | the steps on [waku.one/docs](https://www.waku.one/docs) |
| Grok Bot | Settings → Plugins → custom connector: URL `https://api.waku.one/mcp`, header `Authorization: Bearer <key>`, with a key from waku.one → Account → Keys |
| Muse Code, or any MCP client | a remote (streamable HTTP) server at `https://api.waku.one/mcp` in its MCP settings |

Grok Bot and Muse Code are not yet tested by us. Grok Bot runs in the cloud,
and its connector form takes a URL and a header rather than a browser sign-in,
which is why it needs a key. Keep that key in Grok Bot's own form, never in a
file in this repo.

### Carry your skills too

```bash
waku skill export --to claude,codex    # ~/.claude/skills/ and ~/.codex/skills/
waku skill export --project            # ./.claude/skills/, which Muse Code also reads
```

Each skill folder is copied as it is. A copy you changed in the other agent is
kept unless you pass `--force`. Skills that call Waku's own tools (a calendar
skill calls `create_event`) arrive as instructions without those tools behind
them. Saving skills into Waku Memory, so a cloud agent like Grok Bot can recall
them, waits until Waku Memory has a place for skills.

## Live data for research (treg)

[treg](https://treg.to) is an MCP server with thousands of endpoints behind
it: search results, keyword data, companies and people, social profiles, ad
libraries, web pages. With it connected, a question like "research the
competitors of mem0" is answered from live sources rather than the model's
memory.

```bash
pip install -e '.[mcp]'
waku connect treg            # or /connect treg in the dashboard chat
```

That adds `{"name": "treg", "url": "https://treg.to/mcp/", "oauth": true}` to
`~/.waku/mcp.json`, next to any servers already there, and opens treg's own
sign-in page once. Restart Waku and its tools appear as `treg_*`. Running it
again adds nothing; a server you named `treg` that points somewhere else is
left alone, and the command says so. On your own machine treg is your own
account and bills you directly. The **Connections** page shows treg as
connected, not signed in or not added, with a Connect button that runs the
same `/connect treg` in the chat.

A hosted Waku Agent on waku.one needs none of this: its container reaches treg
through the platform's relay, and the calls are charged to its credits
([hosted/README.md](../hosted/README.md)). To use your own treg account there
instead, click Manage on the treg card and paste an org-scoped treg key:
calls then go straight to `https://treg.to/mcp/` and treg bills your account,
not your credits. Clear the key to go back to the relay.

`TREG_API_KEY` works the same on your own machine: when it is set in `.env`,
Waku reaches the `treg` server in `mcp.json` at treg.to with that key instead
of the sign-in, and the key is sent only to treg.

## Let Jev decide which memories earn a slot

```bash
TYPESAFE_API_KEY=...      # typesafe.ai
WAKU_SLOT_GATE=jev
```

With both set, Jev scores every retrieved memory against your message and only
the ones that change the answer go into the prompt; it also scores facts before
consolidation stores them. One call per turn, about a quarter of a second. Leave
either unset, or let TypeSafe be unreachable, and Waku behaves as before. The
TypeSafe card on Connections sets both.

## Connect MCP servers

```bash
pip install -e '.[mcp]'
```

One command adds any Model Context Protocol server, and its tools appear to
the agent, namespaced `<server>_<tool>` (and on the dashboard's Tools page):

```bash
waku mcp add linear                                  # a name on the starter list: prints the sign-in link and opens your browser
waku mcp add myserver https://mcp.example.com/mcp    # any other remote server, by its address
waku mcp add myserver https://mcp.example.com/mcp --key-env MYSERVER_API_KEY   # one whose key is in .env
waku mcp add fs -- npx -y @modelcontextprotocol/server-filesystem /tmp    # a server this machine runs
waku mcp remove linear                               # deletes the entry and its sign-in
```

The starter list is `waku/connectors.toml`: Linear and Notion, which you sign
in to on their own page, GitHub, which reads a personal access token from
`GITHUB_PERSONAL_ACCESS_TOKEN` in `.env`, and Floo, which reads an API key
from `FLOO_KEY` in `.env`. Each entry is the vendor's own hosted
MCP server. Slack, Gmail and Google Drive have one too, and they are not on
the list yet: each takes sign-in only from a client registered with the vendor
beforehand, and Waku registers itself at sign-in. The list changes by pull
request. Waku runs no marketplace.

### Build and run apps with Floo

Floo runs production web apps that an agent builds: hosting, Postgres,
sign-in for people and agents, scheduled jobs, file storage, secrets and
logs. A person who connects Floo gives Waku the tools that create and
deploy those apps.

```bash
pip install -e '.[mcp]'
# Create a Floo API key in your Floo account, and put the key in .env:
# FLOO_KEY=<your Floo API key>
waku mcp add floo
```

That command adds `{"name": "floo", "url": "https://api.getfloo.com/mcp",
"auth_env": "FLOO_KEY"}` to `~/.waku/mcp.json`, next to any servers already
there. Restart Waku and its tools appear as `floo_*`: ask Waku to create an
app with `floo_create_app`, deploy the app, and read the deploy logs with
`floo_get_logs`. Floo's write tools ask the owner first, because the Floo
entry on the starter list names the write verbs in its `writes` list.
Running the command again adds nothing. Floo also offers OAuth sign-in:
`waku mcp add floo https://api.getfloo.com/mcp` writes an OAuth entry
instead, and `waku mcp login floo` signs the person in. The Floo MCP guide
lives at <https://getfloo.com/docs/guides/mcp>.

There are two more ways to add a remote server, and both take a starter name
or an address, never a command:

- **The dashboard.** The Connections page has a card for each starter entry
  under "Apps Waku can use", with a Connect button, and shows the sign-in link
  while one waits. "Add a server by address", under "For developers" at the foot of the page,
  takes any other address. A connected server's card has a Manage button, which
  opens its writes switch and Remove.
- **Chat, under `waku serve`.** Write "connect Linear" or "connect
  https://mcp.example.com/mcp".
  The agent asks the owner first (see "Always-on: waku serve" above), and after the yes it
  answers with the sign-in link. Open that link on the computer Waku runs on:
  the server sends the browser back to a port on that computer, so the link
  does not work from a phone. The owner gets one message when the server is
  connected: "Linear is connected: 14 tools, 6 of them write and will ask
  first." In the terminal chat and the dashboard chat the agent cannot ask
  for a yes, so it points at the command and the card instead.

The command writes `~/.waku/mcp.json`, which you can also edit by hand:

```json
{"servers": [{"name": "fs", "command": "npx",
  "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]}]}
```

Restart Waku after adding a server from the command line or the card. `waku
serve` loads a server's tools by itself once it is signed in.

**Node-free demo** — a tiny self-contained Python MCP server ships in the repo:

```bash
cp examples/mcp.demo.json .waku/mcp.json   # points at evals/fixtures/mcp_demo_server.py
make dashboard                               # demo_word_count / demo_reverse_text appear in Tools
```

Same pattern scales to any server, yours or a vendor's — no changes to Waku's code.

### Remote servers (Streamable HTTP)

A server that is already running somewhere else is named by `url` instead of
`command`. This is the MCP spec's transport for remote servers; the older
HTTP+SSE transport is deprecated and is not supported.

```json
{"servers": [{"name": "waku_memory",
              "url": "https://your-host/mcp",
              "auth_env": "WAKU_MEMORY_API_KEY"}]}
```

`waku mcp add <name> <address> --key-env VAR` writes this entry.
`auth_env` names an **environment variable**; its value is sent as
`Authorization: Bearer <value>`. The credential never goes in `mcp.json` —
that file gets pasted into bug reports, and a bearer token in one is a leaked
credential. If the variable is not exported, Waku says so by name rather than
connecting anonymously and letting the server's 401 look like an outage.

A remote server that restarts forgets every session it had, and answers the
next call with HTTP 404 "Session not found". Waku then opens a new session and
sends that call once more, as the MCP spec asks of a client. Calls that find
the session gone at the same moment share one new session.

### Signing in instead of holding a key

A server that speaks MCP's authorization spec needs no key at all. `waku mcp
add <name> <address>` writes this entry and signs in at once. Written by hand,
sign in with `waku mcp login <name>`:

```json
{"servers": [{"name": "waku_memory",
              "url": "https://your-host/mcp",
              "oauth": true}]}
```

Nothing is issued out of band and nothing is pasted anywhere. Waku registers
itself with the server, catches the redirect on `127.0.0.1:41765`, and keeps
the result in `~/.waku/mcp-auth/<server>.json`, written `0600` — one file per
server, so a corrupt one costs a single connection rather than all of them.
Delete that file to sign out.

When another program holds port 41765 at the first sign-in to a server, Waku
registers on another free port and keeps that port for that server. A server
Waku is already registered with keeps its port: when that port is held, the
sign-in does not start, and Waku says which port to free.

`oauth` and `auth_env` are two answers to one question, so naming both is
refused rather than resolved by precedence.

**A chat turn never opens a browser** (spec 038). Waku refreshes a token on
its own. When a server has no token, or its sign-in has lapsed and cannot be
refreshed, the turn leaves that server out and answers with everything else.
Under the reply one line names the server, once a day at most, and the
dashboard shows a Sign in button beside it. Telegram, Slack and WhatsApp get
the same line as text. The browser opens only when you ask: the button, "connect
<name>" in chat, or `waku mcp login <name>`. The Connections page marks the
server "needs sign-in". The dashboard also checks every sign-in server in the
background when it starts, and puts a card at the top of the chat for each
one that needs you: **Sign in**, or **Not now** to hear about it tomorrow.

### Which account am I signed in as?

```bash
waku mcp                      # every server, and the account each knows you as
waku mcp login waku_memory    # sign in again — as someone else, or after expiry
waku mcp logout waku_memory   # forget the token
```

Two agents pointed at the same server as two different people look exactly
like a broken server: you write something in one and the other cannot find it.
`waku mcp` prints the email, so the mismatch is visible in one line instead of
inferred from missing memories.

`login` signs out first on purpose. Without that the stored token is still
valid, the server never asks who you are, and "sign in as someone else"
silently keeps the account you were trying to leave.

Headless or over SSH there is no browser to open: the authorization URL is
printed, and you can finish the sign-in from any machine that has one.

Try it against the demo server, no remote host required:

```bash
python evals/fixtures/mcp_demo_server.py --http --port 8931
waku mcp add demo http://127.0.0.1:8931/mcp --no-auth
```

Requires `mcp>=2.1` (`pip install -e '.[mcp]'`). The 1.x SDK spelled this
transport differently and the remote branch does not work on it.

