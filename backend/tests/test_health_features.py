"""T24 (G26, G27): dead firebase_db module is gone, and GET /health/features
reports provider key presence (decrypt-check only), demo resolution, and
scheduler state while /ready stays storage-only.
"""

import importlib.util

import pytest

from app.core.collections import PROVIDER_CONFIGS, WORKSPACES
from app.core.db import AttrDict, FirestoreDB, new_id, now_iso
from app.services import health_features, provider_service


def _store_provider(db_session, provider, encrypted_api_key, **extra):
    db_session.set(
        PROVIDER_CONFIGS,
        provider,
        AttrDict(
            {
                "id": new_id(),
                "provider": provider,
                "encrypted_api_key": encrypted_api_key,
                "base_url": None,
                "default_model": "stub-model",
                "is_active": True,
                "created_at": now_iso(),
                **extra,
            }
        ),
    )


def _store_demo_workspace(db_session):
    db_session.set(
        WORKSPACES,
        "demo-ws-1",
        AttrDict(
            {
                "id": "demo-ws-1",
                "name": "Demo",
                "slug": "demo-workspace",
                "owner_id": "demo-owner",
                "is_demo": True,
                "created_at": now_iso(),
            }
        ),
    )


class _FakeTask:
    def __init__(self, done):
        self._done = done

    def done(self):
        return self._done


# ─── G26: the dead module is gone ────────────────────────────────────────


def test_firebase_db_module_is_gone():
    assert importlib.util.find_spec("app.services.firebase_db") is None


def test_seed_script_that_imported_it_is_gone():
    # The seed script's only job was calls on firestore_db_service, so it
    # went with the module instead of staying behind as a broken import.
    # seed_architecture went too: it seeded a named workspace for one
    # specific account, which is how that account ended up without a
    # Personal workspace. The whole app.scripts package is gone now, so
    # find_spec raises instead of returning None.
    for mod in ("app.scripts.seed_production_firebase", "app.scripts.seed_architecture"):
        try:
            assert importlib.util.find_spec(mod) is None
        except ModuleNotFoundError:
            pass


# ─── G27: /health/features ───────────────────────────────────────────────


async def test_features_empty_deployment(client):
    resp = await client.get("/health/features")
    assert resp.status_code == 200
    body = resp.json()
    assert body["providers"]["status"] == "none"
    assert body["providers"]["configured"] == []
    assert body["demo"] == {
        "status": "missing",
        "workspace_id": None,
        "detail": "no demo workspace seeded",
    }
    # Tests never run the lifespan, so no scheduler task was recorded.
    assert body["scheduler"]["status"] == "unknown"
    assert body["scheduler"]["enabled"] is True
    assert body["status"] == "degraded"


async def test_features_reports_broken_provider_key(client, db_session):
    # A stored key that no longer decrypts (wrong encryption key, corrupt
    # row) must show up as broken, not crash the endpoint or leak the key.
    _store_provider(db_session, "openai", "fernet:AAAAinvalidciphertext")
    resp = await client.get("/health/features")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["providers"]["status"] == "degraded"
    entry = body["providers"]["configured"][0]
    assert entry["provider"] == "openai"
    assert entry["status"] == "broken"
    assert "fernet:AAAAinvalidciphertext" not in resp.text


async def test_features_reports_good_provider_key(client, db_session):
    _store_provider(
        db_session, "openai", provider_service._encrypt_key("sk-test-key")
    )
    resp = await client.get("/health/features")
    assert resp.status_code == 200
    body = resp.json()
    # Decrypting is not proof the provider answers: unverified.
    assert body["providers"]["status"] == "unverified"
    entry = body["providers"]["configured"][0]
    assert entry["provider"] == "openai"
    assert entry["status"] == "unverified"
    # The key itself never appears anywhere in the response.
    assert "sk-test-key" not in resp.text


async def test_features_reports_demo_resolution(client, db_session):
    _store_demo_workspace(db_session)
    resp = await client.get("/health/features")
    assert resp.status_code == 200
    body = resp.json()
    assert body["demo"]["status"] == "ok"
    assert body["demo"]["workspace_id"] == "demo-ws-1"


async def test_features_all_healthy_when_key_demo_and_scheduler_ok(
    client, db_session
):
    # Endpoint-level scheduler state comes from app.state; record a live
    # task the way the lifespan does, then put it back.
    from app.main import app

    _store_provider(
        db_session, "openai", provider_service._encrypt_key("sk-test-key"),
        last_tested_at=now_iso(), last_error=None,
    )
    _store_demo_workspace(db_session)
    old_task = getattr(app.state, "scheduler_task", None)
    old_error = getattr(app.state, "scheduler_error", None)
    app.state.scheduler_task = _FakeTask(done=False)
    app.state.scheduler_error = None
    try:
        resp = await client.get("/health/features")
    finally:
        app.state.scheduler_task = old_task
        app.state.scheduler_error = old_error
    assert resp.status_code == 200
    body = resp.json()
    assert body["scheduler"]["status"] == "running"
    assert body["status"] == "ok"


