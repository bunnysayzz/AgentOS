"""Sync round 2 ledger/preflight: totals mean one thing everywhere."""

from app.core.collections import AGENT_TEAMS, LLM_CALLS
from app.core.db import stamp
from app.schemas.agent import AgentCreate
from app.schemas.tool import ToolCreate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_service,
    run_store,
    tool_service,
    workflow_service,
    workspace_service,
)
from app.core.enums import ToolAuthType, ToolType


async def _ws(db, user, name):
    return await workspace_service.create_workspace(
        db, WorkspaceCreate(name=name), owner=user
    )


async def _agent(db, ws_id, name="Agent", **kw):
    return await agent_service.create_agent(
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


def _ledger_row(db, run_id, ws_id, prompt, completion, cost):
    db.add(LLM_CALLS, stamp({
        "trace_id": str(run_id),
        "workspace_id": ws_id,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "cost_usd": cost,
        "is_error": False,
    }))


class TestTotalUsage:
    async def test_parent_total_usage_includes_children(
        self, db_session, test_user
    ):
        ws = await _ws(db_session, test_user, "Ledger")
        agent = await _agent(db_session, ws["id"])
        parent = await run_store.create_run(db_session, agent, "hi")
        child = await run_store.create_run(
            db_session, agent, "sub", parent_run_id=str(parent["id"])
        )
        parent["child_run_ids"] = [str(child["id"])]
        run_store.save_run(db_session, parent)
        _ledger_row(db_session, parent["id"], ws["id"], 10, 5, 0.01)
        _ledger_row(db_session, child["id"], ws["id"], 20, 7, 0.02)

        await run_store.refresh_run_usage(db_session, parent)
        await run_store.refresh_child_usage(db_session, parent)
        public = run_store.public_run(parent)
        assert public["usage"]["total_tokens"] == 15
        assert public["child_tokens"] == 27
        assert public["total_usage"]["total_tokens"] == 42
        assert public["total_usage"]["prompt_tokens"] == 30
        assert public["total_usage"]["completion_tokens"] == 12
        assert public["total_usage"]["cost_usd"] == 0.03


class TestPreflight:
    async def test_write_agent_tool_call_iteration_and_team(
        self, db_session, test_user
    ):
        ws = await _ws(db_session, test_user, "Preflight")
        tool = await tool_service.create_tool(
            db_session,
            ToolCreate(
                name="send-thing",
                slug="send-thing",
                description="writes",
                tool_type=ToolType.BUILTIN,
                source="builtin",
                schema_definition={"type": "object", "properties": {}},
                auth_type=ToolAuthType.NONE,
                is_public=False,
            ),
            workspace_id=ws["id"],
        )
        agent = await _agent(
            db_session, ws["id"], "Writer", tool_ids=[tool["id"]]
        )
        member = await _agent(db_session, ws["id"], "Member")
        team = stamp({
            "workspace_id": ws["id"],
            "name": "T",
            "supervisor_agent_id": agent["id"],
            "members": [{"agent_id": member["id"], "role": "member"}],
        })
        db_session.add(AGENT_TEAMS, team)

        nodes = [
            {"id": "a1", "type": "agent", "name": "Writer node",
             "config": {"agent_id": agent["id"]}},
            {"id": "t1", "type": "tool_call", "name": "Tool node",
             "config": {"tool_id": tool["id"]}},
            {"id": "i1", "type": "iteration", "name": "Iter",
             "config": {"iterations": 3, "nodes": [
                 {"id": "a2", "type": "agent", "name": "Inner",
                  "config": {"agent_id": member["id"]}},
             ]}},
            {"id": "team1", "type": "team", "name": "Team node",
             "config": {"team_id": team["id"]}},
        ]
        write = await workflow_service._write_nodes(db_session, nodes, ws["id"])
        assert {n["id"] for n in write} == {"a1", "t1", "team1"}

        single = await workflow_service._estimate_nodes_cost(
            db_session, ws["id"], [nodes[2]["config"]["nodes"][0]]
        )
        looped = await workflow_service._estimate_nodes_cost(
            db_session, ws["id"], [nodes[2]]
        )
        if single > 0:
            assert looped == single * 3

        team_cost = await workflow_service._estimate_nodes_cost(
            db_session, ws["id"], [nodes[3]]
        )
        assert team_cost >= single
