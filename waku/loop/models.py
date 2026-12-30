"""Model access — eight providers, one loop, zero framework.

The loop speaks one dialect: Anthropic's Messages shape (system/messages/tools
in, content blocks out). Providers plug in two ways:

  anthropic wire format (native)     → Anthropic, Kimi/Moonshot, GLM/Z.ai, MiniMax
  openai wire format (thin adapter)  → OpenAI, Google Gemini, DeepSeek, OpenRouter

Pick with WAKU_PROVIDER=anthropic|openai|gemini|deepseek|minimax|kimi|glm|openrouter
and set that provider's API key in .env. Override the model ids with WAKU_MODEL /
WAKU_SMALL_MODEL if the defaults below age out — they're just strings. This
matters most for openrouter: it's a single key in front of hundreds of models,
so WAKU_MODEL=<vendor>/<model> (e.g. "google/gemini-3.5-flash") picks whichever
one you want — and its defaults below are $0 ":free" ids, so it works with no
spend at all (rate-limited). The dashboard Settings tab lists the live catalog.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from waku.config import Settings

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderEndpoint:
    """One official regional endpoint and its matching model catalog."""

    label: str
    base_url: str
    catalog_url: str | None = None


@dataclass(frozen=True)
class Provider:
    kind: str        # 'anthropic' or 'openai' — the wire format
    key_env: str     # which env var holds the key
    base_url: str | None
    model: str       # default main model (the loop)
    small_model: str  # default cheap model (retrieval gate + consolidation)
    # Where to LIST this provider's models (the Settings picker). openai-wire
    # providers get {base_url}/models automatically; set this for providers
    # whose chat endpoint and catalog endpoint differ (e.g. kimi talks the
    # anthropic wire but lists models on its OpenAI-compatible API). The
    # defaults above are just starting points — any listed model is one click.
    catalog_url: str | None = None
    # The two models the chat switcher pins by default for this provider: a
    # flagship (top quality) and a fast one (cheap/low-latency). Distinct from
    # model/small_model — e.g. anthropic's loop default is sonnet-5, but the
    # flagship you'd showcase is opus-4.8. Blank falls back to model/small_model.
    flagship: str = ""
    fast: str = ""
    # Providers with separately-issued regional keys keep their endpoint choice
    # in a provider-specific env var.  WAKU_BASE_URL remains the global custom
    # override for backwards compatibility, but must not leak across providers.
    base_url_env: str = ""
    endpoints: tuple[ProviderEndpoint, ...] = ()
    # Seven opt-in fields, used only by the hosted free-tier row. Each
    # defaults to the behaviour every other row already has.
    label: str = ""
    hidden_unless_env: bool = False
    claims_families: bool = True
    catalog_from_base_url: bool = False
    model_env: str = ""
    small_model_env: str = ""
    scoped_credentials: bool = False
    # A server on your own machine (Ollama, LM Studio, llama.cpp, vLLM) asks
    # for no key. Such a row sends a placeholder instead of refusing to start,
    # and counts as set up once it is chosen or its address is set.
    key_optional: bool = False

    def label_text(self, name: str) -> str:
        """What the UI calls this row."""
        return self.label or name.replace("_", " ").title()

    def models_now(self) -> tuple[str, str]:
        """(model, small_model) with the environment overrides applied.

        Read at call time, never at import: PROVIDERS is built once when the
        module loads, and a tenant container sets these after that. Every
        reader of a row's models goes through here so none can miss it.
        """
        model = os.getenv(self.model_env, "").strip() if self.model_env else ""
        small = os.getenv(self.small_model_env, "").strip() if self.small_model_env else ""
        return (model or self.model, small or self.small_model)

    def is_visible(self) -> bool:
        """False while a hidden row's endpoint is unset -- a local user must
        never see the hosted row in a page, a list or an error message."""
        if not self.hidden_unless_env:
            return True
        return bool(os.getenv(self.base_url_env, "").strip()) if self.base_url_env else False

    def default_pair(self) -> list[str]:
        """[flagship, fast], deduped — the switcher's default picks.

        Falls back to models_now(), not the raw model/small_model fields, so
        a row with a model_env/small_model_env override (the hosted free
        tier) never hands out its TOML placeholder here — every reader of
        this pair (default_pinned_specs, _known_default_ids) would otherwise
        pin an id the container will never actually call.
        """
        model, small_model = self.models_now()
        pair = [self.flagship or model, self.fast or small_model]
        return list(dict.fromkeys(m for m in pair if m))

    def configured_base_url(self) -> str | None:
        """Provider-scoped endpoint, falling back to the built-in default."""
        configured = os.getenv(self.base_url_env, "").strip() if self.base_url_env else ""
        return configured or self.base_url

    def has_credentials(self, name: str) -> bool:
        """Could this row answer a turn without the person typing a key?

        True when its key is set. A key_optional row (a model server on this
        computer) is also ready once it is the chosen provider, its address
        is set, or a server answers at its default address, because it was
        never going to have a key.
        """
        if os.getenv(self.key_env, "").strip():
            return True
        if not self.key_optional:
            return False
        chosen = os.getenv("WAKU_PROVIDER", "").strip() == name
        address = bool(os.getenv(self.base_url_env, "").strip()) if self.base_url_env else False
        return chosen or address or local_server_answers(self.base_url)

    def catalog_for(self, base_url: str | None) -> str | None:
        """Return the catalog paired with *base_url*'s region."""
        normalized = (base_url or "").rstrip("/")
        for endpoint in self.endpoints:
            if endpoint.base_url.rstrip("/") == normalized:
                return endpoint.catalog_url
        return self.catalog_url


