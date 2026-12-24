"""Server-side read cache for the hot read paths (dashboard, workspace stats).

The Firestore daily quota on the free Spark plan is the binding
constraint on this deployment, so the goal is fewer reads, not faster
reads. Dashboard loads used to hit Firestore once per card (and the
SPA used to fire a dozen list endpoints to build the same page). This
module wraps the data-fetch functions behind a small in-process cache:

- TTL cache: dashboard stats and workspace resource counts are cached
  for :data:`READ_CACHE_TTL_SECONDS`. A repeat load inside the window
  costs zero Firestore reads. Values are deep-copied on store and on
  return, so callers that mutate the payload (the workspace-stats
  endpoint adds ``member_count``) can never poison the cache.
- Single-flight dedup: concurrent identical requests share one
  underlying fetch instead of each firing their own.
- Graceful degradation: when a fetch fails, a stale entry is served
  with ``stale: True`` instead of a blank page or a fake empty list.
  A quota error (``ResourceExhausted`` / 429) with no cached entry is
  re-raised untouched, so the 429 handling for quota exhaustion
  applies to it. Timeouts after retries with no cached entry become a
  503, never a generic 500.
- Hardening: every fetch runs under a timeout with retry + backoff,
  and the existing per-tool circuit breaker (see
  ``app.services.circuit_breaker``) is reused for the read paths: after
  repeated transient failures the breaker opens and fresh fetches are
  skipped while a stale entry exists. An open breaker never blocks a
  probe when there is nothing stale to serve, so a quota error can
  still surface for the 429 handling instead of being masked by a 503.

Honest limit, same as the circuit breaker: state lives in this
process only. On a multi-worker deploy each worker caches on its own.
The live app runs one Heroku Eco dyno (one process) today, so that is
the real behavior. The TTL is deliberately short (60s). A payload
served from cache inside the TTL reports ``stale: False`` with
``from_cache: True`` and its ``cached_at``; ``stale: True`` is
reserved for an expired entry served because the fresh fetch
failed, so a seconds-old cached payload never claims to be stale
and an old one never claims to be fresh. A finished run invalidates
the cache (see ``run_store.finish_run``), so the dashboard syncs
with the run instead of showing pre-run counts for the rest of
the TTL.
"""

import asyncio
import copy
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable

from fastapi import HTTPException

from app.services import circuit_breaker

logger = logging.getLogger(__name__)

#: How long a cached dashboard / counts payload is fresh.
READ_CACHE_TTL_SECONDS = 60.0
#: Wall-clock cap on one fetch attempt (the underlying Firestore reads
#: run in worker threads; the timeout only stops waiting for them).
READ_TIMEOUT_SECONDS = 20.0
#: Total attempts per fetch: the first try plus this many retries.
READ_MAX_ATTEMPTS = 3
#: Base delay between retries; doubled each attempt, capped at 2s.
READ_RETRY_BASE_DELAY_SECONDS = 0.25
READ_RETRY_MAX_DELAY_SECONDS = 2.0
#: Circuit-breaker id for the dashboard/counts read paths. The breaker
#: module is keyed by an arbitrary string, so the read paths get their
#: own breaker instead of sharing a tool's.
READ_BREAKER_ID = "dashboard-reads"

# key -> {"value": dict, "cached_at": float (monotonic), "cached_at_iso": str}
_cache: dict[str, dict] = {}
_cache_lock = threading.Lock()
# key -> asyncio.Task for the fetch currently in flight (single-flight).
_inflight: dict[str, asyncio.Task] = {}


def is_quota_error(exc: BaseException) -> bool:
    """True when an exception is a Firestore quota-exhaustion failure.

    Matches the google ``ResourceExhausted`` type by class name (the
    google-cloud-firestore package is optional at import time here),
    a 429 status/code, or quota wording in the message. Deliberately
    narrow: a plain 500 or timeout is a transient failure, not quota.
    """
    if exc.__class__.__name__ in ("ResourceExhausted", "QuotaExceeded"):
        return True
    code = getattr(exc, "code", None)
    if code is not None:
        try:
            if int(code) == 429:
                return True
        except (TypeError, ValueError):
            pass
    message = str(exc).lower()
    return "resource exhausted" in message or "quota exceeded" in message


def dashboard_cache_key(
    user_id: str | None, workspace_id: str | None, days: int
) -> str:
    """Cache key for one dashboard-stats payload.

    Scoped to the caller: two users (or the guest demo view) never
    share an entry, and neither does a different workspace selection
    or day window.
    """
    return f"dashboard:{user_id or 'anon'}:{workspace_id or ''}:{int(days)}"


def resource_counts_cache_key(workspace_id: str) -> str:
    """Cache key for one workspace's resource counts."""
    return f"workspace-counts:{workspace_id}"


def clear_read_cache() -> None:
    """Drop every cached entry (tests, and operator resets).

    In-flight fetches are left to finish; their results simply
    repopulate the cache afterwards. Mirrors
    ``provider_service.invalidate_provider_cache``.
    """
    with _cache_lock:
        _cache.clear()


