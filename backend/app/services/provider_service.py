"""Provider config service - manage LLM API keys, test connections, encryption (Firestore).

API keys are encrypted at rest with Fernet (AES-128-CBC + HMAC, key derived
from ``ENCRYPTION_KEY`` via PBKDF2) - the same scheme ``secret_service`` uses.
Legacy XOR-encrypted values (written before the Fernet migration) are still
decrypted transparently, so existing stored keys keep working.
"""

import asyncio
import base64
import threading
import time
from datetime import datetime, timezone

from cryptography.fernet import Fernet

from app.core.collections import PROVIDER_CONFIGS, WORKSPACE_PROVIDER_CONFIGS
from app.core.config import settings
from app.core.db import AnyDB, AttrDict, new_id, now_iso
from app.schemas.mcp import ProviderConfigCreate

# ─── In-process TTL cache ──────────────────────────────────────────────
# Provider configs change rarely (an API-key upsert or delete), but are read
# 2-3 times per LLM call (fallback chain + preferred provider). Each read was
# a full Firestore collection scan - the single hottest repeated DB access in
# the gateway. Cache for 15s; invalidated on any write (upsert/delete/test).
_PROVIDER_CACHE_TTL_SECONDS = 15.0
_provider_cache: list[dict] | None = None
_provider_cache_ts = 0.0
_provider_cache_lock = threading.Lock()


def invalidate_provider_cache() -> None:
    """Drop the cached provider list (call after any provider write)."""
    global _provider_cache, _provider_cache_ts
    with _provider_cache_lock:
        _provider_cache = None
        _provider_cache_ts = 0.0

# Marker prefix for Fernet-encrypted values (legacy XOR values have none).
_FERNET_PREFIX = "fernet:"


def _get_fernet() -> Fernet:
    """Derive a Fernet key from ENCRYPTION_KEY (matches secret_service)."""
    from app.services.key_provider import get_fernet as _provider_fernet

    return _provider_fernet("provider-config")


def _encrypt_key(api_key: str) -> str:
    """Encrypt an API key with Fernet (production-grade)."""
    return _FERNET_PREFIX + _get_fernet().encrypt(api_key.encode()).decode()


def _decrypt_key_legacy_xor(encrypted: str) -> str:
    """Decrypt a legacy XOR-encrypted key (pre-Fernet values only)."""
    key = settings.ENCRYPTION_KEY
    decoded = base64.b64decode(encrypted.encode()).decode()
    decrypted = []
    for i, c in enumerate(decoded):
        k = ord(key[i % len(key)])
        decrypted.append(chr(ord(c) ^ k))
    return "".join(decrypted)


def _decrypt_key(encrypted: str) -> str:
    """Decrypt an API key - Fernet values, falling back to legacy XOR."""
    if encrypted.startswith(_FERNET_PREFIX):
        return _get_fernet().decrypt(encrypted[len(_FERNET_PREFIX):].encode()).decode()
    return _decrypt_key_legacy_xor(encrypted)


def decrypt_provider_key(encrypted: str) -> str:
    """Decrypt a stored provider key for an outbound provider call.

    Internal use only (embedding calls reuse the configured key);
    the value must never reach an API response or a log line.
    """
    return _decrypt_key(encrypted)


def _doc_id(provider) -> str:
    return provider.value if hasattr(provider, "value") else str(provider)


def masked_key_hint(encrypted: str | None) -> str | None:
    """Dify-style masked hint for a stored key: first 2 + *** + last 2.

    The UI shows this after creation so the user can tell keys apart.
    The full key is never returned anywhere.
    """
    if not encrypted:
        return None
    try:
        key = _decrypt_key(encrypted)
    except Exception:
        return None
    if len(key) <= 4:
        return "****"
    return f"{key[:2]}***{key[-2:]}"


