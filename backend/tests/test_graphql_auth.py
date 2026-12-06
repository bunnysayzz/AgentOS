"""GraphQL auth parity tests (PR 2).

Proves the GraphQL context runs the same verifier and the same
workspace checks as REST (ARCHITECTURE.md section 7):

- user A owns workspace WA, user B owns workspace WB. As A, reading
  WB through ``require_workspace`` errors FORBIDDEN at every access
  level, and a missing workspace errors NOT_FOUND.
- As a guest, ``viewer`` resolves to the synthetic guest user and
  workspace access is refused.
- The same checks pass with A's API key sent as ``X-API-Key`` and as
  a Bearer token, so the key path and the JWT path behave identically.

No query field takes a workspace id yet, so the isolation cases run
at the helper level plus the ``viewer`` field over HTTP. The full
field-level isolation tests (``workspace(id: WB)``, ``agents``,
``deleteAgent``) land in PR 3 and PR 7 when those fields exist, and
the ``demoWorkspace`` guest case lands in PR 6.

Local mode has one implicit user and no guests, so the isolation
cases are skipped there and only the viewer shape is asserted.
"""

import pytest
from graphql import GraphQLError
from httpx import AsyncClient

from app.api.deps import get_guest_user
from app.core.db import FirestoreDB
from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.loaders import Loaders
from app.services import auth_service
from tests.conftest import is_local_mode

VIEWER_QUERY = """{ viewer { id email username fullName isActive isSuperuser isVerified avatarUrl createdAt } }"""


