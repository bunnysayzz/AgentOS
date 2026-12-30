"""Guest writes to knowledge and memory stay refused (#521).

The demo guest saw enabled-looking create forms on Knowledge and
Memory. The frontend now gates those forms like every other guest
create, and this pins the backend half: an unauthenticated caller
(the guest role) can read the demo workspace knowledge and memory,
but every create/write endpoint refuses with 401/403 and stores
nothing. Write routes use ``workspace_access(minimum_role=MEMBER)``,
which resolves the caller through ``get_current_active_user`` (no
guest fallback), while reads use ``allow_demo_read=True``.
"""

import pytest
from httpx import AsyncClient


async def _demo_ws_id(client: AsyncClient) -> str:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()["id"]


@pytest.mark.asyncio
async def test_guest_can_read_demo_knowledge_and_memory(client: AsyncClient):
    ws_id = await _demo_ws_id(client)

    docs = await client.get(f"/api/v1/workspaces/{ws_id}/knowledge/documents")
    assert docs.status_code == 200, docs.text
    assert docs.json()["documents"]

    sessions = await client.get(f"/api/v1/workspaces/{ws_id}/memory/sessions")
    assert sessions.status_code == 200, sessions.text
    assert sessions.json()


@pytest.mark.asyncio
async def test_guest_knowledge_writes_are_refused(client: AsyncClient):
    ws_id = await _demo_ws_id(client)
    before = await client.get(f"/api/v1/workspaces/{ws_id}/knowledge/documents")
    assert before.status_code == 200, before.text
    before_names = {d["name"] for d in before.json()["documents"]}

    for path, body in [
        (
            f"/api/v1/workspaces/{ws_id}/knowledge/documents",
            {"name": "guest-write.md", "content": "should never be stored"},
        ),
        (
            f"/api/v1/workspaces/{ws_id}/knowledge/parse-preview",
            {"name": "guest-write.md", "content": "should never be stored"},
        ),
        (f"/api/v1/workspaces/{ws_id}/knowledge/embeddings/reindex", None),
    ]:
        resp = await client.post(path, json=body) if body else await client.post(path)
        assert resp.status_code in (401, 403), (path, resp.status_code, resp.text)

    after = await client.get(f"/api/v1/workspaces/{ws_id}/knowledge/documents")
    assert after.status_code == 200, after.text
    assert {d["name"] for d in after.json()["documents"]} == before_names


@pytest.mark.asyncio
async def test_guest_memory_writes_are_refused(client: AsyncClient):
    ws_id = await _demo_ws_id(client)
    before = await client.get(f"/api/v1/workspaces/{ws_id}/memory/sessions")
    assert before.status_code == 200, before.text
    before_ids = {s["session_id"] for s in before.json()}

    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/memory",
        json={
            "session_id": "guest-write-session",
            "role": "user",
            "content": "should never be stored",
            "memory_type": "conversation",
        },
    )
    assert resp.status_code in (401, 403), (resp.status_code, resp.text)

    consolidate = await client.post(
        f"/api/v1/workspaces/{ws_id}/memory/consolidate"
    )
    assert consolidate.status_code in (401, 403), (
        consolidate.status_code,
        consolidate.text,
    )

    clear = await client.delete(
        f"/api/v1/workspaces/{ws_id}/memory/sessions/guest-write-session"
    )
    assert clear.status_code in (401, 403), (clear.status_code, clear.text)

    after = await client.get(f"/api/v1/workspaces/{ws_id}/memory/sessions")
    assert after.status_code == 200, after.text
    assert {s["session_id"] for s in after.json()} == before_ids