# Key prefix patterns for provider auto-detection, checked
# longest-prefix-first. One table, shared by the REST detect
# endpoint and the GraphQL detectProvider query.
_PROVIDER_SIGNATURES: list[tuple[str, dict]] = [
    ("sk-proj-", {"provider": "openai", "label": "OpenAI (Project Key)", "base_url": "https://api.openai.com/v1", "default_model": "gpt-4o-mini"}),
    ("sk-or-v1", {"provider": "openrouter", "label": "OpenRouter", "base_url": "https://openrouter.ai/api/v1", "default_model": "meta-llama/llama-3.3-70b-instruct:free"}),
    ("sk-ant-", {"provider": "anthropic", "label": "Anthropic", "base_url": "https://api.anthropic.com/v1", "default_model": "claude-3-5-sonnet"}),
    ("sk-moon-", {"provider": "moonshotai", "label": "Moonshot AI (Kimi)", "base_url": "https://api.moonshot.ai/v1", "default_model": "moonshot-v1-128k"}),
    ("sk-", {"provider": "openai", "label": "OpenAI", "base_url": "https://api.openai.com/v1", "default_model": "gpt-4o-mini"}),
    ("AIzaSy", {"provider": "google", "label": "Google Gemini", "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/", "default_model": "gemini-2.0-flash"}),
    ("gsk_", {"provider": "groq", "label": "Groq", "base_url": "https://api.groq.com/openai/v1", "default_model": "openai/gpt-oss-120b"}),
    ("csk-", {"provider": "cerebras", "label": "Cerebras", "base_url": "https://api.cerebras.ai/v1", "default_model": "gpt-oss-120b"}),
    ("dsk-", {"provider": "agentrouter", "label": "AgentRouter (DeepSeek V4)", "base_url": settings.AGENTROUTER_BASE_URL or "", "default_model": "deepseek/deepseek-v4-flash"}),
    ("dinfra_", {"provider": "deepinfra", "label": "DeepInfra", "base_url": "https://api.deepinfra.com/v1/openai", "default_model": "meta-llama/Meta-Llama-3.1-70B-Instruct"}),
    ("fw_", {"provider": "fireworks", "label": "Fireworks AI", "base_url": "https://api.fireworks.ai/inference/v1", "default_model": "accounts/fireworks/models/llama-v3p3-70b-instruct"}),
    ("hf_", {"provider": "huggingface", "label": "HuggingFace", "base_url": "https://router.huggingface.co/v1", "default_model": "meta-llama/Llama-3.3-70B-Instruct"}),
    ("hyp-", {"provider": "hyperbolic", "label": "Hyperbolic", "base_url": "https://api.hyperbolic.xyz/v1", "default_model": "meta-llama/Meta-Llama-3.1-70B-Instruct"}),
    ("nb-", {"provider": "nebius", "label": "Nebius", "base_url": "https://api.tokenfactory.nebius.com/v1", "default_model": "meta-llama/Meta-Llama-3.1-70B-Instruct"}),
    ("nvapi-", {"provider": "nvidia_nim", "label": "NVIDIA NIM", "base_url": "https://integrate.api.nvidia.com/v1", "default_model": "meta/llama-3.1-8b-instruct"}),
    ("nvita-", {"provider": "novita", "label": "Novita AI", "base_url": "https://api.novita.ai/v3/openai", "default_model": "meta-llama/Meta-Llama-3.3-70B-Instruct"}),
    ("pplx-", {"provider": "perplexity", "label": "Perplexity", "base_url": "https://api.perplexity.ai", "default_model": "sonar-pro"}),
    ("tgp_v1", {"provider": "together_ai", "label": "Together AI", "base_url": "https://api.together.xyz/v1", "default_model": "meta-llama/Llama-3.3-70B-Instruct-Turbo"}),
    ("up_", {"provider": "upstage", "label": "Upstage", "base_url": "https://api.upstage.ai/v1/solar", "default_model": "solar-pro-2-preview"}),
    ("v2Sq", {"provider": "mistral", "label": "Mistral AI", "base_url": "https://api.mistral.ai/v1", "default_model": "open-mistral-nemo"}),
    ("xai-", {"provider": "xai", "label": "xAI (Grok)", "base_url": "https://api.x.ai/v1", "default_model": "grok-2-1212"}),
    ("github_pat", {"provider": "github_models", "label": "GitHub Models", "base_url": "https://models.inference.ai.azure.com", "default_model": "gpt-4o-mini"}),
    ("ghp_", {"provider": "github_models", "label": "GitHub (PAT)", "base_url": "https://models.inference.ai.azure.com", "default_model": "gpt-4o-mini"}),
    ("apf_", {"provider": "apifreellm", "label": "API Free LLM", "base_url": "https://apifreellm.com/api/v1/chat/", "default_model": "apifreellm"}),
    ("llmapi", {"provider": "llmapi", "label": "LLM API", "base_url": "https://api.llmapi.ai/v1", "default_model": "gpt-4o"}),
]


