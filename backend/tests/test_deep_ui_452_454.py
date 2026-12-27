"""Deep UI fixes #452 and #454.

#452: direct execute of a saved Python tool must not answer the
generic destructive 403. The member click is the approval for this
test run (same as python-test), so it routes through the sandbox
service; with no provider ready that is a named 503.
#454: an orchestrator run that fails validation before it starts
(a draft member) must still leave a failed parent run row, so the
runs list shows it.
"""

import pytest

from app.core.enums import AgentStatus
from app.schemas.agent import AgentCreate
from app.services import agent_service, sandbox_service


class _UnavailableProvider:
    name = "fake"

    def health(self):
        return {"available": False, "detail": "fake unavailable"}

    async def run(self, request):  # pragma: no cover - never reached
        raise AssertionError("unavailable provider must not run")


@pytest.mark.asyncio
async def test_python_tool_execute_no_provider_is_named_503_not_403(
    client, auth_headers, test_workspace, monkeypatch
):
    for name in ("monty", "microsandbox", "docker_gvisor"):
        monkeypatch.setitem(
            sandbox_service._REGISTRY, name, _UnavailableProvider()
        )
    created = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/tools",
        json={
            "name": "Echo Params",
            "slug": "echo-params",
            "tool_type": "python",
            "parameters": {
                "code": "def run(params):\n    return params\n",
                "sandbox_provider": "auto",
                "network": "off",
            },
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    tool = created.json()

    resp = await client.post(
        f"/api/v1/workspaces/{test_workspace['id']}/tools/{tool['id']}/execute",
        json={"args": {"x": 1}},
        headers=auth_headers,
    )
    assert resp.status_code == 503, resp.text
    detail = resp.json()["detail"].lower()
    assert "sandbox" in detail
    assert "provider" in detail


@pytest.mark.asyncio
async def test_orchestrator_draft_member_records_failed_run(
    client, auth_headers, db_session, test_workspace
):
    ws_id = test_workspace["id"]

    async def make_agent(name, status):
        agent = await agent_service.create_agent(
            db_session,
            ws_id,
            AgentCreate(
                name=name,
                description=f"test agent {name}",
                system_prompt="You help.",
                model_provider="groq",
                model_name="llama-3.3-70b-versatile",
            ),
        )
        agent["status"] = status
        db_session.set(agent_service.AGENTS, agent["id"], agent)
        return agent

    active = await make_agent("Active Member", AgentStatus.ACTIVE.value)
    draft = await make_agent("Draft Member", AgentStatus.DRAFT.value)

    created = await client.post(
        f"/api/v1/workspaces/{ws_id}/orchestrators",
        json={
            "name": "Draft Member Flow",
            "strategy": "sequential",
            "members": [
                {"agent_id": active["id"], "role": "first"},
                {"agent_id": draft["id"], "role": "second"},
            ],
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    orchestrator = created.json()

    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/orchestrators/{orchestrator['id']}/runs",
        json={"input": "do the thing", "mode": "sync"},
        headers=auth_headers,
    )
    # The readable validation error stays; the run is recorded too.
    assert resp.status_code == 400, resp.text
    assert "draft" in resp.json()["detail"].lower()

    listing = await client.get(
        f"/api/v1/workspaces/{ws_id}/orchestrators/{orchestrator['id']}/runs",
        headers=auth_headers,
    )
    assert listing.status_code == 200, listing.text
    runs = listing.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["status"] == "failed"
    assert "draft" in (runs[0].get("error_message") or "").lower()
