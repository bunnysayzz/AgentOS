"""Tests for orchestrator approval resume (sequential / parallel).

Covers the bug where approving a parked orchestrator run failed with
"Paused run has no checkpoint to resume from": a sequential/parallel
parent never ran a model loop, so the checkpoint lives on the parked
child run. The continue endpoint must continue that child, then
resume the member chain after it, so the remaining members run.

The continue endpoint answers 202 at once and resumes in the
background (a resume runs the rest of the chain, past Heroku's 30s
router timeout), so these tests poll the run trace for the outcome
instead of reading it off the continue response.

Uses the FastAPI test client with the fake Firestore + monkeypatched
MCP gateway, so no real LLM call is made. The Writer member parks on
a calculator tool call because its guardrail config lists the
calculator as approval-required; the calculator itself executes for
real (pure builtin).
"""

import asyncio
import json
import time
from datetime import datetime, timezone

import pytest
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.core.enums import AgentStatus, LLMProvider, ToolAuthType, ToolType
from app.schemas.agent import AgentCreate
from app.schemas.mcp import ChatCompletionResponse
from app.schemas.tool import ToolCreate
from app.services import agent_runtime, agent_service, orchestrator_runner, run_store, tool_service
from tests.gateway_fake import record_ledger_row


def _raw_response(content="", tool_calls=None, prompt=10, completion=5, cost=0.0001):
    return {
        "provider": "groq",
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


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


def _tool_call(tool_name, args, call_id="call-1"):
    return {
        "id": call_id, "type": "function",
        "function": {"name": tool_name, "arguments": json.dumps(args)},
    }


@pytest.fixture
async def setup(client: AsyncClient, auth_headers: dict, db_session: FirestoreDB, test_user: dict):
    from app.schemas.workspace import WorkspaceCreate
    from app.services import workspace_service

    ws = await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Orchestrator Resume WS", description="approval resume tests"),
        owner=test_user,
    )
    calculator = await tool_service.create_tool(
        db_session,
        ToolCreate(
            name="Calculator",
            slug="calculator",
            description="Evaluate an arithmetic expression.",
            tool_type=ToolType.BUILTIN,
            source="builtin",
            schema_definition={
                "type": "object",
                "properties": {"expression": {"type": "string"}},
                "required": ["expression"],
            },
            auth_type=ToolAuthType.NONE,
        ),
        workspace_id=ws["id"],
    )

    async def make_agent(name, prompt, tools=None, approval_tools=None):
        agent = await agent_service.create_agent(
            db_session,
            ws["id"],
            AgentCreate(
                name=name,
                description=f"test agent {name}",
                system_prompt=prompt,
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
                temperature=0.2,
                max_tokens=256,
                tool_ids=tools or [],
            ),
        )
        agent["status"] = AgentStatus.ACTIVE.value
        if approval_tools:
            agent["config"] = {"guardrails": {"approval_required_tools": approval_tools}}
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        return agent

    researcher = await make_agent("Researcher", "You research topics.")
    writer = await make_agent(
        "Writer", "You write short briefs. Use the calculator for math.",
        tools=[calculator["id"]], approval_tools=["calculator"],
    )
    reviewer = await make_agent("Reviewer", "You review briefs.")
    return {"ws": ws, "researcher": researcher, "writer": writer, "reviewer": reviewer}


def _orchestrators_url(setup):
    return f"/api/v1/workspaces/{setup['ws']['id']}/orchestrators"


def _agent_runs_url(setup, agent):
    return f"/api/v1/workspaces/{setup['ws']['id']}/agents/{agent['id']}/runs"


async def _create_orchestrator(client, auth_headers, setup, strategy="sequential"):
    body = {
        "name": "Resume Flow",
        "strategy": strategy,
        "members": [
            {"agent_id": setup["researcher"]["id"], "role": "researcher"},
            {"agent_id": setup["writer"]["id"], "role": "writer"},
            {"agent_id": setup["reviewer"]["id"], "role": "reviewer"},
        ],
    }
    resp = await client.post(_orchestrators_url(setup), json=body, headers=auth_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _install_gateway(monkeypatch, raw_script, plain_script):
    raw_calls = {"n": 0}
    plain_calls = {"n": 0}

    async def fake_raw(db, request, **kwargs):
        raw_calls["n"] += 1
        assert raw_calls["n"] <= len(raw_script), f"unexpected raw call {raw_calls['n']}"
        resp = raw_script[raw_calls["n"] - 1]
        record_ledger_row(db, request, resp, kwargs)
        return resp

    async def fake_plain(db, request, **kwargs):
        plain_calls["n"] += 1
        assert plain_calls["n"] <= len(plain_script), f"unexpected plain call {plain_calls['n']}"
        resp = plain_script[plain_calls["n"] - 1]
        record_ledger_row(db, request, resp, kwargs)
        return resp

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)
    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion", fake_plain)