def _registry() -> dict:
    """Read waku/providers.toml -- the whole provider list, as data.

    A provider used to be a row here plus a pricing row, a key-url row, an
    .env.example block and two to four separate eval files: seven to nine files
    for what the rulebook calls a one-line change. It is now one table in that
    file and a logo, and everything below is built from it, so a provider pull
    request is a diff a maintainer can read at a glance.
    """
    path = Path(__file__).resolve().parents[1] / "providers.toml"
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _provider(row: dict) -> Provider:
    return Provider(
        kind=row["kind"], key_env=row["key_env"], base_url=row.get("base_url"),
        model=row["model"], small_model=row["small_model"],
        catalog_url=row.get("catalog_url"),
        flagship=row.get("flagship", ""), fast=row.get("fast", ""),
        base_url_env=row.get("base_url_env", ""),
        endpoints=tuple(ProviderEndpoint(e["label"], e["base_url"], e.get("catalog_url"))
                        for e in row.get("endpoints", ())),
        label=row.get("label", ""),
        hidden_unless_env=row.get("hidden_unless_env", False),
        claims_families=row.get("claims_families", True),
        catalog_from_base_url=row.get("catalog_from_base_url", False),
        model_env=row.get("model_env", ""),
        small_model_env=row.get("small_model_env", ""),
        scoped_credentials=row.get("scoped_credentials", False),
        key_optional=row.get("key_optional", False),
    )


LOCAL_PLACEHOLDER_KEY = "no-key-needed"

# A model server on this computer counts as set up when it answers at its
# own default address, so a person who installed Ollama and started it sees
# Local ready without typing anything (2026-11-29: a fresh install showed
# Local as not set up and offered no local model). One short request, to
# this computer only, at most every 30 seconds.
_ANSWERS_TTL, _ANSWERS_TIMEOUT = 30.0, 0.3
_answers_cache: dict[str, tuple[float, bool]] = {}


def local_server_answers(base_url: str | None) -> bool:
    """Whether a server on this computer answers `GET <base_url>/models`.
    False for any other host, always False in a hosted container, where
    localhost is the container and runs no model server, and never asked
    when WAKU_LOCAL_PROBE=0."""
    import time
    import urllib.parse
    import urllib.request

    if (not base_url or os.getenv("WAKU_HOSTED", "") == "1"
            or os.getenv("WAKU_LOCAL_PROBE", "").strip() == "0"):
        return False
    host = urllib.parse.urlsplit(base_url).hostname or ""
    if host not in ("localhost", "127.0.0.1", "::1"):
        return False
    now = time.monotonic()
    cached = _answers_cache.get(base_url)
    if cached and now - cached[0] < _ANSWERS_TTL:
        return cached[1]
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/models", timeout=_ANSWERS_TIMEOUT) as r:
            ok = 200 <= r.status < 300
    except Exception:  # noqa: BLE001 - not running is the common answer
        ok = False
    _answers_cache[base_url] = (now, ok)
    return ok
# The providers.toml row for a model server on this computer.
LOCAL = "local"


def local_thinking() -> bool:
    """May a local model think before it answers? Read from the environment on
    every call, so the chat's Thinking switch works on the next message."""
    return os.getenv("WAKU_LOCAL_THINKING", "") in ("1", "true", "yes")

REGISTRY: dict[str, dict] = _registry()
PROVIDERS: dict[str, Provider] = {name: _provider(row) for name, row in REGISTRY.items()}

# Where each provider's key actually comes from. Pointing at ".env.example"
# was useless advice for anyone who installed from PyPI — that file only exists
# in a git checkout, so the one instruction the message gave could not be
# followed by the people most likely to need it.
KEY_URLS: dict[str, str] = {name: row["key_url"] for name, row in REGISTRY.items()}


def _visible_names() -> list[str]:
    """Provider names a local user is allowed to see: every row, minus a
    hidden_unless_env row whose endpoint isn't set. Read at call time (never
    cached) because is_visible() depends on the environment, which a tenant
    container sets after PROVIDERS is built."""
    return sorted(name for name, provider in PROVIDERS.items() if provider.is_visible())


