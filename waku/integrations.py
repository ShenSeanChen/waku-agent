"""Single registry for every user-configurable connection.

The declarations in this module intentionally have no I/O.  The read, write
and probe operations below the registry are added here too so all surfaces can
share one small public API.
"""

from __future__ import annotations

import importlib.util
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlsplit

from waku.loop.models import PROVIDERS, REGISTRY, Provider
from waku.memory.episodic.notion_store import normalize_database_id


class IntegrationState(StrEnum):
    """Where an integration stands, from empty to proven working.

    CONFIGURED exists because the other four could not tell two very different
    situations apart. "Telegram is missing its token" and "Telegram has
    everything and I simply have not probed it yet" both returned
    INSTALLED_BUT_UNCONFIGURED, and the dashboard renders that as "needs
    setup" — so a working Tavily key, a live Telegram gateway and a connected
    Notion database all told the user they needed setting up. The health store
    is empty on a fresh checkout, which means EVERY user saw that on their
    first visit, about integrations that were already working.
    """

    NOT_CONFIGURED = "not_configured"                        # nothing filled in
    INSTALLED_BUT_UNCONFIGURED = "installed_but_unconfigured"  # something REQUIRED is missing
    CONFIGURED = "configured"                                # complete, never tested
    CONNECTED = "connected"                                  # probed, and it worked
    ERROR = "error"


class ReloadMode(StrEnum):
    LIVE = "live"
    AGENT = "agent"
    GATEWAY = "gateway"


class FieldKind(StrEnum):
    TEXT = "text"
    BOOL = "bool"
    CHOICE = "choice"


@dataclass(frozen=True)
class EnvField:
    name: str
    label: str
    kind: FieldKind = FieldKind.TEXT
    required: bool = False
    secret: bool = False
    default: str = ""
    options: tuple[str, ...] = ()
    placeholder: str = ""
    help: str = ""
    option_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class IntegrationStatus:
    state: IntegrationState
    message: str = ""
    checked_at: str | None = None


@dataclass(frozen=True)
class Integration:
    key: str
    group: str
    name: str
    what: str
    env: tuple[EnvField, ...]
    extra: str | None
    import_name: str | None
    setup_url: str
    reload: ReloadMode
    enabled: Callable[[Mapping[str, str]], bool]
    probe: Callable[[Mapping[str, str]], None] | None
    normalize: Callable[[dict[str, str]], dict[str, str]] | None = None
    # Optional. A prompt a person copies from the connection's dialog and
    # gives to their own coding agent, which then walks them through making
    # the account or app this connection's values come from. It never holds a
    # secret. Empty means the dialog shows no "copy setup prompt" section.
    setup_prompt: str = ""


@dataclass(frozen=True)
class FieldView:
    name: str
    label: str
    kind: FieldKind
    required: bool
    secret: bool
    configured: bool
    last4: str
    options: tuple[str, ...] = ()
    value: str = ""
    help: str = ""
    option_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class IntegrationView:
    key: str
    group: str
    name: str
    what: str
    status: IntegrationStatus
    fields: tuple[FieldView, ...]
    install_command: str
    setup_url: str
    # For an AI provider: who runs the model. "maker" (the model maker's own
    # API), "platform" (another company runs open models on its hardware) or
    # "local" (a server on this computer). The Models page groups cards by it.
    tier: str = ""
    # Integration.setup_prompt, for the dialog's "Copy setup prompt" button.
    setup_prompt: str = ""


@dataclass(frozen=True)
class ApplyResult:
    ok: bool
    view: IntegrationView | None = None
    error: str = ""
    can_force: bool = False


def _positive_int(values: dict[str, str]) -> dict[str, str]:
    value = values.get("DISCORD_MAX_TURNS_PER_HOUR", "")
    if value:
        try:
            if int(value) <= 0:
                raise ValueError
        except ValueError:
            raise ValueError("DISCORD_MAX_TURNS_PER_HOUR must be a positive integer") from None
    return values


def _notion_normalize(values: dict[str, str]) -> dict[str, str]:
    value = values.get("NOTION_EPISODES_DATABASE_ID", "")
    if value:
        values["NOTION_EPISODES_DATABASE_ID"] = normalize_database_id(value)
    return values


def _darwin(env: Mapping[str, str]) -> bool:
    return sys.platform == "darwin" and bool(env.get("WAKU_APPLE_CALENDAR"))


def _darwin_tools(env: Mapping[str, str]) -> bool:
    return sys.platform == "darwin" and bool(env.get("WAKU_APPLE_TOOLS"))


# The page that says how to make the Slack app from the manifest. A link to
# the repository, because a card's setup link opens in the browser.
SLACK_SETUP = ("https://github.com/ShenSeanChen/waku-agent/blob/main/"
               "docs/integrations.md#slack-from-a-manifest")

