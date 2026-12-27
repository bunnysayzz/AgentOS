"""Batch 13 (#472): duplicate agent/workflow, outcome note.

Duplicate lands draft and unpublished/manual so a copy never runs,
publishes, or fires on the original schedule by itself. The outcome
note keeps the why behind an accepted/rejected verdict and clears
with it.
"""


class TestDuplicateAgent:
    async def test_duplicate_copies_config_lands_draft_unpublished(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={
                "name": "Reviewer", "description": "reviews",
                "system_prompt": "Be strict.", "model_name": "gpt-4o",
                "temperature": 0.2, "config": {"memory_enabled": True},
            },
            headers=auth_headers,
        )).json()
        await client.patch(
            f"/api/v1/workspaces/{ws}/agents/{agent['id']}",
            json={"status": "active"}, headers=auth_headers,
        )
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/agents/{agent['id']}/duplicate",
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        copy = resp.json()
        assert copy["id"] != agent["id"]
        assert copy["name"] == "Reviewer (copy)"
        assert copy["system_prompt"] == "Be strict."
        assert copy["temperature"] == 0.2
        assert copy["config"] == {"memory_enabled": True}
        assert copy["status"] == "draft"
        assert copy["published"] is False

    async def test_duplicate_other_workspace_404(
        self, client, auth_headers, second_user, test_workspace
    ):
        ws = test_workspace["id"]
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Mine", "model_name": "gpt-4o"},
            headers=auth_headers,
        )).json()
        other = (await client.post(
            "/api/v1/workspaces/", json={"name": "Other"},
            headers=second_user["auth_headers"],
        )).json()
        resp = await client.post(
            f"/api/v1/workspaces/{other['id']}/agents/{agent['id']}/duplicate",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 404


class TestDuplicateWorkflow:
    async def test_duplicate_copies_dag_not_schedule(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Briefer", "model_name": "gpt-4o"},
            headers=auth_headers,
        )).json()
        dag = {
            "nodes": [{"id": "n1", "type": "agent", "name": "Brief",
                       "config": {"agent_id": agent["id"]}}],
            "edges": [],
        }
        wf_resp = await client.post(
            f"/api/v1/workspaces/{ws}/workflows/",
            json={
                "name": "Morning", "description": "brief",
                "dag_definition": dag,
                "trigger_type": "schedule",
                "schedule_cron": "0 9 * * *",
                "schedule_timezone": "Asia/Kolkata",
            },
            headers=auth_headers,
        )
        assert wf_resp.status_code == 201, wf_resp.text
        wf = wf_resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/workflows/{wf['id']}/duplicate",
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        copy = resp.json()
        assert copy["id"] != wf["id"]
        assert copy["name"] == "Morning (copy)"
        assert copy["dag_definition"] == dag
        assert copy["status"] == "draft"
        # Never double-fire: schedule and trigger do not ride along.
        assert copy["schedule_cron"] is None
        assert copy["trigger_type"] == "manual"


class TestOutcomeNote:
    async def test_note_saved_and_cleared_with_verdict(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        from app.services import agent_runtime
        from tests.gateway_fake import record_ledger_row
        from tests.test_batch5_backlog import _raw_response

        ws = test_workspace["id"]
        tool = (await client.post(
            f"/api/v1/workspaces/{ws}/tools/",
            json={"name": "Calculator", "slug": "calculator",
                  "description": "calc", "tool_type": "builtin",
                  "source": "builtin",
                  "schema_definition": {
                      "type": "object",
                      "properties": {"expression": {"type": "string"}},
                      "required": ["expression"]}},
            headers=auth_headers,
        )).json()
        agent = (await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={"name": "Noted", "system_prompt": "hi",
                  "tool_ids": [tool["id"]],
                  "model_provider": "groq",
                  "model_name": "llama-3.3-70b-versatile"},
            headers=auth_headers,
        )).json()
        await client.patch(
            f"/api/v1/workspaces/{ws}/agents/{agent['id']}",
            json={"status": "active"}, headers=auth_headers,
        )

        async def fake_raw(db, request, **kwargs):
            resp = _raw_response(content="done")
            record_ledger_row(db, request, resp, kwargs)
            return resp

        monkeypatch.setattr(
            agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw
        )
        runs_url = f"/api/v1/workspaces/{ws}/agents/{agent['id']}/runs"
        run = (await client.post(
            runs_url, json={"input": "hi", "mode": "sync"}, headers=auth_headers
        )).json()
        assert run.get("status") == "completed", run.get("error")

        marked = await client.post(
            f"/api/v1/workspaces/{ws}/runs/{run['run_id']}/outcome",
            json={"outcome": "rejected", "note": "  Missed the deadline in the brief.  "},
            headers=auth_headers,
        )
        assert marked.status_code == 200, marked.text
        assert marked.json()["outcome"] == "rejected"
        assert marked.json()["outcome_note"] == "Missed the deadline in the brief."

        cleared = await client.post(
            f"/api/v1/workspaces/{ws}/runs/{run['run_id']}/outcome",
            json={"outcome": None, "note": "should not stick"},
            headers=auth_headers,
        )
        assert cleared.json()["outcome"] is None
        assert cleared.json()["outcome_note"] is None
