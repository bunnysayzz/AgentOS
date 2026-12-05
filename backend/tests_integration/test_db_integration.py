"""Live-database integration tests for the pluggable storage backends.

Runs against REAL servers only: Postgres, MySQL and MongoDB. Nothing here
touches the fake Firestore from ``tests/conftest.py`` (this directory has
no such conftest), and nothing here runs without a live server: every test
skips unless the backend is selected by env vars.

Run one backend at a time (the CI job does this per matrix leg):

    TEST_STORAGE_BACKEND=postgres \\
      TEST_DATABASE_URL='postgresql+psycopg://agentos:agentos-test@localhost:5432/agentos' \\
      pytest tests_integration/ -q

    TEST_STORAGE_BACKEND=mysql \\
      TEST_DATABASE_URL='mysql+pymysql://agentos:agentos-test@localhost:3306/agentos' \\
      pytest tests_integration/ -q

    TEST_STORAGE_BACKEND=mongo \\
      TEST_MONGODB_URI='mongodb://localhost:27017/agentos' \\
      pytest tests_integration/ -q

Two layers are proven per backend:

1. Adapter CRUD: the same document-store interface the services use
   (workspaces, agents, provider configs, memory entries), including the
   sharp edges (explicit None values, bool vs int filters, unicode,
   nested docs, query_since / query_top / aggregates).
2. App boot: the real uvicorn server starts in local mode on the backend
   and answers /health, /ready and /health/db, then real HTTP CRUD
   (workspace -> agent -> memory entry) works end to end.
"""

import os
import socket
import subprocess
import sys
import time
import uuid

import httpx
import pytest

BACKEND = (os.environ.get("TEST_STORAGE_BACKEND") or "").strip().lower()
DATABASE_URL = (os.environ.get("TEST_DATABASE_URL") or "").strip()
MONGODB_URI = (os.environ.get("TEST_MONGODB_URI") or "").strip()
MONGODB_DATABASE = (os.environ.get("TEST_MONGODB_DATABASE") or "agentos").strip()

RUN_ID = uuid.uuid4().hex[:8]


def _live_db():
    """Build the backend selected by env, or skip when none is configured."""
    if BACKEND in ("postgres", "postgresql", "mysql", "sql"):
        if not DATABASE_URL:
            pytest.skip("TEST_DATABASE_URL is not set for the SQL backend")
        from app.core.db import SQLAlchemyDB

        return SQLAlchemyDB(url=DATABASE_URL)
    if BACKEND == "mongo":
        if not MONGODB_URI:
            pytest.skip("TEST_MONGODB_URI is not set for the mongo backend")
        from app.core.db import MongoDB

        return MongoDB(uri=MONGODB_URI, database=MONGODB_DATABASE)
    pytest.skip(
        "no live database selected: set TEST_STORAGE_BACKEND to "
        "postgres, mysql or mongo (plus TEST_DATABASE_URL / TEST_MONGODB_URI)"
    )


def _coll(name: str) -> str:
    """Per-run collection name, so re-runs never see old rows."""
    return f"it_{RUN_ID}_{name}"


@pytest.fixture(scope="module")
def db():
    handle = _live_db()
    yield handle
    try:
        handle.close()
    except Exception:
        pass


# ─── Adapter CRUD ────────────────────────────────────────────────────


def test_adapter_set_get_roundtrip(db):
    db.set(_coll("workspaces"), "ws1", {"id": "ws1", "name": "Acme", "n": 3, "gone": None})
    got = db.get(_coll("workspaces"), "ws1")
    assert got["id"] == "ws1"
    assert got["name"] == "Acme"
    assert got["n"] == 3
    # Explicit None is persisted, not dropped.
    assert "gone" in got and got["gone"] is None
    assert got["created_at"] and got["updated_at"]
    assert db.get(_coll("workspaces"), "missing") is None
    assert db.exists(_coll("workspaces"), "ws1") is True
    assert db.exists(_coll("workspaces"), "missing") is False


def test_adapter_add_query_count(db):
    db.add(_coll("agents"), {"name": "A", "owner": "x", "active": True})
    db.add(_coll("agents"), {"name": "B", "owner": "y", "active": False})
    db.add(_coll("agents"), {"name": "C", "owner": "x", "active": True})
    assert db.count(_coll("agents")) == 3
    assert {r["name"] for r in db.query(_coll("agents"), "owner", "x")} == {"A", "C"}
    assert db.query(_coll("agents"), "owner", "nobody") == []
    assert db.count(_coll("agents"), "owner", "x") == 2
    assert db.get_first(_coll("agents"), "owner", "y")["name"] == "B"
    assert db.get_first(_coll("agents"), "owner", "nobody") is None