# The prompt the Slack dialog offers under "No Slack app yet?". A person copies
# it into their own coding agent (Claude Code, Codex), which walks them through
# making the app. Its manifest is waku/alwayson/sources/slack-app-manifest.yaml
# with another name, so the scopes and the events are the ones in
# waku/alwayson/sources/slack.py (MANIFEST_SCOPES, MANIFEST_EVENTS,
# APP_SCOPE), and test_connections_review.py holds the two together.
SLACK_SETUP_PROMPT = """\
You are helping me connect my local Waku Agent to my Slack workspace. Waku Agent is an open-source agent that runs on my own computer. Its command `waku serve` answers when someone mentions its bot in Slack, and keeps answering later replies in that thread. I need my own Slack app for it. Walk me through the steps below one at a time, and wait for me to say each one is done before you go on.

Rules about secrets:
- Never ask me to paste a token into this chat, and never print one.
- Do not read, print or edit my .env file. I paste the tokens into Waku's dashboard myself.
- If I paste a token here by mistake, tell me to revoke it in Slack and make a new one.

How it works: the app uses Socket Mode, so my computer calls Slack and needs no public address. It needs two bot scopes, `app_mentions:read` to hear a mention and `chat:write` to answer in the thread, and one event, `app_mention`. Three more scopes are optional, and the manifest asks for them: `reactions:write` puts an eyes mark on a message Waku heard, and `channels:history` (public channels) and `groups:history` (private channels), with the events `message.channels` and `message.groups`, let Waku hear a later reply in a thread it already answered in, so I do not have to mention it again. With the history scopes Slack sends the app every message of a channel the bot is in. Waku keeps only a person's reply in a thread it already answered in, and drops the rest. It never answers a message at the top of a channel that does not mention it. If I do not want an optional scope, I remove its line from the manifest, and for a history scope its `message` event too. Mentions are still answered. Interactivity is on for Waku's Approve and Reject buttons. It needs no request URL.

Step 1. Create the app (I do this in the browser).
Open https://api.slack.com/apps and choose "Create New App", then "From a manifest". Pick my workspace, choose YAML, and paste this manifest:

```yaml
display_information:
  name: Waku Local
  description: My local Waku Agent. It answers when it is mentioned.
features:
  bot_user:
    display_name: Waku Local
    always_online: false
oauth_config:
  scopes:
    bot:
      - app_mentions:read
      - chat:write
      - reactions:write
      - channels:history
      - groups:history
settings:
  event_subscriptions:
    bot_events:
      - app_mention
      - message.channels
      - message.groups
  interactivity:
    is_enabled: true
  org_deploy_enabled: false
  socket_mode_enabled: true
  token_rotation_enabled: false
```

Step 2. Install it (browser).
On the app's "Install App" page, install it to my workspace. If my workspace needs an admin to approve apps, tell me to ask the admin.

Step 3. Make the app-level token (browser).
On "Basic Information", under "App-Level Tokens", generate a token with the scope `connections:write`. It starts with `xapp-`.

Step 4. Find the bot token (browser).
On "Install App", copy the "Bot User OAuth Token". It starts with `xoxb-`.

Step 5. Choose a channel.
In Slack, in the channel where I want the agent, I type `/invite @Waku Local`. Then I open the channel's details. The channel id is at the bottom of the About tab, and it starts with C. Waku hears only the channels on its list, and an empty list hears nobody.

Step 6. Put the three values into Waku (I do this myself).
Open Waku's dashboard at http://127.0.0.1:7777/#connections (the command `waku dashboard` starts it), open the Slack card, and fill in:
- "Bot token": the `xoxb-` token. Its name in .env is SLACK_BOT_TOKEN.
- "App-level token": the `xapp-` token. Its name in .env is SLACK_APP_TOKEN.
- "Allowed channels": the channel id, or several with commas between them. Its name in .env is SLACK_ALLOWED_CHANNELS.
Press Save. The dashboard writes them to the .env file Waku reads. That is the .env in my project folder if there is one, else ~/.waku/.env. Without the dashboard, I add the same three lines to that file in my own editor.

Step 7. Install the Slack extra and check.
Run `pip install 'waku-agent[slack]'` in the Python environment Waku runs in. From a source checkout it is `pip install -e '.[slack]'`. Then press "Test connection" on the Slack card, or run `waku connections`. Both ask Slack whether the two tokens work, and name a scope that is missing. A missing optional scope is named too, and it is not a failure. Neither prints a token.

Step 8. Start it and test.
Run `waku serve` and leave it running. It reads .env when it starts, so start it again after any change to the tokens or the channels. Its log should say "(slack) listening for mentions in 1 allowed channel(s)". In the channel, write `@Waku Local hello`. An eyes mark should appear on my message, and a reply should come in the thread under it. Then I reply in that thread without a mention, and a second answer should come.

If no reply comes, check these in order: `waku serve` is running; the channel id is in "Allowed channels"; the bot was invited to that channel; `waku connections` says "connected" on its Slack line; Waku has a key for an AI provider, because the reply comes from a model. Waku answers mentions in a channel, and replies in a thread it already answered in. It does not answer a direct message to the bot.

If a mention is answered and a reply in the thread is not: on the app's "OAuth & Permissions" page the bot token scopes must include `channels:history` (and `groups:history` for a private channel), on "Event Subscriptions" the bot events must include `message.channels` (and `message.groups`), and the app must be reinstalled after either change. If no eyes mark appears, the scope `reactions:write` is missing.
"""

