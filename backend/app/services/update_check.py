"""Update check against the latest GitHub release.

Pattern borrowed from self-hosted server apps (n8n, Dify, Open WebUI,
Home Assistant, GitLab): the instance only *notifies* an admin that a
newer release exists. It never updates itself, never sends telemetry
or user data, and the check can be turned off for air-gapped installs.

The one outbound request is an unauthenticated GET of the public
latest-release record for bunnysayzz/AgentOS. No version, install id,
or user detail goes out with it (the User-Agent is a bare product
name). Results are cached in memory so opening Settings or the
dashboard does not hammer GitHub: 6 hours for a good answer, 15
minutes for a failed one so an offline box recovers on its own.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import httpx

from app.core.config import settings

RELEASES_URL = "https://api.github.com/repos/bunnysayzz/AgentOS/releases/latest"
RELEASES_PAGE = "https://github.com/bunnysayzz/AgentOS/releases"
CACHE_TTL_SECONDS = 6 * 60 * 60
FAILURE_TTL_SECONDS = 15 * 60
FETCH_TIMEOUT_SECONDS = 5.0
EXCERPT_LIMIT = 500

# {"at": epoch_seconds, "ttl": seconds, "result": dict}
_cache: dict = {}


def parse_version(value: str | None) -> tuple[int, ...] | None:
    """Parse "v0.4.13" / "0.4.13" / "1.0" into a comparable tuple.

    Pre-release and build suffixes ("-rc.1", "+build") are dropped:
    releases here are plain semver, and a suffix should never make an
    older core version look newer. Returns None for junk.
    """
    if not value:
        return None
    text = str(value).strip().lstrip("vV")
    text = text.split("-", 1)[0].split("+", 1)[0]
    parts = text.split(".")
    if not parts or any(not p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def is_newer(latest: str | None, current: str | None) -> bool:
    """True when latest is a strictly newer version than current."""
    latest_t = parse_version(latest)
    current_t = parse_version(current)
    if latest_t is None or current_t is None:
        return False
    width = max(len(latest_t), len(current_t))
    return latest_t + (0,) * (width - len(latest_t)) > current_t + (0,) * (
        width - len(current_t)
    )


def is_security_release(name: str | None, body: str | None) -> bool:
    """True when the release name or notes flag a security fix."""
    haystack = f"{name or ''}\n{body or ''}".lower()
    return "security" in haystack or "cve-" in haystack or "cve " in haystack


def clean_excerpt(body: str | None, limit: int = EXCERPT_LIMIT) -> str:
    """Release notes as safe plain text, truncated.

    Markdown and HTML are stripped, not rendered: the excerpt is shown
    as text in the UI, so nothing in a release body can inject markup.
    """
    text = body or ""
    text = re.sub(r"<!--.*?-->", " ", text, flags=re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"[#>*`_~|]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _now_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).isoformat()


def _base_result(current: str, epoch: float) -> dict:
    return {
        "current_version": current,
        "latest_version": None,
        "update_available": False,
        "security": False,
        "release_url": RELEASES_PAGE,
        "published_at": None,
        "changelog_excerpt": "",
        "checked_at": _now_iso(epoch),
        "cached": False,
        "check_failed": False,
        "enabled": True,
        "status": "up_to_date",
    }


async def _fetch_latest() -> dict:
    """One unauthenticated GET of the public latest-release record."""
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_SECONDS) as client:
        response = await client.get(
            RELEASES_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "AgentOS",
            },
        )
        response.raise_for_status()
        return response.json()


async def check_for_update(
    *,
    refresh: bool = False,
    fetch=None,
    now: float | None = None,
    current_version: str | None = None,
    enabled: bool | None = None,
) -> dict:
    """Latest-release status for this instance. Never raises.

    Disabled (AGENTOS_UPDATE_CHECK_ENABLED=false or
    AGENTOS_OFFLINE_MODE=true) means no network call at all. A failed
    fetch (offline, DNS, GitHub down, rate limited) returns the
    current version with check_failed=True instead of an error, so
    the UI can say "could not check" and move on.
    """
    epoch = time.time() if now is None else now
    current = current_version or settings.VERSION
    if enabled is None:
        enabled = bool(settings.AGENTOS_UPDATE_CHECK_ENABLED) and not bool(
            settings.AGENTOS_OFFLINE_MODE
        )

    if not enabled:
        result = _base_result(current, epoch)
        result.update({"enabled": False, "status": "disabled"})
        return result

    if not refresh and _cache.get("result") is not None:
        if epoch - _cache["at"] < _cache["ttl"]:
            cached = dict(_cache["result"])
            cached["cached"] = True
            # The running version can change under a cached answer
            # only across a restart, which clears the cache, but keep
            # the comparison honest anyway.
            cached["current_version"] = current
            cached["update_available"] = is_newer(
                cached.get("latest_version"), current
            )
            if cached["status"] in ("up_to_date", "update_available"):
                cached["status"] = (
                    "update_available" if cached["update_available"] else "up_to_date"
                )
            return cached

    result = _base_result(current, epoch)
    try:
        release = await (fetch or _fetch_latest)()
        tag = str(release.get("tag_name") or "").strip()
        latest = tag.lstrip("vV") or None
        if latest is None or parse_version(latest) is None:
            raise ValueError("release record has no usable version tag")
        result.update(
            {
                "latest_version": latest,
                "update_available": is_newer(latest, current),
                "security": is_security_release(
                    release.get("name"), release.get("body")
                ),
                "release_url": release.get("html_url") or RELEASES_PAGE,
                "published_at": release.get("published_at"),
                "changelog_excerpt": clean_excerpt(release.get("body")),
            }
        )
        result["status"] = (
            "update_available" if result["update_available"] else "up_to_date"
        )
        ttl = CACHE_TTL_SECONDS
    except Exception:
        result.update({"check_failed": True, "status": "check_failed"})
        ttl = FAILURE_TTL_SECONDS

    _cache.clear()
    _cache.update({"at": epoch, "ttl": ttl, "result": dict(result)})
    return result


def reset_cache() -> None:
    """Drop the in-memory cache (tests, and nothing else)."""
    _cache.clear()