async def _run_and_park(client, auth_headers, setup, orch, monkeypatch, raw_script, plain_script):
    """Start a sync run that parks at the Writer's approval gate."""
    _install_gateway(monkeypatch, raw_script, plain_script)
    resp = await client.post(
        f"{_orchestrators_url(setup)}/{orch['id']}/runs",
        json={"input": "Research then write then review.", "mode": "sync"},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "awaiting_approval", body
    assert "no checkpoint" not in (body.get("error") or "")
    return body


async def _continue(client, auth_headers, setup, orch, run_id, decision):
    """Approve/reject a parked run: 202 at once, resume in the background."""
    resp = await client.post(
        f"{_orchestrators_url(setup)}/{orch['id']}/runs/{run_id}/continue",
        json={"decision": decision},
        headers=auth_headers,
    )
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "running", body
    assert body["run_id"] == run_id, body
    return body


async def _wait_for_run(client, auth_headers, setup, orch, run_id, statuses=("completed", "failed", "cancelled"), timeout=10.0):
    """Poll the parent trace until the run reaches one of the statuses."""
    deadline = asyncio.get_event_loop().time() + timeout
    last = None
    while True:
        resp = await client.get(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs/{run_id}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        last = resp.json()
        if last["status"] in statuses:
            return last
        if asyncio.get_event_loop().time() >= deadline:
            raise AssertionError(f"run {run_id} never reached {statuses}: {last}")
        await asyncio.sleep(0.05)


async def _wait_for_repark(client, auth_headers, setup, orch, run_id, timeout=10.0):
    """Poll until the parent re-parks after a resume actually ran.

    Plain status polling cannot tell the pre-resume park from the
    re-park (both are awaiting_approval), so this also waits for the
    Writer child's first approval to show as approved on its trace:
    that only happens once the resume applied the decision and the
    member parked again on its second gate.
    """
    deadline = asyncio.get_event_loop().time() + timeout
    last = None
    while True:
        resp = await client.get(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs/{run_id}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        last = resp.json()
        children = last.get("child_runs") or []
        writer = next((c for c in children if c.get("agent_name") == "Writer"), None)
        approved = bool(writer) and any(
            step.get("kind") == "approval" and step.get("status") == "approved"
            for step in writer.get("steps") or []
        )
        if last["status"] == "awaiting_approval" and approved:
            return last
        if asyncio.get_event_loop().time() >= deadline:
            raise AssertionError(f"run {run_id} never re-parked after a resume: {last}")
        await asyncio.sleep(0.05)


class TestSequentialApprovalResume:
    async def test_approve_parked_member_continues_to_next_member(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential")
        parked = await _run_and_park(
            client, auth_headers, setup, orch, monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_tool_call("calculator", {"expression": "1+1"})]),
                _raw_response(content="Draft done."),
            ],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Reviewed."),
            ],
        )
        await _continue(client, auth_headers, setup, orch, parked["run_id"], "approve")
        body = await _wait_for_run(client, auth_headers, setup, orch, parked["run_id"])
        assert body["status"] == "completed", body
        assert body["error_message"] is None, body
        assert body["output"] == "Reviewed."
        assert "no checkpoint" not in (body.get("error_message") or "")
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Writer", "Reviewer"]
        assert all(c["status"] == "completed" for c in body["child_runs"])
        assert body["child_runs"][0]["usage"]["total_tokens"] > 0
        # The Writer really ran its tool after the approval.
        writer_child = body["child_runs"][1]
        trace = await client.get(
            f"{_agent_runs_url(setup, setup['writer'])}/{writer_child['run_id']}",
            headers=auth_headers,
        )
        assert trace.status_code == 200, trace.text
        steps = trace.json()["steps"]
        assert any(s.get("kind") == "tool" and s.get("tool_name") == "calculator" for s in steps)
        assert any(s.get("kind") == "approval" and s.get("status") == "approved" for s in steps)

    async def test_reject_parked_member_fails_cleanly_and_chain_continues(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential")
        parked = await _run_and_park(
            client, auth_headers, setup, orch, monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_tool_call("calculator", {"expression": "1+1"})]),
                _raw_response(content="Draft done without the tool."),
            ],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Reviewed."),
            ],
        )
        await _continue(client, auth_headers, setup, orch, parked["run_id"], "reject")
        body = await _wait_for_run(client, auth_headers, setup, orch, parked["run_id"])
        assert body["status"] == "completed", body
        assert body["output"] == "Reviewed."
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Writer", "Reviewer"]
        # The rejection is recorded on the Writer's trace, not as a
        # failed member: the chain went on and the Reviewer ran.
        writer_child = body["child_runs"][1]
        assert writer_child["status"] == "completed", writer_child
        trace = await client.get(
            f"{_agent_runs_url(setup, setup['writer'])}/{writer_child['run_id']}",
            headers=auth_headers,
        )
        assert trace.status_code == 200, trace.text
        steps = trace.json()["steps"]
        assert any(s.get("kind") == "approval" and s.get("status") == "rejected" for s in steps)

    async def test_second_approval_gate_reparks_then_completes(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential")
        parked = await _run_and_park(
            client, auth_headers, setup, orch, monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_tool_call("calculator", {"expression": "1+1"}, "call-1")]),
                _raw_response(tool_calls=[_tool_call("calculator", {"expression": "2+2"}, "call-2")]),
                _raw_response(content="Draft done."),
            ],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Reviewed."),
            ],
        )
        await _continue(client, auth_headers, setup, orch, parked["run_id"], "approve")
        again = await _wait_for_repark(client, auth_headers, setup, orch, parked["run_id"])
        assert again["status"] == "awaiting_approval", again
        await _continue(client, auth_headers, setup, orch, parked["run_id"], "approve")
        body = await _wait_for_run(client, auth_headers, setup, orch, parked["run_id"])
        assert body["status"] == "completed", body
        assert body["output"] == "Reviewed."
        assert [c["agent_name"] for c in body["child_runs"]] == ["Researcher", "Writer", "Reviewer"]


