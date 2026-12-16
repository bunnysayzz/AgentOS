"""Sync round 2: workspace isolation, roles, delete cascades, MCP off.

Service-level tests against the fake store, plus a few API role checks.
"""

import pytest

from app.core.collections import (
    CONNECTOR_CONNECTIONS,
    CUSTOM_MCP_SERVERS,
    MEMBERS,
    SECRETS,
    TEAM_INVITES,
    WORKFLOW_EXECUTIONS,
)
from app.core.db import now_iso, stamp
from app.core.enums import AgentStatus, MembershipRole, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate, AgentUpdate
from app.schemas.prompt import PromptCreate
from app.schemas.tool import ToolCreate
from app.schemas.workflow import WorkflowCreate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_runtime,
    agent_service,
    prompt_service,
    team_service,
    tool_service,
    workflow_service,
    workspace_service,
)


async def _ws(db, user, name):
    return await workspace_service.create_workspace(
        db, WorkspaceCreate(name=name), owner=user
    )


async def _agent(db, ws_id, name="Agent", status=AgentStatus.ACTIVE.value, **kw):
    agent = await agent_service.create_agent(
        db,
        ws_id,
        AgentCreate(
            name=name,
            system_prompt="You help.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            **kw,
        ),
    )
    agent["status"] = status
    db.set(agent_service.AGENTS, agent["id"], agent)
    return agent


async def _tool(db, ws_id, slug="calc"):
    return await tool_service.create_tool(
        db,
        ToolCreate(
            name=slug,
            slug=slug,
            description="tool",
            tool_type=ToolType.BUILTIN,
            source="builtin",
            schema_definition={"type": "object", "properties": {}},
            auth_type=ToolAuthType.NONE,
            is_public=False,
        ),
        workspace_id=ws_id,
    )


def _dag(node):
    return {"nodes": [node], "edges": []}


class TestWorkflowIsolation:
    async def test_cross_workspace_agent_team_prompt_rejected_on_save(
        self, db_session, test_user
    ):
        ws_a = await _ws(db_session, test_user, "A")
        ws_b = await _ws(db_session, test_user, "B")
        agent_b = await _agent(db_session, ws_b["id"], "B Agent")
        prompt_b = await prompt_service.create_prompt(
            db_session,
            PromptCreate(name="B Prompt", initial_content="secret"),
            workspace_id=ws_b["id"],
        )
        for node in (
            {"id": "n1", "type": "agent", "name": "x",
             "config": {"agent_id": agent_b["id"]}},
            {"id": "n1", "type": "team", "name": "x",
             "config": {"team_id": "00000000-0000-0000-0000-000000000001"}},
            {"id": "n1", "type": "prompt", "name": "x",
             "config": {"prompt_id": prompt_b["id"]}},
        ):
            with pytest.raises(workflow_service.WorkflowError):
                await workflow_service.create_workflow(
                    db_session, ws_a["id"],
                    WorkflowCreate(name="W", dag_definition=_dag(node)),
                )

    async def test_snapshot_keeps_prompt_binding(self, db_session, test_user):
        ws = await _ws(db_session, test_user, "Snap")
        prompt = await prompt_service.create_prompt(
            db_session,
            PromptCreate(name="Bound", initial_content="bound text"),
            workspace_id=ws["id"],
        )
        agent = await _agent(
            db_session, ws["id"], "Bound Agent", prompt_id=prompt["id"]
        )
        wf = await workflow_service.create_workflow(
            db_session, ws["id"],
            WorkflowCreate(
                name="W",
                dag_definition=_dag(
                    {"id": "n1", "type": "agent", "name": "Bound Agent",
                     "config": {"agent_id": agent["id"]}}
                ),
            ),
        )
        definition = await workflow_service._build_run_definition(db_session, wf)
        snap = definition["agents"]["n1"]
        assert snap["prompt_id"] == prompt["id"]