def detect_provider_from_key(api_key: str) -> dict:
    """Detect the provider from an API key prefix.

    Longest prefix wins. No key is stored and nothing leaves the
    server: the caller only learns which provider the prefix looks
    like. Same shape as the REST detect endpoint returns.
    """
    sorted_sigs = sorted(_PROVIDER_SIGNATURES, key=lambda x: (-len(x[0]), x[0]))
    for prefix, info in sorted_sigs:
        if api_key.startswith(prefix):
            return {
                "detected": True,
                "provider": info["provider"],
                "label": info["label"],
                "base_url": info["base_url"],
                "default_model": info["default_model"],
            }
    return {
        "detected": False,
        "provider": None,
        "label": "Unknown provider",
        "base_url": None,
        "default_model": None,
    }



def _validate_custom_config(config_in: ProviderConfigCreate, existing: dict | None) -> None:
    """Fail loud on an incomplete custom provider (LibreChat anti-pattern).

    LibreChat silently drops custom endpoints missing name/baseURL/apiKey/
    models. AgentOS does the opposite: saving a custom provider without
    a base URL or a default model is a 400 naming the missing field,
    at add time, not a silent failure at first chat. Merged values count:
    an update that omits base_url keeps the stored one.
    """
    if _doc_id(config_in.provider) != "custom":
        return
    base_url = (
        config_in.base_url
        if config_in.base_url is not None
        else (existing or {}).get("base_url")
    )
    default_model = (
        config_in.default_model
        if config_in.default_model is not None
        else (existing or {}).get("default_model")
    )
    if not (base_url or "").strip():
        raise ValueError(
            "Custom provider needs a base URL: set 'base_url' to your "
            "OpenAI-compatible endpoint, e.g. https://my-gateway.example.com/v1."
        )
    if not (default_model or "").strip():
        raise ValueError(
            "Custom provider needs a default model: set 'default_model' to "
            "a model id the endpoint serves, e.g. my-model."
        )


async def get_provider_config(db: AnyDB, provider) -> dict | None:
    """Get the config for a specific provider."""
    # Single-document get is already cheap (no scan) - read fresh, but mirror
    # the cached list's TTL semantics by seeding from cache when available.
    return db.get(PROVIDER_CONFIGS, _doc_id(provider))


async def list_provider_configs(db: AnyDB) -> list[dict]:
    """List all provider configs (15s in-process TTL cache)."""
    global _provider_cache, _provider_cache_ts
    now = time.monotonic()
    with _provider_cache_lock:
        if (
            _provider_cache is not None
            and (now - _provider_cache_ts) < _PROVIDER_CACHE_TTL_SECONDS
        ):
            return [dict(r) for r in _provider_cache]

    rows = db.query(PROVIDER_CONFIGS)
    rows.sort(key=lambda r: r.get("provider") or "")
    with _provider_cache_lock:
        _provider_cache = [dict(r) for r in rows]
        _provider_cache_ts = time.monotonic()
    return [dict(r) for r in rows]


