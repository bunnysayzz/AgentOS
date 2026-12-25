"""Deep UI test fixes #434 to #441 (v0.4.54).

Backend coverage here: eval suite delete with runs (#438). The
orchestrator error-surfacing tests live with the runner tests in
this file too once the run path is exercised end to end.
"""


async def _create_suite(client, headers, ws_id, name="QA suite"):
    resp = await client.post(
        f"/api/v1/workspaces/{ws_id}/evaluations/suites",
        json={"name": name},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestEvalSuiteDelete:
    async def test_delete_suite_removes_suite_and_runs(
        self, client, auth_headers, test_workspace
    ):
        ws = test_workspace["id"]
        suite = await _create_suite(client, auth_headers, ws)
        run = await client.post(
            f"/api/v1/workspaces/{ws}/evaluations/runs",
            json={"suite_id": suite["id"]},
            headers=auth_headers,
        )
        assert run.status_code == 200, run.text

        resp = await client.delete(
            f"/api/v1/workspaces/{ws}/evaluations/suites/{suite['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "deleted": True,
            "suite_id": suite["id"],
            "deleted_runs": 1,
        }

        listing = await client.get(
            f"/api/v1/workspaces/{ws}/evaluations/suites", headers=auth_headers
        )
        assert listing.json() == []
        runs = await client.get(
            f"/api/v1/workspaces/{ws}/evaluations/runs",
            params={"suite_id": suite["id"]},
            headers=auth_headers,
        )
        assert runs.json() == []

    async def test_delete_missing_suite_404(self, client, auth_headers, test_workspace):
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/evaluations/suites/nope",
            headers=auth_headers,
        )
        assert resp.status_code == 404

    async def test_delete_suite_other_workspace_not_deleted(
        self, client, auth_headers, second_user, test_workspace
    ):
        suite = await _create_suite(client, auth_headers, test_workspace["id"])
        other_ws = await client.post(
            "/api/v1/workspaces/",
            json={"name": "Other WS"},
            headers=second_user["auth_headers"],
        )
        resp = await client.delete(
            f"/api/v1/workspaces/{other_ws.json()['id']}/evaluations/suites/{suite['id']}",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 404
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/evaluations/suites",
            headers=auth_headers,
        )
        assert len(listing.json()) == 1


class TestOrchestratorErrorSurfacing:
    async def test_supervisor_team_error_becomes_orchestrator_error(self, monkeypatch):
        """#434: TeamRunError escaping run_team landed as generic 500."""
        from app.services import orchestrator_runner, supervisor_service

        async def boom(*args, **kwargs):
            raise supervisor_service.TeamRunError(
                "member agent 'API Runner' is paused"
            )

        monkeypatch.setattr(supervisor_service, "run_team", boom)
        orchestrator = {
            "id": "orch-1",
            "strategy": "supervisor",
            "supervisor_agent_id": "sup-1",
            "members": [],
        }
        try:
            await orchestrator_runner.run_orchestrator(
                None, orchestrator, "do the thing"
            )
        except orchestrator_runner.OrchestratorRunError as exc:
            assert "API Runner" in str(exc)
        else:
            raise AssertionError("expected OrchestratorRunError")

    async def test_supervisor_unexpected_error_carries_cause(self, monkeypatch):
        from app.services import orchestrator_runner, supervisor_service

        async def boom(*args, **kwargs):
            raise RuntimeError("LLM API key rejected (HTTP 401)")

        monkeypatch.setattr(supervisor_service, "run_team", boom)
        orchestrator = {
            "id": "orch-1",
            "strategy": "supervisor",
            "supervisor_agent_id": "sup-1",
            "members": [],
        }
        try:
            await orchestrator_runner.run_orchestrator(
                None, orchestrator, "do the thing"
            )
        except orchestrator_runner.OrchestratorRunError as exc:
            assert "HTTP 401" in str(exc)
        else:
            raise AssertionError("expected OrchestratorRunError")

    def test_all_members_failed_names_first_cause(self):
        from app.services.orchestrator_runner import _all_members_failed_error

        error = _all_members_failed_error([
            (
                {"agent_name": "API Runner"},
                {"status": "failed", "error": "LLM API key rejected (HTTP 401)"},
            )
        ])
        assert "API Runner" in error
        assert "HTTP 401" in error


class TestDeadKeyFallback:
    def test_dead_key_error_detection(self):
        from app.services.provider_metadata import is_dead_key_error

        assert is_dead_key_error("OpenAI rejected the API key (HTTP 401). Update the key")
        assert is_dead_key_error("Groq rejected the API key (HTTP 403).")
        assert not is_dead_key_error("Mistral hit a rate or quota limit (HTTP 429).")
        assert not is_dead_key_error("")

    def test_dead_key_member_not_retried(self):
        from app.services.agent_runtime import _is_all_providers_error

        assert _is_all_providers_error(
            "OpenAI rejected the API key (HTTP 401). Update the key on the Providers page"
        )

    def test_negative_per_agent_cap_rejected(self):
        import pytest
        from pydantic import ValidationError

        from app.api.budgets import BudgetUpdate

        with pytest.raises(ValidationError):
            BudgetUpdate(per_agent_limits={"agent-1": -5})
        with pytest.raises(ValidationError):
            BudgetUpdate(per_user_limits={"user-1": -1})
        assert BudgetUpdate(per_agent_limits={"agent-1": 5}).per_agent_limits == {"agent-1": 5}