def _fresh_entry(key: str) -> dict | None:
    """A cached entry that is still inside its TTL, else None."""
    with _cache_lock:
        entry = _cache.get(key)
    if entry is None:
        return None
    if time.monotonic() - entry["cached_at"] >= READ_CACHE_TTL_SECONDS:
        return None
    return entry


def _stale_entry(key: str) -> dict | None:
    """Any cached entry, fresh or expired, for stale fallback."""
    with _cache_lock:
        return _cache.get(key)


def _stamped_copy(entry: dict, *, stale: bool, from_cache: bool = True) -> dict:
    """A caller-owned copy of a cached value, marked fresh or stale."""
    value = copy.deepcopy(entry["value"])
    value["stale"] = stale
    value["from_cache"] = from_cache
    value["cached_at"] = entry["cached_at_iso"]
    return value


def _store(key: str, value: dict) -> dict:
    """Store a fresh entry and return its stamped copy."""
    entry = {
        "value": copy.deepcopy(value),
        "cached_at": time.monotonic(),
        "cached_at_iso": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    with _cache_lock:
        _cache[key] = entry
    return _stamped_copy(entry, stale=False, from_cache=False)


async def _fetch_with_resilience(
    key: str,
    fetch: Callable[[], Awaitable[dict]],
) -> dict:
    """Run one fetch with timeout, retry, breaker, and stale fallback.

    Quota errors fail fast with no retry: retrying a quota hit burns
    nothing but time, and the stale-or-reraise decision has to happen
    at once. Other failures retry with backoff. After the attempts are
    spent, a stale entry is served; with nothing stale, a timeout
    becomes a 503 and anything else is re-raised untouched (so the
    quota 429 handling sees the original quota error).
    """
    # An open breaker means the store just failed repeatedly: skip the
    # fresh fetch while a stale entry exists. With nothing stale there
    # is nothing to serve, so the fetch goes ahead as a probe instead
    # of failing fast: a probe that hits quota must still surface as a
    # quota error for the 429 handling, not as a breaker 503.
    blocked = circuit_breaker.check_breaker(READ_BREAKER_ID)
    if blocked is not None:
        stale = _stale_entry(key)
        if stale is not None:
            logger.info("read cache: breaker open, serving stale %s", key)
            return _stamped_copy(stale, stale=True)

    last_exc: BaseException | None = None
    for attempt in range(READ_MAX_ATTEMPTS):
        try:
            value = await asyncio.wait_for(fetch(), timeout=READ_TIMEOUT_SECONDS)
        except (asyncio.TimeoutError, TimeoutError) as exc:
            last_exc = exc
            circuit_breaker.record_failure(READ_BREAKER_ID)
        except Exception as exc:  # noqa: BLE001 - retried below, re-raised after
            if is_quota_error(exc):
                # Never retry quota, never record it as a breaker
                # failure: the breaker tracks store health, and a
                # quota hit is not a sick store. Serve stale if there
                # is any, else let the caller (the 429 handling) see
                # the original error.
                stale = _stale_entry(key)
                if stale is not None:
                    logger.info("read cache: quota hit, serving stale %s", key)
                    return _stamped_copy(stale, stale=True)
                raise
            last_exc = exc
            circuit_breaker.record_failure(READ_BREAKER_ID)
        else:
            circuit_breaker.record_success(READ_BREAKER_ID)
            return _store(key, value)
        if attempt < READ_MAX_ATTEMPTS - 1:
            delay = min(
                READ_RETRY_BASE_DELAY_SECONDS * (2**attempt),
                READ_RETRY_MAX_DELAY_SECONDS,
            )
            await asyncio.sleep(delay)

    # Attempts spent. Stale beats an error page: the cards show the
    # last good numbers with a stale flag instead of blanking.
    stale = _stale_entry(key)
    if stale is not None:
        logger.info("read cache: fetch failed, serving stale %s", key)
        return _stamped_copy(stale, stale=True)
    if isinstance(last_exc, (asyncio.TimeoutError, TimeoutError)):
        raise HTTPException(
            status_code=503,
            detail="Dashboard data is temporarily unavailable, try again shortly",
        ) from last_exc
    assert last_exc is not None
    raise last_exc


async def cached_read(
    key: str,
    fetch: Callable[[], Awaitable[dict]],
) -> dict:
    """Return the cached payload for ``key``, fetching on a miss.

    A fresh entry costs zero store reads. Concurrent identical
    requests share one in-flight fetch (single-flight dedup) instead
    of each firing their own. The fetch itself runs through
    :func:`_fetch_with_resilience` (timeout, retry, breaker, stale).
    """
    fresh = _fresh_entry(key)
    if fresh is not None:
        # Inside the TTL: fresh by the cache contract, and honest
        # about being a copy via from_cache + cached_at. stale=True
        # only when an expired entry is served after a failed fetch.
        return _stamped_copy(fresh, stale=False)

    loop = asyncio.get_running_loop()
    task = _inflight.get(key)
    if task is not None and not task.done() and task.get_loop() is loop:
        return await task

    task = asyncio.ensure_future(_fetch_with_resilience(key, fetch))
    _inflight[key] = task
    try:
        return await task
    finally:
        if _inflight.get(key) is task:
            _inflight.pop(key, None)


# Backwards-friendly alias: the cache is one store, whatever the key.
invalidate_read_cache = clear_read_cache
