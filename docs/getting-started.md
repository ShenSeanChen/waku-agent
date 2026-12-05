# Getting started

Five steps take you from nothing to a Waku that remembers you. Each step ends
with a check, so you know it worked before you move on. Everything runs on your
own machine.

## 1. Install

```bash
pip install waku-agent
```

To read or change the code, clone it instead:

```bash
git clone https://github.com/ShenSeanChen/waku-agent && cd waku-agent
uv venv && uv pip install -e .
```

### Other ways to run it

In a checkout, `uv run waku …` needs no venv activation. Three ways to run it:

| Command | When |
|---|---|
| `uv run waku dashboard` | quick start, zero activation (recommended) |
| `source .venv/bin/activate` → `waku dashboard` | activate once, bare `waku` all session |
| `uv tool install .` → `waku dashboard` | install `waku` **globally**, forever |

**Check:** `waku connections` prints a list of integrations.

## 2. Add one key

```bash
cp .env.example .env
```

Set `WAKU_PROVIDER=` and paste that provider's key. Anthropic is the default;
OpenAI, Gemini, DeepSeek, MiniMax, Kimi, GLM, xAI, OpenRouter, Groq, Amazon
Bedrock, OpenCode Zen and OpenCode Go work the same way. You can also paste a key in the dashboard
later. Either way the key stays in a `.env` on your machine and is never sent
to the browser.

Waku reads a model key from three places, and the first one that has it wins:
environment variables set before Waku starts, the `.env` in the folder you run
Waku from (or the nearest folder above it), and `~/.waku/.env`. A key you paste
in the dashboard goes to the folder's `.env` when there is one, and to
`~/.waku/.env` when there is not, so Waku finds it from any folder. When Waku
finds no key, the dashboard's "Set up Waku" page lists the paths it checked,
and `waku connections` prints the same list under "Model key". A git worktree
does not see the main checkout's `.env`: start Waku in the main checkout, or
copy the key's line into `~/.waku/.env`.

**Check:** run `waku` and say hi. It answers in the terminal.

### Use an existing OpenAI-compatible proxy

Set the following values in the checkout's `.env` to use a proxy such as
CLIProxyAPI. Use the proxy's client key and a model ID from its `/v1/models`
endpoint. The model must support tool calls.

```dotenv
WAKU_PROVIDER=openai
WAKU_BASE_URL=http://127.0.0.1:8317/v1
OPENAI_API_KEY=your-proxy-client-key
WAKU_MODEL=gpt-5.6-luna
WAKU_SMALL_MODEL=gpt-5.6-luna
```

This example requires the proxy to offer `gpt-5.6-luna`. Waku sends chat
requests and model-list requests to the configured proxy. The proxy forwards
inference to its configured provider; this setup does not install a local model.
Restart Waku after editing `.env`. The proxy needs no configuration change or restart.

### Run it on a model on your own computer