INTEGRATIONS: tuple[Integration, ...] = (
    # Spec 030: Slack has a card like Telegram's. `waku serve` hears Slack
    # (waku/alwayson/sources/slack.py), not the dashboard, so the row is LIVE:
    # a save writes .env and the dashboard starts nothing. Its test is the
    # check `waku connections` makes (slack_status).
    Integration("slack", "Channels", "Slack",
                "Lets Waku answer Slack mentions while waku serve runs.",
                (EnvField("SLACK_BOT_TOKEN", "Bot token", required=True, secret=True,
                          help="Starts with xoxb-. The Bot User OAuth Token of your own Slack app."),
                 EnvField("SLACK_APP_TOKEN", "App-level token", required=True, secret=True,
                          help="Starts with xapp-. It opens the Socket Mode connection."),
                 EnvField("SLACK_ALLOWED_CHANNELS", "Allowed channels",
                          help="Channel ids the agent hears, comma-separated. Empty means it "
                               "hears nobody.")),
                "slack", "slack_sdk", SLACK_SETUP, ReloadMode.LIVE,
                lambda env: bool(env.get("SLACK_BOT_TOKEN")), None,
                setup_prompt=SLACK_SETUP_PROMPT),
    Integration("telegram", "Channels", "Telegram", "Lets Waku receive and send Telegram messages.",
                (EnvField("TELEGRAM_BOT_TOKEN", "Bot token", required=True, secret=True),
                 EnvField("TELEGRAM_ALLOWED_USER", "Allowed user")), "telegram", "telegram",
                "https://t.me/BotFather", ReloadMode.GATEWAY,
                lambda env: bool(env.get("TELEGRAM_BOT_TOKEN")), None),
    Integration("discord", "Channels", "Discord", "Lets Waku answer in a Discord server.",
                (EnvField("DISCORD_BOT_TOKEN", "Bot token", required=True, secret=True),
                 EnvField("DISCORD_ALLOWED_USER", "Allowed user"),
                 EnvField("DISCORD_ALLOWED_CHANNEL", "Allowed channel"),
                 EnvField("DISCORD_REQUIRE_MENTION", "Require mention", FieldKind.BOOL),
                 EnvField("DISCORD_MAX_TURNS_PER_HOUR", "Max turns per hour"),
                 EnvField("DISCORD_HOME", "Workspace directory")), "discord", "discord", "",
                ReloadMode.GATEWAY, lambda env: bool(env.get("DISCORD_BOT_TOKEN")), None,
                _positive_int),
    Integration("whatsapp", "Channels", "WhatsApp", "Lets Waku answer WhatsApp messages via the Meta Cloud API.",
                (EnvField("WHATSAPP_TOKEN", "Access token", required=True, secret=True),
                 EnvField("WHATSAPP_PHONE_NUMBER_ID", "Phone number ID", required=True),
                 EnvField("WHATSAPP_APP_SECRET", "App secret", required=True, secret=True),
                 EnvField("WHATSAPP_VERIFY_TOKEN", "Webhook verify token", required=True, secret=True),
                 EnvField("WHATSAPP_ALLOWED_PHONE", "Allowed phone",
                          help="Without '+' prefix. Empty = answer anyone.")),
                "whatsapp", "httpx", "https://developers.facebook.com/apps",
                ReloadMode.GATEWAY, lambda env: bool(env.get("WHATSAPP_TOKEN")), None),
    Integration("google_calendar", "Calendar & Productivity", "Google Calendar",
                "Lets Waku create and update Google Calendar events.",
                (EnvField("WAKU_GOOGLE_CALENDAR", "Enable Google Calendar", FieldKind.BOOL),
                 EnvField("WAKU_GOOGLE_CALENDAR_ID", "Calendar ID", default="primary")),
                "gcal", "googleapiclient", "https://developers.google.com/calendar/api/quickstart/python",
                ReloadMode.AGENT, lambda env: bool(env.get("WAKU_GOOGLE_CALENDAR")), None),
    Integration("apple_calendar", "Calendar & Productivity", "Apple Calendar",
                "Lets Waku work with Apple Calendar on this Mac.",
                (EnvField("WAKU_APPLE_CALENDAR", "Enable Apple Calendar", FieldKind.BOOL),
                 EnvField("WAKU_APPLE_CALENDARS", "Calendars")), None, None, "", ReloadMode.AGENT,
                _darwin, None),
    Integration("apple_tools", "Calendar & Productivity", "Apple Tools",
                "Lets Waku use Apple Mail and other local Apple tools.",
                (EnvField("WAKU_APPLE_TOOLS", "Enable Apple tools", FieldKind.BOOL),), None, None,
                "", ReloadMode.AGENT, _darwin_tools, None),
    Integration("pdf", "Calendar & Productivity", "PDF reading",
                "Lets Waku read a local PDF file a few pages at a time.",
                (EnvField("WAKU_PDF_TOOLS", "Enable PDF reading", FieldKind.BOOL),),
                "pdf", "pypdf", "", ReloadMode.AGENT,
                lambda env: bool(env.get("WAKU_PDF_TOOLS")), None),
    Integration("notion", "Memory & Storage", "Notion database (memory store)",
                "Stores episodic memory in a Notion database.",
                (EnvField("WAKU_EPISODIC_STORE", "Episodic store", FieldKind.CHOICE,
                          default="sqlite", options=("sqlite", "notion")),
                 EnvField("NOTION_TOKEN", "Integration token", required=True, secret=True),
                 EnvField("NOTION_EPISODES_DATABASE_ID", "Episodes database ID", required=True)),
                "notion", "notion_client", "https://www.notion.so/my-integrations", ReloadMode.AGENT,
                lambda env: env.get("WAKU_EPISODIC_STORE") == "notion", None, _notion_normalize),
    Integration("mem0", "Memory & Storage", "Mem0", "Stores semantic memory in the Mem0 service.",
                (EnvField("WAKU_SEMANTIC_STORE", "Semantic store", FieldKind.CHOICE,
                          default="sqlite", options=("sqlite", "mem0")),
                 EnvField("MEM0_API_KEY", "API key", required=True, secret=True,
                          help="From app.mem0.ai. The adapter sends infer=False so add() always "
                               "stores — a bake-off against it measures retrieval, not Mem0's "
                               "own extraction step."),
                 EnvField("MEM0_USER_ID", "User id", help="Defaults to 'waku'. Change it only if "
                                                          "several people share one Mem0 account.")),
                "arena", "mem0", "", ReloadMode.AGENT,
                lambda env: env.get("WAKU_SEMANTIC_STORE") == "mem0", None),
    Integration("zep", "Memory & Storage", "Zep", "Stores semantic memory in a Zep temporal graph.",
                (EnvField("WAKU_SEMANTIC_STORE", "Semantic store", FieldKind.CHOICE,
                          default="sqlite", options=("sqlite", "zep")),
                 EnvField("ZEP_API_KEY", "API key", required=True, secret=True,
                          help="From getzep.com. Facts become graph edges with validity dates, so a "
                               "correction supersedes the old value instead of ranking beside it — "
                               "the one backend built for the update test."),
                 EnvField("ZEP_USER_ID", "User id", help="Defaults to 'waku'. Zep scopes a graph per user."),
                 EnvField("ZEP_MAX_WAIT_SECONDS", "Max wait (s)",
                          help="Ingestion is asynchronous: graph.add returns in ~0.2s with the episode "
                               "unprocessed, and the text is not searchable until Zep has turned it into "
                               "nodes and edges. Waku polls until it has, up to this long. Default 120 — "
                               "raise it if seeding times out, never lower it to make a benchmark finish.")),
                "arena", "zep_cloud", "", ReloadMode.AGENT,
                lambda env: env.get("WAKU_SEMANTIC_STORE") == "zep", None),
    Integration("langmem", "Memory & Storage", "LangMem",
                "Stores semantic memory in a LangGraph store via LangMem.",
                (EnvField("WAKU_SEMANTIC_STORE", "Semantic store", FieldKind.CHOICE,
                          default="sqlite", options=("sqlite", "langmem")),
                 EnvField("WAKU_LANGMEM_POSTGRES", "Postgres URL",
                          help="Optional. Without it LangGraph's InMemoryStore is used, which its own "
                               "docs describe as a reference implementation whose data dies with the "
                               "process — fine for a benchmark run, not a persistence story."),
                 EnvField("OPENAI_API_KEY", "OpenAI key", required=True, secret=True,
                          help="LangMem has no key of its own; it bills through embeddings. Semantic "
                               "search needs this or the store is a plain key-value dict.")),
                "arena", "langmem", "", ReloadMode.AGENT,
                lambda env: env.get("WAKU_SEMANTIC_STORE") == "langmem", None),
    Integration("supabase", "Memory & Storage", "Supabase", "Stores semantic memory in Supabase pgvector.",
                (EnvField("WAKU_SEMANTIC_STORE", "Semantic store", FieldKind.CHOICE,
                          default="sqlite", options=("sqlite", "supabase")),
                 EnvField("SUPABASE_URL", "Project URL", required=True),
                 EnvField("SUPABASE_SERVICE_KEY", "Service key", required=True, secret=True,
                          help="Embeddings also require OPENAI_API_KEY (optionally OPENAI_EMBED_MODEL).")),
                "supabase", "supabase", "", ReloadMode.AGENT,
                lambda env: env.get("WAKU_SEMANTIC_STORE") == "supabase", None),
    Integration("tavily", "Search & Observability", "Web search", "Search the web, through Tavily.",
                (EnvField("TAVILY_API_KEY", "API key", secret=True),), None, None,
                "https://tavily.com", ReloadMode.LIVE, lambda env: bool(env.get("TAVILY_API_KEY")), None),
    # Spec 014: a person's own treg key. Its card is treg's MCP card
    # (waku/tools/treg.py), which opens this row's dialog; views.js draws no
    # second card for it. Saving rebuilds the agent, which reconnects treg
    # with the key (treg.resolve), so the switch is live on the next message.
    Integration("treg", "Search & Observability", "treg",
                "Your own treg key. treg then bills your treg account, not your Waku credits.",
                (EnvField("TREG_API_KEY", "API key", secret=True,
                          help="An org-scoped key from your treg dashboard. It is sent only to treg."),),
                None, None, "https://treg.to", ReloadMode.AGENT,
                lambda env: bool(env.get("TREG_API_KEY")), None),
    # Spec 005: Jev decides which memories earn a slot. Both fields, or it
    # stays off: WAKU_SLOT_GATE=jev is the switch, the key is the credential.
    Integration("typesafe", "Memory & Storage", "TypeSafe Jev",
                "Lets Jev decide which memories earn a place in each answer.",
                (EnvField("TYPESAFE_API_KEY", "API key", secret=True),
                 EnvField("WAKU_SLOT_GATE", "Set to jev to turn it on")), None, None,
                "https://typesafe.ai", ReloadMode.LIVE,
                lambda env: env.get("WAKU_SLOT_GATE") == "jev" and bool(env.get("TYPESAFE_API_KEY")),
                None),
    Integration("otel", "Search & Observability", "OpenTelemetry", "Exports traces to an OTLP collector.",
                (EnvField("OTEL_EXPORTER_OTLP_ENDPOINT", "OTLP endpoint"),), "tracing", "opentelemetry",
                "", ReloadMode.AGENT, lambda env: bool(env.get("OTEL_EXPORTER_OTLP_ENDPOINT")), None),
)


