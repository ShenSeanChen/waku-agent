# Conventions

How changes get made in waku-agent, for humans and coding agents alike. A rule
that a test can enforce belongs in the test instead of here, and `AGENTS.md`
lists those under "What CI blocks".

## 1. Language

Everything written into the repo is English: code, comments, docs, commit
messages, and issue and PR titles. Conversation can be in any language.

## 2. How much process a change needs

Process scales with how much work is thrown away if the change is wrong, and
with whether it changes something other code depends on. Line count does not
decide it.

| Tier | Examples | What to do |
|---|---|---|
| **Direct** | a bug fix, a copy change, a provider row, a skill, a test | Open the PR. The eval and the review are the guardrails. |
| **Short plan** | a tool behind an extra, a gateway, a dashboard view | Comment a 5–10 line plan on the issue before writing code, so a maintainer can point at the right rung early. |
| **Proposal** | a new top-level package; a change to the loop, the memory interfaces, the graph engine or the tool-call contract; a new core tool; anything that adds to every prompt | Write a design doc in `docs/` and get a maintainer's yes before any code. [agent-graphs-design.md](../agent-graphs-design.md) is the precedent and shows the bar. |

If you are unsure which tier you are in, ask on the issue. That conversation
costs less than a rejected PR.

## 3. Where new capability goes: the footprint ladder

The core is a narrow waist, and capability belongs at the edges. Every tool
Waku registers in `waku/tools/` is sent to the model on every call, so the
bar for adding one is deliberately high. A connected MCP server's tools are
the exception: they wait behind `load_tools` until a turn asks for them
(`waku/tools/on_demand.py`). Start at the top of this ladder and move down only when
the rung above cannot do the job:

1. **Extend something that already exists.** A new provider is one table in
   `waku/providers.toml` plus a logo — see
   [providers-registry.md](../providers-registry.md). A new memory backend
   matches an existing interface.
2. **A skill**: `skills/community/<name>/SKILL.md`. It is Markdown with no
   Python, and it costs no context until the model needs it.
3. **A CLI and a README.** Waku can already run any program on your machine,
   and a command-line tool with docs beside it costs nothing until it is used.
4. **A tool behind an extra**: `waku/tools/`, with heavy dependencies gated by
   an extra and off by default.
5. **A gateway**: one file in `waku/gateway/`. Gateways only move text: in
   through `waku.respond()` and out again, with no memory, tools or loop logic.
   A source for `waku serve` is one file in `waku/alwayson/sources/`. Its
   handler checks who sent the message, inserts one row into `events` and
   returns; it never calls `waku.respond()`.
6. **A new core tool, as a last resort.** It has to earn its place in every
   prompt.

The ladder has no rung for a new top-level package (like `waku/graph/`). That
is an architecture decision and needs a proposal (§2). `hosted/` is a
deployment of waku, not new capability inside it, so it sits on no rung of
this ladder either.

## 4. Testing

- `evals/deterministic/` holds 0/1 tests that run offline with no API key.
  `evals/judge/` holds scored LLM-judge evals. The two never mix: one is a unit
  test, and the other is a scored opinion. `evals/hosted_docker/` is a third
  tier: 0/1 and offline like the first, but needing a Docker daemon, so
  `make gate` does not run it and it has its own CI job.
- Every behaviour change gets a deterministic eval. A bug fix adds the case
  that would have caught the bug.
- **Prove the test can fail.** Break the thing it guards, watch it go red, put
  it back. A test that has never failed has never been tested. Say in the PR
  what you broke.
- Three shapes that pass forever, all three found in this repo: comparing a
  value to the constant that sets it (`assert payload["X"] == module.X` holds
  for every value of `X`, zero included); resting on a number that happens to
  equal a library default; and a `pytest.raises(match=...)` needle that matches
  pytest's `tmp_path`, which spells the test's own name, rather than the
  message the code writes. Pin the literal, or assert the behaviour.
- Never assert that a string appears in source. A test that greps for a
  function's name passes whether or not the function works, and keeps passing
  after it is deleted and written again wrong. Import it and call it.
- Write a guard as a closed set: allow what is named, refuse the rest. A guard
  that enumerates the ways to go wrong is a guess about an open set.
- A new route in `waku/ops/dashboard.py` needs two things beyond its handler:
  a pin in `evals/deterministic/test_dashboard_routes.py`, and a decision in
  `hosted/core/policy.py` about whether the hosted gateway passes, filters or
  blocks it. `test_route_contract.py` fails until you make that decision, and
  it does not guess a default for you.
- Run `make gate` and `make lint` before you push. CI runs the deterministic
  tier. The judge tier needs a key, so only `make gate` runs it.
- The dashboard's JavaScript has no test runner. Verify a frontend change in a
  browser, as [waku/ops/static/README.md](../../waku/ops/static/README.md)
  describes.

