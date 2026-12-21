"""REST is internal only: same-origin frontend session, nothing else.

Owner rule: REST (/api/v1) is not an exposed API. External clients
invoke over GraphQL (/graphql) or MCP (/mcp) with an API key. These
tests prove the gate in app.main plus the deps split behind it:

- a valid API key on REST is refused 403 (X-API-Key and Bearer forms)
- a cross-origin browser request to REST is refused 403, preflight
  included, even from a CORS_ORIGINS allowlisted origin
- same-origin session and guest demo traffic keeps working
- webhook and public-form triggers stay reachable cross-origin
  (they are triggers, not the REST API)
- health/readiness stay public, GraphQL with a key stays external
"""

import pytest

from tests.conftest import is_local_mode

EVIL = {"Origin": "https://evil.example.com"}
SAME_ORIGIN = {"Origin": "http://test", "Sec-Fetch-Site": "same-origin"}


async def _make_key(client, auth_headers):
    resp = await client.post(
        "/api/v1/api-keys/",
        json={"name": "lockdown", "scopes": ["read", "write"]},
        headers=auth_headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["full_key"]


class TestApiKeyRefusedOnRest:
    async def test_valid_key_x_api_key_header_403(self, client, auth_headers):
        key = await _make_key(client, auth_headers)
        resp = await client.get("/api/v1/auth/me", headers={"X-API-Key": key})
        assert resp.status_code == 403
        assert "GraphQL" in resp.json()["detail"]

    async def test_valid_key_bearer_403(self, client, auth_headers):
        key = await _make_key(client, auth_headers)
        resp = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {key}"}
        )
        assert resp.status_code == 403

    async def test_key_on_write_route_403(self, client, auth_headers, test_workspace):
        key = await _make_key(client, auth_headers)
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/agents",
            json={"name": "Nope"},
            headers={"X-API-Key": key},
        )
        assert resp.status_code == 403

    async def test_key_plus_session_still_403(self, client, auth_headers):
        key = await _make_key(client, auth_headers)
        resp = await client.get(
            "/api/v1/auth/me", headers={**auth_headers, "X-API-Key": key}
        )
        assert resp.status_code == 403

    async def test_key_on_guest_route_403(self, client, auth_headers):
        key = await _make_key(client, auth_headers)
        resp = await client.get("/api/v1/gallery", headers={"X-API-Key": key})
        assert resp.status_code == 403