def _integration_from_provider(name: str, provider: Provider) -> Integration:
    if provider.key_optional:
        # A model server on this computer: the address is what matters, and a
        # key is only for a server someone put behind one.
        fields = (EnvField(provider.base_url_env, "Server address", default=provider.base_url or ""),
                  EnvField(provider.key_env, "API Key (optional)", secret=True))
    else:
        fields = (EnvField(provider.key_env, "API Key", secret=True),)
    if provider.base_url_env and provider.endpoints:
        fields += (EnvField(provider.base_url_env, "Base URL", FieldKind.CHOICE,
                            default=provider.base_url or "",
                            options=tuple(endpoint.base_url for endpoint in provider.endpoints),
                            option_labels=tuple(endpoint.label for endpoint in provider.endpoints)),)
    # label_text() falls back to the title-cased row name, so this changes
    # nothing for a row that never sets `label` -- only waku-platform does.
    label = provider.label_text(name)
    about = ("A model server on this computer, such as Ollama or LM Studio."
             if provider.key_optional else f"Uses {label} models.")
    return Integration(name, "AI Providers", label,
                       about,
                       fields, None, None, "",
                       ReloadMode.AGENT, lambda env, p=provider, n=name: _provider_ready(env, n, p),
                       _provider_probe)


def _provider_ready(env: Mapping[str, str], name: str, provider: Provider) -> bool:
    """The Connections card's "configured": a key, or for a key_optional row
    an address, being the chosen provider, or a server answering at its
    default address. Same rule as Provider.has_credentials, read from the env
    the page passes in."""
    from waku.loop.models import local_server_answers

    if env.get(provider.key_env):
        return True
    if not provider.key_optional:
        return False
    return (env.get("WAKU_PROVIDER") == name
            or bool(provider.base_url_env and env.get(provider.base_url_env))
            or local_server_answers(provider.base_url))


def provider_integrations() -> tuple[Integration, ...]:
    # A hidden_unless_env row (the hosted free tier) must appear in no local
    # page or list — see Provider.is_visible().
    return tuple(_integration_from_provider(name, provider) for name, provider in PROVIDERS.items()
                 if provider.is_visible())


def registry() -> tuple[Integration, ...]:
    return provider_integrations() + INTEGRATIONS


def _env_example_provider_integrations() -> tuple[Integration, ...]:
    """Like provider_integrations(), but for the file that gets committed:
    .env.example must read the same on every machine, so a hidden_unless_env
    row is skipped unconditionally — even on a host where it happens to be
    visible right now (a tenant container generating its own copy)."""
    return tuple(_integration_from_provider(name, provider) for name, provider in PROVIDERS.items()
                 if not provider.hidden_unless_env)


# T2 implementation: the cache path mirrors waku.ops.catalog's .waku storage.
_IMPORT_OK: dict[str, bool] = {}
_HEALTH: dict[str, IntegrationStatus] | None = None
_gateway_status_provider: Callable[[str], IntegrationStatus | None] | None = None
_gateway_reloader: Callable[[set[str]], dict[str, IntegrationStatus]] | None = None


def _health_path() -> Path:
    # Keep CLI and Dashboard aligned with the rest of Waku's runtime files.
    from waku.config import load_settings

    return load_settings().home / "connections_health.json"


def _reset_import_cache() -> None:
    _IMPORT_OK.clear()


def _extra_installed(import_name: str) -> bool:
    if import_name not in _IMPORT_OK:
        try:
            _IMPORT_OK[import_name] = importlib.util.find_spec(import_name) is not None
        except ValueError:
            # Test doubles and a few lazy optional packages can be present in
            # sys.modules without a spec; they are still importable in practice.
            _IMPORT_OK[import_name] = import_name in sys.modules
    return _IMPORT_OK[import_name]


def _health() -> dict[str, IntegrationStatus]:
    global _HEALTH
    if _HEALTH is not None:
        return _HEALTH
    _HEALTH = {}
    try:
        raw = json.loads(_health_path().read_text(encoding="utf-8"))
        for key, value in raw.items():
            _HEALTH[key] = IntegrationStatus(IntegrationState(value["state"]), value.get("message", ""),
                                             value.get("checked_at"))
    except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
        pass
    return _HEALTH


def _save_health() -> None:
    path = _health_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({key: asdict(value) for key, value in _health().items()}), encoding="utf-8")
        temp.replace(path)
    except OSError:
        pass


def record_health(key: str, status: IntegrationStatus) -> None:
    checked_at = status.checked_at or datetime.now(UTC).isoformat()
    _health()[key] = IntegrationStatus(status.state, status.message, checked_at)
    _save_health()


def invalidate_health(key: str) -> None:
    _health().pop(key, None)
    _save_health()


def register_gateway_status_provider(fn: Callable[[str], IntegrationStatus | None]) -> None:
    global _gateway_status_provider
    _gateway_status_provider = fn


def register_gateway_reloader(fn: Callable[[set[str]], dict[str, IntegrationStatus]]) -> None:
    global _gateway_reloader
    _gateway_reloader = fn


def _configured(field: EnvField, value: str) -> bool:
    if field.kind is FieldKind.BOOL:
        return value not in ("", "0")
    return bool(value)


def _status(integration: Integration, env: Mapping[str, str]) -> IntegrationStatus:
    values = [env.get(field.name, "") for field in integration.env]
    enabled = integration.enabled(env)
    any_configured = any(_configured(field, value) for field, value in zip(integration.env, values, strict=True))
    if not enabled and not any_configured:
        message = "macOS only" if integration.key.startswith("apple_") and sys.platform != "darwin" else ""
        return IntegrationStatus(IntegrationState.NOT_CONFIGURED, message)
    missing = [field.name for field in integration.env if field.required and not env.get(field.name)]
    if missing:
        return IntegrationStatus(IntegrationState.INSTALLED_BUT_UNCONFIGURED, f"missing {', '.join(missing)}")
    if integration.import_name and not _extra_installed(integration.import_name):
        return IntegrationStatus(IntegrationState.INSTALLED_BUT_UNCONFIGURED, f"missing {integration.extra} extra")
    if integration.reload is ReloadMode.GATEWAY and _gateway_status_provider:
        status = _gateway_status_provider(integration.key)
        if status is not None:
            return status
    # Everything required is present and the extra is installed. Whether it
    # actually WORKS is a separate question, answered only by a probe — so the
    # honest answer when no probe has run is "configured", not "needs setup".
    return _health().get(integration.key, IntegrationStatus(IntegrationState.CONFIGURED,
                                                            "configured — not tested yet"))


def list_integrations() -> tuple[IntegrationView, ...]:
    env = os.environ
    views = []
    for integration in registry():
        fields = tuple(
            FieldView(field.name, field.label, field.kind, field.required, field.secret,
                      _configured(field, env.get(field.name, "")),
                      env.get(field.name, "")[-4:] if field.secret else "",
                      field.options, "" if field.secret else env.get(field.name, field.default), field.help,
                      field.option_labels)
            for field in integration.env
        )
        views.append(IntegrationView(integration.key, integration.group, integration.name, integration.what,
                                     _status(integration, env), fields,
                                     f"pip install -e '.[{integration.extra}]'" if integration.extra else "",
                                     integration.setup_url,
                                     REGISTRY.get(integration.key, {}).get("tier", "")
                                     if integration.group == "AI Providers" else "",
                                     integration.setup_prompt))
    return tuple(views)


