"""Parallel orchestrator child runs stay linked to the parent trace (M-P0-1).

Covers the read-modify-write on the parent run's ``child_run_ids``:
parallel members link their child runs concurrently, and no member's
child id may be lost from the parent row or the trace. The API-level
test stresses it with 6 members and a jittered gateway; the unit
test pins the hazard directly with two concurrent linkers holding
separate copies of the parent row. A third test checks the parent
trace carries every child with its tokens and cost.
"""

import asyncio
import random
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, LLMProvider
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.services import agent_runtime, agent_service, run_store
from app.services import orchestrator_runner
from tests.gateway_fake import record_ledger_row


def _plain_response(content, prompt=10, completion=5, cost=0.0001):
    return ChatCompletionResponse(
        id="chatcmpl-fake",
        model="llama-3.3-70b-versatile",
        provider=LLMProvider.GROQ,
        choices=[{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        usage={"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        cost_usd=cost,
        created=datetime.now(timezone.utc),
    )


@pytest.fixture
async def setup6(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Race Repro WS", description="repro"),
        owner=test_user,
    )

    async def make_agent(name):
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name=name,
                description=f"test agent {name}",
                system_prompt=f"You are {name}.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                temperature=0.2,
                max_tokens=256,
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        return agent

    members = [await make_agent(f"Member{i}") for i in range(6)]
    return {"ws": ws, "members": members}


async def test_parallel_keeps_all_child_ids(client, auth_headers, setup6, monkeypatch, db_session):
    async def fake_plain(db, request, **kwargs):
        await asyncio.sleep(random.uniform(0, 0.01))
        resp = _plain_response(f"done {random.random()}")
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_raw(db, request, **kwargs):
        raise AssertionError("no raw calls expected")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)

    url = f"/api/v1/workspaces/{setup6['ws']['id']}/orchestrators"
    resp = await client.post(url, json={
        "name": "Race Flow",
        "strategy": "parallel",
        "members": [{"agent_id": m["id"], "role": f"role{i}"} for i, m in enumerate(setup6["members"])],
    }, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    orch = resp.json()

    dropped = 0
    for n in range(10):
        resp = await client.post(
            f"{url}/{orch['id']}/runs",
            json={"input": "Do the thing.", "mode": "sync"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["status"] == "completed", body
        run_id = body["run_id"]
        stored = await run_store.get_run(db_session, run_id)
        listed, _ = await run_store.list_runs(db_session, parent_run_id=run_id)
        trace = await client.get(f"{url}/{orch['id']}/runs/{run_id}", headers=auth_headers)
        assert trace.status_code == 200, trace.text
        trace_body = trace.json()
        got_ids = stored.get("child_run_ids") or []
        want_ids = {c["id"] for c in listed}
        print(f"run {n}: stored={len(got_ids)} listed={len(want_ids)} trace={len(trace_body.get('child_runs') or [])}")
        if set(got_ids) != want_ids:
            dropped += 1
        # The per-run lock is dropped once the run finishes: no entry
        # left behind per run.
        assert run_id not in orchestrator_runner._child_link_locks
    print(f"dropped runs: {dropped}/10")
    assert dropped == 0, f"child ids dropped in {dropped}/10 parallel runs"


async def test_two_writers_same_parent_keep_both_children(db_session, monkeypatch):
    """Deterministic repro: two concurrent linkers, separate row copies."""
    agent = {"id": "agent-1", "name": "A", "workspace_id": "ws-1", "version": 1}
    parent = await run_store.create_run(db_session, agent, "hi")
    parent["status"] = "running"
    run_store.save_run(db_session, parent)
    children = [await run_store.create_run(db_session, agent, "hi") for _ in range(2)]
    child_by_agent = {f"member-{i}": str(children[i]["id"]) for i in range(2)}

    async def fake_run_agent(db, member_agent, *args, **kwargs):
        await asyncio.sleep(0)  # let the other linker start too
        return {
            "run_id": child_by_agent[member_agent["id"]],
            "status": "completed",
            "output": "ok",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost_usd": 0.0001},
        }

    monkeypatch.setattr(agent_runtime, "run_agent", fake_run_agent)
    orch = {"id": "orch-1"}
    members = [
        {"agent_id": f"member-{i}", "agent_name": f"M{i}", "role": "r", "tool_name": f"t{i}", "agent": {"id": f"member-{i}"}}
        for i in range(2)
    ]

    async def link(i):
        own_copy = await run_store.get_run(db_session, str(parent["id"]))
        return await orchestrator_runner._run_member(
            db_session, own_copy, orch, members[i], "task", None, None, None
        )

    await asyncio.gather(link(0), link(1))
    stored = await run_store.get_run(db_session, str(parent["id"]))
    print(f"stored child_run_ids={stored.get('child_run_ids')} want={sorted(child_by_agent.values())}")
    assert set(stored.get("child_run_ids") or []) == set(child_by_agent.values())


async def test_parent_trace_includes_every_child_with_tokens_and_cost(
    client, auth_headers, setup6, monkeypatch, db_session
):
    """The parent trace lists every child with its tokens and cost."""
    async def fake_plain(db, request, **kwargs):
        await asyncio.sleep(random.uniform(0, 0.01))
        resp = _plain_response("done")
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_raw(db, request, **kwargs):
        raise AssertionError("no raw calls expected")

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)

    url = f"/api/v1/workspaces/{setup6['ws']['id']}/orchestrators"
    resp = await client.post(url, json={
        "name": "Trace Flow",
        "strategy": "parallel",
        "members": [{"agent_id": m["id"], "role": f"role{i}"} for i, m in enumerate(setup6["members"])],
    }, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    orch = resp.json()
    resp = await client.post(
        f"{url}/{orch['id']}/runs",
        json={"input": "Do the thing.", "mode": "sync"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "completed", body
    run_id = body["run_id"]

    trace = await client.get(f"{url}/{orch['id']}/runs/{run_id}", headers=auth_headers)
    assert trace.status_code == 200, trace.text
    trace_body = trace.json()
    child_runs = trace_body.get("child_runs") or []
    assert len(child_runs) == 6, trace_body
    # Every child carries its own tokens and cost in the trace.
    for child in child_runs:
        assert child["usage"]["total_tokens"] == 15, child
        assert child["usage"]["cost_usd"] == 0.0001, child
    # The parent totals cover every child, none omitted.
    stored = await run_store.get_run(db_session, run_id)
    assert len(stored.get("child_run_ids") or []) == 6
    assert stored.get("child_tokens") == 6 * 15
    assert stored.get("child_cost_usd") == pytest.approx(6 * 0.0001)
    assert body["total_usage"]["total_tokens"] == 6 * 15
    assert body["total_usage"]["cost_usd"] == pytest.approx(6 * 0.0001)
