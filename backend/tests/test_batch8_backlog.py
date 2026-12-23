"""Batch 8: output schema save validation, typed state variables,
answer receipts, skill from success."""

import asyncio

import pytest

from app.core.collections import AGENTS, RUNS, TOOLS
from app.core.db import SQLiteDB, stamp
from app.schemas.agent import AgentCreate, AgentUpdate
from app.services import agent_service, guardrails, run_store, skill_service
from app.services import workflow_service
from app.services.execution_engine import _run_workflow_transform

WS = "11111111-1111-1111-1111-111111111111"
AGENT = "22222222-2222-2222-2222-222222222222"
RUN = "33333333-3333-3333-3333-333333333333"


def _db(tmp_path):
    return SQLiteDB(path=str(tmp_path / "batch8.db"))


class TestOutputSchemaDefinition:
    def test_valid_schema_passes(self):
        schema = {
            "type": "object",
            "required": ["answer"],
            "properties": {"answer": {"type": "string", "minLength": 1}},
        }
        assert guardrails.validate_output_schema_definition(schema) == []

    def test_bad_type_and_required_named(self):
        problems = guardrails.validate_output_schema_definition(
            {"type": "date", "required": "answer"}
        )
        assert any("output_schema.type" in p for p in problems)
        assert any("output_schema.required" in p for p in problems)

    def test_nested_property_checked(self):
        problems = guardrails.validate_output_schema_definition(
            {"type": "object", "properties": {"n": {"type": "nope"}}}
        )
        assert any("properties.n.type" in p for p in problems)

    def test_agent_create_rejects_broken_schema(self, tmp_path):
        db = _db(tmp_path)
        with pytest.raises(agent_service.AgentError, match="Invalid output schema"):
            asyncio.run(agent_service.create_agent(db, WS, AgentCreate(
                name="Bad schema",
                config={"guardrails": {"output_schema": {"type": "date"}}},
            )))

    def test_agent_update_rejects_bad_retries(self, tmp_path):
        db = _db(tmp_path)
        agent = asyncio.run(agent_service.create_agent(
            db, WS, AgentCreate(name="Fine")
        ))
        with pytest.raises(agent_service.AgentError, match="output_max_retries"):
            asyncio.run(agent_service.update_agent(db, agent, AgentUpdate(
                config={"guardrails": {
                    "output_schema": {"type": "object"},
                    "output_max_retries": 99,
                }},
            )))

    def test_agent_create_accepts_good_schema(self, tmp_path):
        db = _db(tmp_path)
        agent = asyncio.run(agent_service.create_agent(db, WS, AgentCreate(
            name="Good schema",
            config={"guardrails": {
                "output_schema": {"type": "object", "required": ["answer"]},
                "output_max_retries": 1,
            }},
        )))
        assert agent["config"]["guardrails"]["output_max_retries"] == 1


class TestTypedState:
    def test_coerce_number_and_boolean_strings(self):
        assert workflow_service.coerce_state_value("count", "number", "42") == (
            True, 42, None)
        assert workflow_service.coerce_state_value("count", "number", "4.5")[1] == 4.5
        assert workflow_service.coerce_state_value("flag", "boolean", "true") == (
            True, True, None)

    def test_mismatch_names_key_and_type(self):
        ok, _value, error = workflow_service.coerce_state_value(
            "count", "number", "many")
        assert not ok
        assert "'count'" in error and "number" in error

    def test_bool_is_not_a_number(self):
        ok, _value, _error = workflow_service.coerce_state_value(
            "count", "number", True)
        assert not ok

    def test_json_needs_structure(self):
        assert workflow_service.coerce_state_value(
            "payload", "json", '{"a": 1}')[1] == {"a": 1}
        assert not workflow_service.coerce_state_value(
            "payload", "json", "plain text")[0]
        assert workflow_service.coerce_state_value(
            "payload", "json", [1, 2])[0]

    def test_json_type_valid_in_dag(self):
        dag = {
            "nodes": [{"id": "t1", "type": "transform", "name": "T",
                       "config": {"fields": [{"key": "p", "value": "{}"}]}}],
            "edges": [{"source": "trigger", "target": "t1"}],
            "state_keys": [{"key": "p", "type": "json"}],
        }
        assert workflow_service.validate_dag(dag) == []

    def _transform(self, db, fields, state_keys):
        execution = {
            "id": "exec-1",
            "input_data": {},
            "run_definition": {"dag_definition": {"state_keys": state_keys}},
        }
        node = {"id": "t1", "type": "transform", "name": "T",
                "config": {"fields": fields}}
        context = {"state": {}}
        out = asyncio.run(_run_workflow_transform(
            db, execution, node, context, {}))
        return out, context

    def test_transform_coerces_typed_write(self, tmp_path):
        out, context = self._transform(
            _db(tmp_path),
            [{"key": "count", "value": "42"}],
            [{"key": "count", "type": "number"}],
        )
        assert context["state"]["count"] == 42
        assert out["count"] == 42

    def test_transform_rejects_mismatched_write(self, tmp_path):
        with pytest.raises(ValueError, match="declared number"):
            self._transform(
                _db(tmp_path),
                [{"key": "count", "value": "many"}],
                [{"key": "count", "type": "number"}],
            )


