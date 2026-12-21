"""Regression tests for the Dec 4 signed-in chat failures.

Live symptoms (browser test, Dec 4 00:01-00:05 IST):
1. AgentRouter chat 401d with "This Provider rejected the API key" while the
   stored AgentRouter config pointed at the deleted deepseek-console host.
2. Switching the chat provider to Groq answered "OpenAI doesn't have the
   model 'llama-3.3-70b-versatile' (HTTP 404)": Groq shut that model down on
   2026-08-16 (every call 404s) and the error was mislabelled OpenAI because
   _provider_from_url matched "openai" in Groq's "/openai/v1" path.
3. Switching to LLM API / gpt-4o 401d the same way.
4. Agent runs via route_chat_completion_raw crashed with NameError
   (``primary_provider`` was never assigned in that function).

Uses the in-memory FakeFirestore; no real LLM/HTTP calls are made.
"""

import json as json_lib

from app.core.db import FirestoreDB
from app.core.enums import LLMProvider
from app.schemas.mcp import ChatCompletionRequest, ChatMessage, ProviderConfigCreate
from app.services import mcp_service, provider_service
from app.services.provider_metadata import get_provider_metadata

GROQ_URL = "https://api.groq.com/openai/v1"
AGENTROUTER_URL = "https://agentrouter-5c61ba90b667.herokuapp.com/v1"
OLD_AGENTROUTER_URL = "https://deepseek-console-913582f071dc.herokuapp.com/v1"


async def _seed_live_like_configs(db_session):
    """The five providers the live app shows, with the stored values as
    seeded (AgentRouter on the old dead host). Keys are fake."""
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(provider=LLMProvider.AGENTROUTER, api_key="<redacted>", base_url=OLD_AGENTROUTER_URL, default_model="deepseek/deepseek-v4-flash"),
    )
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(provider=LLMProvider.CEREBRAS, api_key="<redacted>", base_url="https://api.cerebras.ai/v1", default_model="gpt-oss-120b"),
    )
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(provider=LLMProvider.GROQ, api_key="<redacted>", base_url=GROQ_URL, default_model="openai/gpt-oss-120b"),
    )
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(provider=LLMProvider.LLMAPI, api_key="<redacted>", base_url="https://api.llmapi.ai/v1", default_model="gpt-4o"),
    )


def _req(model):
    return ChatCompletionRequest(
        model=model, messages=[ChatMessage(role="user", content="Say hello in one short sentence.")]
    )


# ─── Error attribution ──────────────────────────────────────────


def test_provider_from_url_matches_hostname_only():
    # Groq's base URL carries "/openai/v1" in its path; the host is groq.
    assert mcp_service._provider_from_url(GROQ_URL) == "groq"
    # Google's OpenAI-compat base URL also ends in "/openai/".
    assert (
        mcp_service._provider_from_url("https://generativelanguage.googleapis.com/v1beta/openai/")
        == "google"
    )
    assert mcp_service._provider_from_url(AGENTROUTER_URL) == "agentrouter"
    assert mcp_service._provider_from_url(OLD_AGENTROUTER_URL) == "deepseek"
    assert mcp_service._provider_from_url("https://api.llmapi.ai/v1") == "this provider"


def test_groq_default_model_is_live():
    # llama-3.3-70b-versatile was shut down by Groq on 2026-08-16.
    assert get_provider_metadata(LLMProvider.GROQ)["default_model"] == "openai/gpt-oss-120b"
    assert mcp_service._get_model_for_provider(LLMProvider.GROQ) == "openai/gpt-oss-120b"
    assert "llama-3.3-70b-versatile" not in get_provider_metadata(LLMProvider.GROQ)["default_model"]
    assert mcp_service._get_model_for_provider(LLMProvider.LLMAPI) == "gpt-4o"


# ─── Routing ────────────────────────────────────────────────────