async def _gql(client: AsyncClient, query: str, headers: dict | None = None):
    resp = await client.post("/graphql", json={"query": query}, headers=headers or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _make_workspace(client: AsyncClient, headers: dict, name: str) -> dict:
    resp = await client.post(
        "/api/v1/workspaces/", json={"name": name}, headers=headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _user_dict(db: FirestoreDB, user_id: str) -> dict:
    user = auth_service.get_user_by_id(db, user_id)
    assert user is not None
    return user


def _ctx(user: dict, db: FirestoreDB, is_guest: bool = False) -> GraphQLContext:
    return GraphQLContext(user=user, is_guest=is_guest, db=db, loaders=Loaders())


class TestViewer:
    async def test_viewer_returns_current_user(self, client, test_user, auth_headers):
        body = await _gql(client, VIEWER_QUERY, auth_headers)
        assert "errors" not in body, body
        viewer = body["data"]["viewer"]
        assert viewer["id"] == test_user["id"]
        assert viewer["email"] == test_user["email"]
        assert viewer["username"] == test_user["username"]

    async def test_viewer_has_no_password_fields(self, client, auth_headers):
        body = await _gql(client, VIEWER_QUERY, auth_headers)
        viewer = body["data"]["viewer"]
        assert set(viewer) == {
            "id",
            "email",
            "username",
            "fullName",
            "isActive",
            "isSuperuser",
            "isVerified",
            "avatarUrl",
            "createdAt",
        }
        assert "password" not in str(body).lower()

    async def test_viewer_same_user_via_api_key_and_bearer(
        self, client, test_user, auth_headers
    ):
        resp = await client.post(
            "/api/v1/api-keys/",
            json={"name": "graphql-parity"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        full_key = resp.json()["full_key"]
        assert full_key

        bearer_body = await _gql(client, VIEWER_QUERY, auth_headers)
        key_body = await _gql(client, VIEWER_QUERY, {"X-API-Key": full_key})
        assert "errors" not in key_body, key_body
        assert key_body["data"]["viewer"]["id"] == test_user["id"]
        assert (
            key_body["data"]["viewer"]["id"]
            == bearer_body["data"]["viewer"]["id"]
        )

    async def test_viewer_unauthenticated_is_guest(self, client):
        if is_local_mode():
            body = await _gql(client, VIEWER_QUERY)
            assert body["data"]["viewer"]["id"] == "local-user"
            return
        body = await _gql(client, VIEWER_QUERY)
        assert "errors" not in body, body
        viewer = body["data"]["viewer"]
        assert viewer["id"] == "guest"
        assert viewer["username"] == "guest"
        assert viewer["isSuperuser"] is False

    async def test_viewer_with_stale_token_falls_back_to_guest(self, client):
        if is_local_mode():
            pytest.skip("no guest fallback in local mode")
        body = await _gql(
            client, VIEWER_QUERY, {"Authorization": "Bearer not-a-real-token"}
        )
        assert "errors" not in body, body
        assert body["data"]["viewer"]["id"] == "guest"


class TestRequireWorkspaceIsolation:
    """Helper-level isolation: user A owns WA, user B owns WB."""

    async def test_non_member_read_is_forbidden(
        self, client, db_session, test_user, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        wb = await _make_workspace(client, second_user["auth_headers"], "B Workspace")
        ctx_a = _ctx(await _user_dict(db_session, test_user["id"]), db_session)
        with pytest.raises(GraphQLError) as exc:
            await require_workspace(ctx_a, wb["id"], "read")
        assert exc.value.extensions["code"] == "FORBIDDEN"

    async def test_non_member_write_and_admin_are_forbidden(
        self, client, db_session, test_user, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        wb = await _make_workspace(client, second_user["auth_headers"], "B Workspace")
        ctx_a = _ctx(await _user_dict(db_session, test_user["id"]), db_session)
        for access in ("write", "admin", "strict"):
            with pytest.raises(GraphQLError) as exc:
                await require_workspace(ctx_a, wb["id"], access)
            assert exc.value.extensions["code"] == "FORBIDDEN"

    async def test_owner_read_write_admin_pass(
        self, client, db_session, test_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        ctx_a = _ctx(await _user_dict(db_session, test_user["id"]), db_session)
        for access in ("read", "write", "admin", "strict"):
            ws = await require_workspace(ctx_a, test_workspace["id"], access)
            assert str(ws["id"]) == test_workspace["id"]

    async def test_missing_workspace_is_not_found(
        self, db_session, test_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("local mode resolves any lookup to the default workspace")
        ctx_a = _ctx(await _user_dict(db_session, test_user["id"]), db_session)
        with pytest.raises(GraphQLError) as exc:
            await require_workspace(
                ctx_a, "00000000-0000-0000-0000-000000000000", "read"
            )
        assert exc.value.extensions["code"] == "NOT_FOUND"

    async def test_guest_workspace_access_is_refused(
        self, db_session, test_workspace
    ):
        if is_local_mode():
            pytest.skip("no guest user in local mode")
        ctx_guest = _ctx(get_guest_user(), db_session, is_guest=True)
        for access in ("read", "write", "admin", "strict"):
            with pytest.raises(GraphQLError) as exc:
                await require_workspace(ctx_guest, test_workspace["id"], access)
            assert exc.value.extensions["code"] == "FORBIDDEN"


class TestFieldLevelIsolation:
    """Field-level isolation (PR 3): the same checks over HTTP.

    Counterparts to the helper-level tests above, now through the
    real ``/graphql`` endpoint: as A, ``workspace(id: WB)`` and
    ``agents(workspaceId: WB)`` both error FORBIDDEN.
    """

    async def test_workspace_and_agents_of_other_owner_are_forbidden(
        self, client, auth_headers, second_user, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        wb = await _make_workspace(client, second_user["auth_headers"], "B Workspace")
        body = await _gql(
            client, f'{{ workspace(id: "{wb["id"]}") {{ id }} }}', auth_headers
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        body = await _gql(
            client,
            f"""{{ agents(workspaceId: "{wb["id"]}") {{
              edges {{ node {{ id }} }}
            }} }}""",
            auth_headers,
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"

    async def test_own_workspace_and_agents_resolve(
        self, client, auth_headers, test_workspace
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        body = await _gql(
            client,
            f'{{ workspace(id: "{test_workspace["id"]}") {{ id }} }}',
            auth_headers,
        )
        assert "errors" not in body, body
        assert body["data"]["workspace"]["id"] == test_workspace["id"]
        body = await _gql(
            client,
            f"""{{ agents(workspaceId: "{test_workspace["id"]}") {{
              totalCount edges {{ node {{ id }} }}
            }} }}""",
            auth_headers,
        )
        assert "errors" not in body, body
        assert body["data"]["agents"]["totalCount"] == 0

    async def test_guest_workspace_queries_are_forbidden(self, client, test_workspace):
        if is_local_mode():
            pytest.skip("no guest user in local mode")
        body = await _gql(
            client, f'{{ workspace(id: "{test_workspace["id"]}") {{ id }} }}'
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"
        body = await _gql(client, "{ workspaces { totalCount } }")
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"


class TestAgentByIdLoader:
    """The first loader: batch order, missing rows, workspace filter."""

    async def _create_agent(self, client, headers, ws_id, name):
        resp = await client.post(
            f"/api/v1/workspaces/{ws_id}/agents/",
            json={"name": name, "model_name": "gpt-4o"},
            headers=headers,
        )
        assert resp.status_code == 201, resp.text
        return resp.json()

    async def test_loader_returns_rows_in_key_order_with_none_for_missing(
        self, client, db_session, test_user, auth_headers, test_workspace
    ):
        agent = await self._create_agent(
            client, auth_headers, test_workspace["id"], "Loader A"
        )
        loaders = Loaders(
            db=db_session,
            user=await _user_dict(db_session, test_user["id"]),
        )
        missing = "00000000-0000-0000-0000-000000000000"
        rows = await loaders.agent_by_id.load_many([missing, agent["id"]])
        assert rows[0] is None
        assert rows[1] is not None
        assert rows[1]["id"] == agent["id"]
        rows = await loaders.agent_by_id.load_many([agent["id"], missing])
        assert rows[0]["id"] == agent["id"]
        assert rows[1] is None

    async def test_loader_hides_agents_from_other_workspaces(
        self, client, db_session, test_user, auth_headers, second_user,
        test_workspace,
    ):
        if is_local_mode():
            pytest.skip("one implicit user in local mode")
        own = await self._create_agent(
            client, auth_headers, test_workspace["id"], "Loader Own"
        )
        wb = await _make_workspace(client, second_user["auth_headers"], "B Workspace")
        other = await self._create_agent(
            client, second_user["auth_headers"], wb["id"], "Loader Other"
        )
        loaders = Loaders(
            db=db_session,
            user=await _user_dict(db_session, test_user["id"]),
        )
        rows = await loaders.agent_by_id.load_many([other["id"], own["id"]])
        assert rows[0] is None
        assert rows[1] is not None
        assert rows[1]["id"] == own["id"]


class TestGuestDemoWorkspace:
    """PR 6 guest contract, deferred from PR 2: the demo workspace is
    the only guest-readable workspace query."""

    async def test_guest_demo_workspace_works_other_workspace_forbidden(
        self, client, auth_headers, test_workspace
    ):
        body = await _gql(
            client,
            """{ demoWorkspace {
              id name isDemo
              counts { agents prompts }
              publishedAgents { id name }
            } }""",
        )
        assert "errors" not in body, body
        demo = body["data"]["demoWorkspace"]
        assert demo["id"]
        assert demo["isDemo"] is True
        assert demo["counts"]["agents"] == 4
        assert len(demo["publishedAgents"]) >= 2

        body = await _gql(
            client,
            f'{{ workspace(id: "{test_workspace["id"]}") {{ id }} }}',
        )
        assert body.get("errors"), body
        assert body["errors"][0]["extensions"]["code"] == "FORBIDDEN"

        body = await _gql(client, "{ galleryAgents(first: 5) { totalCount } }")
        assert "errors" not in body, body
        assert body["data"]["galleryAgents"]["totalCount"] >= 2