def _no_key_message(name: str, key_env: str) -> str:
    """Say what to set, where to get it, and WHICH file we read.

    The old message named one env var and pointed at a file that does not exist
    off a git checkout. Three things were missing and each one cost a search:
    the URL to get a key, the absolute path of the .env actually in play, and
    the fact that Waku speaks to eleven providers, not one.
    """
    from waku import config

    # Name the variable in every branch. "add the line there" without saying
    # which line is the same dead end as pointing at .env.example was.
    read = config.DOTENV_PATH or config.HOME_DOTENV_PATH
    home_env = config.resolve_home().path / ".env"
    where = (f"Add it to {read}:\n"
             f"    {key_env}=your-key-here"
             if read else
             f"No .env found from {os.getcwd()} upward or in {home_env.parent}.\n"
             f"    Create {home_env} so Waku finds the key from any folder:\n"
             f"    mkdir -p {home_env.parent} && echo '{key_env}=your-key-here' >> {home_env}")
    url = KEY_URLS.get(name)
    return (
        f"No API key for provider '{name}'.\n\n"
        f"  1. Get a key: {url}\n" if url else f"No API key for provider '{name}'.\n\n"
    ) + (
        f"  2. {where}\n\n"
        f"Other providers: {', '.join(_visible_names())}\n"
        f"Switch with WAKU_PROVIDER=<name> and that provider's key."
    )


def _families(provider: Provider) -> set[str]:
    """The model FAMILIES this provider ships — "claude", "grok", "gemini"...

    Taken from the provider's own four defaults rather than a hand-kept list, so
    a new provider is covered the moment it is added. Aggregators whose ids are
    vendor-namespaced ("anthropic/claude-3" on openrouter) are excluded by the
    caller: for them the first segment names a VENDOR, not the host.
    """
    names = (provider.model, provider.small_model, provider.flagship, provider.fast)
    return {n.split("-")[0].lower() for n in names if n and "/" not in n}


def _belongs_elsewhere(model: str, provider_name: str) -> bool:
    """Is this model name positively another provider's?

    Deliberately asks the POSITIVE question. "Does it not look like ours?" would
    drop anything unfamiliar — a legitimately odd id, a preview name, a model
    added since — and silently downgrade a deliberate choice. This only fires
    when the family is one some OTHER provider actually owns, which is the case
    that produces a 400 rather than a surprise.

    A row with claims_families = false (the hosted free tier) is left out of
    the owners below, because it fronts a live catalog behind a single
    placeholder id and its own family tells you nothing about what is valid
    there. It is still checked against those owners, and that is deliberate
    (spec 001, "The free tier is a provider"): a real anthropic owns
    "claude", so a leftover
    claude-* WAKU_MODEL under the hosted row is replaced by the row's own
    model rather than reaching the proxy, where it would meet the allowlist.
    """
    family = model.split("-")[0].lower()
    if "/" in model or not family:
        return False
    # DeepSeek and OpenCode both serve deepseek-* models. Keep every owner:
    # choosing the last row silently reset valid DeepSeek overrides to Pro.
    owners = {name for name, p in PROVIDERS.items()
              if p.claims_families and "/" not in (p.model or "x")
              and family in _families(p)}
    return bool(owners) and provider_name not in owners


def models_for(provider_name: str, model: str = "", small_model: str = "") -> tuple[str, str]:
    """The model ids a turn against `provider_name` will ACTUALLY run.

    One answer from one place. get_client builds its client with these, and
    settings_info/list_models report them, so the Models page can never name a
    model the next turn will not use — which is what spec 001 asks of the two
    readers ("report the model get_client will actually use, not the one in
    .env"). They drifted apart once already: the hosted row resolved a leftover
    claude-* to the deploy-time override in get_client while both readers still
    showed the leftover.

    A model name belongs to the provider it was configured FOR. WAKU_MODEL and
    WAKU_SMALL_MODEL are global, so code that switches provider — the arena
    races ten of them — carried anthropic's gate model to xAI, which answers
    `400 Model not found: claude-haiku-4-5-20251001`. The retrieval gate then
    FAILS OPEN by design, so it retrieved on every single turn for every
    non-anthropic model instead of deciding, and reported that as a normal
    "retrieve". A silent permanent failure wearing the costume of a healthy
    decision.

    So: a value INHERITED from the env for a different provider is dropped and
    the provider's own default fills in; a value the caller passed explicitly
    is kept, because that is a choice, not a leak. The two are distinguishable
    exactly when the value still equals the env string.
    """
    provider = PROVIDERS.get(provider_name)
    resolved: list[str] = []
    for attr, value in (("model", model), ("small_model", small_model)):
        inherited = os.getenv(f"WAKU_{attr.upper()}", "").strip()
        if inherited and value == inherited and _belongs_elsewhere(inherited, provider_name):
            value = ""
        resolved.append(value)
    default_model, default_small_model = provider.models_now() if provider else ("", "")
    return resolved[0] or default_model, resolved[1] or default_small_model


def _build_raw_client(provider_name: str, provider: Provider, api_key: str,
                      base_url: str | None, timeout: float):
    """Instantiate the SDK or adapter client for one validated provider."""
    if provider.kind == "anthropic":
        import anthropic

        kwargs: dict = {"api_key": api_key, "timeout": timeout}
        if base_url:
            kwargs["base_url"] = base_url
        client = anthropic.Anthropic(**kwargs)
        # Spec 011 B1: the hosted free tier's proxy is told which turn each
        # call belongs to, and answers what the turn was charged.
        return TurnTagged(client) if provider_name == PLATFORM else client
    # Only the local row is told so: its calls carry the Thinking switch.
    local = {"local": True} if provider_name == LOCAL else {}
    return OpenAICompatClient(api_key=api_key, base_url=base_url, timeout=timeout, **local)