class TestToolAssignment:
    async def test_stale_duplicate_cross_workspace_rejected(
        self, db_session, test_user
    ):
        ws_a = await _ws(db_session, test_user, "TA")
        ws_b = await _ws(db_session, test_user, "TB")
        tool_b = await _tool(db_session, ws_b["id"], "b-tool")
        tool_a = await _tool(db_session, ws_a["id"], "a-tool")
        for tool_ids in (
            ["00000000-0000-0000-0000-000000000099"],
            [tool_a["id"], tool_a["id"]],
            [tool_b["id"]],
        ):
            with pytest.raises(agent_service.AgentError):
                await _agent(db_session, ws_a["id"], "Bad", tool_ids=tool_ids)

    async def test_delete_tool_prunes_agent_bindings(self, db_session, test_user):
        ws = await _ws(db_session, test_user, "Prune")
        tool = await _tool(db_session, ws["id"])
        agent = await _agent(db_session, ws["id"], "Bound", tool_ids=[tool["id"]])
        await tool_service.delete_tool(db_session, tool)
        fresh = await agent_service.get_agent_by_id(db_session, agent["id"])
        assert fresh["tool_ids"] == []


class TestMcpOff:
    async def test_removing_last_mcp_tool_stays_off(self, db_session, test_user):
        ws = await _ws(db_session, test_user, "MCP")
        # Seed an enabled MCP server row with one tool snapshot.
        server = stamp({
            "workspace_id": ws["id"],
            "name": "srv",
            "url": "https://example.invalid/mcp",
            "transport": "http",
            "enabled": True,
            "last_tested_at": now_iso(),
            "tools": [{"name": "ping", "description": "ping",
                       "inputSchema": {"type": "object", "properties": {}}}],
        })
        db_session.add(CUSTOM_MCP_SERVERS, server)
        mcp_id = f"mcp:{server['id']}:ping"
        agent = await _agent(db_session, ws["id"], "M", tool_ids=[mcp_id])
        tools = await agent_runtime.load_agent_tools(db_session, agent)
        assert [t["id"] for t in tools] == [mcp_id]

        updated = await agent_service.update_agent(
            db_session, agent, AgentUpdate(tool_ids=[])
        )
        assert updated["config"]["mcp_tools_enabled"] is False
        tools = await agent_runtime.load_agent_tools(db_session, updated)
        assert tools == []


class TestStatusGate:
    def test_agent_status_error(self):
        assert agent_service.agent_status_error({"name": "x", "status": "active"}) is None
        assert agent_service.agent_status_error({"name": "x"}) is None
        for status in ("draft", "paused", "archived"):
            assert agent_service.agent_status_error(
                {"name": "x", "status": status}
            )


class TestInvitesAndRoles:
    async def test_invite_cannot_grant_owner(self, db_session, test_user):
        ws = await _ws(db_session, test_user, "Inv")
        with pytest.raises(workspace_service.WorkspaceError):
            team_service.create_invite(
                db_session, ws["id"], "a@example.com", role="owner",
                invited_by=test_user["id"],
            )

    async def test_role_update_cannot_demote_owner(self, db_session, test_user):
        ws = await _ws(db_session, test_user, "Roles")
        with pytest.raises(workspace_service.WorkspaceError):
            await team_service.update_member_role(
                db_session, ws["id"], test_user["id"], "member"
            )
        with pytest.raises(workspace_service.WorkspaceError):
            await workspace_service.update_member_role(
                db_session, ws, test_user["id"], MembershipRole.MEMBER
            )

    async def test_deleted_workspace_invite_cannot_accept(
        self, db_session, test_user, second_user
    ):
        ws = await _ws(db_session, test_user, "Gone")
        invite = team_service.create_invite(
            db_session, ws["id"], second_user["email"], role="member",
            invited_by=test_user["id"],
        )
        await workspace_service.delete_workspace(db_session, ws)
        with pytest.raises(workspace_service.WorkspaceError):
            team_service.accept_invite_by_token(
                db_session, invite["invite_token"], second_user
            )
        assert db_session.query(MEMBERS, "workspace_id", ws["id"]) == []