async def upsert_provider_config(db: AnyDB, config_in: ProviderConfigCreate) -> dict:
    """Create or update a provider config."""
    from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed

    doc_id = _doc_id(config_in.provider)
    if config_in.base_url:
        try:
            # check_url_allowed resolves DNS synchronously: run it off the
            # event loop, or one slow lookup stalls every in-flight
            # request (the providers list included) for the whole lookup.
            await asyncio.to_thread(check_url_allowed, config_in.base_url)
        except SSRFBlockedError as e:
            raise ValueError(str(e))
    existing = db.get(PROVIDER_CONFIGS, doc_id)
    _validate_custom_config(config_in, existing)

    if existing:
        existing["encrypted_api_key"] = _encrypt_key(config_in.api_key)
        if config_in.base_url is not None:
            existing["base_url"] = config_in.base_url
        if config_in.default_model is not None:
            existing["default_model"] = config_in.default_model
        if config_in.display_name is not None:
            existing["display_name"] = config_in.display_name
        if config_in.config is not None:
            existing["config"] = config_in.config
        existing["is_active"] = True
        existing["last_error"] = None
        existing["last_tested_at"] = None
    else:
        existing = AttrDict({
            "id": new_id(),
            "provider": _doc_id(config_in.provider),
            "encrypted_api_key": _encrypt_key(config_in.api_key),
            "base_url": config_in.base_url,
            "default_model": config_in.default_model,
            "display_name": config_in.display_name,
            "config": config_in.config,
            "is_active": True,
            "last_tested_at": None,
            "last_error": None,
            "created_at": now_iso(),
        })

    db.set(PROVIDER_CONFIGS, doc_id, existing)
    invalidate_provider_cache()
    return existing


def heal_provider_base_url(db: AnyDB, provider, base_url: str) -> bool:
    """Point an existing provider config at a new base URL (key untouched).

    Returns True when the stored URL was updated. The startup seed never
    rewrites API keys, but a stale base URL is not a secret and the env
    value is the deployment's declared endpoint: the AgentRouter config
    seeded against the old deepseek-console host kept calling a deleted
    Heroku app ("No such app") on every boot until someone re-saved it
    by hand. Healing only the URL keeps the key the user configured.
    """
    doc_id = _doc_id(provider)
    existing = db.get(PROVIDER_CONFIGS, doc_id)
    if existing is None:
        return False
    if (existing.get("base_url") or "") == base_url:
        return False
    existing["base_url"] = base_url
    db.set(PROVIDER_CONFIGS, doc_id, existing)
    invalidate_provider_cache()
    return True


# Model IDs a provider shut down. A stored default model in this set can
# never succeed again, so the seed heals it to the provider's current
# metadata default (the key and base URL are untouched).
RETIRED_DEFAULT_MODELS: dict[str, set[str]] = {
    "groq": {
        "llama-3.3-70b-versatile",
        "llama-3.1-8b-instant",
        "mixtral-8x7b-32768",
        "gemma2-9b-it",
    },
}


def heal_retired_default_model(db: AnyDB, provider) -> bool:
    """Replace a stored default model the provider shut down.

    Returns True when the stored default was updated. Groq retired
    llama-3.3-70b-versatile (and the other ids above) on 2026-08-16, so a
    config seeded with one of them as its default would keep offering a
    model that 404s on every call until someone re-saved the provider.
    """
    from app.services.provider_metadata import get_provider_metadata

    doc_id = _doc_id(provider)
    existing = db.get(PROVIDER_CONFIGS, doc_id)
    if existing is None:
        return False
    if (existing.get("default_model") or "") not in RETIRED_DEFAULT_MODELS.get(doc_id, set()):
        return False
    replacement = get_provider_metadata(provider).get("default_model")
    if not replacement:
        return False
    existing["default_model"] = replacement
    db.set(PROVIDER_CONFIGS, doc_id, existing)
    invalidate_provider_cache()
    return True


async def delete_provider_config(db: AnyDB, provider) -> bool:
    """Delete a provider config."""
    doc_id = _doc_id(provider)
    if db.get(PROVIDER_CONFIGS, doc_id) is None:
        return False
    db.delete(PROVIDER_CONFIGS, doc_id)
    invalidate_provider_cache()
    return True