def _build_fallback_target(name: str, timeout: float) -> FallbackTarget | None:
    """Build a FallbackTarget for `name` if it is visible, has credentials, and
    has a valid key; return None when not ready so unconfigured backups skip."""
    provider = PROVIDERS.get(name)
    if (provider is None or name == PLATFORM or provider.scoped_credentials
            or not provider.is_visible() or not provider.has_credentials(name)):
        return None
    api_key = os.getenv(provider.key_env, "").strip()
    if not api_key and provider.key_optional:
        api_key = LOCAL_PLACEHOLDER_KEY
    if not api_key:
        return None
    try:
        api_key.encode("latin-1")
    except UnicodeEncodeError:
        return None
    model, small_model = models_for(name)
    client = _build_raw_client(name, provider, api_key, provider.configured_base_url(), timeout)
    return FallbackTarget(name=name, client=client, model=model, small_model=small_model)


def get_client(settings: Settings):
    """Build the client for settings.provider and fill in default model ids.
    Returns anything with .messages.create(...) in the Anthropic shape."""
    provider = PROVIDERS.get(settings.provider)
    if provider is None:
        raise SystemExit(f"Unknown WAKU_PROVIDER '{settings.provider}'. "
                         f"Pick one of: {', '.join(_visible_names())}")

    # A hidden row that isn't configured yet must never build a client — it has
    # no endpoint to talk to, and the message needs to name the variable that
    # would turn it on, not "no API key", which would be misleading here.
    if not provider.is_visible():
        raise SystemExit(
            f"'{settings.provider}' is not configured: set {provider.base_url_env} "
            f"to enable it."
        )

    # .strip() so a trailing newline/space from a copy-paste doesn't corrupt the
    # auth header (headers are latin-1; a stray non-ASCII char errors cryptically).
    # A scoped_credentials row (the hosted free tier) never falls back to
    # WAKU_API_KEY: that global override exists for BYOK and must not outrank
    # the platform token a tenant container was actually given.
    api_key = (os.getenv(provider.key_env, "") if provider.scoped_credentials
              else (settings.api_key or os.getenv(provider.key_env, ""))).strip()
    if not api_key and provider.key_optional:
        # The OpenAI client refuses an empty key, and a local server ignores
        # whatever it is sent, so a fixed word stands in for one.
        api_key = LOCAL_PLACEHOLDER_KEY
    if not api_key:
        raise SystemExit(_no_key_message(settings.provider, provider.key_env))
    try:
        api_key.encode("latin-1")
    except UnicodeEncodeError:
        raise SystemExit(
            f"{provider.key_env} contains a non-ASCII character (e.g. a smart quote "
            f"or arrow from a bad paste). Re-paste the key with no spaces or line breaks."
        )

    # The ids the turn will run — resolved by models_for() above, which
    # settings_info and list_models call too, so the page and the turn cannot
    # name different models.
    settings.model, settings.small_model = models_for(
        settings.provider, settings.model, settings.small_model)
    # Same scoping as the key above: WAKU_BASE_URL is a global BYOK override
    # and must not leak into a scoped_credentials row's own endpoint.
    base_url = (provider.configured_base_url() if provider.scoped_credentials
               else settings.base_url or provider.configured_base_url())

    # a hung network call must never freeze a turn silently
    timeout = float(os.getenv("WAKU_LLM_TIMEOUT", "120"))
    primary = _build_raw_client(settings.provider, provider, api_key, base_url, timeout)

    if settings.provider != PLATFORM and settings.fallback_providers:
        seen = {settings.provider}
        fallbacks: list[FallbackTarget] = []
        for name in settings.fallback_providers:
            if name in seen or name in settings.disabled_providers:
                continue
            seen.add(name)
            if (target := _build_fallback_target(name, timeout)) is not None:
                fallbacks.append(target)
        if fallbacks:
            primary_target = FallbackTarget(
                name=settings.provider, client=primary,
                model=settings.model, small_model=settings.small_model)
            return FallbackClient(primary_target, fallbacks)
    return primary


#: HTTP status codes that trigger failover to the next configured provider.
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504, 529})
_LIMIT_WORDS = ("usage limit", "credit balance")
#: Cooldown after a retryable failure so subsequent turns skip the downed target.
FALLBACK_DOWN_SECONDS = 600.0


def _is_retryable(exc: BaseException) -> bool:
    """True for rate limits (429), server outages (5xx/529), quota exhaustion
    on 400, and transport/timeout failures. False for malformed requests (400),
    bad credentials (401/403), or missing models (404)."""
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        if status in RETRYABLE_STATUSES:
            return True
        if status == 400:
            msg = str(exc).lower()
            return any(word in msg for word in _LIMIT_WORDS)
        return False
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    name = type(exc).__name__
    return "Connection" in name or "Timeout" in name


@dataclass
class FallbackTarget:
    """One candidate provider in a FallbackClient chain."""

    name: str
    client: object
    model: str
    small_model: str
    down_until: float = 0.0