class TestParallelApprovalResume:
    async def test_approve_parked_parallel_member_completes_join(
        self, client, auth_headers, setup, monkeypatch
    ):
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="parallel")
        parked = await _run_and_park(
            client, auth_headers, setup, orch, monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_tool_call("calculator", {"expression": "1+1"})]),
                _raw_response(content="Draft done."),
            ],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Reviewed."),
            ],
        )
        await _continue(client, auth_headers, setup, orch, parked["run_id"], "approve")
        body = await _wait_for_run(client, auth_headers, setup, orch, parked["run_id"])
        assert body["status"] == "completed", body
        assert body["error_message"] is None, body
        assert "## Researcher" in (body["output"] or "")
        assert "## Writer" in (body["output"] or "")
        assert all(c["status"] == "completed" for c in body["child_runs"])


class TestContinueWithNothingToResume:
    async def test_parked_parent_with_no_checkpoint_reports_no_checkpoint(
        self, client, auth_headers, setup, db_session
    ):
        # A parent parked with no checkpoint, no children and no
        # resume state has nothing to resume: the honest error stays.
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential")
        run = await run_store.create_run(
            db_session, setup["researcher"], "Research then write then review.",
            orchestrator_id=orch["id"],
        )
        run["status"] = "awaiting_approval"
        run_store.save_run(db_session, run)
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs/{run['id']}/continue",
            json={"decision": "approve"},
            headers=auth_headers,
        )
        assert resp.status_code == 202, resp.text
        # The failure lands on the run row, not in the 202: the resume
        # has nothing to resume, so the background worker finishes the
        # run as failed and polling the run shows the honest error.
        body = await _wait_for_run(client, auth_headers, setup, orch, run["id"])
        assert body["status"] == "failed", body
        assert body["error_message"] == "Paused run has no checkpoint to resume from."


class TestContinueReturns202Immediately:
    async def test_continue_returns_202_while_resume_still_running(
        self, client, auth_headers, setup, monkeypatch
    ):
        # Block the resume behind an event: the endpoint must answer
        # 202 while the resume is still waiting, not after it finishes.
        # This is the regression test for the Heroku H12: a synchronous
        # continue came back 503 while the run actually completed.
        orch = await _create_orchestrator(client, auth_headers, setup, strategy="sequential")
        parked = await _run_and_park(
            client, auth_headers, setup, orch, monkeypatch,
            raw_script=[
                _raw_response(tool_calls=[_tool_call("calculator", {"expression": "1+1"})]),
                _raw_response(content="Draft done."),
            ],
            plain_script=[
                _plain_response("Fusion facts."),
                _plain_response("Reviewed."),
            ],
        )
        started = asyncio.Event()
        release = asyncio.Event()
        real_resume = orchestrator_runner.resume_orchestrator

        async def blocked_resume(db, orchestrator, run, user_id=None, decision=None, trigger_source=None):
            started.set()
            await release.wait()
            return await real_resume(
                db, orchestrator, run, user_id=user_id,
                decision=decision, trigger_source=trigger_source,
            )

        monkeypatch.setattr(orchestrator_runner, "resume_orchestrator", blocked_resume)
        t0 = time.monotonic()
        resp = await client.post(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs/{parked['run_id']}/continue",
            json={"decision": "approve"},
            headers=auth_headers,
        )
        elapsed = time.monotonic() - t0
        assert resp.status_code == 202, resp.text
        assert resp.json()["status"] == "running", resp.json()
        # The 202 came back while the resume was still blocked: the
        # endpoint did not wait for it. 10s is generous; the resume
        # never returns until the test releases it below.
        assert elapsed < 10, elapsed
        await asyncio.wait_for(started.wait(), timeout=5)
        assert not release.is_set()
        # From the caller's view the run is still parked: the resume
        # has not finished anything yet.
        trace = await client.get(
            f"{_orchestrators_url(setup)}/{orch['id']}/runs/{parked['run_id']}",
            headers=auth_headers,
        )
        assert trace.status_code == 200, trace.text
        assert trace.json()["status"] == "awaiting_approval", trace.json()
        release.set()
        done = await _wait_for_run(client, auth_headers, setup, orch, parked["run_id"])
        assert done["status"] == "completed", done
        assert done["output"] == "Reviewed."