## 5. Git, commits and PRs

- `main` is protected. Every change lands through a PR whose checks pass, and a
  maintainer squash-merges it.
- **A commit message is about the code, not the conversation.** The subject
  says what changed, in under about 70 characters. The body says why, in a few
  lines, and then stops. Leave out who asked for it, what you tried first and
  the story of the session: a stranger reading `git log` wants the change.
  Reasoning worth keeping goes in a code comment next to the code it explains.
- One logical change per commit. A `uv.lock` change only rides along with a
  `pyproject.toml` change.
- A PR says how it was tested: the commands, and what you saw.

## 6. examples/ and video material

Two folders hold material that is not the product, and each has one job.

- **`examples/` holds short lessons about Waku itself.** Each one is a file a
  stranger can run in one command to learn exactly one thing, like
  `tiny_memory_agent.py`, which shows the loop's three steps with nothing else
  in frame.
- **`lab/` holds one folder per outside topic**: another agent, model or
  memory product, and how Waku's agent, memory and skills connect to it. Video
  work starts here. Every topic starts from `lab/_template/README.md`, and its
  README keeps the six playbook headings and a `Verified against:` line.

Five rules apply to both, and `evals/deterministic/test_rulebook.py` enforces
the first three:

1. **Nothing under `waku/` or `evals/` imports from `examples/` or `lab/`.** The
   dependency runs one way, always.
2. **`lab/` never ships.** The wheel packages only `waku/`, and the source
   distribution excludes `lab/`.
3. **`make gate` never depends on either folder.** A third-party SDK shipping a
   breaking release is their problem, not a red CI. A server that a test needs
   lives in `evals/fixtures/`.
4. **No new default dependencies.** Use the stdlib or an extra that already
   exists, or state the `pip install` in the file's own header.
5. **Anything that uses someone else's SDK carries a dated header** naming the
   version it was verified against. A silently rotted example is worse than no
   example.

**Graduation.** Lab code moves into `waku/` only through a normal PR at the
right tier (§2) and rung (§3). The topic's "Graduation" section then says where
the code went, and the lab keeps the experiment as the on-its-own-terms
baseline.

**Whiteboards.** `docs/whiteboards/` holds only boards that explain this
codebase. A board drawn for a video stays private: its `.excalidraw` source
and the script that draws it live outside the repo, and the lab topic commits
PNG screenshots only, in `screenshots/`. `lab/kimi-k3/` and `lab/pi-agent/`
predate this rule. The drawing toolkit is `scripts/whiteboard/`, and it never
ships.

**What stays out of the repo:** video scripts, subtitles and shot-by-shot
filming notes. A topic's "Video angle" section is a brief: the hook, the one
surprising finding, and which board to film.

## 7. Dependencies and extras

The default install is the stdlib plus the Anthropic and OpenAI clients, and
`mcp`, which connects Waku Memory. An optional feature goes behind an extra in `pyproject.toml`, and it fails with an
install hint, not a crash, when the extra is missing. A new core dependency
needs a discussion on an issue first.

## 8. Scope and framing

Scheduling is the flagship teaching task, but the project is growing toward a
full assistant. New providers, tools, gateways and integrations are welcome
when they are self-contained, tested, and keep the core legible. We decline
complexity that muddies how the system works or bloats the default path, and
we prefer opt-in extras.

Docs name providers neutrally (Anthropic, OpenAI, Gemini, DeepSeek, Kimi, GLM,
OpenRouter): no ranking, and no "open-source versus closed" framing.

## 9. The rulebook: what each file holds and how it grows

| File | Holds | How it grows |
|---|---|---|
| `AGENTS.md` | the routing table, hard rules, what CI blocks, commands | 100 lines at most (test). Push detail down into these files; never split it in two. |
| `docs/context/conventions.md` | process, testing, git, scope | Replace, never append. |
| `docs/architecture.md` | the system, and which file is which box | Present tense. A change that makes a sentence false fixes it in the same PR. |
| `docs/context/design-system.md` | how the dashboard looks, and which primitive to use | Changes with the design files. |
| `docs/context/writing-rules.md` | how we write English for a reader | A rule arrives with the Bad/Good pair that produced it. A rule that two others cover is deleted. |
| `docs/context/gotchas.md` | traps someone already stepped on | The only append-only file. Every entry has a date and a `Retire when:`; 40 entries at most (test). Anyone deletes an entry that no longer holds. |
| `docs/status.md` | what works, what is known-broken, what is deliberately not built | Rewritten whole, never appended; 120 lines at most (test). It holds no decisions. |
| `docs/context/maintainers.md` | how maintainers review, merge and release | Maintainers only. |

A rule that can become a test becomes one: write the test, add a row to "What
CI blocks" in `AGENTS.md`, and delete the sentence here.