class TestWorkspaceDeleteCascade:
    async def test_delete_cleans_secrets_invites_members_executions(
        self, db_session, test_user
    ):
        ws = await _ws(db_session, test_user, "Cascade")
        for coll, extra in (
            (CONNECTOR_CONNECTIONS, {"encrypted_credentials": "blob"}),
            (CUSTOM_MCP_SERVERS, {"auth_token": "blob"}),
            (SECRETS, {"value": "blob"}),
            (TEAM_INVITES, {"email": "a@example.com", "status": "pending"}),
            (WORKFLOW_EXECUTIONS, {"workflow_id": "w1", "status": "completed"}),
        ):
            db_session.add(coll, stamp({"workspace_id": ws["id"], **extra}))
        await workspace_service.delete_workspace(db_session, ws)
        for coll in (CONNECTOR_CONNECTIONS, CUSTOM_MCP_SERVERS, SECRETS,
                     TEAM_INVITES, MEMBERS):
            assert db_session.query(coll, "workspace_id", ws["id"]) == [], coll
        executions = db_session.query(WORKFLOW_EXECUTIONS, "workspace_id", ws["id"])
        assert executions and executions[0]["deleted_at"]

    async def test_personal_cannot_be_deleted(self, db_session, test_user):
        personal = await workspace_service.ensure_personal_workspace(
            db_session, test_user
        )
        with pytest.raises(workspace_service.WorkspaceError):
            await workspace_service.delete_workspace(db_session, personal)

    async def test_transfer_ownership_is_not_instant(
        self, db_session, test_user, second_user
    ):
        ws = await _ws(db_session, test_user, "Transfer")
        db_session.add(MEMBERS, stamp({
            "workspace_id": ws["id"], "user_id": second_user["id"],
            "role": "member",
        }))
        # The old one-call transfer no longer moves ownership: typed
        # confirm and reauth are required, then accept plus cooling.
        with pytest.raises(workspace_service.WorkspaceError):
            await workspace_service.transfer_ownership(
                db_session, ws, second_user["id"], actor_id=test_user["id"]
            )
        roles = {
            r["user_id"]: r["role"]
            for r in db_session.query(MEMBERS, "workspace_id", ws["id"])
        }
        assert roles[second_user["id"]] == "member"
        assert roles[test_user["id"]] == "owner"


class TestPublicPrompts:
    async def test_public_prompt_merges_and_binds(self, db_session, test_user):
        ws_a = await _ws(db_session, test_user, "PA")
        ws_b = await _ws(db_session, test_user, "PB")
        prompt = await prompt_service.create_prompt(
            db_session,
            PromptCreate(name="Public", initial_content="hi", is_public=True),
            workspace_id=ws_b["id"],
        )
        rows, total = await prompt_service.list_workspace_prompts(
            db_session, ws_a["id"]
        )
        assert total == 1 and rows[0]["id"] == prompt["id"]
        assert await prompt_service.count_workspace_prompts(
            db_session, ws_a["id"]
        ) == 1
        agent = await _agent(
            db_session, ws_a["id"], "Uses Public", prompt_id=prompt["id"]
        )
        assert agent["prompt_id"] == prompt["id"]


class TestViewerCannotRun:
    async def test_viewer_run_403_and_draft_400(
        self, client, auth_headers, test_workspace, second_user, db_session
    ):
        agent = await _agent(db_session, test_workspace["id"], "Runner")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/members",
            json={"user_id": second_user["id"], "role": "viewer"},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        url = (
            f"/api/v1/workspaces/{test_workspace['id']}"
            f"/agents/{agent['id']}/runs"
        )
        resp = await client.post(
            url, json={"input": "hi"}, headers=second_user["auth_headers"]
        )
        assert resp.status_code == 403, resp.text

        agent["status"] = "draft"
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        resp = await client.post(url, json={"input": "hi"}, headers=auth_headers)
        assert resp.status_code == 400, resp.text
        assert "draft" in resp.text