class TestReceipts:
    def _run(self, **extra):
        run = {
            "id": RUN, "workspace_id": WS, "agent_id": AGENT,
            "status": "completed", "output": "done",
            "prompt_tokens": 10, "completion_tokens": 5,
            "total_tokens": 15, "cost_usd": 0.001, "duration_ms": 1200,
            "citations": [{"n": 1, "document_name": "Guide",
                           "excerpt": "text"}],
            "output_validation": {"checked": True, "valid": True,
                                  "problems": [], "retries": 1},
        }
        run.update(extra)
        return run

    def test_receipts_from_stored_trace(self):
        steps = [
            {"seq": 1, "kind": "model", "status": "completed",
             "model": "mistral-large", "provider": "mistral"},
            {"seq": 2, "kind": "tool", "status": "completed",
             "tool_name": "web-search", "duration_ms": 300},
        ]
        payload = run_store.public_run(self._run(), steps)
        receipts = payload["receipts"]
        assert receipts["model"] == "mistral-large"
        assert receipts["tools_used"] == [{
            "tool": "web-search", "status": "completed",
            "seq": 2, "duration_ms": 300,
        }]
        assert receipts["citations"][0]["document_name"] == "Guide"
        assert receipts["total_tokens"] == 15
        assert receipts["output_validation"]["valid"] is True
        assert payload["citations"][0]["n"] == 1

    def test_missing_fields_stay_none_not_invented(self):
        run = self._run(prompt_tokens=None, completion_tokens=None,
                        total_tokens=None, cost_usd=None,
                        duration_ms=None, citations=None,
                        output_validation=None)
        receipts = run_store.public_run(run, [])["receipts"]
        assert receipts["model"] is None
        assert receipts["total_tokens"] is None
        assert receipts["cost_usd"] is None
        assert receipts["citations"] is None
        assert receipts["tools_used"] == []

    def test_guest_redaction_hides_citations(self):
        payload = run_store.public_run(
            self._run(), [], redact_content=True)
        assert payload["citations"] is None
        assert payload["receipts"]["citations"] is None
        # Showcase numbers stay for guests.
        assert payload["receipts"]["total_tokens"] == 15


class TestSkillFromSuccess:
    def _seed(self, db, status="completed"):
        agent = stamp({
            "id": AGENT, "workspace_id": WS, "name": "Researcher",
            "description": "Finds things",
            "system_prompt": "Use {{secret.api_key}} carefully. Research well.",
            "model_provider": "mistral", "model_name": "mistral-large",
            "temperature": 0.4, "max_tokens": 2048,
            "tool_ids": ["44444444-4444-4444-4444-444444444444"],
            "config": {
                "memory_mode": "workspace",
                "injected_secrets": ["secret-1"],
                "guardrails": {"approval_mode": "destructive",
                               "api_key": "sk-live-should-not-copy"},
            },
            "status": "active", "version": 3,
        })
        db.add(AGENTS, agent)
        db.add(TOOLS, stamp({
            "id": "44444444-4444-4444-4444-444444444444", "workspace_id": WS, "name": "Search",
            "slug": "search", "tool_type": "builtin", "parameters": {},
            "is_active": True, "source": "builtin", "version": 1,
        }))
        run = stamp({
            "id": RUN, "workspace_id": WS, "agent_id": AGENT,
            "status": status, "input": "Find the pricing page",
            "output": "Found it",
        })
        db.add(RUNS, run)
        return agent, run

    def test_create_list_and_reuse(self, tmp_path):
        db = _db(tmp_path)
        self._seed(db)
        skill = skill_service.create_skill_from_run(db, WS, RUN)
        assert skill["name"] == "Researcher skill"
        assert skill["example_input"] == "Find the pricing page"
        assert skill["tool_ids"] == ["44444444-4444-4444-4444-444444444444"]
        # Secrets stripped, never copied.
        assert "injected_secrets" not in skill["config"]
        assert "api_key" not in skill["config"]["guardrails"]
        assert "sk-live" not in str(skill)
        assert "{{secret" not in skill["system_prompt"]
        assert skill_service.list_skills(db, WS)[0]["id"] == skill["id"]

        agent = asyncio.run(
            skill_service.create_agent_from_skill(db, WS, skill["id"]))
        assert agent["name"] == "Researcher skill"
        assert agent["model_name"] == "mistral-large"
        assert agent["tool_ids"] == ["44444444-4444-4444-4444-444444444444"]
        assert agent["config"]["memory_mode"] == "workspace"

    def test_only_completed_runs(self, tmp_path):
        db = _db(tmp_path)
        self._seed(db, status="failed")
        with pytest.raises(skill_service.SkillError, match="completed"):
            skill_service.create_skill_from_run(db, WS, RUN)

    def test_other_workspace_run_is_not_found(self, tmp_path):
        db = _db(tmp_path)
        self._seed(db)
        with pytest.raises(skill_service.SkillError, match="not found"):
            skill_service.create_skill_from_run(
                db, "99999999-9999-9999-9999-999999999999", RUN)

    def test_delete(self, tmp_path):
        db = _db(tmp_path)
        self._seed(db)
        skill = skill_service.create_skill_from_run(db, WS, RUN)
        assert skill_service.delete_skill(db, WS, skill["id"])
        assert skill_service.list_skills(db, WS) == []
        assert not skill_service.delete_skill(db, WS, skill["id"])
