"""Cloudflare Workers AI env seed: token plus account id.

CLOUDFLARE_API_TOKEN alone cannot build the OpenAI-compatible base
URL, the account id is part of the path. Both set seeds the provider
with the real URL and the metadata default model. Token without
account seeds nothing. A provider the operator already configured is
never overwritten.
"""

import asyncio

from app import main as main_module
from app.core.config import settings
from app.core.db import FirestoreDB
from app.core.enums import LLMProvider
from app.schemas.mcp import ProviderConfigCreate
from app.services import provider_service
from app.services.provider_metadata import cloudflare_workers_ai_base_url


def _seed(monkeypatch, db_session, token="cf-test-token", account="acct123"):
    monkeypatch.setattr(main_module, "make_db", lambda: db_session)
    monkeypatch.setattr(settings, "CLOUDFLARE_API_TOKEN", token)
    monkeypatch.setattr(settings, "CLOUDFLARE_ACCOUNT_ID", account)
    monkeypatch.setattr("app.services.ssrf_guard.check_url_allowed", lambda url: url)
    main_module._seed_agentrouter_sync()


def _cfg(db_session):
    return asyncio.run(
        provider_service.get_provider_config(db_session, LLMProvider.CLOUDFLARE)
    )


def test_base_url_helper():
    assert cloudflare_workers_ai_base_url(" acct123 ") == (
        "https://api.cloudflare.com/client/v4/accounts/acct123/ai/v1"
    )
    assert cloudflare_workers_ai_base_url("") is None
    assert cloudflare_workers_ai_base_url("  ") is None


def test_seed_writes_real_url_and_default_model(monkeypatch, db_session: FirestoreDB):
    _seed(monkeypatch, db_session)
    cfg = _cfg(db_session)
    assert cfg is not None
    assert cfg["base_url"] == (
        "https://api.cloudflare.com/client/v4/accounts/acct123/ai/v1"
    )
    assert cfg["default_model"] == "@cf/meta/llama-3.1-8b-instruct"
    assert provider_service.get_api_key_for_provider(cfg) == "cf-test-token"


def test_seed_skips_without_account_id(monkeypatch, db_session: FirestoreDB):
    _seed(monkeypatch, db_session, account="")
    assert _cfg(db_session) in (None, {})


def test_seed_never_overwrites_configured_provider(
    monkeypatch, db_session: FirestoreDB
):
    monkeypatch.setattr("app.services.ssrf_guard.check_url_allowed", lambda url: url)
    asyncio.run(
        provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(
                provider=LLMProvider.CLOUDFLARE,
                api_key="operator-key",
                base_url="https://api.cloudflare.com/client/v4/accounts/mine/ai/v1",
                default_model="@cf/meta/llama-3.1-8b-instruct",
            ),
        )
    )
    _seed(monkeypatch, db_session)
    cfg = _cfg(db_session)
    assert provider_service.get_api_key_for_provider(cfg) == "operator-key"
    assert "/accounts/mine/" in cfg["base_url"]


def test_env_lookup_helpers(monkeypatch):
    monkeypatch.setattr(settings, "CLOUDFLARE_API_TOKEN", "tok")
    monkeypatch.setattr(settings, "CLOUDFLARE_ACCOUNT_ID", "acct123")
    assert provider_service.env_api_key_for_provider("cloudflare") == "tok"
    assert provider_service.env_base_url_for_provider("cloudflare") == (
        "https://api.cloudflare.com/client/v4/accounts/acct123/ai/v1"
    )
    monkeypatch.setattr(settings, "CLOUDFLARE_ACCOUNT_ID", "")
    assert provider_service.env_base_url_for_provider("cloudflare") is None
    assert provider_service.env_base_url_for_provider("openai") is None


async def test_demo_chat_falls_back_to_cloudflare_env(client, monkeypatch):
    """Agent provider unconfigured plus Cloudflare env set: guest chat
    answers through Workers AI instead of 503 at the demo gate."""
    from app.api import demo as demo_api
    from app.services import mcp_service

    demo_api._chat_hits.clear()
    monkeypatch.setattr(settings, "CLOUDFLARE_API_TOKEN", "cf-test-token")
    monkeypatch.setattr(settings, "CLOUDFLARE_ACCOUNT_ID", "acct123")
    monkeypatch.setattr(
        "app.services.ssrf_guard.check_url_allowed", lambda url: url
    )
    seen = {}

    async def _fake(api_key, messages, model, temperature, max_tokens,
                    base_url=None, **kwargs):
        seen["base_url"] = base_url
        seen["model"] = model
        return {
            "choices": [{
                "message": {"role": "assistant", "content": "Workers AI reply"},
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                      "total_tokens": 15},
        }

    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake)
    demo = (await client.get("/api/v1/demo/workspace")).json()
    agent_id = demo["published_agents"][0]["id"]
    resp = await client.post(
        "/api/v1/demo/chat",
        json={"agent_id": agent_id,
              "messages": [{"role": "user", "content": "Hello"}]},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["choices"][0]["message"]["content"] == "Workers AI reply"
    assert seen["base_url"] == (
        "https://api.cloudflare.com/client/v4/accounts/acct123/ai/v1"
    )
    assert seen["model"] == "@cf/meta/llama-3.1-8b-instruct"
    assert resp.headers["x-demo-chat-remaining-minute"] == "4"