class _FallbackStream:
    """Stream context manager that fails over before any text delta is yielded."""

    def __init__(self, owner: FallbackClient, kwargs: dict) -> None:
        self._owner = owner
        self._kwargs = kwargs
        self._active = None
        self._active_cm = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self._active_cm is not None:
            cm, self._active_cm = self._active_cm, None
            return cm.__exit__(*exc)
        return False

    @property
    def text_stream(self):
        last_exc: BaseException | None = None
        for target in self._owner._candidates():
            call_kwargs = self._owner._rewrite_kwargs(target, self._kwargs)
            yielded = False
            cm = None
            s = None
            try:
                cm = target.client.messages.stream(**call_kwargs)
                s = cm.__enter__()
                for delta in s.text_stream:
                    if not yielded:
                        yielded = True
                        self._active_cm = cm
                        self._active = s
                    yield delta
                # Stream completed cleanly (even with 0 deltas): keep cm open until __exit__.
                self._active_cm = cm
                self._active = s
                return
            except Exception as exc:
                if yielded or not _is_retryable(exc):
                    if s is not None:
                        self._active_cm = cm
                        self._active = s
                    raise
                if s is not None and cm is not None:
                    cm.__exit__(type(exc), exc, exc.__traceback__)
                self._active_cm = None
                self._active = None
                self._owner._mark_down(target, exc)
                last_exc = exc
        if last_exc is not None:
            raise last_exc

    def get_final_message(self):
        if self._active is None:
            raise RuntimeError("get_final_message called before stream succeeded")
        return self._active.get_final_message()


class FallbackClient:
    """Tries primary first, failing over to configured backup providers on
    429/5xx/connection errors and cooling down the failed target."""

    def __init__(self, primary: FallbackTarget, fallbacks: list[FallbackTarget], *,
                 monotonic: Callable[[], float] = time.monotonic) -> None:
        self._primary = primary
        self._targets = [primary, *fallbacks]
        self._monotonic = monotonic
        self.messages = SimpleNamespace(create=self._create, stream=self._stream)

    def _candidates(self) -> list[FallbackTarget]:
        now = self._monotonic()
        ready = [t for t in self._targets if now >= t.down_until]
        return ready or list(self._targets)

    def _mark_down(self, target: FallbackTarget, exc: BaseException) -> None:
        target.down_until = self._monotonic() + FALLBACK_DOWN_SECONDS
        log.warning("Provider '%s' failed (%s); cooling down for %ds",
                    target.name, exc, int(FALLBACK_DOWN_SECONDS))

    def _rewrite_kwargs(self, target: FallbackTarget, kwargs: dict) -> dict:
        if target is self._primary:
            return kwargs
        requested = kwargs.get("model")
        is_small = (requested and requested == self._primary.small_model
                    and self._primary.small_model != self._primary.model)
        return {**kwargs, "model": target.small_model if is_small else target.model}

    def _create(self, **kwargs):
        last_exc: BaseException | None = None
        for target in self._candidates():
            call_kwargs = self._rewrite_kwargs(target, kwargs)
            try:
                return target.client.messages.create(**call_kwargs)
            except Exception as exc:
                if not _is_retryable(exc):
                    raise
                self._mark_down(target, exc)
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    def _stream(self, **kwargs):
        return _FallbackStream(self, kwargs)


# The hosted free tier's provider row (providers.toml), whose endpoint is the
# metering proxy in hosted/proxy/.
PLATFORM = "waku-platform"

# Which first-party app the turn came from (waku-memory spec 108), e.g.
# `waku-ios/1.2.2`. The hosted gateway passes it in only when well-formed;
# it is checked again here and at the proxy, and used for nothing but the
# channel on Waku Memory's usage and MCP rows. Same shape as
# hosted/core/client.py. Spec 117 adds `waku-slack` (a Slack turn, named by
# the always-on worker) and `waku-watch`.
CLIENT_HEADER = "X-Waku-Client"
_CLIENT_SHAPE = re.compile(r"waku-(ios|android|web|slack|watch)/[\w.\-]{1,40}", re.ASCII)


def client_name(value: str | None) -> str:
    """The X-Waku-Client value when it is well-formed, else ""."""
    return value if value and _CLIENT_SHAPE.fullmatch(value) else ""


@contextmanager
def turn_client(agent, value: str | None) -> Iterator[str]:
    """Label one turn with the app it came from, for as long as it runs.

    Two things carry the label, and each holds it in its own `client_name`:
    the `waku-platform` model client (TurnTagged), which sends it on every
    model call to the metering proxy, and the MCP bridge, which sends it on
    every request to Waku Memory (spec 117). Either may be missing: a local
    provider has no TurnTagged, and an agent without Waku Memory has no
    bridge. A malformed value labels nothing. Both are cleared when the turn
    ends, so a later turn is never labelled by an earlier one."""
    name = client_name(value)
    holders = [h for h in (getattr(agent, "client", None), getattr(agent, "mcp_bridge", None))
               if isinstance(h, TurnTagged) or hasattr(h, "set_client_name")]
    for holder in holders:
        _label(holder, name)
    try:
        yield name
    finally:
        for holder in holders:
            _label(holder, "")


def _label(holder, name: str) -> None:
    if isinstance(holder, TurnTagged):
        holder.client_name = name
    else:
        holder.set_client_name(name)