async def test_ready_still_answers_on_storage_alone(client, db_session):
    # G27 keeps /ready storage-only: a broken provider key must not flip
    # readiness, the load balancer still gets its answer from the store.
    _store_provider(db_session, "openai", "fernet:AAAAinvalidciphertext")
    resp = await client.get("/ready")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"


# ─── Scheduler state, unit level ─────────────────────────────────────────


async def test_scheduler_states(db_session):
    base = await health_features.collect_feature_health(
        db_session, scheduler_task=_FakeTask(done=False)
    )
    assert base["scheduler"]["status"] == "running"

    stopped = await health_features.collect_feature_health(
        db_session, scheduler_task=_FakeTask(done=True)
    )
    assert stopped["scheduler"]["status"] == "stopped"

    disabled = await health_features.collect_feature_health(
        db_session, scheduler_task=None, scheduler_enabled=False
    )
    assert disabled["scheduler"]["status"] == "disabled"

    not_started = await health_features.collect_feature_health(
        db_session,
        scheduler_task=None,
        scheduler_enabled=True,
        scheduler_error="boom",
    )
    assert not_started["scheduler"]["status"] == "stopped"
    assert "boom" in not_started["scheduler"]["detail"]


# ─── Store down: the endpoint stays 200 ───────────────────────────────────


async def test_features_reports_store_errors_not_500(client, monkeypatch):
    """Live catch (Dec 7): with the Firestore quota exceeded, GET
    /health/features 500d because the provider/demo reads raised out of
    collect_feature_health. The endpoint must stay 200 and report the
    failure per feature, like /health/db."""
    from app.services import demo_service

    async def _raise_providers(db):
        raise RuntimeError("429 Quota exceeded.")

    async def _raise_demo(db):
        raise RuntimeError("429 Quota exceeded.")

    monkeypatch.setattr(
        provider_service, "list_provider_configs", _raise_providers
    )
    monkeypatch.setattr(demo_service, "get_demo_workspace", _raise_demo)
    resp = await client.get("/health/features")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "degraded"
    assert body["providers"]["status"] == "error"
    assert body["demo"]["status"] == "error"


async def test_collect_reports_store_errors_not_raising(db_session, monkeypatch):
    from app.services import demo_service

    async def _raise_providers(db):
        raise RuntimeError("429 Quota exceeded.")

    async def _raise_demo(db):
        raise RuntimeError("429 Quota exceeded.")

    monkeypatch.setattr(
        provider_service, "list_provider_configs", _raise_providers
    )
    monkeypatch.setattr(demo_service, "get_demo_workspace", _raise_demo)
    report = await health_features.collect_feature_health(db_session)
    assert report["status"] == "degraded"
    assert report["providers"]["status"] == "error"
    assert report["demo"]["status"] == "error"
    assert report["scheduler"]["status"] == "unknown"


async def test_health_and_api_root_report_settings_version(client):
    """Every version surface reads settings.VERSION, so a release
    bump cannot leave /health or the API root reporting an old
    version (they sat at 0.1.0 through the v0.4.0 release)."""
    from app.core.config import settings

    health = await client.get("/health")
    assert health.status_code == 200, health.text
    assert health.json()["version"] == settings.VERSION

    ready = await client.get("/ready")
    assert ready.status_code == 200, ready.text
    assert ready.json()["version"] == settings.VERSION

    root = await client.get("/api/v1/")
    assert root.status_code == 200, root.text
    assert root.json()["version"] == settings.VERSION


def test_demo_seed_warmup_respects_demo_enabled(monkeypatch):
    """Boot warmup seeds the demo only when demo mode is on, so
    /health/features stops reporting demo "missing" after a restart
    on an ephemeral demo deploy (it seeded lazily on first guest hit).
    """
    from app import main as main_module
    from app.core import deployment
    from app.services import demo_service

    calls = []

    async def _fake_ensure(db):
        calls.append(db)
        return {"id": "demo-ws-1"}

    monkeypatch.setattr(demo_service, "ensure_demo_workspace", _fake_ensure)
    monkeypatch.setattr(main_module, "make_db", lambda: "db")

    monkeypatch.setattr(deployment, "is_demo_enabled", lambda db=None: False)
    main_module._seed_demo_workspace_sync()
    assert calls == []

    monkeypatch.setattr(deployment, "is_demo_enabled", lambda db=None: True)
    main_module._seed_demo_workspace_sync()
    assert calls == ["db"]
