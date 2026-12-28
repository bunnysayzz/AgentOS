"""Dec 28 deep-UI clusters (#488-#494), backend halves."""

import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.services import artifact_service, mcp_service, provider_service
from app.services import execution_engine


@pytest.mark.asyncio
async def test_mcp_browser_get_serves_spa_not_landing(tmp_path, monkeypatch):
    """#491: /mcp in a browser is the Studio page; protocol clients
    still get the MCP endpoint behaviour."""
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><body>studio</body></html>")
    monkeypatch.setattr("app.main._frontend_dist_dir", lambda: dist)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        page = await client.get("/mcp", headers={"Accept": "text/html"})
        assert page.status_code == 200
        assert "studio" in page.text
        protocol = await client.get("/mcp", headers={"Accept": "application/json"})
        assert protocol.status_code == 405
        post = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert post.status_code in (401, 403)


def test_call_total_tokens_falls_back_to_parts():
    """#492: stored total 0 with real parts is not 0 tokens."""
    assert mcp_service.call_total_tokens(
        {"total_tokens": 0, "prompt_tokens": 60, "completion_tokens": 34}
    ) == 94
    assert mcp_service.call_total_tokens(
        {"total_tokens": 94, "prompt_tokens": 60, "completion_tokens": 34}
    ) == 94
    assert mcp_service.call_total_tokens({}) == 0


def test_transform_accepts_object_fields(monkeypatch):
    """#488: {"qa": "ok"} sets qa, same as the key/value list."""
    async def fake_create_node(db, execution_id, node_type, **kw):
        return {"id": "gn1"}

    async def fake_update(db, gnode, status, **kw):
        return gnode

    monkeypatch.setattr(
        execution_engine.execution_graph_service, "create_node", fake_create_node
    )
    monkeypatch.setattr(
        execution_engine.execution_graph_service, "update_node_status", fake_update
    )
    node = {"id": "t", "type": "transform", "config": {"fields": {"qa": "ok"}}}
    out = asyncio.run(
        execution_engine._run_workflow_transform(
            None, {"id": "ex1"}, node, {}, {}, edges=[]
        )
    )
    assert out["qa"] == "ok"


def test_artifact_pdf_content_type_inferred(monkeypatch):
    """#494: a .pdf declared text/plain is stored as a pdf."""
    from app.schemas.artifact import ArtifactCreate

    saved = {}

    class FakeDB:
        def add(self, collection, row):
            saved.update(row)
            return row

        def get(self, *a, **k):
            return None
    row = asyncio.run(
        artifact_service.create_artifact(
            FakeDB(),
            "ws1",
            ArtifactCreate(name="report.pdf", content_type="text/plain"),
        )
    )
    assert row["content_type"] == "application/pdf"


def test_env_api_key_for_provider(monkeypatch):
    """#493: env key lookup is provider-scoped, empty means None."""
    monkeypatch.setattr(provider_service.settings, "AGENTROUTER_API_KEY", "k")
    assert provider_service.env_api_key_for_provider("agentrouter") == "k"
    monkeypatch.setattr(provider_service.settings, "AGENTROUTER_API_KEY", "")
    assert provider_service.env_api_key_for_provider("agentrouter") is None
    assert provider_service.env_api_key_for_provider("nope") is None


def test_undecryptable_provider_key_reads_as_missing():
    """#493: a row encrypted under a rotated key must not 500."""
    assert provider_service.get_api_key_for_provider(
        {"encrypted_api_key": "fernet:not-a-real-token"}
    ) is None
    assert provider_service.get_api_key_for_provider(None) is None
    assert provider_service.get_api_key_for_provider({}) is None