# ─── Workspace-scoped provider overrides ─────────────────────────────
# A workspace can bring its own key for a provider. The override is
# stored in its own collection (one doc per workspace + provider, same
# Fernet encryption as instance configs) and wins over the instance
# default for that workspace only: the gateway resolves the override
# first whenever a workspace_id is in play, everywhere else the
# instance config is untouched. Listing never returns the key.



def _ws_doc_id(workspace_id: str, provider) -> str:
    return f"{workspace_id}:{_doc_id(provider)}"


def _public_ws_config(row: dict) -> dict:
    """Workspace override without the encrypted key (safe to return)."""
    return {
        "id": row.get("id"),
        "workspace_id": row.get("workspace_id"),
        "provider": row.get("provider"),
        "base_url": row.get("base_url"),
        "default_model": row.get("default_model"),
        "display_name": row.get("display_name"),
        "key_hint": masked_key_hint(row.get("encrypted_api_key")),
        "is_active": row.get("is_active", True),
        "last_tested_at": row.get("last_tested_at"),
        "last_error": row.get("last_error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


async def get_workspace_provider_config(
    db: AnyDB, workspace_id: str, provider
) -> dict | None:
    """The workspace override for one provider, if one is set."""
    return db.get(WORKSPACE_PROVIDER_CONFIGS, _ws_doc_id(workspace_id, provider))


async def list_workspace_provider_configs(db: AnyDB, workspace_id: str) -> list[dict]:
    """All provider overrides for a workspace (keys stripped)."""
    rows = db.query(WORKSPACE_PROVIDER_CONFIGS, "workspace_id", str(workspace_id))
    rows.sort(key=lambda r: r.get("provider") or "")
    return [_public_ws_config(r) for r in rows]


async def upsert_workspace_provider_config(
    db: AnyDB, workspace_id: str, config_in: ProviderConfigCreate
) -> dict:
    """Create or update a workspace provider override (key encrypted)."""
    from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed

    if config_in.base_url:
        try:
            # Sync DNS resolution: off the event loop (see upsert above).
            await asyncio.to_thread(check_url_allowed, config_in.base_url)
        except SSRFBlockedError as e:
            raise ValueError(str(e))
    doc_id = _ws_doc_id(workspace_id, config_in.provider)
    existing = db.get(WORKSPACE_PROVIDER_CONFIGS, doc_id)
    _validate_custom_config(config_in, existing)
    if existing:
        existing["encrypted_api_key"] = _encrypt_key(config_in.api_key)
        if config_in.base_url is not None:
            existing["base_url"] = config_in.base_url
        if config_in.default_model is not None:
            existing["default_model"] = config_in.default_model
        if config_in.display_name is not None:
            existing["display_name"] = config_in.display_name
        if config_in.config is not None:
            existing["config"] = config_in.config
        existing["is_active"] = True
        existing["last_error"] = None
        existing["last_tested_at"] = None
        existing["updated_at"] = now_iso()
    else:
        existing = AttrDict({
            "id": new_id(),
            "workspace_id": str(workspace_id),
            "provider": _doc_id(config_in.provider),
            "encrypted_api_key": _encrypt_key(config_in.api_key),
            "base_url": config_in.base_url,
            "default_model": config_in.default_model,
            "display_name": config_in.display_name,
            "config": config_in.config,
            "is_active": True,
            "last_tested_at": None,
            "last_error": None,
            "created_at": now_iso(),
            "updated_at": now_iso(),
        })
    db.set(WORKSPACE_PROVIDER_CONFIGS, doc_id, existing)
    return _public_ws_config(existing)


async def delete_workspace_provider_config(
    db: AnyDB, workspace_id: str, provider
) -> bool:
    """Delete a workspace provider override (falls back to instance)."""
    doc_id = _ws_doc_id(workspace_id, provider)
    if db.get(WORKSPACE_PROVIDER_CONFIGS, doc_id) is None:
        return False
    db.delete(WORKSPACE_PROVIDER_CONFIGS, doc_id)
    return True


async def test_workspace_provider_connection(
    db: AnyDB, workspace_id: str, provider
) -> tuple[bool, str]:
    """Test a workspace override's key against the provider (no writes
    to the instance config)."""
    config = await get_workspace_provider_config(db, workspace_id, provider)
    if config is None:
        return False, "No workspace override set for this provider"
    api_key = _decrypt_key(config["encrypted_api_key"])
    base_url = config.get("base_url")
    success, error = await _probe_provider(provider, api_key, base_url)
    config["last_tested_at"] = datetime.now(timezone.utc).isoformat()
    config["last_error"] = error
    db.set(WORKSPACE_PROVIDER_CONFIGS, _ws_doc_id(workspace_id, provider), config)
    return success, error or "Connection successful"


async def _probe_provider(provider, api_key: str, base_url: str | None) -> tuple[bool, str | None]:
    """One live probe of a provider key. Shared by the instance and
    workspace test paths so both test the same way."""
    from app.core.enums import LLMProvider
    from app.services.provider_metadata import get_provider_metadata

    base_url = base_url or get_provider_metadata(provider).get("base_url") or ""
    import httpx

    try:
        if provider == LLMProvider.CUSTOM:
            # A custom provider is any OpenAI-compatible endpoint: it has
            # no hardcoded base URL, so one is required, and the probe is
            # the plain GET {base_url}/models call. Without the branch the
            # generic path below would silently probe api.openai.com with
            # the user's key for their gateway, which fails confusingly.
            from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed

            if not (base_url or "").strip():
                return False, (
                    "Custom provider needs a base URL. Set it on the "
                    "Providers page, then test again."
                )
            try:
                # Sync DNS resolution: off the event loop (see upsert above).
                await asyncio.to_thread(check_url_allowed, base_url)
            except SSRFBlockedError as e:
                return False, str(e)
            url = base_url.rstrip("/") + "/models"
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            from app.services.ssrf_guard import pin_if_custom
            target = await asyncio.to_thread(pin_if_custom, url, None)
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                r = await client.get(target.url, headers={**headers, **target.headers}, extensions=target.extensions or None)
                if r.status_code == 200:
                    return True, None
                try:
                    error = r.json().get("error", {}).get("message", str(r.status_code))
                except Exception:
                    error = str(r.status_code)
                return False, error

        if provider == LLMProvider.ANTHROPIC:
            headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
            url = (base_url or "https://api.anthropic.com").rstrip("/") + "/v1/messages"
            from app.services.ssrf_guard import pin_if_custom
            target = await asyncio.to_thread(pin_if_custom, url, "https://api.anthropic.com")
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                r = await client.post(
                    target.url,
                    headers={**headers, **target.headers},
                    extensions=target.extensions or None,
                    json={
                        "model": "claude-3-5-haiku-20241022",
                        "max_tokens": 1,
                        "messages": [{"role": "user", "content": "ping"}],
                    },
                )
                if r.status_code in (200, 201):
                    return True, None
                try:
                    error = r.json().get("error", {}).get("message", str(r.status_code))
                except Exception:
                    error = str(r.status_code)
                return False, error

        elif provider == LLMProvider.GOOGLE:
            url = (base_url or f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}")
            from app.services.ssrf_guard import pin_if_custom
            target = await asyncio.to_thread(pin_if_custom, url, "https://generativelanguage.googleapis.com")
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                r = await client.get(target.url, headers=target.headers, extensions=target.extensions or None)
                if r.status_code == 200:
                    return True, None
                try:
                    error = r.json().get("error", {}).get("message", str(r.status_code))
                except Exception:
                    error = str(r.status_code)
                return False, error

        elif provider == LLMProvider.OLLAMA:
            url = (base_url or "http://localhost:11434").rstrip("/") + "/api/tags"
            # Local endpoint: an env proxy must not intercept it.
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                r = await client.get(url)
                if r.status_code == 200:
                    return True, None
                return False, f"HTTP {r.status_code}"

        else:
            url = (base_url or "https://api.openai.com/v1").rstrip("/") + "/models"
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            from app.services.ssrf_guard import pin_if_custom
            target = await asyncio.to_thread(
                pin_if_custom, url, get_provider_metadata(provider).get("base_url")
            )
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                r = await client.get(target.url, headers={**headers, **target.headers}, extensions=target.extensions or None)
                if r.status_code == 200:
                    return True, None
                try:
                    error = r.json().get("error", {}).get("message", str(r.status_code))
                except Exception:
                    error = str(r.status_code)
                return False, error

    except Exception as e:
        error_msg = str(e)
        if api_key and len(api_key) > 6:
            error_msg = error_msg.replace(api_key, api_key[:4] + '****' + api_key[-4:])
        return False, error_msg


def mark_provider_success(db: AnyDB, provider) -> bool:
    """Record that a real call just succeeded on this provider.

    Health used to learn only from the manual Test button, so a demo
    provider answering chat all day still read degraded (stale
    last_error) or unverified (never tested) on /health/features.
    A completed call is stronger proof than a probe: stamp
    last_tested_at and clear last_error. Throttled: when the row is
    already clean and was stamped in the last hour, skip the write
    so a busy demo does not pay a store write per message.
    Returns True when the row was updated.
    """
    if not provider:
        return False
    doc_id = _doc_id(provider)
    config = db.get(PROVIDER_CONFIGS, doc_id)
    if config is None:
        return False
    now = datetime.now(timezone.utc)
    if not config.get("last_error") and config.get("last_tested_at"):
        try:
            tested = datetime.fromisoformat(
                str(config["last_tested_at"]).replace("Z", "+00:00")
            )
            if tested.tzinfo is None:
                tested = tested.replace(tzinfo=timezone.utc)
            if (now - tested).total_seconds() < 3600:
                return False
        except ValueError:
            pass
    config["last_tested_at"] = now.isoformat()
    config["last_error"] = None
    db.set(PROVIDER_CONFIGS, doc_id, config)
    invalidate_provider_cache()
    return True


async def test_connection(db: AnyDB, provider) -> tuple[bool, str]:
    """Test the connection to a provider by making a minimal API call.

    Supports every provider the gateway can route to: OpenAI-compatible
    providers (OpenAI, Groq, Cerebras, OpenRouter, Mistral, DeepSeek, LLM API,
    Together, Fireworks, and friends) are tested with a lightweight GET to
    their ``/models`` endpoint; Anthropic and Google use their native health
    calls; Ollama checks the local tags endpoint. The probe itself lives in
    :func:`_probe_provider` (shared with workspace overrides).
    """
    config = await get_provider_config(db, provider)
    if config is None:
        return False, "Provider not configured"

    api_key = _decrypt_key(config["encrypted_api_key"])
    success, error = await _probe_provider(provider, api_key, config.get("base_url"))
    config["last_tested_at"] = datetime.now(timezone.utc).isoformat()
    config["last_error"] = error
    db.set(PROVIDER_CONFIGS, _doc_id(provider), config)
    invalidate_provider_cache()
    return success, error or "Connection successful"


_ENV_KEY_ATTRS = {
    "agentrouter": "AGENTROUTER_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "google": "GOOGLE_API_KEY",
    "groq": "GROQ_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
    "openrouter": "OPENROUTER_API_KEY",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
}


def env_api_key_for_provider(provider) -> str | None:
    """The operator env key for a provider, server-side only (#493).

    The demo deployment sets AGENTROUTER_API_KEY in env, but the
    stored provider row can be missing (seed warmup timed out or
    failed) or undecryptable, and guest chat then 503s as
    "not configured" while the key sits in env. Callers use this
    as a per-request override and heal the stored row; the value
    never reaches a response.
    """
    slug = provider.value if hasattr(provider, "value") else str(provider or "")
    attr = _ENV_KEY_ATTRS.get(slug.lower())
    if not attr:
        return None
    value = str(getattr(settings, attr, "") or "").strip()
    return value or None


def env_base_url_for_provider(provider) -> str | None:
    """The operator env base URL for a provider, when env declares one.

    AgentRouter declares its proxy URL directly. Cloudflare Workers AI
    builds its OpenAI-compatible URL from CLOUDFLARE_ACCOUNT_ID; the
    metadata URL is only a placeholder template. Other providers use
    their metadata base URL, so this returns None for them.
    """
    slug = provider.value if hasattr(provider, "value") else str(provider or "")
    slug = slug.lower()
    if slug == "agentrouter":
        return str(getattr(settings, "AGENTROUTER_BASE_URL", "") or "").strip() or None
    if slug == "cloudflare":
        from app.services.provider_metadata import cloudflare_workers_ai_base_url

        return cloudflare_workers_ai_base_url(
            str(getattr(settings, "CLOUDFLARE_ACCOUNT_ID", "") or "")
        )
    return None


def get_api_key_for_provider(provider_config: dict | None) -> str | None:
    """Get the decrypted API key for a provider config."""
    if provider_config is None or not provider_config.get("encrypted_api_key"):
        return None
    try:
        return _decrypt_key(provider_config["encrypted_api_key"]) or None
    except Exception:
        # A key encrypted under a rotated ENCRYPTION_KEY is not a
        # usable key; callers fall back to env instead of 500ing.
        return None


async def fetch_provider_models(
    db: AnyDB,
    provider,
    api_key: str | None = None,
    base_url: str | None = None,
    workspace_id: str | None = None,
) -> list[str]:
    """Live model list for a provider via GET {base_url}/models.

    Uses the supplied key/URL when given (the fetch-models form, nothing
    stored), else the stored config: workspace override first, then the
    instance config. Raises ValueError with a plain message on any
    failure; the caller turns it into a 400.
    """
    import httpx

    from app.services.ssrf_guard import SSRFBlockedError, check_url_allowed

    api_key = (api_key or "").strip() or None
    base_url = (base_url or "").strip() or None
    if base_url is not None and api_key is None:
        # A caller-supplied URL must never receive the stored key:
        # that pair is exactly how a stored credential gets sent to
        # an attacker-chosen host. Supply a key with the URL, or
        # omit both and use the stored config as saved.
        raise ValueError(
            "Supply an API key with a custom base URL, or omit both "
            "to use the stored provider config."
        )
    if api_key is None or base_url is None:
        config = None
        if workspace_id:
            config = await get_workspace_provider_config(db, str(workspace_id), provider)
        if config is None:
            config = await get_provider_config(db, provider)
        if config is None:
            raise ValueError("Provider not configured")
        if api_key is None:
            api_key = _decrypt_key(config["encrypted_api_key"])
        if base_url is None:
            base_url = config.get("base_url")
    if not (base_url or "").strip():
        if provider == "custom" or str(provider) == "custom":
            raise ValueError("Custom provider needs a base URL before models can be listed")
        from app.services.provider_metadata import get_provider_metadata

        base_url = get_provider_metadata(provider).get("base_url") or ""
    if not (base_url or "").strip():
        raise ValueError("No base URL for this provider")
    try:
        # Sync DNS resolution: off the event loop (see upsert above).
        await asyncio.to_thread(check_url_allowed, base_url)
    except SSRFBlockedError as e:
        raise ValueError(f"Could not reach the provider: {e}")
    url = base_url.rstrip("/") + "/models"
    from app.services.provider_metadata import get_provider_metadata as _meta
    from app.services.ssrf_guard import pin_if_custom
    target = await asyncio.to_thread(
        pin_if_custom, url, _meta(provider).get("base_url")
    )
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            r = await client.get(
                target.url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", **target.headers},
                extensions=target.extensions or None,
            )
    except Exception as e:
        raise ValueError(f"Could not reach the provider: {e}")
    if r.status_code != 200:
        try:
            error = r.json().get("error", {}).get("message", str(r.status_code))
        except Exception:
            error = str(r.status_code)
        raise ValueError(f"Provider returned HTTP {r.status_code}: {error}")
    data = r.json().get("data") or []
    return [str(item.get("id")) for item in data if isinstance(item, dict) and item.get("id")]
