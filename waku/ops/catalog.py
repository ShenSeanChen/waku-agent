"""The model catalog — what you can actually run, and the shortlist you curated.

Two related jobs, both feeding the settings model picker:

1. **What exists.** `list_models()` asks a provider what it can serve. There is
   no single way to ask: some endpoints publish an explicit catalog URL (kimi
   chats on the Anthropic wire but lists on its OpenAI-compatible one), most
   OpenAI-compatible endpoints answer `GET {base_url}/models`, and some — the
   Anthropic wire among them — have no listing at all, so we fall back to that
   provider's own known defaults. Cached 5 minutes; failures are cached ~1
   minute WITH the reason, so an unreachable catalog can't stall the
   dashboard's 5-second poll and still tells you why.

2. **What you chose.** `.waku/models.json` holds an ordered `provider:model`
   shortlist. The chat switcher shows exactly these — the built-in defaults are
   a starting point, never the menu. The first pinned model for a provider is
   that provider's default when you switch to it.

Writing the shortlist lives here (`save_pinned`); the pin/unpin HTTP action
lives in settings_api, because its reply is a whole settings payload. That
keeps the dependency pointing one way: settings_api -> catalog, never back.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from waku.config import load_settings
from waku.ops.pricing import remember_price

_models_cache: dict[str, tuple[float, list]] = {}


def _known_default_ids(prov, out: dict, is_active: bool) -> list[dict]:
    """Best-effort model list when the live catalog is unreachable: the provider's
    flagship + fast + loop/gate defaults — so the showcase model (e.g. opus-4.8)
    is offered too, not just the two loop defaults — plus the active model when
    this is the active provider.

    default_pair() already resolves through models_now(), so it alone carries
    the loop/gate defaults AND any live override (flagship/fast fall back to
    the overridden model/small_model, not the raw TOML fields) — appending a
    second, un-overridden model/small_model pair here would put a stale
    placeholder id ahead of the real one in the deduped list.
    """
    ids = list(prov.default_pair()) if prov else []
    if is_active:
        ids = [out.get("model"), out.get("small_model"), *ids]
    return [{"id": m} for m in dict.fromkeys(m for m in ids if m)]


def list_models(provider: str | None = None, *, use_cache: bool = True) -> dict:
    """Model ids available on a provider, for the settings model picker — the
    defaults are starting points, never the menu. Pass `provider` to list ANY
    provider's catalog (the "Your models" add-row picks a provider first);
    without it, the ACTIVE provider is used. Three sources: an explicit
    Provider.catalog_url (anthropic, kimi), GET {base_url}/models on
    OpenAI-compatible endpoints (OpenRouter, Gemini, any WAKU_BASE_URL), or the
    two known defaults when no catalog exists. OpenRouter entries carry free /
    tool-support / context metadata so the picker can surface the $0
    tool-capable models. Cached 5 minutes."""
    import time
    import urllib.request

    from waku.loop.models import PROVIDERS, models_for

    s = load_settings()
    # An explicit provider overrides the active one (and its custom base_url:
    # WAKU_BASE_URL only applies to the provider it was set for).
    name = provider or s.provider
    prov = PROVIDERS.get(name)
    # A scoped_credentials row (the hosted free tier) never reads the global
    # WAKU_BASE_URL override — a leftover custom endpoint must not leak into
    # the row that always talks to the metering proxy.
    if prov is not None and prov.scoped_credentials:
        base = prov.configured_base_url()
    else:
        base = ((s.base_url if name == s.provider else None)
                or (prov.configured_base_url() if prov else None))
    # Same resolution get_client runs, so the picker names the model a turn on
    # this provider would actually use — not the leftover WAKU_MODEL that
    # get_client would drop.
    model, small_model = models_for(name, s.model, s.small_model)
    out = {
        "provider": name,
        "model": model,
        "small_model": small_model,
        "endpoint": base or name,
    }
    # A custom OpenAI-compatible endpoint owns its catalog and credentials.
    # Otherwise an explicit catalog_url wins
    # (kimi chats on the anthropic wire but lists on its OpenAI-compatible API;
    # anthropic itself has GET /v1/models); otherwise openai-wire endpoints get
    # {base_url}/models; a catalog_from_base_url row (the hosted free tier)
    # gets {base_url}/v1/models even on the anthropic wire, because the proxy
    # behind it speaks the OpenAI-style listing endpoint; otherwise fall back
    # to the two known defaults.
    catalog_url = prov.catalog_for(base) if prov is not None else None
    if (prov is not None and prov.kind == "openai" and not prov.scoped_credentials
            and name == s.provider and s.base_url):
        url = base.rstrip("/") + "/models"
    elif catalog_url:
        url = catalog_url
    elif prov is not None and prov.kind == "openai" and base:
        url = base.rstrip("/") + "/models"
    elif prov is not None and prov.catalog_from_base_url and base:
        url = base.rstrip("/") + "/v1/models"
    else:
        # No catalog endpoint: fall back to the provider's own known defaults
        # (flagship + fast + loop/gate), not just the active model.
        return {**out, "listed": False,
                "models": _known_default_ids(prov, out, name == s.provider)}

    cached = _models_cache.get(url) if use_cache else None
    if cached and time.time() - cached[0] < 300:
        _ts, cmodels, cerr = cached          # cerr None on a real listing
        r = {**out, "listed": cerr is None, "models": cmodels}
        if cerr:
            r["error"] = cerr
        return r
    # Use this provider's own key; s.api_key only holds the ACTIVE provider's.
    # A scoped_credentials row never falls back to it — see the base_url note
    # above; the same leftover-custom-key risk applies to the key.
    key = (os.getenv(prov.key_env, "") if prov.scoped_credentials
          else (s.api_key if name == s.provider else "") or os.getenv(prov.key_env, "")).strip()
    # HTTP headers must be latin-1; a key with a stray non-ASCII char (a smart
    # arrow/quote or a line-break from a bad paste) would otherwise crash the
    # whole listing with an opaque codec error and silently drop back to two
    # defaults. Catch it here with a message that actually says how to fix it.
    try:
        key.encode("latin-1")
    except UnicodeEncodeError:
        msg = (f"{prov.key_env} contains a non-ASCII character — re-paste the key "
               f"(no spaces, line breaks, or arrows).")
        return {**out, "listed": False,
                "models": _known_default_ids(prov, out, name == s.provider), "error": msg}
    # Bearer for every catalog; an anthropic-wire provider also gets x-api-key +
    # version. An OpenAI-wire provider must NOT: OpenRouter sees anthropic-version
    # and answers with a 20-id "anthropic/..." page that 400s when used.
    # Set a browser-like User-Agent: some OpenAI-compatible proxies (e.g.
    # opencode.ai) block Python-urllib/3.x with a 403 / error code 1010.
    headers = {"Authorization": f"Bearer {key}",
               "User-Agent": "Mozilla/5.0 (compatible; Waku)"}
    if prov.kind != "openai":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
    except Exception as exc:
        # Surface the server's actual reason (e.g. xAI's 403 "no credits"), not
        # just "HTTP Error 403" — an HTTPError carries the body on .read().
        msg = str(exc)
        try:
            msg = f"{msg} — {exc.read().decode()[:160]}"
        except Exception:
            pass
        # still offer the provider's known defaults so the picker isn't empty
        known = _known_default_ids(prov, out, name == s.provider)
        # cache the failure (defaults + reason) for ~1 minute so an unreachable
        # catalog doesn't stall every 5-second dashboard poll for 10s — and so a
        # cache hit still shows the defaults and the reason, not a blank list.
        _models_cache[url] = (time.time() - 240, known, msg)
        return {**out, "listed": False, "models": known, "error": msg}
    models = []
    for m in data.get("data", []):
        mid = m.get("id", "")
        if not mid:
            continue
        pricing = m.get("pricing") or {}
        params = m.get("supported_parameters")
        entry = {
            "id": mid,
            "free": mid.endswith(":free") or pricing.get("prompt") == "0",
            # None means the endpoint doesn't say (only OpenRouter reports this)
            "tools": ("tools" in params) if params is not None else None,
            # reasoning models spend tokens thinking out loud, which breaks the
            # gate's tiny budget: the UI steers them away from the gate slot
            "reasoning": ("reasoning" in params) if params is not None else None,
            "context": m.get("context_length"),
        }
        try:
            # OpenRouter prices are $/token strings; keep $/M for display + cost
            pin, pout = float(pricing["prompt"]) * 1e6, float(pricing["completion"]) * 1e6
            remember_price(mid, pin, pout)
            entry["price_in"], entry["price_out"] = round(pin, 3), round(pout, 3)
        except (KeyError, TypeError, ValueError):
            pass
        models.append(entry)
    models.sort(key=lambda x: (not x["free"], x["tools"] is False, x["id"]))
    _models_cache[url] = (time.time(), models, None)   # None error = a real listing
    return {**out, "listed": True, "models": models}


def _models_json() -> Path:
    return load_settings().home / "models.json"


def default_pinned_specs() -> list[str]:
    """Starter shortlist before the user has curated their own: flagship + fast
    for every provider that has a key set (so the switcher only shows models you
    can actually use). Flagship comes first, so it's that provider's default."""
    from waku.loop.models import PROVIDERS

    specs = []
    for name, prov in PROVIDERS.items():
        if prov.is_visible() and prov.has_credentials(name):
            specs += [f"{name}:{m}" for m in prov.default_pair()]
    return specs


def _stale_platform_pin(spec: str) -> bool:
    """True only when a saved pin equals this row's TOML placeholder model or
    small_model AND that placeholder is no longer what an operator's
    model_env/small_model_env override actually resolves to -- e.g. someone
    pinned the placeholder before WAKU_PLATFORM_MODEL was set, or before it
    moved on to a newer id.

    Deliberately narrow: this row also gets a live catalog
    (catalog_from_base_url), so a tenant can pin whatever the proxy actually
    serves. Only the placeholder can ever be provably wrong -- anything else
    pinned is left alone, or this filter would fight the live catalog on
    every read for no reason the spec asks for.
    """
    from waku.loop.models import PROVIDERS, REGISTRY

    name, _, model = spec.partition(":")
    prov = PROVIDERS.get(name)
    if not prov or not model or not (prov.model_env or prov.small_model_env):
        return False
    row = REGISTRY.get(name, {})
    if model not in (row.get("model", ""), row.get("small_model", "")):
        return False   # not a placeholder id at all -- a real catalog pin
    return model not in prov.models_now()


def pinned_specs() -> list[str]:
    """The user's curated 'provider:model' shortlist (ordered), from
    .waku/models.json. The chat switcher shows exactly these. Before they've
    saved anything, fall back to the flagship+fast defaults."""
    p = _models_json()
    if p.exists():
        try:
            saved = json.loads(p.read_text(encoding="utf-8")).get("pinned", [])
        except (json.JSONDecodeError, OSError):
            saved = None
        if saved is not None:
            kept = [spec for spec in saved if not _stale_platform_pin(spec)]
            return kept + _unpinned_provider_defaults(kept)
    return default_pinned_specs()


def _unpinned_provider_defaults(kept: list[str]) -> list[str]:
    """Defaults for a provider that has a key but no pin in the saved list.

    The starter shortlist is written once. Without this, a provider whose key
    is added later (Groq, Amazon Bedrock) showed "enabled" on the Models page
    and never reached the chat switcher, because nothing pinned it. These are
    not written to models.json: pinning one of them keeps it, and the Models
    page's Disable button is how a provider leaves the switcher."""
    have = {spec.partition(":")[0] for spec in kept}
    return [spec for spec in default_pinned_specs() if spec.partition(":")[0] not in have]


def default_model_for(provider: str) -> str:
    """A provider's default model = the FIRST one the user pinned for it.
    Empty string means 'use the provider's built-in default'."""
    for spec in pinned_specs():
        p, _, m = spec.partition(":")
        if p == provider and m:
            return m
    return ""


def save_pinned(specs: list[str]) -> None:
    """Persist the curated shortlist, in order. The ONLY writer of models.json —
    keep it that way so the file has one shape and one owner."""
    path = _models_json()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pinned": specs}, indent=1))