class TestCrossOriginRefusedOnRest:
    async def test_cross_origin_session_request_403(self, client, auth_headers):
        resp = await client.get(
            "/api/v1/auth/me", headers={**auth_headers, **EVIL}
        )
        assert resp.status_code == 403
        assert "same-origin" in resp.json()["detail"]

    async def test_cross_origin_guest_request_403(self, client):
        resp = await client.get("/api/v1/gallery", headers=EVIL)
        assert resp.status_code == 403

    async def test_allowlisted_cors_origin_still_403_on_rest(
        self, client, auth_headers
    ):
        # CORS_ORIGINS defaults include http://localhost:5173. That
        # allowlist governs GraphQL/MCP browser access, never REST.
        resp = await client.get(
            "/api/v1/auth/me",
            headers={**auth_headers, "Origin": "http://localhost:5173"},
        )
        assert resp.status_code == 403

    async def test_cross_origin_preflight_403_no_cors_headers(self, client):
        resp = await client.options(
            "/api/v1/auth/me",
            headers={
                **EVIL,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert resp.status_code == 403
        assert "access-control-allow-origin" not in resp.headers

    async def test_sec_fetch_cross_site_403(self, client, auth_headers):
        resp = await client.get(
            "/api/v1/auth/me",
            headers={**auth_headers, "Sec-Fetch-Site": "cross-site"},
        )
        assert resp.status_code == 403

    async def test_sec_fetch_same_site_subdomain_403(self, client, auth_headers):
        resp = await client.get(
            "/api/v1/auth/me",
            headers={**auth_headers, "Sec-Fetch-Site": "same-site"},
        )
        assert resp.status_code == 403

    async def test_cross_origin_referer_403(self, client, auth_headers):
        resp = await client.get(
            "/api/v1/auth/me",
            headers={**auth_headers, "Referer": "https://evil.example.com/page"},
        )
        assert resp.status_code == 403

    async def test_cross_origin_demo_alias_403(self, client):
        resp = await client.post("/demo/chat", json={}, headers=EVIL)
        assert resp.status_code == 403


class TestSameOriginStillWorks:
    async def test_same_origin_session_200(self, client, auth_headers):
        resp = await client.get(
            "/api/v1/auth/me", headers={**auth_headers, **SAME_ORIGIN}
        )
        assert resp.status_code == 200, resp.text

    async def test_no_origin_session_200(self, client, auth_headers):
        # Non-browser same-host tooling sends no Origin; the session
        # token is still required and still checked by the route.
        resp = await client.get("/api/v1/auth/me", headers=auth_headers)
        assert resp.status_code == 200, resp.text

    async def test_same_origin_guest_demo_200(self, client):
        resp = await client.get("/api/v1/demo/workspace", headers=SAME_ORIGIN)
        assert resp.status_code == 200, resp.text

    async def test_same_origin_guest_gallery_200(self, client):
        resp = await client.get("/api/v1/gallery", headers=SAME_ORIGIN)
        assert resp.status_code == 200, resp.text

    async def test_health_and_ready_public_cross_origin(self, client):
        for path in ("/health", "/ready"):
            resp = await client.get(path, headers=EVIL)
            assert resp.status_code == 200, (path, resp.text)


class TestExternalTriggersStayReachable:
    async def test_webhook_cross_origin_reaches_route(self, client):
        # Unknown token 404s in the route; the gate must not 403 it.
        resp = await client.post(
            "/api/v1/webhooks/no-such-token", json={"input": "hi"}, headers=EVIL
        )
        assert resp.status_code == 404, resp.text

    async def test_public_form_cross_origin_reaches_route(self, client):
        resp = await client.get(
            "/api/v1/workflows/no-such-id/form", headers=EVIL
        )
        assert resp.status_code == 404, resp.text
        resp = await client.post(
            "/api/v1/workflows/no-such-id/form/submit",
            json={"values": {}},
            headers=EVIL,
        )
        assert resp.status_code == 404, resp.text

    async def test_sso_callback_cross_site_reaches_route(self, client):
        # IdP redirect: cross-site by design, state/code checks in route.
        resp = await client.get(
            "/api/v1/auth/sso/callback",
            headers={"Sec-Fetch-Site": "cross-site"},
            follow_redirects=False,
        )
        assert resp.status_code != 403, resp.text


class TestExternalSurfacesStillWork:
    async def test_graphql_api_key_cross_origin_ok(self, client, auth_headers):
        key = await _make_key(client, auth_headers)
        resp = await client.post(
            "/graphql",
            json={"query": "{ viewer { id email } }"},
            headers={**EVIL, "X-API-Key": key},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "errors" not in body, body
        assert body["data"]["viewer"]["email"]

    async def test_graphql_bearer_api_key_not_accepted(self, client, auth_headers):
        # Keys go in X-API-Key on GraphQL (Bearer is MCP's form and
        # the session token's form here). A Bearer key must not
        # authenticate as the owner.
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        key = await _make_key(client, auth_headers)
        resp = await client.post(
            "/graphql",
            json={"query": "{ viewer { id email } }"},
            headers={"Authorization": f"Bearer {key}"},
        )
        assert resp.status_code == 403, resp.text

    async def test_mcp_without_key_is_401_not_gate_403(self, client):
        resp = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            headers={**EVIL, "Accept": "application/json, text/event-stream"},
        )
        assert resp.status_code == 401, resp.text


@pytest.mark.skipif(is_local_mode(), reason="guest role does not exist in local mode")
class TestGuestBoundariesUnchanged:
    async def test_guest_same_origin_cannot_read_private_route(self, client):
        resp = await client.get("/api/v1/auth/me", headers=SAME_ORIGIN)
        assert resp.status_code == 401