Waku needs no key for a model server on your machine. Install
[Ollama](https://ollama.com/download), download a model that can call tools,
and point Waku at it:

```bash
ollama pull qwen3:8b
WAKU_PROVIDER=local waku
```

Your words stay on your machine. With Ollama running at its usual address,
the Models page shows Local as set up without anything typed: Waku asks
`http://localhost:11434/v1/models` whether a server answers, on this computer
only and at most every 30 seconds. `WAKU_LOCAL_PROBE=0` turns that off. LM Studio, llama.cpp's server and vLLM work
the same way: set `WAKU_LOCAL_BASE_URL` to the server's address, for example
`http://localhost:1234/v1` for LM Studio. The model must support tool calls,
because every Waku turn offers tools; `llama3` does not, and the server
refuses the turn.

### Explore a small local model

To explore the **LLM** page on a CPU-only computer, a smaller model is enough:

```bash
ollama pull qwen3:1.7b
```

The LLM explorer reads models from `~/.ollama/models` and connects to Ollama
at `127.0.0.1:11434`. Run Ollama as the same user as Waku, with models in
that folder. The explorer works independently of `WAKU_PROVIDER`, so chat
can keep using a proxy while the explorer runs a local model. Linux hardware
reporting reads the CPU name and total RAM from `/proc`.

If Ollama is not already running, start it from the checkout in one terminal:

```bash
./scripts/run-local-ollama.sh
```

The script uses `ollama` from your PATH, or `../runtime/bin/ollama` for a
folder-local installation beside the checkout. Set `OLLAMA_BIN` to use another
executable path. It binds to loopback, disables Ollama cloud features, and
uses one parallel request with a 4096-token context. It installs no system service.

In another terminal, run `make dashboard` and open
<http://localhost:7777/#model>. Select `qwen3:1.7b` and use **Run** or
**Open weights**. The explorer's button for opening macOS Terminal is unavailable
on Linux; use the browser's **Run** button instead. Press Ctrl+C in each terminal
to stop Waku and Ollama. The model files and Waku's saved memory remain on disk.

### Run it on open models in the cloud

Groq and Amazon Bedrock run open-weight models such as gpt-oss-120b and
Qwen3 on their own hardware, and the Models page lists both under "Inference
platforms". Groq reads `GROQ_API_KEY`. Bedrock reads a Bedrock API key from
`AWS_BEARER_TOKEN_BEDROCK`, the variable AWS's own tools read, so a key you
already exported for the AWS CLI works unchanged:

```bash
WAKU_PROVIDER=bedrock waku
```

Bedrock answers from `https://bedrock-mantle.us-east-1.api.aws/v1` by
default. That address lists its models and takes ids without a `-1:0` suffix.
Waku starts on `openai.gpt-oss-120b`; `deepseek.v3.2`, `qwen.qwen3-32b`,
`nvidia.nemotron-super-3-120b` and `mistral.devstral-2-123b` each called a
tool and are one pick away in the Models page. To use a `bedrock-runtime`
address instead, for example
`https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1`, set
`WAKU_BEDROCK_BASE_URL` to it and pick ids with the suffix, such as
`openai.gpt-oss-120b-1:0`. A model has to be
enabled in your AWS account before Bedrock answers for it.

## 3. Open the dashboard

```bash
waku dashboard          # → http://localhost:7777
```

`waku` and `waku dashboard` are two doors into the **same** Waku. The dashboard
is a small web server on your machine (`127.0.0.1`): the browser is the UI, and
the same process runs every turn. Set `TELEGRAM_BOT_TOKEN` and it starts your
Telegram bot too.

**Check:** send a message from the chat dock and watch the Overview diagram
light up as it flows through the harness.

## 4. Watch it remember

Say *"Remember that Alex prefers morning meetings."* Quit, and restart. Then
say *"Book a catch-up with Alex on Friday."*

**Check:** it books 9am, and **Memory ▸ Semantic** lists the fact. Your memory
is one file: `~/.waku/state.db`, the same from every folder. Set `WAKU_HOME`
to keep it somewhere else. If you ran Waku before v0.2, your memory is in the
`.waku/` folder you ran it from, and Waku keeps using it there until you copy
it: `mkdir -p ~/.waku && cp -R ./.waku/. ~/.waku/`.

## 5. Share memory with your other agents (optional)

[Waku Memory](https://www.waku.one) is a hosted memory that several agents
share, so a fact saved in Claude Code can be recalled here, and the other way
round.

```bash
waku plugin install waku@waku-memory    # or /plugin install waku@waku-memory in the dashboard chat
waku mcp login waku_memory              # sign in, once, in your browser
waku skill export --to claude,codex     # optional: carry Waku's skills too
```

Restart Waku to load the `waku_memory_*` tools.

**Check:** `waku mcp` names the account you signed in as, and
`waku connections` lists Waku Memory as connected.

To connect Claude Code, Codex, Hermes or Grok Bot to the same memory, see
[integrations](integrations.md#share-one-memory-with-your-other-agents-waku-memory).

Beside it, [treg](https://treg.to) gives Waku live data when it researches,
on your own treg account:

```bash
waku connect treg                       # or /connect treg in the dashboard chat
```

**Check:** `waku connections` lists treg as connected, and so does the
**Connections** page. More in
[integrations](integrations.md#live-data-for-research-treg).

## Next

- [The tour](tour.md): the dashboard's tabs, things to try, and the loop up close.
- [Integrations](integrations.md): voice, Telegram, calendars and MCP servers.
- [Commands](commands.md): every `waku` and `make` command.
