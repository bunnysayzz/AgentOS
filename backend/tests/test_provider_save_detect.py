"""Provider save/detect: Mistral path, admin gate, POST detect (bugs 3/5).

Root causes pinned here (test-app UI bugs, Dec 9):
- A non-superuser save 403s when ``allow_user_provider_keys`` is off
  (the prod default): the provider is never stored, so after a
  re-sign-in it is absent from the list.
- Mistral keys carry no detectable prefix: a 32-char unprefixed key is
  undetected, and an ``sk-`` key reads as OpenAI. The quick-add presets
  had no Mistral entry, so there was no working paste-key path at all.
- Detect sent the key as a URL query param (logs/history); POST /detect
  carries it in the body instead.
"""

from app.core import deployment as deployment_module


def _set_allow_user_provider_keys(db_session, value: bool):
    doc = db_session.get(
        deployment_module.DEPLOYMENT_SETTINGS, deployment_module.DEPLOYMENT_DOC_ID
    ) or {}
    doc["allow_user_provider_keys"] = value
    db_session.set(
        deployment_module.DEPLOYMENT_SETTINGS, deployment_module.DEPLOYMENT_DOC_ID, doc
    )


class TestNonSuperuserSaveGate:
    async def test_custom_save_403_when_gate_off(self, client, auth_headers, db_session):
        _set_allow_user_provider_keys(db_session, False)
        resp = await client.put(
            "/api/v1/mcp/providers/custom",
            json={
                "provider": "custom",
                "api_key": "test-mistral-key",
                "base_url": "https://api.mistral.ai/v1",
                "default_model": "open-mistral-nemo",
                "display_name": "Mistral",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 403
        assert "Only admins" in resp.json()["detail"]
        assert "workspace provider override" in resp.json()["detail"]
        # The frontend only displays server details under 200 chars:
        # longer, and the user sees a generic error instead of the fix.
        assert len(resp.json()["detail"]) < 200

    async def test_mistral_save_403_when_gate_off(self, client, auth_headers, db_session):
        _set_allow_user_provider_keys(db_session, False)
        resp = await client.put(
            "/api/v1/mcp/providers/mistral",
            json={
                "provider": "mistral",
                "api_key": "test-mistral-key",
                "base_url": "https://api.mistral.ai/v1",
                "default_model": "open-mistral-nemo",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 403

    async def test_mistral_save_succeeds_when_gate_on(
        self, client, auth_headers, db_session
    ):
        _set_allow_user_provider_keys(db_session, True)
        resp = await client.put(
            "/api/v1/mcp/providers/mistral",
            json={
                "provider": "mistral",
                "api_key": "test-mistral-key",
                "base_url": "https://api.mistral.ai/v1",
                "default_model": "open-mistral-nemo",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["provider"] == "mistral"
        assert resp.json()["is_configured"] is True
        listing = await client.get("/api/v1/mcp/providers", headers=auth_headers)
        assert [c["provider"] for c in listing.json()] == ["mistral"]


class TestDetectPost:
    async def test_post_detect_known_prefix(self, client, auth_headers):
        resp = await client.post(
            "/api/v1/mcp/providers/detect",
            json={"api_key": "gsk_abc123"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json() == {
            "detected": True,
            "provider": "groq",
            "label": "Groq",
            "base_url": "https://api.groq.com/openai/v1",
            "default_model": "openai/gpt-oss-120b",
        }

    async def test_post_detect_requires_api_key(self, client, auth_headers):
        resp = await client.post(
            "/api/v1/mcp/providers/detect", json={}, headers=auth_headers
        )
        assert resp.status_code == 422

    async def test_get_detect_still_works(self, client, auth_headers):
        resp = await client.get(
            "/api/v1/mcp/providers/detect",
            params={"api_key": "gsk_abc123"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["provider"] == "groq"

    async def test_unprefixed_32_char_key_is_undetected(self, client, auth_headers):
        # Real Mistral keys are 32 unprefixed alphanumerics: no prefix
        # can identify them, so detect honestly says so and the UI must
        # point at the provider presets instead of dead-ending.
        resp = await client.post(
            "/api/v1/mcp/providers/detect",
            json={"api_key": "aB3dEf6hJk9mN2pQr5sT8uVwXyZ1aB4"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["detected"] is False
        assert resp.json()["provider"] is None

    async def test_sk_prefix_reads_as_openai(self, client, auth_headers):
        # Documented prefix ambiguity: an sk- key cannot be told apart
        # from OpenAI by prefix alone. The Mistral preset (not detect)
        # is the correct path for such a key.
        resp = await client.post(
            "/api/v1/mcp/providers/detect",
            json={"api_key": "sk-abcdef123456"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["provider"] == "openai"


class TestFetchModelsErrorPath:
    async def test_fetch_models_unreachable_host_is_400(self, client, auth_headers):
        resp = await client.post(
            "/api/v1/mcp/providers/custom/fetch-models",
            json={"base_url": "https://nonexistent.invalid/v1", "api_key": "x"},
            headers=auth_headers,
        )
        assert resp.status_code == 400
        assert "Could not reach the provider" in resp.json()["detail"]