def test_adapter_bool_is_not_int(db):
    # Firestore == treats True and 1 as different values; every backend
    # must agree, or filters silently return wrong rows.
    db.set(_coll("flags"), "t", {"id": "t", "flag": True})
    db.set(_coll("flags"), "one", {"id": "one", "flag": 1})
    assert [r["id"] for r in db.query(_coll("flags"), "flag", True)] == ["t"]
    assert [r["id"] for r in db.query(_coll("flags"), "flag", 1)] == ["one"]


def test_adapter_unicode_and_nested_docs(db):
    doc = {
        "id": "u1",
        "name": "Ünïcödé 🤖 café",
        "nested": {"a": [1, 2, {"b": "c"}], "empty": {}, "nothing": None},
        "tags": ["x", "y"],
    }
    db.set(_coll("agents"), "u1", doc)
    got = db.get(_coll("agents"), "u1")
    assert got["name"] == doc["name"]
    assert got["nested"] == doc["nested"]
    assert got["tags"] == ["x", "y"]


def test_adapter_overwrite_and_delete(db):
    db.set(_coll("tools"), "t1", {"id": "t1", "v": 1})
    db.set(_coll("tools"), "t1", {"id": "t1", "v": 2})
    assert db.get(_coll("tools"), "t1")["v"] == 2
    db.delete(_coll("tools"), "t1")
    assert db.get(_coll("tools"), "t1") is None
    assert db.count(_coll("tools")) == 0
    # Deleting a missing doc is a no-op, not an error.
    db.delete(_coll("tools"), "t1")


def test_adapter_query_since_and_top(db):
    db.set(_coll("memory_entries"), "m1", {"id": "m1", "created_at": "2026-01-01T00:00:00Z"})
    db.set(_coll("memory_entries"), "m2", {"id": "m2", "created_at": "2026-06-01T00:00:00Z"})
    db.set(_coll("memory_entries"), "m3", {"id": "m3", "created_at": "2026-12-01T00:00:00Z"})
    recent = db.query_since(_coll("memory_entries"), None, None, "2026-05-01T00:00:00Z")
    assert [r["id"] for r in recent] == ["m2", "m3"]
    limited = db.query_since(
        _coll("memory_entries"), None, None, "2026-01-01T00:00:00Z", limit=2
    )
    assert len(limited) == 2
    top = db.query_top(_coll("memory_entries"), None, None, 2)
    assert [r["id"] for r in top] == ["m3", "m2"]
    assert db.count_since(_coll("memory_entries"), None, None, "2026-05-01T00:00:00Z") == 2


def test_adapter_aggregates(db):
    db.set(_coll("telemetry_events"), "e1", {"id": "e1", "kind": "chat", "cost": 0.5})
    db.set(_coll("telemetry_events"), "e2", {"id": "e2", "kind": "chat", "cost": 1.5})
    db.set(_coll("telemetry_events"), "e3", {"id": "e3", "kind": "run", "cost": 4.0})
    assert db.sum_field(_coll("telemetry_events"), "kind", "chat", "cost") == 2.0
    assert db.sum_field(_coll("telemetry_events"), None, None, "cost") == 6.0
    assert db.avg_field(_coll("telemetry_events"), "kind", "chat", "cost") == 1.0
    assert db.avg_field(_coll("telemetry_events"), "kind", "none", "cost") == 0.0
    assert db.group_sum(_coll("telemetry_events"), None, None, "kind", "cost") == {
        "chat": 2.0,
        "run": 4.0,
    }
    assert db.sum_since(
        _coll("telemetry_events"), None, None, "cost", "2999-01-01T00:00:00Z"
    ) == 0


def test_adapter_provider_configs(db):
    # The same collection the provider service reads and writes, without
    # touching any real provider key: a throwaway provider id only.
    db.set(
        _coll("provider_configs"),
        "it-test-provider",
        {"id": "it-test-provider", "provider": "it-test-provider", "is_active": True},
    )
    got = db.get(_coll("provider_configs"), "it-test-provider")
    assert got["provider"] == "it-test-provider"
    assert got["is_active"] is True
    assert db.count(_coll("provider_configs"), "is_active", True) == 1
    db.delete(_coll("provider_configs"), "it-test-provider")
    assert db.count(_coll("provider_configs")) == 0


def test_adapter_invalid_collection_name(db):
    with pytest.raises(ValueError):
        db.set("workspaces; DROP TABLE workspaces", "w1", {"id": "w1"})