class _TaggedMessages:
    def __init__(self, owner: TurnTagged) -> None:
        self._owner = owner

    def _tag(self, kwargs: dict) -> dict:
        # The proxy reads the platform token from `x-api-key`. anthropic 2.x
        # sends an API key as `Authorization: Bearer` instead, so the header
        # is set here and the proxy gets the same one from every SDK version.
        headers = {**(kwargs.get("extra_headers") or {}), **self._owner.auth_headers()}
        if self._owner.turn_id:
            headers["X-Waku-Turn"] = self._owner.turn_id
        if self._owner.client_name:
            headers[CLIENT_HEADER] = self._owner.client_name
        kwargs["extra_headers"] = headers
        return kwargs

    def create(self, **kwargs):
        return self._owner.client.messages.create(**self._tag(kwargs))

    def stream(self, **kwargs):
        return self._owner.client.messages.stream(**self._tag(kwargs))

    def __getattr__(self, name: str):
        return getattr(self._owner.client.messages, name)


class TurnTagged:
    """The `waku-platform` client (spec 011 B1). Every model call carries
    `X-Waku-Turn: <turn_id>`, which the metering proxy reads and never
    forwards to Anthropic, and `charges()` asks the proxy what the turn was
    charged: `GET /v1/turns/<turn_id>/charges` answers
    `{"model_usd", "calls", "credits", "credits_state"}`, the last one "ok",
    "low" or "empty" for the person's Waku credits (spec 042). It goes to the same proxy, with the
    same platform token, as every model call; no other provider sends either.
    """

    def __init__(self, client) -> None:
        self.client = client
        self.turn_id = ""
        self.client_name = ""   # X-Waku-Client for this turn, or ""
        self.messages = _TaggedMessages(self)

    def __getattr__(self, name: str):
        return getattr(self.client, name)

    def auth_headers(self) -> dict:
        """The platform token as `x-api-key`, which hosted/proxy/ authenticates
        on, whatever header the installed anthropic SDK sends by default."""
        key = getattr(self.client, "api_key", None)
        return {"x-api-key": key} if key else {}

    def charges(self, turn_id: str) -> dict | None:
        """The proxy's answer for one turn, or None: an older proxy, a turn
        it never saw (404) and an unreachable proxy all leave the receipt's
        estimate in place, and never fail the turn."""
        try:
            answer = self.client.get(f"/v1/turns/{turn_id}/charges", cast_to=object,
                                     options={"timeout": 10.0, "max_retries": 0,
                                              "headers": self.auth_headers()})
        except Exception:
            return None
        return answer if isinstance(answer, dict) else None


_REASONING_OPEN, _REASONING_CLOSE = "<reasoning>", "</reasoning>"


def _split_reasoning(text: str) -> tuple[str | None, str]:
    """(reasoning, reply) for a reply that STARTS with <reasoning>...</reasoning>.

    gpt-oss on Amazon Bedrock writes its reasoning into the answer text this
    way (spec 036). Only a closed block at the very start counts, after any
    leading whitespace; a reply that mentions the tag anywhere else, or never
    closes it, comes back as (None, text), unchanged."""
    body = text.lstrip()
    if not body.startswith(_REASONING_OPEN):
        return None, text
    end = body.find(_REASONING_CLOSE)
    if end < 0:
        return None, text
    reasoning = body[len(_REASONING_OPEN):end].strip()
    return reasoning, body[end + len(_REASONING_CLOSE):].lstrip()


def _reasoning_from_text(thinking: str):
    """A thinking block for reasoning that arrived inside the answer text.
    from_text marks it so _to_openai does not send it back as
    reasoning_content, a field this endpoint never used."""
    return SimpleNamespace(type="thinking", thinking=thinking, from_text=True)