class TestDefaultModelRouting:
    async def test_deepseek_model_routes_to_agentrouter_first(
        self, db_session: FirestoreDB, monkeypatch
    ):
        await _seed_live_like_configs(db_session)
        seen = []

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
            seen.append(base_url)
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)
        resp = await mcp_service.route_chat_completion(db_session, _req("deepseek/deepseek-v4-flash"))
        assert resp.provider == LLMProvider.AGENTROUTER
        assert seen[0] == OLD_AGENTROUTER_URL

    async def test_gpt4o_routes_to_llmapi_first(self, db_session: FirestoreDB, monkeypatch):
        await _seed_live_like_configs(db_session)
        seen = []

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
            seen.append(base_url)
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)
        resp = await mcp_service.route_chat_completion(db_session, _req("gpt-4o"))
        assert resp.provider == LLMProvider.LLMAPI
        assert seen[0] == "https://api.llmapi.ai/v1"

    async def test_gpt_oss_model_routes_to_groq_first(self, db_session: FirestoreDB, monkeypatch):
        await _seed_live_like_configs(db_session)
        seen = []

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
            seen.append((base_url, model))
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)
        resp = await mcp_service.route_chat_completion(db_session, _req("openai/gpt-oss-120b"))
        assert resp.provider == LLMProvider.GROQ
        assert seen[0] == (GROQ_URL, "openai/gpt-oss-120b")

    async def test_llama_model_never_hits_openai(self, db_session: FirestoreDB, monkeypatch):
        # The old route_chat_completion only knew claude/gemini/ollama/deepseek
        # prefixes and defaulted everything else to OpenAI, so a llama model
        # was posted to api.openai.com and 404d there.
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.GROQ, api_key="<redacted>", base_url=GROQ_URL, default_model="openai/gpt-oss-120b"),
        )
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.OPENAI, api_key="<redacted>", base_url="https://api.openai.com/v1", default_model="gpt-4o-mini"),
        )
        seen = []

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
            seen.append(base_url)
            return {
                "choices": [{"message": {"role": "assistant", "content": "hi"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)
        resp = await mcp_service.route_chat_completion(db_session, _req("llama-3.3-70b-versatile"))
        assert resp.provider == LLMProvider.GROQ
        assert "https://api.openai.com/v1" not in seen


# ─── Streaming error labels ─────────────────────────────────────


class _Fake404StreamResp:
    status_code = 404

    def __init__(self, body):
        self._body = body

    async def aread(self):
        return self._body.encode()


class _Fake404StreamCtx:
    def __init__(self, resp):
        self.resp = resp

    async def __aenter__(self):
        return self.resp

    async def __aexit__(self, *args):
        return False


class _Fake404Client:
    def __init__(self, timeout=120, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, method, url, headers=None, json=None, **kwargs):  # noqa: A002 (mirrors httpx signature)
        body = json_lib.dumps(
            {"error": {"message": "The model `llama-3.3-70b-versatile` does not exist or you do not have access to it."}}
        )
        return _Fake404StreamCtx(_Fake404StreamResp(body))


class TestStreamErrorLabels:
    async def test_groq_404_names_groq_not_openai(self, db_session: FirestoreDB, monkeypatch):
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.GROQ, api_key="<redacted>", base_url=GROQ_URL, default_model="openai/gpt-oss-120b"),
        )
        monkeypatch.setattr(mcp_service.httpx, "AsyncClient", _Fake404Client)
        events = [
            evt
            async for evt in mcp_service.stream_chat_completion(db_session, _req("llama-3.3-70b-versatile"))
        ]
        errors = [e for e in events if e["type"] == "error"]
        assert len(errors) == 1
        assert "Groq" in errors[0]["message"]
        assert "OpenAI" not in errors[0]["message"]
        assert "llama-3.3-70b-versatile" in errors[0]["message"]


# ─── Agent runs ─────────────────────────────────────────────────


class TestRawRoute:
    async def test_route_chat_completion_raw_has_no_name_error(
        self, db_session: FirestoreDB, monkeypatch
    ):
        # route_chat_completion_raw used ``primary_provider`` without ever
        # assigning it, so every agent run crashed with NameError.
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(provider=LLMProvider.GROQ, api_key="<redacted>", base_url=GROQ_URL, default_model="openai/gpt-oss-120b"),
        )

        async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", tools=None, **kwargs):
            return {
                "choices": [{"message": {"role": "assistant", "content": "done"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3},
            }

        monkeypatch.setattr(mcp_service, "_call_openai_compatible", fake_call)
        result = await mcp_service.route_chat_completion_raw(db_session, _req("gpt-4o"))
        assert result["provider"] == "groq"
        assert result["message"]["content"] == "done"


# ─── Seed healing ───────────────────────────────────────────────


class TestHealBaseUrl:
    async def test_heals_stale_agentrouter_url_and_leaves_key_alone(self, db_session: FirestoreDB):
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(
                provider=LLMProvider.AGENTROUTER,
                api_key="<redacted>",
                base_url=OLD_AGENTROUTER_URL,
                default_model="deepseek/deepseek-v4-flash",
            ),
        )
        before = await provider_service.get_provider_config(db_session, LLMProvider.AGENTROUTER)
        key_before = provider_service.get_api_key_for_provider(before)

        assert provider_service.heal_provider_base_url(db_session, LLMProvider.AGENTROUTER, AGENTROUTER_URL) is True
        after = await provider_service.get_provider_config(db_session, LLMProvider.AGENTROUTER)
        assert after["base_url"] == AGENTROUTER_URL
        assert provider_service.get_api_key_for_provider(after) == key_before

        # Second heal is a no-op once the URL already matches.
        assert provider_service.heal_provider_base_url(db_session, LLMProvider.AGENTROUTER, AGENTROUTER_URL) is False
        # Unknown provider heals nothing.
        assert provider_service.heal_provider_base_url(db_session, LLMProvider.MISTRAL, AGENTROUTER_URL) is False

    async def test_heals_retired_groq_default_model(self, db_session: FirestoreDB):
        await provider_service.upsert_provider_config(
            db_session,
            ProviderConfigCreate(
                provider=LLMProvider.GROQ,
                api_key="<redacted>",
                base_url=GROQ_URL,
                default_model="llama-3.3-70b-versatile",
            ),
        )
        assert provider_service.heal_retired_default_model(db_session, LLMProvider.GROQ) is True
        after = await provider_service.get_provider_config(db_session, LLMProvider.GROQ)
        assert after["default_model"] == "openai/gpt-oss-120b"
        # A live default model is left alone, and a missing provider heals nothing.
        assert provider_service.heal_retired_default_model(db_session, LLMProvider.GROQ) is False
        assert provider_service.heal_retired_default_model(db_session, LLMProvider.MISTRAL) is False
