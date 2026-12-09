"""Gateway 429 retry: a transient rate limit retries the SAME provider
before falling back, and a rate limit is surfaced honestly when every
provider fails.

Proves the fix for the live failure on run 649e03bf: Mistral returned
HTTP 429, the gateway fell back at once to AgentRouter, which 502d
(Puter credits exhausted), and the member error showed the AgentRouter
502, hiding the real cause (the Mistral 429).
"""

import pytest

from app.core.enums import LLMProvider
from app.schemas.mcp import ChatCompletionRequest, ChatMessage, ProviderConfigCreate
from app.services import mcp_service, provider_service


def _ok_result(content="answer"):
    return {
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _rate_limit_error(provider_label="Mistral"):
    return mcp_service.MCPError(
        f"{provider_label} hit a rate or quota limit (HTTP 429). Wait a moment and try again.",
        status_code=429,
    )


def _server_error(provider_label="AgentRouter"):
    return mcp_service.MCPError(
        f"{provider_label} is having server issues (HTTP 502). Try again shortly.",
        status_code=502,
    )


async def _setup_two_providers(db_session):
    """Mistral (primary) + AgentRouter (fallback), both configured."""
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(
            provider=LLMProvider.MISTRAL,
            api_key="<redacted>",
            default_model="open-mistral-nemo",
        ),
    )
    await provider_service.upsert_provider_config(
        db_session,
        ProviderConfigCreate(
            provider=LLMProvider.AGENTROUTER,
            api_key="<redacted>",
            default_model="deepseek/deepseek-v4-flash",
        ),
    )


def _scripted_transport(script, called):
    """Fake _call_openai_compatible driven by a per-provider script.

    script maps provider slug -> list of outcomes, consumed in order.
    An outcome is "ok" (success) or an Exception to raise. Every call
    is recorded in ``called`` as (provider, outcome).
    """

    async def fake_call(api_key, messages, model, temperature, max_tokens, base_url="https://api.openai.com/v1", **kwargs):
        provider = kwargs.get("provider", "")
        outcomes = script.get(provider, [])
        outcome = outcomes.pop(0) if outcomes else "ok"
        called.append((provider, "ok" if outcome == "ok" else "error"))
        if outcome == "ok":
            return _ok_result()
        raise outcome

    return fake_call


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    """Retries sleep ~0 in tests: the backoff shape is covered by the
    retry counts, not by wall-clock waiting."""
    monkeypatch.setattr(mcp_service, "_429_BACKOFF_BASE_S", 0.01)
    monkeypatch.setattr(mcp_service, "_429_BACKOFF_CAP_S", 0.01)


class TestPrimary429RetriesBeforeFallback:
    async def test_primary_429_then_success_never_touches_fallback(
        self, test_workspace, test_user, db_session, monkeypatch
    ):
        """Primary 429, 429, then 200: the call succeeds on the primary
        and the fallback provider is never called."""
        ws_id = test_workspace["id"]
        await _setup_two_providers(db_session)
        called: list = []
        script = {
            "mistral": [_rate_limit_error(), _rate_limit_error(), "ok"],
            "agentrouter": ["ok"],
        }
        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _scripted_transport(script, called))

        result = await mcp_service.route_chat_completion_raw(
            db_session,
            ChatCompletionRequest(
                model="open-mistral-nemo",
                messages=[ChatMessage(role="user", content="hi")],
            ),
            workspace_id=ws_id,
            user_id=test_user["id"],
            preferred_provider=LLMProvider.MISTRAL,
        )

        assert result["provider"] == "mistral"
        assert result["message"]["content"] == "answer"
        providers_called = [p for p, _ in called]
        assert providers_called == ["mistral", "mistral", "mistral"]
        assert "agentrouter" not in providers_called

    async def test_primary_429_exhausted_falls_back_and_surfaces_429(
        self, test_workspace, test_user, db_session, monkeypatch
    ):
        """Primary 429 on every retry, then the fallback 502s: the
        fallback IS attempted, but the raised error is the 429 (the
        honest cause), not the fallback's 502."""
        ws_id = test_workspace["id"]
        await _setup_two_providers(db_session)
        called: list = []
        script = {
            "mistral": [_rate_limit_error() for _ in range(10)],
            "agentrouter": [_server_error()],
        }
        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _scripted_transport(script, called))

        with pytest.raises(mcp_service.MCPError) as excinfo:
            await mcp_service.route_chat_completion_raw(
                db_session,
                ChatCompletionRequest(
                    model="open-mistral-nemo",
                    messages=[ChatMessage(role="user", content="hi")],
                ),
                workspace_id=ws_id,
                user_id=test_user["id"],
                preferred_provider=LLMProvider.MISTRAL,
            )

        assert excinfo.value.status_code == 429
        assert "429" in str(excinfo.value)
        assert "502" not in str(excinfo.value)
        providers_called = [p for p, _ in called]
        assert "agentrouter" in providers_called
        # Primary retried (initial + 3 retries) before the fallback.
        assert providers_called.count("mistral") == 4
        assert providers_called[-1] == "agentrouter"

    async def test_primary_402_is_not_retried(
        self, test_workspace, test_user, db_session, monkeypatch
    ):
        """A 402 (billing/quota) is not a transient 429: it falls
        back at once with no retries on the primary."""
        ws_id = test_workspace["id"]
        await _setup_two_providers(db_session)
        called: list = []
        billing = mcp_service.MCPError(
            "Mistral needs billing or credits (HTTP 402). Top up your account on the provider's site.",
            status_code=402,
        )
        script = {
            "mistral": [billing, billing, billing, billing],
            "agentrouter": ["ok"],
        }
        monkeypatch.setattr(mcp_service, "_call_openai_compatible", _scripted_transport(script, called))

        result = await mcp_service.route_chat_completion_raw(
            db_session,
            ChatCompletionRequest(
                model="open-mistral-nemo",
                messages=[ChatMessage(role="user", content="hi")],
            ),
            workspace_id=ws_id,
            user_id=test_user["id"],
            preferred_provider=LLMProvider.MISTRAL,
        )

        assert result["provider"] == "agentrouter"
        providers_called = [p for p, _ in called]
        assert providers_called == ["mistral", "agentrouter"]
