"""Bare demo URL aliases: /demo/workspace and /demo/chat redirect to the
real /api/v1/demo/* endpoints instead of falling through to the SPA 404 page.

Regression: visiting those URLs in a browser rendered the app's own
"Error 404 / Page not found" page, because no such routes existed and the
SPA catch-all served index.html. The demo API always lived at /api/v1/demo.
"""

import pytest
from httpx import AsyncClient

from app.services import mcp_service


@pytest.fixture(autouse=True)
def _reset_demo_chat_buckets():
    """Demo-chat rate limits are module-global; reset per test so tests
    never consume each other's 5/minute budget."""
    from app.api import demo as demo_module

    demo_module._chat_hits.clear()
    yield
    demo_module._chat_hits.clear()


async def _demo_workspace(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_bare_demo_workspace_redirects_to_api(client: AsyncClient):
    resp = await client.get("/demo/workspace", follow_redirects=False)
    assert resp.status_code == 307, resp.text
    assert resp.headers["location"] == "/api/v1/demo/workspace"

    followed = await client.get("/demo/workspace", follow_redirects=True)
    assert followed.status_code == 200, followed.text
    assert followed.headers["content-type"].startswith("application/json")
    assert followed.json()["published_agents"]


@pytest.mark.asyncio
async def test_bare_demo_chat_redirects_to_api(client: AsyncClient):
    demo = await _demo_workspace(client)
    agent_id = demo["published_agents"][0]["id"]
    body = {
        "agent_id": agent_id,
        "messages": [{"role": "user", "content": "Hello"}],
    }

    resp = await client.post("/demo/chat", json=body, follow_redirects=False)
    assert resp.status_code == 307, resp.text
    assert resp.headers["location"] == "/api/v1/demo/chat"

    # No provider key is configured in tests: the real endpoint answers
    # 503, never the SPA 404 page.
    followed = await client.post("/demo/chat", json=body, follow_redirects=True)
    assert followed.status_code == 503, followed.text
    assert "not configured" in followed.json()["detail"].lower()


@pytest.mark.asyncio
async def test_bare_demo_chat_with_mocked_provider_answers_200(
    client: AsyncClient, auth_headers: dict, monkeypatch
):
    """Proves a POSTed chat body survives the 307 and the real endpoint runs."""
    demo = await _demo_workspace(client)
    agent = demo["published_agents"][0]
    provider = agent["model_provider"]
    resp = await client.put(
        f"/api/v1/mcp/providers/{provider}",
        json={
            "provider": provider,
            "api_key": "<redacted>",
            "default_model": agent["model_name"],
        },
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text

    async def _fake(api_key, messages, model, temperature, max_tokens, base_url=None, **kwargs):
        return {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "Mock LLM response"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
            },
        }

    monkeypatch.setattr(mcp_service, "_call_openai_compatible", _fake)

    body = {
        "agent_id": agent["id"],
        "messages": [{"role": "user", "content": "Hello"}],
    }
    resp = await client.post("/demo/chat", json=body, follow_redirects=True)
    assert resp.status_code == 200, resp.text
    assert resp.json()["choices"][0]["message"]["content"] == "Mock LLM response"


@pytest.mark.asyncio
async def test_bare_demo_chat_get_goes_to_dashboard(client: AsyncClient):
    """A browser opening /demo/chat wants the chat page, not the API. The
    guest demo chat lives on the dashboard, so it redirects there instead
    of rendering the SPA 404 page."""
    resp = await client.get("/demo/chat", follow_redirects=False)
    assert resp.status_code == 302, resp.text
    assert resp.headers["location"] == "/"
