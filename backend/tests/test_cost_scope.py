"""T1 (G1): cost endpoints are scoped to the caller.

Before T1, GET /mcp/costs and GET /mcp/calls took any workspace_id
with no auth and no membership check, so anyone could read any
workspace's costs, tokens, and call counts, and with no workspace_id
they got the global total. Now both endpoints require sign-in, a
workspace_id is checked for membership, and without one the caller
sees only their own workspaces (superusers see the global total).
"""

from app.models.mcp import LLMProvider
from app.services import auth_service, mcp_service
from app.services.model_pricing import calculate_cost


def _seed_call(db_session, ws_id, execution_id=None):
    """One ledger row in a workspace, priced like a real call."""
    return mcp_service._record_call(
        db_session, ws_id, None, execution_id, LLMProvider.OPENAI, "gpt-4o",
        None, [], 0.7, None, "x", "stop", 100, 50,
        calculate_cost("gpt-4o", 100, 50), 10, False, None, False,
    )


async def _make_superuser(db_session, test_user):
    user = db_session.get_first(auth_service.USERS, "email", test_user["email"])
    assert user is not None
    user["is_superuser"] = True
    db_session.set(auth_service.USERS, user["id"], user)


async def _other_workspace(client, second_user):
    resp = await client.post(
        "/api/v1/workspaces/",
        json={"name": "Other Workspace"},
        headers=second_user["auth_headers"],
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestCostScope:
    async def test_costs_require_auth(self, client):
        assert (await client.get("/api/v1/mcp/costs")).status_code == 401
        assert (await client.get("/api/v1/mcp/calls")).status_code == 401

    async def test_costs_forbidden_for_non_member(
        self, client, auth_headers, test_workspace, second_user
    ):
        ws_id = test_workspace["id"]
        other = second_user["auth_headers"]
        costs = await client.get(f"/api/v1/mcp/costs?workspace_id={ws_id}", headers=other)
        assert costs.status_code == 403, costs.text
        calls = await client.get(f"/api/v1/mcp/calls?workspace_id={ws_id}", headers=other)
        assert calls.status_code == 403, calls.text

    async def test_costs_scoped_to_my_workspaces(
        self, client, auth_headers, test_workspace, second_user, db_session
    ):
        own_id = test_workspace["id"]
        other = await _other_workspace(client, second_user)
        _seed_call(db_session, own_id)
        _seed_call(db_session, other["id"])

        costs = await client.get("/api/v1/mcp/costs", headers=auth_headers)
        assert costs.status_code == 200, costs.text
        assert costs.json()["summary"]["total_calls"] == 1
        assert costs.json()["summary"]["total_tokens"] == 150

        calls = await client.get("/api/v1/mcp/calls", headers=auth_headers)
        assert calls.status_code == 200, calls.text
        assert len(calls.json()) == 1
        assert calls.json()[0].get("model_name") == "gpt-4o"

        own_costs = await client.get(
            f"/api/v1/mcp/costs?workspace_id={own_id}", headers=auth_headers
        )
        assert own_costs.json()["summary"]["total_calls"] == 1

    async def test_superuser_sees_global(
        self, client, auth_headers, test_workspace, second_user, db_session, test_user
    ):
        other = await _other_workspace(client, second_user)
        _seed_call(db_session, test_workspace["id"])
        _seed_call(db_session, other["id"])
        await _make_superuser(db_session, test_user)

        costs = await client.get("/api/v1/mcp/costs", headers=auth_headers)
        assert costs.status_code == 200, costs.text
        assert costs.json()["summary"]["total_calls"] == 2

    async def test_calls_by_execution_id_scoped(
        self, client, auth_headers, test_workspace, second_user, db_session
    ):
        import uuid

        own_id = test_workspace["id"]
        other = await _other_workspace(client, second_user)
        own_exec = str(uuid.uuid4())
        other_exec = str(uuid.uuid4())
        _seed_call(db_session, own_id, execution_id=own_exec)
        _seed_call(db_session, other["id"], execution_id=other_exec)

        other_calls = await client.get(
            f"/api/v1/mcp/calls?execution_id={other_exec}", headers=auth_headers
        )
        assert other_calls.status_code == 200, other_calls.text
        assert other_calls.json() == []

        own_calls = await client.get(
            f"/api/v1/mcp/calls?execution_id={own_exec}", headers=auth_headers
        )
        assert own_calls.status_code == 200, own_calls.text
        assert len(own_calls.json()) == 1
        assert own_calls.json()[0]["execution_id"] == own_exec
