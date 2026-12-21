"""Schema version gate: stamp, migrate, refuse newer, warn override.

The gate is the rollback guard: data written by newer code must stop
old code from serving (and misreading) it, while a fresh or pre-gate
install stamps itself and an older store migrates then stamps.
"""

import pytest

from app.core import schema_gate
from app.core.collections import SYSTEM_STATE
from app.core.schema_gate import (
    CURRENT_SCHEMA_VERSION,
    SCHEMA_DOC_ID,
    SchemaGateError,
    check_schema,
    migrate_and_stamp,
    parse_stored_version,
)


class FakeDB:
    """Minimal document store: get/set over a dict."""

    def __init__(self):
        self.docs = {}

    def get(self, coll, doc_id):
        doc = self.docs.get((coll, doc_id))
        return dict(doc) if doc else None

    def set(self, coll, doc_id, data):
        self.docs[(coll, doc_id)] = dict(data)


def _db_with(version):
    db = FakeDB()
    if version is not None:
        db.set(SYSTEM_STATE, SCHEMA_DOC_ID, {"schema_version": version})
    return db


def test_fresh_install_stamps_current():
    db = FakeDB()
    verdict = migrate_and_stamp(db, "0.4.16")
    assert verdict["status"] == "stamped"
    assert verdict["previous"] is None
    doc = db.get(SYSTEM_STATE, SCHEMA_DOC_ID)
    assert doc["schema_version"] == CURRENT_SCHEMA_VERSION
    assert doc["app_version"] == "0.4.16"
    assert doc["stamped_at"]


def test_current_version_is_ok_and_not_rewritten():
    db = _db_with(CURRENT_SCHEMA_VERSION)
    verdict = migrate_and_stamp(db, "0.4.16")
    assert verdict == {
        "status": "ok",
        "stored": CURRENT_SCHEMA_VERSION,
        "supported": CURRENT_SCHEMA_VERSION,
    }
    # No stamp churn on every boot.
    assert "stamped_at" not in db.get(SYSTEM_STATE, SCHEMA_DOC_ID)


def test_newer_schema_refuses_and_keeps_stamp():
    newer = CURRENT_SCHEMA_VERSION + 1
    db = _db_with(newer)
    with pytest.raises(SchemaGateError, match="newer release"):
        migrate_and_stamp(db, "0.4.16")
    assert db.get(SYSTEM_STATE, SCHEMA_DOC_ID)["schema_version"] == newer
    verdict = check_schema(db)
    assert verdict["status"] == "too_new"
    assert verdict["stored"] == newer


def test_allow_newer_env_warns_and_serves_without_lowering_stamp(monkeypatch):
    newer = CURRENT_SCHEMA_VERSION + 1
    db = _db_with(newer)
    monkeypatch.setenv(schema_gate.ALLOW_NEWER_ENV, "true")
    assert migrate_and_stamp(db, "0.4.16")["status"] == "ok"
    assert check_schema(db)["status"] == "ok"
    assert db.get(SYSTEM_STATE, SCHEMA_DOC_ID)["schema_version"] == newer


def test_older_schema_migrates_in_order_then_stamps(monkeypatch):
    db = _db_with(1)
    calls = []
    monkeypatch.setattr(schema_gate, "CURRENT_SCHEMA_VERSION", 3)
    monkeypatch.setattr(
        schema_gate,
        "MIGRATIONS",
        {
            2: lambda db: calls.append(2),
            3: lambda db: calls.append(3),
        },
    )
    assert check_schema(db)["status"] == "needs_migration"
    verdict = migrate_and_stamp(db, "9.9.9")
    assert calls == [2, 3]
    assert verdict["status"] == "stamped"
    assert verdict["previous"] == 1
    doc = db.get(SYSTEM_STATE, SCHEMA_DOC_ID)
    assert doc["schema_version"] == 3
    assert doc["previous_schema_version"] == 1


def test_missing_migration_step_refuses_instead_of_stamping(monkeypatch):
    db = _db_with(1)
    monkeypatch.setattr(schema_gate, "CURRENT_SCHEMA_VERSION", 3)
    monkeypatch.setattr(schema_gate, "MIGRATIONS", {3: lambda db: None})
    with pytest.raises(SchemaGateError, match="No migration step"):
        migrate_and_stamp(db, "9.9.9")
    assert db.get(SYSTEM_STATE, SCHEMA_DOC_ID)["schema_version"] == 1


def test_unstamped_check_serves_while_boot_stamp_pending():
    assert check_schema(FakeDB())["status"] == "unstamped"
    assert check_schema(_db_with(0))["status"] == "unstamped"
    assert check_schema(_db_with(CURRENT_SCHEMA_VERSION))["status"] == "ok"


@pytest.mark.parametrize("raw", ["abc", -1, True, 1.5, "1.5"])
def test_invalid_stored_version_refuses(raw):
    db = _db_with(raw)
    with pytest.raises(SchemaGateError, match="not a version number"):
        migrate_and_stamp(db, "0.4.16")
    assert check_schema(db)["status"] == "invalid"


def test_parse_stored_version_accepts_int_and_numeric_string():
    assert parse_stored_version(None) is None
    assert parse_stored_version({}) is None
    assert parse_stored_version({"schema_version": 2}) == 2
    assert parse_stored_version({"schema_version": "2"}) == 2


async def test_api_refuses_when_schema_is_newer(client, db_session):
    """End to end: too-new stamp 503s the API, /health stays up so the
    operator can see the instance, /ready reports not ready."""
    from app import main as main_module

    db_session.set(
        SYSTEM_STATE,
        SCHEMA_DOC_ID,
        {"schema_version": CURRENT_SCHEMA_VERSION + 1},
    )
    main_module.reset_schema_gate_cache()
    try:
        resp = await client.get("/api/v1/")
        assert resp.status_code == 503, resp.text
        assert resp.json()["schema_too_new"] is True

        health = await client.get("/health")
        assert health.status_code == 200, health.text
        assert health.json()["schema_version_supported"] == CURRENT_SCHEMA_VERSION

        ready = await client.get("/ready")
        assert ready.status_code == 503, ready.text
        assert ready.json()["schema"]["status"] == "too_new"
    finally:
        main_module.reset_schema_gate_cache()


async def test_api_serves_when_schema_is_current(client, db_session):
    from app import main as main_module

    db_session.set(
        SYSTEM_STATE, SCHEMA_DOC_ID, {"schema_version": CURRENT_SCHEMA_VERSION}
    )
    main_module.reset_schema_gate_cache()
    try:
        resp = await client.get("/api/v1/")
        assert resp.status_code == 200, resp.text
        ready = await client.get("/ready")
        assert ready.status_code == 200, ready.text
        assert ready.json()["schema"]["status"] == "ok"
    finally:
        main_module.reset_schema_gate_cache()
