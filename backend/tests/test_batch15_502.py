"""Batch 15 (#502): annotation queue, prompt promotion, trace to
dataset, online eval sampling, alert rules.

Each item is exercised through the API or the service it ships in,
including the gates: guests/viewers cannot annotate, the demo
workspace never spends on online evals, alert delivery dedupes per
incident day, and dataset cases never carry stripped secrets.
"""

import uuid

import pytest

from app.core.collections import RUNS, TOOLS, WORKSPACES
from app.core.db import now_iso
from app.services import quality_service


def _seed_run(db, workspace_id, **over):
    run = {
        "id": str(uuid.uuid4()),
        "workspace_id": str(workspace_id),
        "agent_id": str(uuid.uuid4()),
        "agent_name": "Helper",
        "status": "completed",
        "input": "What is the refund window?",
        "output": "30 days from delivery.",
        "cost_usd": 0.01,
        "created_at": now_iso(),
    }
    run.update(over)
    db.set(RUNS, run["id"], run)
    return run


class TestAnnotationQueue:
    async def test_assign_annotate_and_pending_count(
        self, client, auth_headers, test_user, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        run = _seed_run(db_session, ws)
        base = f"/api/v1/workspaces/{ws}/quality"

        resp = await client.get(f"{base}/annotations", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["pending_count"] == 0
        assert resp.json()["unassigned_count"] == 1

        resp = await client.post(
            f"{base}/runs/{run['id']}/assign",
            json={"assignee_id": test_user["id"], "assignee_name": "Test User"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["annotation"]["status"] == "pending"

        resp = await client.get(f"{base}/annotations", headers=auth_headers)
        assert resp.json()["pending_count"] == 1

        resp = await client.post(
            f"{base}/runs/{run['id']}/annotate",
            json={"verdict": "down", "note": "Window is wrong for electronics"},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        ann = resp.json()["annotation"]
        assert ann["status"] == "done"
        assert ann["verdict"] == "down"
        assert ann["note"] == "Window is wrong for electronics"

        resp = await client.get(f"{base}/annotations", headers=auth_headers)
        assert resp.json()["pending_count"] == 0
        assert resp.json()["items"] == []

        # The annotation rides on the run row, so the trace shows it.
        stored = db_session.get(RUNS, run["id"])
        assert stored["annotation"]["verdict"] == "down"

    async def test_viewer_and_guest_cannot_annotate(
        self, client, auth_headers, second_user, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        run = _seed_run(db_session, ws)
        await client.post(
            f"/api/v1/workspaces/{ws}/members",
            json={"user_id": second_user["id"], "role": "viewer"},
            headers=auth_headers,
        )
        base = f"/api/v1/workspaces/{ws}/quality"
        resp = await client.post(
            f"{base}/runs/{run['id']}/annotate",
            json={"verdict": "up"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text
        resp = await client.post(
            f"{base}/runs/{run['id']}/assign",
            json={"assignee_id": second_user["id"]},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text
        # Unauthenticated (guest path) is refused too.
        resp = await client.post(
            f"{base}/runs/{run['id']}/annotate", json={"verdict": "up"}
        )
        assert resp.status_code in (401, 403)
        assert db_session.get(RUNS, run["id"]).get("annotation") is None

    async def test_failed_run_cannot_be_annotated(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        run = _seed_run(db_session, ws, status="failed", output="")
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/quality/runs/{run['id']}/annotate",
            json={"verdict": "up"},
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text


class TestPromptPromotion:
    async def _prompt_with_versions(self, client, auth_headers, ws):
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/prompts",
            json={"name": "Support tone", "initial_content": "Be brief."},
            headers=auth_headers,
        )
        assert resp.status_code in (200, 201), resp.text
        prompt = resp.json()
        resp = await client.post(
            f"/api/v1/prompts/{prompt['id']}/versions",
            json={"content": "Be warm and brief."},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        return prompt

    async def test_promote_rollback_and_labels_on_prompt(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        prompt = await self._prompt_with_versions(client, auth_headers, ws)
        pid = prompt["id"]

        resp = await client.post(
            f"/api/v1/prompts/{pid}/labels",
            json={"label": "production", "version": 1},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["labels"] == {"production": 1}

        resp = await client.post(
            f"/api/v1/prompts/{pid}/labels",
            json={"label": "production", "version": 2},
            headers=auth_headers,
        )
        assert resp.json()["labels"] == {"production": 2}

        resp = await client.post(
            f"/api/v1/prompts/{pid}/labels",
            json={"label": "staging", "version": 2},
            headers=auth_headers,
        )
        assert resp.json()["labels"] == {"production": 2, "staging": 2}

        # Rollback is one click back to the previous pointer.
        resp = await client.post(
            f"/api/v1/prompts/{pid}/labels/production/rollback",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["labels"]["production"] == 1

        # A label with no earlier pointer cannot roll back.
        resp = await client.post(
            f"/api/v1/prompts/{pid}/labels/staging/rollback",
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

        # Promoting a missing version is a 404, not a dangling label.
        resp = await client.post(
            f"/api/v1/prompts/{pid}/labels",
            json={"label": "staging", "version": 99},
            headers=auth_headers,
        )
        assert resp.status_code == 404, resp.text

    async def test_agent_label_binding_resolves_and_records(
        self, client, auth_headers, test_workspace, db_session
    ):
        from app.services.agent_runtime import resolve_agent_system_prompt

        ws = test_workspace["id"]
        prompt = await self._prompt_with_versions(client, auth_headers, ws)
        pid = prompt["id"]
        await client.post(
            f"/api/v1/prompts/{pid}/labels",
            json={"label": "production", "version": 1},
            headers=auth_headers,
        )
        agent = {
            "name": "Support", "prompt_id": pid,
            "prompt_version": 2, "prompt_label": "production",
        }
        content, prompt_id, version, label = await resolve_agent_system_prompt(
            db_session, agent
        )
        assert content == "Be brief."
        assert (prompt_id, version, label) == (pid, 1, "production")

        # Binding to a label with no version is refused at save time.
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/agents/",
            json={
                "name": "Bad binding", "prompt_id": pid,
                "prompt_label": "staging",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "staging" in resp.text


class TestTraceToDataset:
    async def test_preview_and_case_strip_secrets_and_keep_edits(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        run = _seed_run(
            db_session, ws,
            input="Use api_key=" + "sk" + "-live-1234567890 to check order 42",
            output="Done. Bearer " + "a" * 26,
        )
        base = f"/api/v1/workspaces/{ws}/quality"

        resp = await client.get(
            f"{base}/runs/{run['id']}/dataset-preview", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        preview = resp.json()
        assert "sk-live" not in preview["input"]
        assert "[redacted]" in preview["input"]
        assert "a" * 26 not in preview["expected_output"]

        resp = await client.post(
            f"{base}/runs/{run['id']}/dataset-case",
            json={
                "input": "Edited: check order 42 with token=" + "super" + "secretvalue",
                "expected_output": "Order 42 is shipped.",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        case = resp.json()["test_case"]
        assert case["input"].startswith("Edited: check order 42")
        assert "super" + "secretvalue" not in case["input"]
        assert case["expected_output"] == "Order 42 is shipped."
        assert case["source_run_id"] == run["id"]

    async def test_failed_run_becomes_case(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        run = _seed_run(db_session, ws, status="failed", output="")
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/quality/runs/{run['id']}/dataset-case",
            json={"expected_output": "A clear refusal."},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        assert resp.json()["test_case"]["expected_output"] == "A clear refusal."


class TestOnlineEval:
    async def test_off_by_default_and_settings_round_trip(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        base = f"/api/v1/workspaces/{ws}/quality"
        resp = await client.get(f"{base}/online-eval", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["settings"]["enabled"] is False

        resp = await client.put(
            f"{base}/online-eval",
            json={"enabled": True, "sample_percent": 25,
                  "daily_budget_usd": 2.5},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["settings"]["sample_percent"] == 25
        assert resp.json()["settings"]["daily_budget_usd"] == 2.5

    def test_sampling_is_deterministic(self):
        run_id = str(uuid.uuid4())
        assert quality_service.is_sampled(run_id, 0) is False
        assert quality_service.is_sampled(run_id, 100) is True
        assert quality_service.is_sampled(run_id, 50) == quality_service.is_sampled(run_id, 50)

    async def test_scoring_stores_score_and_respects_budget_and_demo(
        self, test_workspace, db_session, monkeypatch
    ):
        from app.services import eval_service

        ws = test_workspace["id"]
        quality_service.update_online_eval_settings(
            db_session, ws,
            {"enabled": True, "sample_percent": 100, "daily_budget_usd": 1.0},
        )
        run = _seed_run(db_session, ws)

        async def fake_judge(db, workspace_id, model, tc, actual, eval_run_id=None):
            return {"score": 0.9, "passed": True,
                    "judge_reasoning": "Answers the question.",
                    "judge_run_id": None}

        monkeypatch.setattr(eval_service, "_llm_judge", fake_judge)
        block = await quality_service.maybe_score_online_eval(db_session, ws, run)
        assert block["score"] == 0.9
        assert db_session.get(RUNS, run["id"])["online_eval"]["passed"] is True

        summary = quality_service.online_eval_summary(db_session, ws)
        assert summary["scored_count"] == 1
        assert summary["average_score"] == 0.9

        # Daily budget already spent: no second judge call.
        spent = _seed_run(
            db_session, ws,
            online_eval={"score": 0.5, "passed": False, "cost_usd": 1.0,
                         "scored_at": now_iso()},
        )
        another = _seed_run(db_session, ws)
        assert await quality_service.maybe_score_online_eval(
            db_session, ws, another
        ) is None
        assert spent["id"] != another["id"]

        # Demo workspace never spends, even at 100 percent.
        demo = dict(db_session.get(WORKSPACES, ws))
        demo["is_demo"] = True
        db_session.set(WORKSPACES, ws, demo)
        demo_run = _seed_run(db_session, ws)
        assert await quality_service.maybe_score_online_eval(
            db_session, ws, demo_run
        ) is None


class TestAlertRules:
    async def test_create_masks_webhook_and_test_alert_delivers(
        self, client, auth_headers, test_workspace, monkeypatch
    ):
        ws = test_workspace["id"]
        base = f"/api/v1/workspaces/{ws}/quality"
        resp = await client.post(
            f"{base}/alert-rules",
            json={
                "name": "Daily cost", "metric": "cost_per_day",
                "threshold": 5, "channel": "webhook",
                "webhook_url": "https://hooks.example.com/services/secret-path",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        rule = resp.json()
        assert rule["has_webhook"] is True
        assert "secret-path" not in resp.text
        assert rule["webhook_hint"] == "https://hooks.example.com/..."

        sent = {}

        async def fake_deliver(db, workspace_id, rule_row, message):
            sent["message"] = message
            return {"delivered": True, "channel": "webhook", "status_code": 200}

        monkeypatch.setattr(quality_service, "deliver_alert", fake_deliver)
        resp = await client.post(
            f"{base}/alert-rules/{rule['id']}/test", headers=auth_headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["delivered"] is True
        assert "test alert" in sent["message"]

    async def test_evaluate_fires_once_per_incident_day(
        self, test_workspace, db_session, monkeypatch
    ):
        ws = test_workspace["id"]
        for _ in range(3):
            _seed_run(db_session, ws, status="failed", output="")
        rule = quality_service.create_alert_rule(db_session, ws, {
            "name": "Failures", "metric": "failed_runs", "threshold": 2,
            "window_hours": 24, "channel": "webhook",
            "webhook_url": "https://hooks.example.com/x",
        })
        deliveries = []

        async def fake_deliver(db, workspace_id, rule_row, message):
            deliveries.append(message)
            return {"delivered": True, "channel": "webhook", "status_code": 200}

        monkeypatch.setattr(quality_service, "deliver_alert", fake_deliver)
        first = await quality_service.evaluate_alert_rules(db_session, ws)
        second = await quality_service.evaluate_alert_rules(db_session, ws)
        assert first[0]["crossed"] is True
        assert first[0]["fired"] is True
        assert first[0]["value"] == 3
        assert second[0]["fired"] is False
        assert second[0]["deduped"] is True
        assert len(deliveries) == 1
        assert rule["id"] == first[0]["rule_id"]

    async def test_slack_channel_uses_tool_config_and_errors_honestly(
        self, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        rule = quality_service.create_alert_rule(db_session, ws, {
            "name": "Error rate", "metric": "error_rate", "threshold": 50,
            "channel": "slack",
        })
        stored = quality_service.get_quality_settings(db_session, ws)["alert_rules"][0]
        with pytest.raises(quality_service.QualityError) as exc:
            await quality_service.send_test_alert(db_session, ws, rule["id"])
        assert "Slack Notify has no webhook URL" in exc.value.message
        assert stored["channel"] == "slack"

        db_session.set(TOOLS, "tool-1", {
            "id": "tool-1", "workspace_id": ws, "slug": "slack-notify-abcd1234",
            "parameters": {"webhook_url": "https://hooks" + ".slack.com/services/T/B/x"},
        })
        assert quality_service._slack_tool_url(db_session, ws).startswith(
            "https://hooks" + ".slack.com/"
        )

    def test_metric_values(self, test_workspace, db_session):
        ws = test_workspace["id"]
        _seed_run(db_session, ws, cost_usd=1.5)
        _seed_run(db_session, ws, status="failed", output="", cost_usd=0.5)
        _seed_run(db_session, ws, status="failed", output="", cost_usd=0.0)
        assert quality_service.metric_value(
            db_session, ws, {"metric": "cost_per_day"}
        ) == 2.0
        assert quality_service.metric_value(
            db_session, ws, {"metric": "failed_runs", "window_hours": 24}
        ) == 2
        assert quality_service.metric_value(
            db_session, ws, {"metric": "error_rate", "window_hours": 24}
        ) == pytest.approx(66.67, abs=0.01)