def list_providers() -> tuple[IntegrationView, ...]:
    """AI Provider integrations only."""
    return tuple(view for view in list_integrations() if view.group == "AI Providers")


def list_connections() -> tuple[IntegrationView, ...]:
    """Non-provider integrations: channels, memory, search, observability, productivity."""
    return tuple(view for view in list_integrations() if view.group != "AI Providers")


def render_env_example_block() -> str:
    """Render the deterministic Connections section of ``.env.example``."""
    lines = [
        "# BEGIN GENERATED CONNECTIONS",
        "# Generated by scripts/generate_env_example.py; definitions live in waku/integrations.py",
        "",
        "WAKU_PROVIDER=anthropic",
    ]
    group = ""
    for integration in _env_example_provider_integrations() + INTEGRATIONS:
        if integration.group != group:
            group = integration.group
            lines.extend(("", f"# ── {group} ──"))
        lines.extend(("", f"# ── {integration.name} ──", f"# {integration.what}"))
        if integration.extra:
            lines.append(f"# Install: pip install -e '.[{integration.extra}]'")
        if integration.setup_url:
            lines.append(f"# Setup: {integration.setup_url}")
        for field in integration.env:
            if field.help:
                lines.append(f"# {field.help}")
            if field.kind is FieldKind.BOOL:
                lines.append("# Set to 1 to enable.")
            elif field.kind is FieldKind.CHOICE:
                lines.append(f"# Choices: {', '.join(field.options)}.")
            lines.append(f"# {field.name}={field.default}")
    lines.extend(("", "# END GENERATED CONNECTIONS", ""))
    return "\n".join(lines)


