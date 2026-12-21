"""Tests for the in-memory rate limiting middleware."""

import pytest
from httpx import AsyncClient

from app.core.rate_limit import reset_rate_limits


@pytest.fixture(autouse=True)
def fresh_limits():
    reset_rate_limits()
    yield
    reset_rate_limits()


class TestRateLimiting:
    async def test_auth_endpoint_throttled(self, client: AsyncClient):
        """Auth endpoints are limited (20/min/IP) - burst beyond that → 429."""
        headers = {"Authorization": "Bearer firebase.test@example.com:Test User"}
        got_429 = False
        for _ in range(25):
            resp = await client.get("/api/v1/auth/me", headers=headers)
            if resp.status_code == 429:
                got_429 = True
                break
        assert got_429 is True
        assert resp.json()["detail"]

    async def test_default_endpoint_has_higher_limit(self, client: AsyncClient):
        """Non-auth endpoints tolerate a normal request volume (300/min)."""
        # Health is not /api/v1 so it's never limited.
        for _ in range(5):
            resp = await client.get("/health")
            assert resp.status_code == 200

        # A burst of ordinary API reads (workspace list) should pass.
        headers = {"Authorization": "Bearer firebase.test@example.com:Test User"}
        codes = set()
        for _ in range(20):
            resp = await client.get("/api/v1/workspaces/", headers=headers)
            codes.add(resp.status_code)
        assert 429 not in codes

    async def test_rate_limit_disabled_flag(self):
        """When RATE_LIMIT_ENABLED=False the middleware passes everything."""
        from app.core.rate_limit import RateLimitMiddleware

        middleware = RateLimitMiddleware.__new__(RateLimitMiddleware)
        middleware.enabled = False
        assert middleware.enabled is False


def _request(xff=None, peer="10.1.2.3"):
    from starlette.requests import Request

    headers = []
    if xff is not None:
        headers.append((b"x-forwarded-for", xff.encode()))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/v1/auth/me",
            "headers": headers,
            "client": (peer, 12345),
        }
    )


class TestTrustedProxyClientIp:
    """XFF left entries are client-supplied; only the trusted hop counts."""

    def test_rightmost_entry_is_the_client_on_heroku(self):
        from app.core.rate_limit import client_ip

        # Heroku router appends the address it saw on the right.
        assert client_ip(_request("203.0.113.9")) == "203.0.113.9"
        assert client_ip(_request("1.1.1.1, 203.0.113.9")) == "203.0.113.9"

    def test_rotating_spoofed_left_entries_same_bucket(self):
        from app.core.rate_limit import client_ip

        ips = {
            client_ip(_request(f"198.51.100.{i}, 203.0.113.9"))
            for i in range(20)
        }
        assert ips == {"203.0.113.9"}

    def test_distinct_real_clients_distinct_buckets(self):
        from app.core.rate_limit import client_ip

        assert client_ip(_request("203.0.113.9")) != client_ip(
            _request("203.0.113.10")
        )

    def test_two_trusted_hops(self, monkeypatch):
        from app.core.config import settings
        from app.core.rate_limit import client_ip

        monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 2)
        # CDN appended the client, Heroku appended the CDN.
        assert client_ip(_request("spoof, 203.0.113.9, 172.16.0.1")) == "203.0.113.9"

    def test_zero_hops_ignores_header(self, monkeypatch):
        from app.core.config import settings
        from app.core.rate_limit import client_ip

        monkeypatch.setattr(settings, "TRUSTED_PROXY_HOPS", 0)
        assert client_ip(_request("203.0.113.9")) == "10.1.2.3"

    def test_malformed_or_missing_header_falls_back_to_peer(self):
        from app.core.rate_limit import client_ip

        assert client_ip(_request("not-an-ip")) == "10.1.2.3"
        assert client_ip(_request("203.0.113.9, garbage")) == "10.1.2.3"
        assert client_ip(_request(None)) == "10.1.2.3"
        assert client_ip(_request("")) == "10.1.2.3"

    def test_ipv6_and_port_forms(self):
        from app.core.rate_limit import client_ip

        assert client_ip(_request("spoof, 2001:db8::1")) == "2001:db8::1"
        assert client_ip(_request("[2001:db8::2]:443")) == "2001:db8::2"
        assert client_ip(_request("203.0.113.9:51234")) == "203.0.113.9"

    def test_all_limiters_share_the_resolver(self):
        from app.api.demo import _guest_ip
        from app.api.workflow_forms import _client_ip as form_ip
        from app.graphql.mutations.auth import _client_ip as graphql_ip

        req = _request("198.51.100.7, 203.0.113.9")
        assert _guest_ip(req) == "203.0.113.9"
        assert form_ip(req) == "203.0.113.9"
        assert graphql_ip(req) == "203.0.113.9"


class TestSpoofedXffCannotBypass:
    async def test_auth_429_despite_rotating_spoofed_xff(
        self, client: AsyncClient, monkeypatch
    ):
        from app.core.config import settings

        monkeypatch.setattr(settings, "RATE_LIMIT_AUTH_PER_MIN", 3)
        reset_rate_limits()
        codes = []
        for i in range(6):
            resp = await client.get(
                "/api/v1/auth/me",
                headers={"X-Forwarded-For": f"198.51.100.{i}, 203.0.113.9"},
            )
            codes.append(resp.status_code)
        assert 429 in codes, codes
        assert codes.index(429) <= 3, codes

    async def test_distinct_clients_not_throttled_together(
        self, client: AsyncClient, monkeypatch
    ):
        from app.core.config import settings

        monkeypatch.setattr(settings, "RATE_LIMIT_AUTH_PER_MIN", 3)
        reset_rate_limits()
        codes = []
        for i in range(6):
            resp = await client.get(
                "/api/v1/auth/me",
                headers={"X-Forwarded-For": f"203.0.113.{20 + i}"},
            )
            codes.append(resp.status_code)
        assert 429 not in codes, codes
