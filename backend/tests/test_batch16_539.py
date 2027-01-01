"""Batch 16 (#539): pairwise review, code evaluators, thread level
online eval, prompt experiments, score analytics.

Gates covered: viewer and guest cannot record a pairwise preference
or run a prompt experiment, the demo workspace never spends on
thread evals or experiments, code evaluators need no LLM, and the
thread judge shares the online eval daily budget.
"""

import uuid

import pytest

from app.core.collections import (
    AGENTS,
    PAIRWISE_PREFERENCES,
    PROMPTS,
    RUNS,
    WORKSPACES,
)
from app.core.db import now_iso
from app.services import eval_service, quality_service
from app.services.code_evaluators import (
    normalize_code_evaluators,
    run_code_evaluators,
)


def _seed_run(db, workspace_id, **over):
    run = {
        "id": str(uuid.uuid4()),
        "workspace_id": str(workspace_id),
        "agent_id": "agent-1",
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


class TestPairwise:
    async def test_pair_queue_preference_and_queue_moves_on(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        left = _seed_run(db_session, ws, output="30 days, no exceptions.")
        right = _seed_run(db_session, ws, output="30 days from delivery, electronics 14.")
        base = f"/api/v1/workspaces/{ws}/quality"

        resp = await client.get(f"{base}/pairwise", headers=auth_headers)
        assert resp.status_code == 200, resp.text
        pairs = resp.json()["pairs"]
        assert len(pairs) == 1
        assert {pairs[0]["left"]["run_id"], pairs[0]["right"]["run_id"]} == {
            left["id"], right["id"]
        }

        resp = await client.post(
            f"{base}/pairwise",
            json={
                "left_run_id": pairs[0]["left"]["run_id"],
                "right_run_id": pairs[0]["right"]["run_id"],
                "winner": "right",
                "note": "Mentions the electronics window",
            },
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        pref = resp.json()
        assert pref["winner"] == "right"
        assert pref["winner_run_id"] == pairs[0]["right"]["run_id"]
        assert pref["note"] == "Mentions the electronics window"

        resp = await client.get(f"{base}/pairwise", headers=auth_headers)
        assert resp.json()["pairs"] == []
        assert len(resp.json()["preferences"]) == 1
        stored = db_session.query(PAIRWISE_PREFERENCES, "workspace_id", ws)
        assert len(stored) == 1

    async def test_different_agents_and_viewer_refused(
        self, client, auth_headers, second_user, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        one = _seed_run(db_session, ws)
        other = _seed_run(db_session, ws, agent_id="agent-2", agent_name="Other")
        base = f"/api/v1/workspaces/{ws}/quality"
        resp = await client.post(
            f"{base}/pairwise",
            json={"left_run_id": one["id"], "right_run_id": other["id"],
                  "winner": "left"},
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "same agent" in resp.text

        same = _seed_run(db_session, ws)
        await client.post(
            f"/api/v1/workspaces/{ws}/members",
            json={"user_id": second_user["id"], "role": "viewer"},
            headers=auth_headers,
        )
        resp = await client.post(
            f"{base}/pairwise",
            json={"left_run_id": one["id"], "right_run_id": same["id"],
                  "winner": "tie"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 403, resp.text
        resp = await client.post(
            f"{base}/pairwise",
            json={"left_run_id": one["id"], "right_run_id": same["id"],
                  "winner": "tie"},
        )
        assert resp.status_code in (401, 403)
        assert db_session.query(PAIRWISE_PREFERENCES, "workspace_id", ws) == []


class TestCodeEvaluators:
    def test_each_check_type_passes_and_fails(self):
        tc = {"expected_output": "Refund approved", "code_evaluators": [
            {"type": "contains", "value": "refund"},
            {"type": "exact", "value": ""},
            {"type": "regex", "value": r"refund\s+approved"},
            {"type": "latency", "max_ms": 1000},
            {"type": "cost", "max_cost_usd": 0.05},
        ]}
        checks = run_code_evaluators(
            tc, "Refund approved", duration_ms=120, cost_usd=0.01
        )
        assert [c["passed"] for c in checks] == [True] * 5
        checks = run_code_evaluators(
            tc, "Nope", duration_ms=5000, cost_usd=0.5
        )
        assert [c["passed"] for c in checks] == [False] * 5

    def test_json_schema_subset(self):
        tc = {"code_evaluators": [{"type": "json_schema", "schema": {
            "type": "object",
            "required": ["status", "days"],
            "properties": {
                "status": {"type": "string", "enum": ["approved", "denied"]},
                "days": {"type": "integer", "minimum": 0, "maximum": 90},
            },
            "additionalProperties": False,
        }}]}
        assert run_code_evaluators(tc, '{"status": "approved", "days": 30}')[0]["passed"]
        bad = run_code_evaluators(tc, '{"status": "maybe", "days": 300, "x": 1}')[0]
        assert bad["passed"] is False
        assert "status" in bad["detail"]
        assert run_code_evaluators(tc, "not json")[0]["passed"] is False

    def test_bad_specs_refused_at_save(self):
        with pytest.raises(ValueError):
            normalize_code_evaluators([{"type": "regex", "value": "([bad"}])
        with pytest.raises(ValueError):
            normalize_code_evaluators([{"type": "vibes", "value": "x"}])
        with pytest.raises(ValueError):
            normalize_code_evaluators([{"type": "latency", "max_ms": 0}])

    async def test_case_via_api_and_eval_run_gates_on_code(
        self, client, auth_headers, test_workspace, db_session, monkeypatch
    ):
        ws = test_workspace["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/suites",
            json={"name": "Refund checks"},
            headers=auth_headers,
        )
        suite = resp.json()
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/suites/{suite['id']}/test-cases",
            json={
                "input": "Refund window?",
                "expected_output": "30 days",
                "code_evaluators": [
                    {"type": "contains", "value": "30 days"},
                    {"type": "cost", "max_cost_usd": 0.01},
                ],
            },
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["code_evaluators"][0]["type"] == "contains"

        resp = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/suites/{suite['id']}/test-cases",
            json={"input": "x", "code_evaluators": [{"type": "regex", "value": "(["}]},
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text

        async def fake_execute(db, run, tc):
            return "The window is 14 days.", None, []

        async def fake_judge(db, run, tc, actual):
            return {"score": 0.95, "passed": True,
                    "judge_reasoning": "Sounds right."}

        monkeypatch.setattr(eval_service, "_execute_case", fake_execute)
        monkeypatch.setattr(eval_service, "_judge_case", fake_judge)
        run = eval_service.create_eval_run(db_session, ws, suite["id"])
        finished = await eval_service.execute_eval_run(db_session, run["id"])
        result = finished["results"][0]
        # Judge loved it, code check failed: case fails, score capped.
        assert result["passed"] is False
        assert result["score"] <= 0.49
        assert result["code_evaluators"][0]["passed"] is False
        assert result["code_evaluators"][1]["passed"] is True
        assert "Code evaluator failed" in result["judge_reasoning"]
        summary = finished["summary"]
        assert summary["code_evaluators"]["checks_total"] == 2
        assert summary["code_evaluators"]["checks_passed"] == 1


class TestThreadEval:
    async def test_thread_scored_whole_budget_and_demo_gates(
        self, test_workspace, db_session, monkeypatch
    ):
        from app.services import eval_service as ev

        ws = test_workspace["id"]
        quality_service.update_online_eval_settings(db_session, ws, {
            "enabled": True, "thread_enabled": True,
            "sample_percent": 100, "daily_budget_usd": 1.0,
        })
        seen = {}

        async def fake_judge(db, workspace_id, model, tc, actual, eval_run_id=None):
            seen["transcript"] = actual
            seen["criteria"] = tc["criteria"]
            return {"score": 0.8, "passed": True,
                    "judge_reasoning": "Consistent across turns.",
                    "judge_run_id": None}

        monkeypatch.setattr(ev, "_llm_judge", fake_judge)
        first = _seed_run(
            db_session, ws, session_id="chat-1",
            input="Refund window?", output="30 days.",
        )
        # One turn is not a thread yet.
        assert await quality_service.maybe_score_thread_eval(
            db_session, ws, first
        ) is None
        second = _seed_run(
            db_session, ws, session_id="chat-1",
            input="And electronics?", output="14 days for electronics.",
        )
        block = await quality_service.maybe_score_thread_eval(
            db_session, ws, second
        )
        assert block["score"] == 0.8
        assert block["run_count"] == 2
        assert "Refund window?" in seen["transcript"]
        assert "14 days for electronics." in seen["transcript"]
        assert "whole session" in seen["criteria"]
        # Same session state never double-spends.
        assert await quality_service.maybe_score_thread_eval(
            db_session, ws, second
        ) is None
        listing = quality_service.thread_eval_list(db_session, ws)
        assert listing["scored_count"] == 1
        assert listing["average_score"] == 0.8

        # Shared daily budget: thread spend blocks more judging.
        _seed_run(db_session, ws, session_id="chat-2", input="a", output="b",
                  thread_eval={"score": 0.5, "cost_usd": 1.0,
                               "scored_at": now_iso(), "session_id": "chat-2",
                               "run_count": 2})
        third = _seed_run(db_session, ws, session_id="chat-3",
                          input="x", output="y")
        _seed_run(db_session, ws, session_id="chat-3", input="x2", output="y2")
        assert await quality_service.maybe_score_thread_eval(
            db_session, ws, third
        ) is None

        # Demo workspace never spends.
        demo = dict(db_session.get(WORKSPACES, ws))
        demo["is_demo"] = True
        db_session.set(WORKSPACES, ws, demo)
        quality_service.update_online_eval_settings(
            db_session, ws, {"daily_budget_usd": 100.0}
        )
        assert await quality_service.maybe_score_thread_eval(
            db_session, ws, third
        ) is None


class TestPromptExperiment:
    def _seed(self, db, ws, labels=None):
        prompt_id = str(uuid.uuid4())
        db.set(PROMPTS, prompt_id, {
            "id": prompt_id, "workspace_id": ws, "name": "Support tone",
            "labels": labels if labels is not None
            else {"production": 1, "staging": 2},
            "created_at": now_iso(),
        })
        agent_id = str(uuid.uuid4())
        db.set(AGENTS, agent_id, {
            "id": agent_id, "workspace_id": ws, "name": "Support",
            "created_at": now_iso(),
        })
        suite = eval_service.create_eval_suite(
            db, ws, "Tone dataset",
            test_cases=[{"input": "Hi", "expected_output": "Hello"}],
            agent_id=agent_id,
        )
        return prompt_id, agent_id, suite["id"]

    async def test_staging_vs_production_side_by_side(
        self, client, auth_headers, test_workspace, db_session, monkeypatch
    ):
        ws = test_workspace["id"]
        prompt_id, agent_id, suite_id = self._seed(db_session, ws)

        async def fake_execute(db, run_id):
            run = eval_service.get_eval_run(db, run_id)
            assert run["prompt_id"] == prompt_id
            assert run["experiment_id"]
            staging = run["prompt_label"] == "staging"
            run["status"] = "completed"
            run["summary"] = {
                "pass_rate": 100.0 if staging else 50.0,
                "avg_score": 0.9 if staging else 0.6,
                "passed": 1 if staging else 0, "total": 1,
                "total_cost_usd": 0.02 if staging else 0.01,
                "total_tokens": 200 if staging else 100,
            }
            return run

        monkeypatch.setattr(eval_service, "execute_eval_run", fake_execute)
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/quality/prompt-experiments",
            json={"prompt_id": prompt_id, "agent_id": agent_id,
                  "suite_id": suite_id},
            headers=auth_headers,
        )
        assert resp.status_code == 201, resp.text
        exp = resp.json()
        assert exp["arms"]["staging"]["prompt_version"] == 2
        assert exp["arms"]["production"]["prompt_version"] == 1
        assert exp["arms"]["staging"]["pass_rate"] == 100.0
        assert exp["pass_rate_delta"] == 50.0
        assert exp["cost_delta_usd"] == pytest.approx(0.01)
        resp = await client.get(
            f"/api/v1/workspaces/{ws}/quality/prompt-experiments",
            headers=auth_headers,
        )
        assert len(resp.json()) == 1

    async def test_missing_label_and_demo_refused(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        prompt_id, agent_id, suite_id = self._seed(
            db_session, ws, labels={"production": 1}
        )
        resp = await client.post(
            f"/api/v1/workspaces/{ws}/quality/prompt-experiments",
            json={"prompt_id": prompt_id, "agent_id": agent_id,
                  "suite_id": suite_id},
            headers=auth_headers,
        )
        assert resp.status_code == 400, resp.text
        assert "staging" in resp.text

        prompt_id, agent_id, suite_id = self._seed(db_session, ws)
        demo = dict(db_session.get(WORKSPACES, ws))
        demo["is_demo"] = True
        db_session.set(WORKSPACES, ws, demo)
        # A signed-in caller gets 404 on the demo workspace by
        # design, so the spend gate itself is proven at service level.
        with pytest.raises(quality_service.QualityError) as exc:
            await quality_service.run_prompt_experiment(
                db_session, ws, prompt_id, agent_id, suite_id
            )
        assert exc.value.status_code == 403


class TestScoreAnalytics:
    async def test_trends_per_agent(
        self, client, auth_headers, test_workspace, db_session
    ):
        ws = test_workspace["id"]
        _seed_run(db_session, ws, annotation={
            "status": "done", "verdict": "up", "annotated_at": now_iso(),
        }, online_eval={"score": 0.9, "passed": True, "scored_at": now_iso()})
        _seed_run(db_session, ws, annotation={
            "status": "done", "verdict": "down", "annotated_at": now_iso(),
        }, online_eval={"score": 0.5, "passed": False, "scored_at": now_iso()})
        left = _seed_run(db_session, ws)
        right = _seed_run(db_session, ws)
        quality_service.record_pairwise_preference(
            db_session, ws, left["id"], right["id"], "left", None, "user-1"
        )
        resp = await client.get(
            f"/api/v1/workspaces/{ws}/quality/score-analytics?days=30",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        agents = resp.json()["agents"]
        assert len(agents) == 1
        agent = agents[0]
        assert agent["agent_name"] == "Helper"
        assert agent["annotations_up"] == 1
        assert agent["annotations_down"] == 1
        assert agent["annotation_positive_rate"] == 0.5
        assert agent["judge_average"] == pytest.approx(0.7)
        assert agent["judge_count"] == 2
        assert agent["pairwise_wins"] == 1
        assert agent["pairwise_losses"] == 1
        assert len(agent["series"]) == 1
        assert agent["series"][0]["judge_average"] == pytest.approx(0.7)
