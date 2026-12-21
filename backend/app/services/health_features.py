"""Feature health checks behind ``GET /health/features`` (T24, G27).

``/ready`` stays storage-only: load balancers use it, and a slow or
flaky provider check there would flap readiness. This module answers
the questions ``/ready`` deliberately does not:

- providers: does every stored provider key still decrypt with the
  current encryption key? No network call, decrypt-check only. A key
  that fails to decrypt is reported ``broken``; the key itself is never
  returned, logged, or included in the response.
- demo: does the public demo workspace resolve (``is_demo`` flag)?
- scheduler: is the in-process cron scheduler enabled, and is its task
  actually running?

The overall ``status`` is ``ok`` only when a provider key decrypts,
the demo resolves, and the scheduler is running (or deliberately
disabled). Anything else is ``degraded``. The endpoint always answers
200: the per-feature statuses carry the signal, like ``/health/db``.
"""

from typing import Any

from app.core.config import settings
from app.services import demo_service, provider_service

# Sentinel: the lifespan never recorded a scheduler task (e.g. the app
# was built without running lifespan, as in tests). Distinct from None,
# which means the lifespan ran and no task was started.
SCHEDULER_NOT_RECORDED: Any = object()


async def _provider_health(db) -> dict:
    """Per-provider decrypt-check over the stored provider configs.

    A store failure (Firestore quota, lost connection) is reported as an
    error entry, never raised: the endpoint must stay 200 when the store
    is down, like /health/db.
    """
    try:
        configs = await provider_service.list_provider_configs(db)
    except Exception as e:
        return {
            "status": "error",
            "configured": [],
            "detail": f"provider check failed: {e}",
        }
    entries: list[dict] = []
    for row in configs:
        provider = row.get("provider") or row.get("id") or "unknown"
        encrypted = row.get("encrypted_api_key")
        if not encrypted:
            entries.append(
                {
                    "provider": provider,
                    "status": "missing",
                    "detail": "provider configured but no key stored",
                }
            )
            continue
        try:
            key = provider_service._decrypt_key(encrypted)
        except Exception:
            entries.append(
                {
                    "provider": provider,
                    "status": "broken",
                    "detail": "stored key does not decrypt with the current encryption key",
                }
            )
            continue
        if not key:
            entries.append(
                {
                    "provider": provider,
                    "status": "broken",
                    "detail": "stored key decrypts to an empty value",
                }
            )
        elif row.get("last_error"):
            entries.append(
                {
                    "provider": provider,
                    "status": "degraded",
                    "detail": "key decrypts but the provider did not answer at the last test",
                    "last_tested_at": row.get("last_tested_at"),
                }
            )
        elif row.get("last_tested_at"):
            entries.append(
                {
                    "provider": provider,
                    "status": "ok",
                    "detail": "key decrypts and the provider answered at the last test",
                    "last_tested_at": row.get("last_tested_at"),
                }
            )
        else:
            # A decrypting key is not proof the provider answers. Say
            # unverified instead of ok: a dead or exhausted key used
            # to read healthy here while chat 503d.
            entries.append(
                {
                    "provider": provider,
                    "status": "unverified",
                    "detail": "key present and decrypts, provider not tested yet",
                }
            )
    if not entries:
        status = "none"
    elif any(e["status"] in ("broken", "degraded") for e in entries):
        status = "degraded"
    elif any(e["status"] == "ok" for e in entries):
        status = "ok"
    elif any(e["status"] == "unverified" for e in entries):
        status = "unverified"
    else:
        status = "degraded"
    from app.core import deployment

    default_slug = deployment.resolve_default_provider(db)
    configured_slugs = {e["provider"] for e in entries}
    default = {
        "provider": default_slug,
        "configured": bool(default_slug and default_slug in configured_slugs),
    }
    if default_slug and not default["configured"] and status == "ok":
        status = "degraded"
    return {"status": status, "configured": entries, "default": default}


async def _demo_health(db) -> dict:
    """Does the public demo workspace resolve?

    A store failure is reported as an error entry, never raised: the
    endpoint must stay 200 when the store is down, like /health/db.
    """
    try:
        demo = await demo_service.get_demo_workspace(db)
    except Exception as e:
        return {
            "status": "error",
            "workspace_id": None,
            "detail": f"demo check failed: {e}",
        }
    if demo is None:
        return {
            "status": "missing",
            "workspace_id": None,
            "detail": "no demo workspace seeded",
        }
    return {
        "status": "ok",
        "workspace_id": demo.get("id"),
        "detail": "demo workspace resolves",
    }


def _scheduler_health(
    task,
    *,
    enabled: bool,
    interval_seconds: int,
    error: str | None = None,
) -> dict:
    """Scheduler state from the task the lifespan recorded (or did not)."""
    base = {"enabled": enabled, "interval_seconds": interval_seconds}
    if not enabled:
        return {
            **base,
            "status": "disabled",
            "detail": "scheduler disabled by setting",
        }
    if task is SCHEDULER_NOT_RECORDED:
        return {
            **base,
            "status": "unknown",
            "detail": "scheduler task state not recorded (lifespan did not run)",
        }
    if task is None:
        return {
            **base,
            "status": "stopped",
            "detail": f"scheduler task was not started{': ' + error if error else ''}",
        }
    if task.done():
        return {
            **base,
            "status": "stopped",
            "detail": "scheduler task ended",
        }
    return {**base, "status": "running", "detail": "scheduler task running"}


async def collect_feature_health(
    db,
    *,
    scheduler_task=SCHEDULER_NOT_RECORDED,
    scheduler_enabled: bool | None = None,
    scheduler_interval_seconds: int | None = None,
    scheduler_error: str | None = None,
) -> dict:
    """Full feature-health report for ``GET /health/features``."""
    if scheduler_enabled is None:
        scheduler_enabled = settings.SCHEDULER_ENABLED
    if scheduler_interval_seconds is None:
        scheduler_interval_seconds = settings.SCHEDULER_INTERVAL_SECONDS
    providers = await _provider_health(db)
    demo = await _demo_health(db)
    scheduler = _scheduler_health(
        scheduler_task,
        enabled=scheduler_enabled,
        interval_seconds=scheduler_interval_seconds,
        error=scheduler_error,
    )
    overall_ok = (
        providers["status"] == "ok"
        and demo["status"] == "ok"
        and scheduler["status"] in ("running", "disabled")
    )
    return {
        "status": "ok" if overall_ok else "degraded",
        "providers": providers,
        "demo": demo,
        "scheduler": scheduler,
    }
