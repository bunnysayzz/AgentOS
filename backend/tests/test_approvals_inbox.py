"""Approvals inbox endpoint (#426): one list, workspace scoped.

Seeds each pending source directly: a connector write approval, an
agent run parked at awaiting_approval, a workflow execution waiting
at a gate (with its own parked run, which must not double-list), and
matching rows in another workspace that must never leak in.
"""

from app.core.collections import (
    CONNECTOR_APPROVALS,
    MEMBERS,
    RUNS,
    WORKFLOW_EXECUTIONS,
    WORKFLOWS,
)
from app.core.db import stamp


def _seed(db, workspace_id):
    db.add(CONNECTOR_APPROVALS, stamp({
        "workspace_id": str(workspace_id),
        "connection_id": "conn-1",
        "connector_id": "slack",
        "action_name": "post_message",
        "params": {"channel": "#ops", "api_key": "should-not-show"},
        "params_hash": "x",
        "status": "pending",
        "requested_by": "u-requester",
        "expires_at": "2999-01-01T00:00:00Z",
    }))
    # Decided connector approvals stay out.
    db.add(CONNECTOR_APPROVALS, stamp({
        "workspace_id": str(workspace_id),
        "connection_id": "conn-1",
        "connector_id": "slack",
        "action_name": "post_message",
        "params": {},
        "status": "rejected",
        "requested_by": "u-requester",
        "expires_at": "2999-01-01T00:00:00Z",
    }))
    run = stamp({
        "workspace_id": str(workspace_id),
        "agent_id": "agent-1",
        "agent_name": "Support Hero",
        "status": "awaiting_approval",
        "user_id": "u-requester",
        "trigger_source": "manual",
        "pending_approval": {
            "approval_id": "appr-run-1",
            "tool": "send_email",
            "args": {"to": "a@example.com", "token": "should-not-show"},
            "reason": "write tool",
        },
    })
    db.add(RUNS, run)
    # A finished run is not pending.
    db.add(RUNS, stamp({
        "workspace_id": str(workspace_id),
        "agent_id": "agent-1",
        "status": "completed",
        "pending_approval": None,
    }))
    workflow = stamp({
        "workspace_id": str(workspace_id),
        "name": "Ticket triage",
        "status": "active",
    })
    db.add(WORKFLOWS, workflow)
    # The workflow's parked agent run: owned by the execution, so it
    # must not also appear as a standalone run item.
    parked = stamp({
        "workspace_id": str(workspace_id),
        "agent_id": "agent-1",
        "status": "awaiting_approval",
        "pending_approval": {
            "approval_id": "appr-wf-1",
            "tool": "slack_notify",
            "args": {"channel": "#support"},
            "reason": "write tool",
        },
    })
    db.add(RUNS, parked)
    execution = stamp({
        "workflow_id": str(workflow["id"]),
        "status": "awaiting_approval",
        "triggered_by": "u-requester",
        "trigger_source": "manual",
        "snapshot": {"pending_agent_run_id": str(parked["id"])},
    })
    db.add(WORKFLOW_EXECUTIONS, execution)
    return run, workflow, execution


async def test_inbox_aggregates_all_three_kinds(
    client, auth_headers, test_workspace, db_session
):
    run, workflow, execution = _seed(db_session, test_workspace["id"])
    resp = await client.get(
        f"/api/v1/workspaces/{test_workspace['id']}/approvals",
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["counts"] == {
        "connector": 1, "run": 1, "workflow": 1, "total": 3,
    }
    assert body["total"] == 3
    by_kind = {item["kind"]: item for item in body["items"]}

    connector = by_kind["connector"]
    assert connector["action_name"] == "post_message"
    assert connector["params"]["channel"] == "#ops"
    assert connector["params"]["api_key"] == "[redacted]"

    run_item = by_kind["run"]
    assert run_item["id"] == str(run["id"])
    assert run_item["run_kind"] == "agent"
    assert run_item["target_id"] == "agent-1"
    assert run_item["approval_id"] == "appr-run-1"
    assert run_item["tool"] == "send_email"
    assert run_item["args"]["token"] == "[redacted]"

    workflow_item = by_kind["workflow"]
    assert workflow_item["id"] == str(execution["id"])
    assert workflow_item["workflow_id"] == str(workflow["id"])
    assert workflow_item["workflow_name"] == "Ticket triage"
    assert workflow_item["tool"] == "slack_notify"


async def test_inbox_is_workspace_scoped(
    client, auth_headers, test_workspace, db_session
):
    _seed(db_session, "some-other-workspace")
    resp = await client.get(
        f"/api/v1/workspaces/{test_workspace['id']}/approvals",
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["total"] == 0
    assert resp.json()["items"] == []


async def test_inbox_refuses_guest_and_non_member_and_viewer(
    client, auth_headers, test_workspace, second_user, db_session
):
    _seed(db_session, test_workspace["id"])
    url = f"/api/v1/workspaces/{test_workspace['id']}/approvals"

    # Guest: no session at all.
    guest = await client.get(url)
    assert guest.status_code in (401, 403)

    # Signed in but not a member of this workspace.
    outsider = await client.get(url, headers=second_user["auth_headers"])
    assert outsider.status_code == 403

    # Viewer member: approvals are Member+, deciding needs a writer.
    db_session.add(MEMBERS, stamp({
        "workspace_id": str(test_workspace["id"]),
        "user_id": str(second_user["id"]),
        "role": "viewer",
    }))
    viewer = await client.get(url, headers=second_user["auth_headers"])
    assert viewer.status_code == 403