class OpenAICompatClient:
    """Speaks the Anthropic Messages shape the loop expects, backed by an
    OpenAI-style chat.completions API. The adapter preserves reasoning and
    provider metadata that subsequent tool requests need to echo back.
    """

    def __init__(self, api_key: str, base_url: str | None = None, timeout: float = 120.0,
                 local: bool = False):
        import openai

        self._client = openai.OpenAI(api_key=api_key, base_url=base_url, timeout=timeout)
        self._local = local   # the "local" provider: see local_thinking()
        self.messages = SimpleNamespace(create=self._create, stream=self._stream)

    def _remember_reasoning(self, model: str) -> None:
        # One endpoint can serve several models (for example OpenRouter).
        # Learn this requirement per model, never for every model on the client.
        if not hasattr(self, "_reasoning_models"):
            self._reasoning_models: set[str] = set()
        self._reasoning_models.add(model)

    @staticmethod
    def _with_reasoning(kwargs: dict) -> dict:
        """Old text-only history has no reasoning to recover. Fill only gaps."""
        return {**kwargs, "messages": [
            {"reasoning_content": "", **m} if m["role"] == "assistant" else m
            for m in kwargs["messages"]]}

    def _to_openai(self, *, model, messages, max_tokens, system=None, tools=None,
                   tool_choice=None) -> dict:
        oai_messages = []
        if system:
            oai_messages.append({"role": "system", "content": system})
        for message in messages:
            content = message["content"]
            if isinstance(content, str):
                oai_messages.append({"role": message["role"], "content": content})
            elif message["role"] == "assistant":
                # anthropic content blocks → assistant text + tool_calls
                text = "".join(b.text for b in content if getattr(b, "type", "") == "text")
                calls = []
                for b in content:
                    if getattr(b, "type", "") != "tool_use":
                        continue
                    call = {"id": b.id, "type": "function",
                            "function": {"name": b.name, "arguments": json.dumps(b.input)}}
                    extra = getattr(b, "extra", None)   # Gemini thought_signature
                    if extra:
                        call["extra_content"] = extra
                    calls.append(call)
                entry: dict = {"role": "assistant", "content": text or None}
                thinking = [b.thinking for b in content if getattr(b, "type", "") == "thinking"
                            and not getattr(b, "from_text", False)]
                if thinking:
                    entry["reasoning_content"] = "".join(thinking)
                if calls:
                    entry["tool_calls"] = calls
                oai_messages.append(entry)
            else:
                # anthropic tool_result blocks → one 'tool' message each
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        oai_messages.append({
                            "role": "tool",
                            "tool_call_id": block["tool_use_id"],
                            "content": block["content"],
                        })

        kwargs: dict = {"model": model, "messages": oai_messages,
                        "max_completion_tokens": max_tokens}
        if tools:
            kwargs["tools"] = [
                {"type": "function",
                 "function": {"name": t["name"], "description": t["description"],
                              "parameters": t["input_schema"]}}
                for t in tools
            ]
            # Anthropic's {"type": "none"} is OpenAI's "none": the tools are
            # described but may not be called (the loop's final answer).
            if tool_choice and tool_choice.get("type") == "none":
                kwargs["tool_choice"] = "none"
            # GPT-5.6 (sol/terra/luna) defaults to reasoning.effort=medium.
            # Chat Completions rejects function tools unless effort is none
            # (otherwise: use /v1/responses). Waku's loop is chat.completions,
            # so pin none whenever tools are on the request. Gate/summarizer
            # calls have tools=None and keep the model's default reasoning.
            # Default stays gpt-5.5 (#136); this only unlocks WAKU_MODEL=gpt-5.6-*.
            if (model or "").lower().startswith("gpt-5.6"):
                kwargs["reasoning_effort"] = "none"
        # A local model that thinks first (qwen3) spends most of a turn on it.
        # Ollama skips the thinking for reasoning_effort "none"; a model that
        # cannot stop (deepseek-r1) or never thinks (llama3) ignores the field.
        if getattr(self, "_local", False) and not local_thinking():
            kwargs["reasoning_effort"] = "none"
        if tools and model in getattr(self, "_reasoning_models", set()):
            kwargs = self._with_reasoning(kwargs)
        return kwargs

    def _call(self, kwargs: dict, **extra):
        """Run chat.completions.create with bounded compatibility fallbacks.

        Older OpenAI-compatible endpoints only know max_tokens, not the newer
        max_completion_tokens. Only retry when the error is ABOUT that param —
        retrying on any error masked the real failure (e.g. a gpt-5.x call would
        fail for some other reason, then the max_tokens retry buried it under a
        confusing 'use max_completion_tokens' message)."""
        try:
            return self._client.chat.completions.create(**kwargs, **extra)
        except Exception as exc:
            m = str(exc).lower()
            # A fresh client may first see restored text-only history. Repair
            # only a 400 naming this field, once: filled messages cannot match
            # again. Preserve existing reasoning and all streaming options.
            if (getattr(exc, "status_code", None) == 400 and "reasoning_content" in m
                    and kwargs.get("tools") and any(
                        msg["role"] == "assistant" and "reasoning_content" not in msg
                        for msg in kwargs["messages"])):
                self._remember_reasoning(kwargs["model"])
                return self._call(self._with_reasoning(kwargs), **extra)
            # A local server that does not know reasoning_effort: ask again
            # without it, and let the model think as it would have.
            if (getattr(self, "_local", False) and "reasoning_effort" in kwargs
                    and getattr(exc, "status_code", None) == 400 and "reasoning_effort" in m):
                return self._call({k: v for k, v in kwargs.items() if k != "reasoning_effort"},
                                  **extra)
            if ("max_completion_tokens" in kwargs
                    and ("max_completion_tokens" in m or "max_tokens" in m)):
                k = dict(kwargs)
                k["max_tokens"] = k.pop("max_completion_tokens")
                return self._call(k, **extra)
            raise

    def _create(self, *, model, messages, max_tokens, system=None, tools=None, tool_choice=None):
        response = self._call(self._to_openai(
            model=model, messages=messages, max_tokens=max_tokens, system=system, tools=tools,
            tool_choice=tool_choice))
        if not getattr(response, "choices", None):
            # some OpenAI-compatible endpoints (e.g. OpenRouter on a rate
            # limit) return 200 with an error body and no choices: surface
            # that message instead of dying on a TypeError below
            err = getattr(response, "error", None) or "endpoint returned no choices"
            raise RuntimeError(f"{model}: {err}")
        choice = response.choices[0].message
        blocks = []
        reasoning = getattr(choice, "reasoning_content", None)
        if isinstance(reasoning, str):
            self._remember_reasoning(model)
            blocks.append(SimpleNamespace(type="thinking", thinking=reasoning))
        text = choice.content or ""
        in_text, text = _split_reasoning(text)
        if in_text is not None:
            blocks.append(_reasoning_from_text(in_text))
        if text:
            blocks.append(SimpleNamespace(type="text", text=text))
        for call in choice.tool_calls or []:
            blocks.append(SimpleNamespace(
                type="tool_use", id=call.id, name=call.function.name,
                input=json.loads(call.function.arguments or "{}"),
                # Gemini's thinking models attach a thought_signature here and
                # REQUIRE it echoed back with the tool call next turn, else the
                # follow-up 400s ("missing a thought_signature"). Carry it so
                # _to_openai can put it back. None for every other provider.
                extra=getattr(call, "extra_content", None),
            ))
        usage = getattr(response, "usage", None)
        return SimpleNamespace(
            stop_reason="tool_use" if choice.tool_calls else "end_turn",
            usage=SimpleNamespace(
                input_tokens=getattr(usage, "prompt_tokens", 0),
                output_tokens=getattr(usage, "completion_tokens", 0),
            ),
            content=blocks,
        )

    def _stream(self, *, model, messages, max_tokens, system=None, tools=None):
        """Anthropic-shaped streaming over an OpenAI chat.completions stream —
        same two-format bridge as _create, but yielding text as it arrives.
        Used by the loop when stream=True (e.g. the dashboard's live chat)."""
        kwargs = self._to_openai(
            model=model, messages=messages, max_tokens=max_tokens, system=system, tools=tools)
        return _OpenAIStream(self, kwargs)


