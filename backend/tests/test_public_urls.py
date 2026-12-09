"""Tests for the canonical public origin: generated sitemap/robots and the
AgentRouter default (no owner proxy).

The app serves /sitemap.xml and /robots.txt from the canonical origin
(AGENTOS_PUBLIC_URL when set, else the incoming request's origin) instead
of committed static files with a hardcoded domain. AgentRouter has no
default base URL any more: without AGENTROUTER_BASE_URL the provider is
simply not seeded from env.
"""

import asyncio

import pytest
from httpx import AsyncClient

from app import main as main_module
from app.core.config import Settings, settings
from app.core.db import FirestoreDB
from app.core.enums import LLMProvider
from app.services import provider_service
from app.services.provider_metadata import get_provider_metadata


@pytest.mark.asyncio
async def test_sitemap_uses_request_origin(client: AsyncClient):
    """GET /sitemap.xml lists the SPA pages under the request origin."""
    resp = await client.get("/sitemap.xml")
    assert resp.status_code == 200, resp.text
    assert "application/xml" in resp.headers["content-type"]
    for path in ("/", "/login", "/gallery", "/register", "/terms", "/privacy"):
        assert f"<loc>http://test{path}</loc>" in resp.text
    for dead_domain in ("onrender.com", "herokuapp.com"):
        assert dead_domain not in resp.text


@pytest.mark.asyncio
async def test_robots_points_at_same_origin_sitemap(client: AsyncClient):
    """GET /robots.txt points crawlers at this deployment's sitemap."""
    resp = await client.get("/robots.txt")
    assert resp.status_code == 200, resp.text
    assert "text/plain" in resp.headers["content-type"]
    assert "Sitemap: http://test/sitemap.xml" in resp.text
    assert "Disallow: /api/" in resp.text
    assert "onrender.com" not in resp.text
    assert "herokuapp.com" not in resp.text


@pytest.mark.asyncio
async def test_sitemap_and_robots_use_configured_public_url(
    client: AsyncClient, monkeypatch
):
    """AGENTOS_PUBLIC_URL wins over the request origin (trailing slash stripped)."""
    monkeypatch.setattr(settings, "AGENTOS_PUBLIC_URL", "https://agentos.example.com/")

    sitemap = await client.get("/sitemap.xml")
    assert sitemap.status_code == 200, sitemap.text
    assert "<loc>https://agentos.example.com/gallery</loc>" in sitemap.text
    assert "http://test" not in sitemap.text

    robots = await client.get("/robots.txt")
    assert robots.status_code == 200, robots.text
    assert "Sitemap: https://agentos.example.com/sitemap.xml" in robots.text


def test_agentrouter_has_no_default_proxy(monkeypatch):
    """The code default for AGENTROUTER_BASE_URL is empty, and the
    provider metadata carries no owner proxy URL either."""
    monkeypatch.delenv("AGENTROUTER_BASE_URL", raising=False)
    assert Settings().AGENTROUTER_BASE_URL == ""
    assert get_provider_metadata("agentrouter")["base_url"] == ""


def test_public_url_property_strips_trailing_slash(monkeypatch):
    """AGENTOS_PUBLIC_URL is normalized to an origin, no trailing slash."""
    monkeypatch.setattr(settings, "AGENTOS_PUBLIC_URL", "https://agentos.example.com/")
    assert settings.public_url == "https://agentos.example.com"
    monkeypatch.setattr(settings, "AGENTOS_PUBLIC_URL", "")
    assert settings.public_url == ""


def test_root_path_property_normalizes(monkeypatch):
    """ROOT_PATH normalizes to a leading slash with no trailing slash."""
    monkeypatch.setattr(settings, "ROOT_PATH", "agentos/")
    assert settings.root_path == "/agentos"
    monkeypatch.setattr(settings, "ROOT_PATH", "")
    assert settings.root_path == ""


def test_agentrouter_seed_skips_without_base_url(monkeypatch, db_session: FirestoreDB):
    """A set AGENTROUTER_API_KEY with no AGENTROUTER_BASE_URL seeds
    nothing: no broken provider row pointing nowhere.

    Sync test on purpose: the seeder uses asyncio.run() internally,
    which cannot run inside the async test loop.
    """
    monkeypatch.setattr(main_module, "make_db", lambda: db_session)
    monkeypatch.setattr(settings, "AGENTROUTER_API_KEY", "dsk-test-key")
    monkeypatch.setattr(settings, "AGENTROUTER_BASE_URL", "")

    main_module._seed_agentrouter_sync()

    cfg = asyncio.run(
        provider_service.get_provider_config(db_session, LLMProvider.AGENTROUTER)
    )
    assert cfg in (None, {})


def test_agentrouter_seed_uses_configured_base_url(monkeypatch, db_session: FirestoreDB):
    """With AGENTROUTER_BASE_URL set, the seed writes that URL, not a
    hardcoded proxy."""
    monkeypatch.setattr(main_module, "make_db", lambda: db_session)
    monkeypatch.setattr(settings, "AGENTROUTER_API_KEY", "dsk-test-key")
    monkeypatch.setattr(settings, "AGENTROUTER_BASE_URL", "https://proxy.example.com/v1")
    # The seed validates the URL through the SSRF guard, which resolves
    # DNS: the fake proxy host never resolves, so stub the guard the
    # same way the HTTP-tool tests stub it for fake hosts.
    monkeypatch.setattr(
        "app.services.ssrf_guard.check_url_allowed", lambda url: url
    )

    main_module._seed_agentrouter_sync()

    cfg = asyncio.run(
        provider_service.get_provider_config(db_session, LLMProvider.AGENTROUTER)
    )
    assert cfg is not None
    assert cfg["base_url"] == "https://proxy.example.com/v1"
