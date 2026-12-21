"""Update check: semver compare, cache, opt-out, offline, security
flag, and the superuser gate on GET /admin/update-check.

No network: every fetch is a stub. The feature only notifies an
admin, it never updates anything and sends no user data.
"""

import pytest

from app.core.config import settings
from app.services import auth_service, update_check


@pytest.fixture(autouse=True)
def _clean_cache():
    update_check.reset_cache()
    yield
    update_check.reset_cache()


def _release(tag="v0.5.0", name="v0.5.0", body="Bug fixes and polish."):
    return {
        "tag_name": tag,
        "name": name,
        "body": body,
        "html_url": f"https://github.com/bunnysayzz/AgentOS/releases/tag/{tag}",
        "published_at": "2026-12-20T00:00:00Z",
    }


def _fetch_of(release, calls=None):
    async def fetch():
        if calls is not None:
            calls.append(1)
        return release

    return fetch


# ─── Semver ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "latest,current,expected",
    [
        ("0.4.13", "0.4.12", True),
        ("v0.4.13", "0.4.12", True),
        ("0.5.0", "0.4.99", True),
        ("1.0.0", "0.99.99", True),
        ("0.4.12", "0.4.12", False),
        ("0.4.11", "0.4.12", False),
        ("0.4", "0.4.0", False),
        ("0.4.1", "0.4", True),
        ("junk", "0.4.12", False),
        ("", "0.4.12", False),
        (None, "0.4.12", False),
        ("0.5.0-rc.1", "0.4.12", True),
    ],
)
def test_is_newer(latest, current, expected):
    assert update_check.is_newer(latest, current) is expected


def test_parse_version_rejects_junk():
    assert update_check.parse_version("v1.2.3") == (1, 2, 3)
    assert update_check.parse_version("latest") is None
    assert update_check.parse_version("") is None
    assert update_check.parse_version(None) is None


# ─── Security flag + excerpt ─────────────────────────────────────────


def test_security_flag_from_name_or_body():
    assert update_check.is_security_release("Security fix", "")
    assert update_check.is_security_release("v0.5.0", "Fixes CVE-2026-1234.")
    assert update_check.is_security_release("v0.5.0", "SECURITY: patch auth")
    assert not update_check.is_security_release("v0.5.0", "Bug fixes.")


def test_excerpt_is_plain_text_and_truncated():
    body = "# Title\n\n**Bold** [link](https://example.com) <script>alert(1)</script> " + "x" * 900
    excerpt = update_check.clean_excerpt(body)
    assert "<" not in excerpt and ">" not in excerpt
    assert "https://" not in excerpt
    assert "**" not in excerpt
    assert len(excerpt) <= 500
    assert excerpt.endswith("…")


# ─── Check behaviour ─────────────────────────────────────────────────


async def test_update_available():
    result = await update_check.check_for_update(
        fetch=_fetch_of(_release()), current_version="0.4.12", enabled=True, now=1000.0
    )
    assert result["status"] == "update_available"
    assert result["update_available"] is True
    assert result["current_version"] == "0.4.12"
    assert result["latest_version"] == "0.5.0"
    assert result["security"] is False
    assert result["check_failed"] is False
    assert result["cached"] is False
    assert result["release_url"].endswith("/v0.5.0")
    assert result["published_at"] == "2026-12-20T00:00:00Z"
    assert result["checked_at"]


async def test_up_to_date_and_security_release():
    result = await update_check.check_for_update(
        fetch=_fetch_of(_release(tag="v0.4.12", body="Security fix for auth.")),
        current_version="0.4.12",
        enabled=True,
        now=1000.0,
    )
    assert result["status"] == "up_to_date"
    assert result["update_available"] is False
    assert result["security"] is True