class _OpenAIStream:
    """A context manager mirroring anthropic's messages.stream(): iterate
    .text_stream for text deltas, then .get_final_message() for the assembled
    Anthropic-shaped response (text + reassembled tool calls + usage)."""

    def __init__(self, client: OpenAICompatClient, kwargs: dict):
        self._client = client
        self._kwargs = kwargs
        self._text: list[str] = []
        self._reasoning: list[str] = []
        # Text held back until it is clear whether the reply opens with a
        # <reasoning> block (see _split_reasoning). None once that is decided.
        self._held: str | None = ""
        self._reasoning_in_text: str | None = None
        self._after_block = False           # drop whitespace between block and answer
        self._tools: dict[int, dict] = {}   # index → {id, name, args, extra?}
        self._usage = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @property
    def text_stream(self):
        stream = self._client._call(
            self._kwargs, stream=True, stream_options={"include_usage": True})
        for chunk in stream:
            if getattr(chunk, "usage", None):
                self._usage = chunk.usage
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            reasoning = getattr(delta, "reasoning_content", None)
            if isinstance(reasoning, str):
                self._client._remember_reasoning(self._kwargs["model"])
                self._reasoning.append(reasoning)
            if getattr(delta, "content", None):
                shown = self._show(delta.content)
                if shown:
                    self._text.append(shown)
                    yield shown
            for tc in (getattr(delta, "tool_calls", None) or []):
                slot = self._tools.setdefault(tc.index, {"id": None, "name": "", "args": ""})
                if tc.id:
                    slot["id"] = tc.id
                if tc.function and tc.function.name:
                    slot["name"] = tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
                # Gemini requires this metadata on the follow-up request.
                # Later argument chunks may omit it; keep what we received.
                if getattr(tc, "extra_content", None):
                    slot["extra"] = tc.extra_content
        if self._held:
            # The stream ended before a block closed: show the text as written.
            shown, self._held = self._held, None
            self._text.append(shown)
            yield shown

    def _show(self, piece: str) -> str:
        """The part of `piece` a person may see now. A reply that opens with
        <reasoning> is held until </reasoning> arrives, then the block moves to
        the trace and only the answer after it is shown."""
        if self._held is None:
            if self._after_block:
                piece = piece.lstrip()
                self._after_block = not piece
            return piece
        self._held += piece
        start = self._held.lstrip()
        if not start or _REASONING_OPEN.startswith(start):
            return ""                       # still could be the opening tag
        if start.startswith(_REASONING_OPEN) and _REASONING_CLOSE not in start:
            return ""                       # inside the block, not closed yet
        reasoning, shown = _split_reasoning(self._held)
        self._reasoning_in_text = reasoning
        self._after_block = reasoning is not None and not shown
        self._held = None
        return shown

    def get_final_message(self):
        blocks = []
        if self._reasoning:
            blocks.append(SimpleNamespace(type="thinking", thinking="".join(self._reasoning)))
        if self._reasoning_in_text is not None:
            blocks.append(_reasoning_from_text(self._reasoning_in_text))
        text = "".join(self._text)
        if text:
            blocks.append(SimpleNamespace(type="text", text=text))
        for slot in self._tools.values():
            blocks.append(SimpleNamespace(
                type="tool_use", id=slot["id"], name=slot["name"],
                input=json.loads(slot["args"] or "{}"), extra=slot.get("extra")))
        usage = self._usage
        return SimpleNamespace(
            stop_reason="tool_use" if self._tools else "end_turn",
            usage=SimpleNamespace(
                input_tokens=getattr(usage, "prompt_tokens", 0),
                output_tokens=getattr(usage, "completion_tokens", 0)),
            content=blocks,
        )