# ─── App boot + HTTP CRUD ────────────────────────────────────────────


def _client() -> httpx.Client:
    """httpx client that never uses the sandbox proxy env vars.

    This VM sets HTTP_PROXY for outbound traffic; the test server runs on
    127.0.0.1, so proxying it breaks the URL. CI runners have no such
    proxy, but trust_env=False is correct either way.
    """
    return httpx.Client(trust_env=False, timeout=15)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server():
    """Start the real app on the selected backend; yield the base URL."""
    if BACKEND not in ("postgres", "postgresql", "mysql", "sql", "mongo"):
        pytest.skip("no live database selected for the boot test")
    backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    port = _free_port()
    env = dict(os.environ)
    env.update(
        {
            "AGENTOS_MODE": "local",
            "STORAGE_BACKEND": BACKEND,
            "SECRET_KEY": "db-integration-test-secret-key",
            "ENCRYPTION_KEY": "db-integration-test-encryption-key",
            "PYTHONUNBUFFERED": "1",
        }
    )
    if DATABASE_URL:
        env["DATABASE_URL"] = DATABASE_URL
    if MONGODB_URI:
        env["MONGODB_URI"] = MONGODB_URI
        env["MONGODB_DATABASE"] = MONGODB_DATABASE
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=backend_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 90
        while time.time() < deadline:
            if proc.poll() is not None:
                out = proc.stdout.read() if proc.stdout else ""
                pytest.fail(f"uvicorn exited early ({proc.returncode}):\n{out[-4000:]}")
            try:
                resp = _client().get(f"{base}/health", timeout=2)
                if resp.status_code == 200:
                    break
            except httpx.RequestError:
                time.sleep(1)
        else:
            pytest.fail("uvicorn did not answer /health within 90s")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_app_ready_reports_backend(live_server):
    with _client() as c:
        resp = c.get(f"{live_server}/ready")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "ready"
        assert body["storage_backend"] in ("postgres", "mysql", "mongo", "sql")
        health = c.get(f"{live_server}/health/db")
        assert health.status_code == 200
        assert health.json()["status"] == "healthy"


def test_app_http_crud_workspace_agent_memory(live_server):
    slug = f"it-{RUN_ID}"
    with _client() as c:
        ws = c.post(
            f"{live_server}/api/v1/workspaces/",
            json={"name": "Integration Test", "slug": slug},
        )
        assert ws.status_code == 201, ws.text
        ws_id = ws.json()["id"]
        try:
            got = c.get(f"{live_server}/api/v1/workspaces/{ws_id}")
            assert got.status_code == 200
            assert got.json()["slug"] == slug

            agent = c.post(
                f"{live_server}/api/v1/workspaces/{ws_id}/agents",
                json={"name": "Integration Agent", "model_provider": "openai"},
            )
            assert agent.status_code == 201, agent.text
            agent_id = agent.json()["id"]

            listed = c.get(f"{live_server}/api/v1/workspaces/{ws_id}/agents")
            assert listed.status_code == 200
            assert any(a["id"] == agent_id for a in listed.json())

            mem = c.post(
                f"{live_server}/api/v1/workspaces/{ws_id}/memory",
                params={"agent_id": agent_id},
                json={
                    "role": "user",
                    "content": "remember this for the integration test",
                    "memory_type": "conversation",
                    "session_id": f"it-{RUN_ID}",
                },
            )
            assert mem.status_code == 201, mem.text
            mem_list = c.get(f"{live_server}/api/v1/workspaces/{ws_id}/memory")
            assert mem_list.status_code == 200
            assert any(
                e["content"] == "remember this for the integration test"
                for e in mem_list.json()
            )

            # Provider configs are readable over the API without touching keys.
            providers = c.get(f"{live_server}/api/v1/mcp/providers")
            assert providers.status_code == 200, providers.text
        finally:
            gone = c.delete(f"{live_server}/api/v1/workspaces/{ws_id}")
            assert gone.status_code == 204, gone.text
            # Delete is a soft delete (deleted_at), and in local mode a GET
            # for a missing workspace resolves to the default workspace
            # instead of 404ing, so prove the deletion by the list and by
            # the id: the deleted workspace must be gone from the list and
            # a GET must no longer return it.
            listed_after = c.get(f"{live_server}/api/v1/workspaces/")
            assert listed_after.status_code == 200
            assert all(w["id"] != ws_id for w in listed_after.json())
            assert c.get(f"{live_server}/api/v1/workspaces/{ws_id}").json()["id"] != ws_id