def _slack_api(method: str, token: str) -> tuple[dict, dict]:
    """One call to Slack's Web API: (the JSON body, the response headers with
    lower-case names). The token goes to slack.com and nowhere else."""
    request = urllib.request.Request(f"https://slack.com/api/{method}", data=b"",
                                     headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - fixed provider endpoint
        headers = {name.lower(): value for name, value in response.headers.items()}
        return json.loads(response.read().decode("utf-8") or "{}"), headers


def slack_status(env: Mapping[str, str] | None = None, fetch=None,
                 extra_installed: bool | None = None) -> tuple[bool | None, str]:
    """Slack's line for `waku connections` (spec 025, decision 5): (whether
    `waku serve` would hear a mention, the line). None means Slack is not set
    up at all, which is not a failure.

    With both tokens set it asks Slack two things. `auth.test` says whose bot
    token this is and which scopes it holds, and a scope the Slack source or
    sender needs and the token lacks is named. An optional scope it lacks
    (slack.OPTIONAL_SCOPES) is named on a connected line, with what is missed. `apps.connections.open` says
    whether the app-level token may open a Socket Mode connection. No token is
    ever part of the line.
    """
    from waku.alwayson.sources import slack

    env = os.environ if env is None else env
    bot, app = env.get("SLACK_BOT_TOKEN", "").strip(), env.get("SLACK_APP_TOKEN", "").strip()
    if not bot and not app:
        return None, f"not configured · create the app from {slack.MANIFEST}"
    for name, value in (("SLACK_BOT_TOKEN", bot), ("SLACK_APP_TOKEN", app)):
        if not value:
            return False, f"{name} is not set · docs/integrations.md, \"Slack from a manifest\""
    if not bot.startswith("xoxb-") or not app.startswith("xapp-"):
        return False, ("SLACK_BOT_TOKEN starts xoxb- (the Bot User OAuth Token) and "
                       "SLACK_APP_TOKEN starts xapp- (an app-level token): check which is which")
    if not (_extra_installed("slack_sdk") if extra_installed is None else extra_installed):
        return False, "needs the slack extra: pip install 'waku-agent[slack]'"
    try:
        who, headers = (fetch or _slack_api)("auth.test", bot)
        if not who.get("ok"):
            return False, f"Slack refused SLACK_BOT_TOKEN ({who.get('error', 'no reason given')})"
        held = {scope.strip() for scope in headers.get("x-oauth-scopes", "").split(",")}
        missing = [scope for scope in slack.BOT_SCOPES if scope not in held]
        if missing:
            return False, (f"the bot token is missing the scope{'s' if len(missing) > 1 else ''} "
                           f"{' and '.join(missing)}: add under OAuth & Permissions, then "
                           "reinstall the app")
        opened, _ = (fetch or _slack_api)("apps.connections.open", app)
    except (OSError, ValueError):
        return False, "could not reach Slack to check the tokens"
    if not opened.get("ok"):
        if opened.get("error") == "missing_scope":
            return False, (f"SLACK_APP_TOKEN is missing the scope "
                           f"{opened.get('needed') or slack.APP_SCOPE}: generate an app-level "
                           "token with it under Basic Information")
        return False, f"Slack refused SLACK_APP_TOKEN ({opened.get('error', 'no reason given')})"
    channels = [c for c in env.get("SLACK_ALLOWED_CHANNELS", "").split(",") if c.strip()]
    if not channels:
        return False, ("the tokens work, and SLACK_ALLOWED_CHANNELS is empty, so nobody "
                       "is heard: put a channel id in it")
    # An optional scope the token lacks is named, and it is not a failure:
    # mentions are answered without it.
    without = "".join(f" · no {what} without the scope {scope}"
                      for scope, what in slack.OPTIONAL_SCOPES.items() if scope not in held)
    return True, (f"connected · workspace {who.get('team', '?')} as {who.get('user', '?')} · "
                  f"hears {len(channels)} channel{'' if len(channels) == 1 else 's'}{without}")



def approvers_status(env: Mapping[str, str] | None = None,
                     run=None) -> tuple[bool | None, str]:
    """The PR desk's approvers for `waku connections` (spec 035): who is
    mapped, and the role GitHub gives each login on each repository right
    now. None means approvals in Slack are not set up, which is not a failure.
    The line names logins and roles, never a token."""
    from waku.alwayson import approvals
    from waku.tools import github

    env = os.environ if env is None else env
    if not env.get("WAKU_APPROVERS", "").strip():
        return None, "not configured · set WAKU_APPROVERS=<slack user id>:<github login>"
    mapped = approvals.approvers(env)
    if not mapped:
        return False, "WAKU_APPROVERS holds no <slack user id>:<github login> pair"
    if not env.get("WAKU_DIGEST_CHANNEL", "").strip():
        return False, "WAKU_DIGEST_CHANNEL is not set, so no review is asked in Slack"
    repos = [r.strip() for r in env.get("WAKU_GITHUB_REPOS", "").split(",")
             if github._REPO_RE.match(r.strip())]
    if not repos:
        return False, "WAKU_GITHUB_REPOS is not set, so there is no repository to review"
    roles = [(login, repo, approvals.permission(repo, login, run))
             for login in mapped.values() for repo in repos]
    said = ", ".join(f"{login} {role or 'unknown'} on {repo}" for login, repo, role in roles)
    ok = any(role in approvals.WRITE_ROLES for _, _, role in roles)
    return ok, f"{len(mapped)} mapped · {said}"

def cli_main() -> int:
    """Print the current Connections surface and return a meaningful exit code."""
    from rich.console import Console

    console = Console()
    group = ""
    failed = False
    for view in list_integrations():
        if view.group != group:
            group = view.group
            console.print(f"\n[bold]{group}[/bold]")
        status = view.status
        label = status.state.replace("_", " ")
        detail = status.message if status.state is not IntegrationState.NOT_CONFIGURED else ""
        checked = f" (checked {status.checked_at})" if status.checked_at else ""
        console.print(f"  {view.name:<20} {label}{' · ' + detail if detail else ''}{checked}")
        if status.state is IntegrationState.ERROR and any(field.configured for field in view.fields):
            failed = True

    from waku.config import (
        DOTENV_PATH,
        HOME_DOTENV_PATH,
        describe_home,
        home_notice,
        load_settings,
        resolve_home,
    )
    from waku.tools.treg import status as treg_status
    from waku.tools.waku_memory import status as waku_memory_status

    # Where this run keeps its memory, and which .env files supplied the keys.
    console.print("\n[bold]Home[/bold]")
    console.print(f"  {'Memory folder':<20} {describe_home(resolve_home())}", markup=False)
    env_files = ", ".join(path for path in (DOTENV_PATH, HOME_DOTENV_PATH) if path) or "none found"
    console.print(f"  {'.env read':<20} {env_files}", markup=False)
    if notice := home_notice():
        console.print(f"  {notice}", markup=False)

    # Where a model key was looked for, in the order the places win (spec 013).
    # Paths and yes-or-no only: no value is printed.
    from waku.key_locations import cli_lines, model_key_locations

    console.print("\n[bold]Model key[/bold]")
    for line in cli_lines(model_key_locations()):
        console.print(f"  {line}", markup=False)

    # Waku Memory is not an .env field like the rows above: it is a server in
    # mcp.json with a sign-in token beside it, so its line comes from there.
    console.print("\n[bold]Shared memory[/bold]")
    console.print(f"  {'Waku Memory':<20} {waku_memory_status(load_settings().home)}", markup=False)
    # treg the same way: an MCP server with a sign-in, not an .env field.
    console.print("\n[bold]Live data[/bold]")
    console.print(f"  {'treg':<20} {treg_status(load_settings().home)}", markup=False)
    # Slack for `waku serve` (spec 025): two tokens that Slack is asked about
    # here, so a missing scope is named before the first mention goes unheard.
    slack_ok, slack_line = slack_status()
    console.print("\n[bold]Always-on[/bold]")
    console.print(f"  {'Slack':<20} {slack_line}", markup=False)
    # The PR desk (spec 035): who may approve a drafted review, as GitHub
    # says now.
    approvers_ok, approvers_line = approvers_status()
    console.print(f"  {'PR approvers':<20} {approvers_line}", markup=False)
    return int(failed or slack_ok is False or approvers_ok is False)


def _find_integration(key: str) -> Integration | None:
    return next((item for item in registry() if item.key == key), None)


def _env_path() -> Path:
    from waku.config import env_write_path

    return env_write_path()


def _safe_error(exc: Exception, values: Mapping[str, str], integration: Integration) -> str:
    message = str(exc)
    for field in integration.env:
        if field.secret and (secret := values.get(field.name)):
            message = message.replace(secret, "***")
    return message or "connection test failed"


def _notion_probe(values: Mapping[str, str]) -> None:
    from waku.memory.episodic.notion_store import NotionEpisodeStore

    NotionEpisodeStore(values.get("NOTION_TOKEN"), values.get("NOTION_EPISODES_DATABASE_ID"))


def _google_calendar_probe(values: Mapping[str, str]) -> None:
    from waku.config import load_settings
    from waku.tools import calendar

    calendar.probe_google_calendar(
        load_settings().home,
        values.get("WAKU_GOOGLE_CALENDAR_ID", "") or "primary",
    )


def _apple_calendar_probe(values: Mapping[str, str]) -> None:
    from waku.tools import calendar

    calendar.probe_apple_calendar()


def _apple_tools_probe(values: Mapping[str, str]) -> None:
    from waku.tools import apple

    apple.probe_apple_tools()


def _tavily_probe(values: Mapping[str, str]) -> None:
    body = json.dumps({"api_key": values.get("TAVILY_API_KEY", ""), "query": "health check", "max_results": 1}).encode()
    request = urllib.request.Request("https://api.tavily.com/search", body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - fixed provider endpoint
        if response.status >= 300:
            raise ValueError(f"Tavily returned HTTP {response.status}")


def _slack_probe(values: Mapping[str, str]) -> None:
    """Ask Slack whether the two tokens work and hold the scopes `waku serve`
    needs: the same check `waku connections` prints."""
    ok, line = slack_status(values)
    if not ok:
        raise ValueError(line)


def _treg_probe(values: Mapping[str, str]) -> None:
    """Ask treg whether the key is good: GET /tools lists the team's own tools,
    is free, writes nothing and answers 401 on a bad key. Straight to treg.to,
    never through a relay, and never `balance`."""
    request = urllib.request.Request("https://treg.to/tools",
                                     headers={"X-Treg-Token": values.get("TREG_API_KEY", ""),
                                              "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310 - fixed provider endpoint
            if response.status >= 300:
                raise ValueError(f"treg returned HTTP {response.status}")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError("treg did not accept this key") from None
        raise ValueError(f"treg returned HTTP {exc.code}") from None


def _otel_probe(values: Mapping[str, str]) -> None:
    """Check that the configured OTLP/gRPC collector accepts TCP connections."""
    endpoint = values.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    parsed = urlsplit(endpoint if "://" in endpoint else f"//{endpoint}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("OTLP endpoint must be a valid host:port") from exc
    if (not parsed.hostname or port is None or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or parsed.username or parsed.password):
        raise ValueError("OTLP endpoint must be host:port (for example localhost:4317)")
    connection = socket.create_connection((parsed.hostname, port), timeout=3)
    connection.close()


def _provider_probe(values: Mapping[str, str]) -> None:
    # Catalog has the provider-specific URL logic; a list operation is safe and
    # is deliberately the same non-writing check used by the existing UI.
    from waku.ops import catalog

    provider = next((name for name, item in PROVIDERS.items()
                     if item.key_env in values
                     or (item.key_optional and item.base_url_env and item.base_url_env in values)), "")
    if not provider:
        return
    # A Save must validate the candidate key/endpoint, never a cached result
    # produced by a previous credential for the same URL.
    result = catalog.list_models(provider, use_cache=False)
    if result.get("error"):
        raise ValueError(result["error"])


def _probed(integration: Integration) -> Integration:
    if integration.key == "apple_calendar":
        return Integration(**{**integration.__dict__, "probe": _apple_calendar_probe})
    if integration.key == "apple_tools":
        return Integration(**{**integration.__dict__, "probe": _apple_tools_probe})
    if integration.key == "google_calendar":
        return Integration(**{**integration.__dict__, "probe": _google_calendar_probe})
    if integration.key == "notion":
        return Integration(**{**integration.__dict__, "probe": _notion_probe})
    if integration.key == "tavily":
        return Integration(**{**integration.__dict__, "probe": _tavily_probe})
    if integration.key == "slack":
        return Integration(**{**integration.__dict__, "probe": _slack_probe})
    if integration.key == "treg":
        return Integration(**{**integration.__dict__, "probe": _treg_probe})
    if integration.key == "otel":
        return Integration(**{**integration.__dict__, "probe": _otel_probe})
    return integration


def _current_view(key: str) -> IntegrationView | None:
    return next((view for view in list_integrations() if view.key == key), None)


def _write_updates(updates: Mapping[str, str], clear: tuple[str, ...]) -> None:
    from dotenv import set_key, unset_key

    path = _env_path()
    for name in clear:
        unset_key(str(path), name)
        os.environ.pop(name, None)
    for name, value in updates.items():
        set_key(str(path), name, value)
        os.environ[name] = value


def _restore(path: Path, contents: str | None, environment: Mapping[str, str | None]) -> None:
    if contents is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    else:
        path.write_text(contents, encoding="utf-8")
    for name, value in environment.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def apply_integration(key: str, values: Mapping[str, str], clear: tuple[str, ...] = (), *, force: bool = False) -> ApplyResult:
    integration = _find_integration(key)
    if integration is None:
        return ApplyResult(False, error="unknown integration")
    # Providers have cross-field switching semantics and therefore their own API.
    if integration.group == "AI Providers":
        return ApplyResult(False, error="use apply_provider for AI Providers")
    fields = {field.name: field for field in integration.env}
    if any(name not in fields for name in values) or any(name not in fields for name in clear):
        return ApplyResult(False, error="unknown configuration field")
    merged = {field.name: os.environ.get(field.name, field.default) for field in integration.env}
    updates: dict[str, str] = {}
    clears = tuple(clear)
    for name, raw in values.items():
        field = fields[name]
        value = str(raw)
        if field.secret and not value:
            continue
        if field.kind is FieldKind.BOOL:
            value = "1" if value.strip() and value.strip() != "0" else ""
        elif field.kind is FieldKind.CHOICE and value not in field.options:
            return ApplyResult(False, error=f"{name} must be one of: {', '.join(field.options)}")
        merged[name] = value
        updates[name] = value
    for name in clears:
        merged[name] = ""
        updates.pop(name, None)
    try:
        if integration.normalize:
            merged = integration.normalize(dict(merged))
            updates = {name: merged[name] for name in updates}
        enabled = integration.enabled(merged)
        missing = [field.name for field in integration.env if field.required and enabled and not merged.get(field.name)]
        if missing:
            return ApplyResult(False, error=f"missing {', '.join(missing)}")
        if enabled and integration.import_name and not _extra_installed(integration.import_name):
            return ApplyResult(False, error=f"missing {integration.extra} extra")
        tested = False
        effective = _probed(integration)
        if enabled and effective.probe and not force:
            effective.probe(merged)
            tested = True
    except Exception as exc:
        return ApplyResult(False, error=_safe_error(exc, merged, integration), can_force=True)
    changed = set(updates) | set(clears)
    path = _env_path()
    contents = path.read_text(encoding="utf-8") if path.exists() else None
    before = {name: os.environ.get(name) for name in changed}
    try:
        invalidate_health(key)
        _write_updates(updates, clears)
        if integration.reload is ReloadMode.AGENT:
            from waku.ops import browser_agent

            if error := browser_agent.rebuild():
                raise RuntimeError(error)
        elif integration.reload is ReloadMode.GATEWAY and _gateway_reloader:
            statuses = _gateway_reloader({key})
            status = statuses.get(key)
            if status and status.state is IntegrationState.ERROR:
                raise RuntimeError(status.message or "gateway failed to start")
            if status:
                record_health(key, status)
        if force:
            record_health(key, IntegrationStatus(IntegrationState.ERROR, "Saved without a successful test"))
        elif tested or integration.reload is ReloadMode.GATEWAY:
            record_health(key, IntegrationStatus(IntegrationState.CONNECTED))
    except Exception as exc:
        _restore(path, contents, before)
        record_health(key, IntegrationStatus(IntegrationState.ERROR, _safe_error(exc, merged, integration)))
        if integration.reload is ReloadMode.GATEWAY and _gateway_reloader:
            _gateway_reloader({key})
        return ApplyResult(False, error=_safe_error(exc, merged, integration))
    return ApplyResult(True, _current_view(key))


def test_integration(key: str) -> IntegrationView:
    integration = _find_integration(key)
    if integration is None:
        raise ValueError("unknown integration")
    values = {field.name: os.environ.get(field.name, field.default) for field in integration.env}
    if not integration.enabled(values):
        view = _current_view(key)
        assert view is not None
        # Switched off. The two "not ready" states survive as they are — turning
        # a toggle off doesn't fill in a missing token. Anything that WAS ready
        # (configured / connected / error) drops to CONFIGURED, because a
        # disabled integration must never keep claiming it is connected.
        state = (
            view.status.state
            if view.status.state in (IntegrationState.NOT_CONFIGURED,
                                     IntegrationState.INSTALLED_BUT_UNCONFIGURED)
            else IntegrationState.CONFIGURED
        )
        status = IntegrationStatus(state, "integration is disabled", view.status.checked_at)
        return IntegrationView(view.key, view.group, view.name, view.what, status, view.fields,
                               view.install_command, view.setup_url, view.tier,
                               view.setup_prompt)
    effective = _probed(integration)
    if effective.probe is None:
        view = _current_view(key)
        assert view is not None
        status = IntegrationStatus(view.status.state, "no test available", view.status.checked_at)
        return IntegrationView(view.key, view.group, view.name, view.what, status, view.fields,
                               view.install_command, view.setup_url, view.tier,
                               view.setup_prompt)
    try:
        effective.probe(values)
    except Exception as exc:
        record_health(key, IntegrationStatus(IntegrationState.ERROR, _safe_error(exc, values, integration)))
    else:
        record_health(key, IntegrationStatus(IntegrationState.CONNECTED))
    view = _current_view(key)
    assert view is not None
    return view


def _provider_can_serve(name: str) -> bool:
    """Whether `name` could answer a turn right now: it exists, and it has a
    key. `bool(env.get(key_env))` is the same test the Models grid colours a
    card with, so the two cannot disagree about what "configured" means."""
    selected = PROVIDERS.get(name)
    if selected is None:
        # Names a provider this build does not have. A stored setting outlives
        # the code that gave it meaning: a row removed from a release leaves
        # every user who had selected it pointing at nothing.
        return False
    return selected.has_credentials(name)


def _adoptable(selected: Provider, key: str | None) -> bool:
    """True when saving `selected` should also make it current.

    IT TAKES A KEY IN THIS CALL, not merely a key on file. The rule is "the
    first key you enter becomes your provider", and an adoption that fired on
    any save of an already-keyed provider is a wider rule than that sentence:
    test_saving_noncurrent_provider_does_not_activate_or_rebuild edits a base
    URL on a provider that happens to hold a key, while the current provider
    holds none, and that must stay a base-URL edit rather than a switch. The
    person is editing settings, not choosing a provider.

    Somebody already stranded on an unusable provider, who is not entering a
    key, is recovered by the dashboard's first-run gate instead
    (waku/ops/static/js/setup.js, needsSetup), which can ask rather than guess.
    """
    return bool(key) and not _provider_can_serve(
        os.environ.get("WAKU_PROVIDER", ""))


def apply_provider(provider: str, *, key: str | None = None, model: str | None = None,
                   small_model: str | None = None, base_url: str | None = None,
                   custom_key: str | None = None, force: bool = False,
                   activate: bool = True) -> ApplyResult:
    """Save provider fields and optionally make that provider active."""
    if provider not in PROVIDERS:
        return ApplyResult(False, error="unknown provider")
    from waku.ops import browser_agent, catalog

    previous = os.environ.get("WAKU_PROVIDER", "")
    selected = PROVIDERS[provider]
    # THE FIRST WORKING KEY BECOMES THE CURRENT PROVIDER, whatever the caller
    # asked for.
    #
    # The Models modal's save button sends activate=False on purpose: once you
    # have a provider that works, adding a second one should not silently move
    # your turns onto it. But that default is wrong in the one case where the
    # user has nothing -- they paste their first key, the save does not
    # activate, WAKU_PROVIDER still names whatever it named before, and the
    # next message fails with no visible reason.
    #
    # It is not hypothetical. On 2026-09-28 a hosted tenant's WAKU_PROVIDER
    # said `waku-platform` -- the free tier, whose row had just been removed
    # from the build -- so the setting named a provider that no longer
    # existed. They pasted a valid Anthropic key, the dashboard showed it
    # configured, and every turn went nowhere, quietly.
    #
    # So: adopt when the CURRENT provider cannot serve a turn and the one
    # being saved can. Both halves matter. Without the first, adding a second
    # provider hijacks a working setup; without the second, a save that
    # carries no key moves the user from one dead provider to another.
    if not activate and _adoptable(selected, key):
        activate = True
    switching = activate and provider != previous
    updates: dict[str, str] = {"WAKU_PROVIDER": provider} if activate else {}
    if model is not None:
        updates["WAKU_MODEL"] = model
    elif switching:
        updates["WAKU_MODEL"] = catalog.default_model_for(provider)
    if small_model is not None:
        updates["WAKU_SMALL_MODEL"] = small_model
    elif switching:
        updates["WAKU_SMALL_MODEL"] = ""
    if key:
        updates[selected.key_env] = key
    # Regional providers own their endpoint choice.  Keeping it beside that
    # provider's key prevents a MiniMax URL, for example, from leaking into Kimi
    # after a switch.  A legacy WAKU_BASE_URL for the current provider is
    # migrated the next time its endpoint is saved.
    if selected.base_url_env and (base_url is not None or switching):
        legacy = os.environ.get("WAKU_BASE_URL", "") if provider == previous else ""
        selected_base_url = (base_url or legacy or selected.configured_base_url() or "").strip()
        if selected_base_url:
            updates[selected.base_url_env] = selected_base_url
        updates["WAKU_BASE_URL"] = ""
    elif base_url is not None:
        updates["WAKU_BASE_URL"] = base_url
    if custom_key is not None:
        updates["WAKU_API_KEY"] = custom_key
    # The modal always submits its selected Base URL.  Compare effective values
    # rather than field presence so reopening and saving an unchanged provider
    # does not perform a synchronous network probe every time.
    current_key = os.environ.get(selected.key_env, "")
    legacy_base_url = os.environ.get("WAKU_BASE_URL", "") if provider == previous else ""
    current_base_url = legacy_base_url or selected.configured_base_url() or ""
    candidate_base_url = (
        updates.get(selected.base_url_env, current_base_url)
        if selected.base_url_env else updates.get("WAKU_BASE_URL", current_base_url)
    )
    key_changed = bool(key and key != current_key)
    base_url_changed = (
        base_url is not None
        and candidate_base_url.rstrip("/") != current_base_url.rstrip("/")
    )
    changed_updates = {
        name: value for name, value in updates.items()
        if (os.environ.get(name) or "") != value
    }
    path = _env_path()
    contents = path.read_text(encoding="utf-8") if path.exists() else None
    before = {name: os.environ.get(name) for name in changed_updates}
    try:
        # Validate a newly supplied key before persisting it.  catalog's probe
        # intentionally reads environment variables, so expose only the
        # candidate values for the duration of this non-writing request.
        candidate_key = key or os.environ.get(selected.key_env, "")
        if candidate_key and (key_changed or base_url_changed) and not force:
            probe_names = {"WAKU_PROVIDER", selected.key_env}
            if selected.base_url_env:
                probe_names.update({selected.base_url_env, "WAKU_BASE_URL"})
            probe_before = {name: os.environ.get(name) for name in probe_names}
            os.environ["WAKU_PROVIDER"] = provider
            os.environ[selected.key_env] = candidate_key
            if selected.base_url_env and selected.base_url_env in updates:
                os.environ[selected.base_url_env] = updates[selected.base_url_env]
                os.environ["WAKU_BASE_URL"] = ""
            elif base_url is not None:
                os.environ["WAKU_BASE_URL"] = base_url
            try:
                _provider_probe({selected.key_env: candidate_key})
            finally:
                for name, old in probe_before.items():
                    if old is None:
                        os.environ.pop(name, None)
                    else:
                        os.environ[name] = old
        if changed_updates:
            _write_updates(changed_updates, ())
        affects_active_agent = bool(changed_updates) and (provider == previous or activate)
        if affects_active_agent and browser_agent.current() is not None:
            if error := browser_agent.rebuild():
                raise RuntimeError(error)
            current_agent = browser_agent.current()
            if current_agent is not None:
                current_agent.tracer.event("config", {"from": {"provider": previous},
                                                       "to": {"provider": provider}})
        status = (IntegrationStatus(IntegrationState.ERROR, "Saved without a successful test")
                  if force else IntegrationStatus(IntegrationState.CONNECTED))
        record_health(provider, status)
    except Exception as exc:
        _restore(path, contents, before)
        result = _safe_error(exc, changed_updates, _find_integration(provider) or provider_integrations()[0])
        return ApplyResult(False, error=result, can_force=bool(key or os.environ.get(selected.key_env)))
    return ApplyResult(True, _current_view(provider))


def apply_provider_disabled(provider: str, *, disabled: bool) -> ApplyResult:
    """Toggle a provider's availability (the Models grid's enable/disable).

    Disabled providers are hidden from pickers/switchers but keep their key.
    The ACTIVE provider can't be disabled — switch to another provider first.
    """
    if provider not in PROVIDERS:
        return ApplyResult(False, error="unknown provider")
    if disabled and os.environ.get("WAKU_PROVIDER", "") == provider:
        return ApplyResult(False, error="cannot disable the current provider — switch to another provider first")
    current = {p.strip() for p in os.environ.get("WAKU_DISABLED_PROVIDERS", "").split(",") if p.strip()}
    updated = (current | {provider}) if disabled else (current - {provider})
    _write_updates({"WAKU_DISABLED_PROVIDERS": ",".join(sorted(updated))}, ())
    return ApplyResult(True, _current_view(provider))