async def test_cache_avoids_second_fetch_until_ttl():
    calls = []
    fetch = _fetch_of(_release(), calls)
    first = await update_check.check_for_update(
        fetch=fetch, current_version="0.4.12", enabled=True, now=1000.0
    )
    second = await update_check.check_for_update(
        fetch=fetch, current_version="0.4.12", enabled=True, now=1000.0 + 3600
    )
    assert len(calls) == 1
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["latest_version"] == "0.5.0"

    # Past the 6h TTL it fetches again, and refresh always fetches.
    await update_check.check_for_update(
        fetch=fetch,
        current_version="0.4.12",
        enabled=True,
        now=1000.0 + update_check.CACHE_TTL_SECONDS + 1,
    )
    assert len(calls) == 2
    await update_check.check_for_update(
        fetch=fetch, current_version="0.4.12", enabled=True, now=2000.0, refresh=True
    )
    assert len(calls) == 3


async def test_opt_out_never_fetches(monkeypatch):
    calls = []
    fetch = _fetch_of(_release(), calls)

    result = await update_check.check_for_update(
        fetch=fetch, current_version="0.4.12", enabled=False, now=1000.0
    )
    assert result["status"] == "disabled"
    assert result["enabled"] is False
    assert result["latest_version"] is None
    assert calls == []

    # Both env switches disable it, with no fetch either way.
    monkeypatch.setattr(settings, "AGENTOS_UPDATE_CHECK_ENABLED", False)
    monkeypatch.setattr(settings, "AGENTOS_OFFLINE_MODE", False)
    result = await update_check.check_for_update(fetch=fetch, now=1000.0)
    assert result["status"] == "disabled"
    assert calls == []

    monkeypatch.setattr(settings, "AGENTOS_UPDATE_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "AGENTOS_OFFLINE_MODE", True)
    result = await update_check.check_for_update(fetch=fetch, now=1000.0)
    assert result["status"] == "disabled"
    assert calls == []


async def test_offline_failure_is_graceful():
    async def boom():
        raise ConnectionError("no network")

    result = await update_check.check_for_update(
        fetch=boom, current_version="0.4.12", enabled=True, now=1000.0
    )
    assert result["status"] == "check_failed"
    assert result["check_failed"] is True
    assert result["current_version"] == "0.4.12"
    assert result["latest_version"] is None
    assert result["update_available"] is False


async def test_bad_release_record_is_check_failed_not_crash():
    result = await update_check.check_for_update(
        fetch=_fetch_of({"tag_name": "not-a-version"}),
        current_version="0.4.12",
        enabled=True,
        now=1000.0,
    )
    assert result["check_failed"] is True


# ─── Endpoint auth gate ──────────────────────────────────────────────


async def _make_superuser(db_session, test_user):
    user = db_session.get_first(auth_service.USERS, "email", test_user["email"])
    assert user is not None
    user["is_superuser"] = True
    db_session.set(auth_service.USERS, user["id"], user)


async def test_endpoint_requires_superuser(client, auth_headers):
    resp = await client.get("/api/v1/admin/update-check")
    assert resp.status_code in (401, 403)
    resp = await client.get("/api/v1/admin/update-check", headers=auth_headers)
    assert resp.status_code == 403


async def test_endpoint_superuser_gets_status(
    client, auth_headers, db_session, test_user, monkeypatch
):
    await _make_superuser(db_session, test_user)

    async def fake_fetch():
        return _release()

    monkeypatch.setattr(update_check, "_fetch_latest", fake_fetch)
    monkeypatch.setattr(settings, "AGENTOS_UPDATE_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "AGENTOS_OFFLINE_MODE", False)

    resp = await client.get("/api/v1/admin/update-check", headers=auth_headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["current_version"] == settings.VERSION
    assert data["latest_version"] == "0.5.0"
    assert data["update_available"] is True


async def test_endpoint_offline_still_200(
    client, auth_headers, db_session, test_user, monkeypatch
):
    await _make_superuser(db_session, test_user)

    async def boom():
        raise ConnectionError("offline")

    monkeypatch.setattr(update_check, "_fetch_latest", boom)
    monkeypatch.setattr(settings, "AGENTOS_UPDATE_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "AGENTOS_OFFLINE_MODE", False)

    resp = await client.get("/api/v1/admin/update-check", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json()["check_failed"] is True
    assert resp.json()["current_version"] == settings.VERSION
