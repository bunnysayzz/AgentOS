"""Usecase proper: real tools, real nodes, linked eval/A-B, idempotent.

Regression for the Dec 24 audit: demo agents carried no tools, the
workflows were agent-only chains, the eval suite linked to nothing,
knowledge citations were switched off, and a second seed could not
converge an older demo workspace.
"""

import pytest
from httpx import AsyncClient

from app.core.collections import (
    AB_TESTS,
    AGENTS,
    EVAL_SUITES,
    TOOLS,
    WORKFLOWS,
    WORKSPACES,
)
from app.services import budget_service, demo_service
from app.services.execution_engine import run_tool

PUBLIC_BINDINGS = {
    "Code Reviewer": {"github-search", "write-code"},
    "Brief Writer": {"word-counter", "json-formatter"},
    "Research Analyst": {"web-search", "web-extract"},
}


def _agents(db, ws_id):
    return {
        a["name"]: a
        for a in db.query(AGENTS, "workspace_id", ws_id)
        if not a.get("deleted_at")
    }


def _tool_slugs(db, agent):
    slugs = set()
    for tool_id in agent.get("tool_ids") or []:
        row = db.get(TOOLS, str(tool_id))
        if row is not None:
            slugs.add(str(row.get("slug") or ""))
    return slugs


@pytest.mark.asyncio
async def test_demo_agents_carry_real_tools_and_knowledge(db_session):
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    ws_id = str(ws["id"])
    agents = _agents(db, ws_id)

    for name, expected in PUBLIC_BINDINGS.items():
        assert expected <= _tool_slugs(db, agents[name]), name
    support_slugs = _tool_slugs(db, agents["Support Hero"])
    assert any(s.startswith("search-knowledge-base") for s in support_slugs)
    assert any(s.startswith("get-order-status") for s in support_slugs)
    for name in ("Support Hero", "Research Analyst"):
        assert (agents[name].get("config") or {}).get("knowledge_enabled") is True
    # Slack Notify is a workflow node behind approval, never an
    # agent tool a chat could fire.
    for agent in agents.values():
        assert not any(
            s.startswith("slack-notify") for s in _tool_slugs(db, agent)
        )

    # The local builtin tools really execute with the bound rows.
    brief_tools = {
        str(db.get(TOOLS, str(t)).get("slug")): db.get(TOOLS, str(t))
        for t in agents["Brief Writer"]["tool_ids"]
    }
    output, _ = await run_tool(
        db, brief_tools["word-counter"],
        params={"text": "one two three four"}, workspace_id=ws_id,
    )
    assert output["ok"] is True, output
    output, _ = await run_tool(
        db, brief_tools["json-formatter"],
        params={"text": '{"a": 1}'}, workspace_id=ws_id,
    )
    assert output["ok"] is True, output
    code_tools = {
        str(db.get(TOOLS, str(t)).get("slug")): db.get(TOOLS, str(t))
        for t in agents["Code Reviewer"]["tool_ids"]
    }
    output, _ = await run_tool(
        db, code_tools["write-code"],
        params={
            "filename": "usecase-check.py",
            "content": "print('hello')\n",
            "language": "python",
        },
        workspace_id=ws_id,
    )
    assert output["ok"] is True, output


@pytest.mark.asyncio
async def test_support_triage_is_a_real_ticket_flow(db_session):
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    ws_id = str(ws["id"])
    workflows = {
        w["name"]: w for w in db.query(WORKFLOWS, "workspace_id", ws_id)
    }
    triage = workflows["Support Triage"]
    dag = triage["dag_definition"]
    types = {n["id"]: n["type"] for n in dag["nodes"]}
    assert types["kb_search"] == "tool"
    assert types["order_status"] == "tool"
    assert types["order_found"] == "condition"
    assert types["approve"] == "approval"
    assert types["slack_notify"] == "tool"
    edges = {(e["source"], e["target"]) for e in dag["edges"]}
    assert ("approve", "slack_notify") in edges
    assert ("order_status", "order_found") in edges
    assert triage["trigger_config"]["sample_input"]["order_id"] == "ORD-1234"

    research = workflows["Research Brief"]["dag_definition"]
    assert {n["type"] for n in research["nodes"]} >= {"tool", "agent"}
    digest = workflows["Weekly Digest"]
    assert digest["trigger_type"] == "schedule"
    assert digest["schedule_cron"] == "0 9 * * 1"
    assert digest["schedule_timezone"] == "Asia/Kolkata"

    # Budget cap is real and hard.
    budget = budget_service.get_budget_settings(db, ws_id)
    assert budget["hard_limit"] is True
    assert budget["monthly_limit_usd"]
    assert budget["daily_limit_usd"]


@pytest.mark.asyncio
async def test_eval_and_ab_are_linked(db_session):
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    ws_id = str(ws["id"])
    agents = _agents(db, ws_id)
    suites = db.query(EVAL_SUITES, "workspace_id", ws_id)
    assert len(suites) == 2
    support_suite = next(s for s in suites if s.get("name") == "Support Hero quality")
    assert str(support_suite.get("agent_id")) == str(agents["Support Hero"]["id"])
    cases = support_suite.get("test_cases") or []
    assert any(c.get("expected_tools") for c in cases)
    tests = db.query(AB_TESTS, "workspace_id", ws_id)
    assert len(tests) == 1
    assert tests[0].get("prompt_id")
    from app.core.collections import AB_VARIANTS

    variants = db.query(AB_VARIANTS, "test_id", str(tests[0]["id"]))
    assert len(variants) == 2


@pytest.mark.asyncio
async def test_seed_is_idempotent_and_converges_old_demo(db_session):
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    ws_id = str(ws["id"])

    # Simulate the pre-usecase demo: strip bindings, knowledge,
    # links and the real-node DAG, drop the presets version.
    for agent in _agents(db, ws_id).values():
        agent["tool_ids"] = []
        config = dict(agent.get("config") or {})
        config.pop("knowledge_enabled", None)
        agent["config"] = config
        db.set(AGENTS, agent["id"], dict(agent))
    for suite in db.query(EVAL_SUITES, "workspace_id", ws_id):
        suite.pop("agent_id", None)
        db.set(EVAL_SUITES, suite["id"], dict(suite))
    for row in db.query(WORKFLOWS, "workspace_id", ws_id):
        if row["name"] == "Support Triage":
            row["dag_definition"] = {"nodes": [], "edges": []}
            db.set(WORKFLOWS, row["id"], dict(row))
        if row["name"] == "Weekly Digest":
            row["trigger_type"] = "manual"
            row["schedule_cron"] = None
            db.set(WORKFLOWS, row["id"], dict(row))
    stored = db.get(WORKSPACES, ws_id)
    stored.pop("demo_presets_version", None)
    db.set(WORKSPACES, ws_id, dict(stored))

    await demo_service.seed_public_content(db)
    agents = _agents(db, ws_id)
    for name, expected in PUBLIC_BINDINGS.items():
        assert expected <= _tool_slugs(db, agents[name]), name
    suite = db.query(EVAL_SUITES, "workspace_id", ws_id)[0]
    assert str(suite.get("agent_id")) == str(agents["Support Hero"]["id"])
    triage = next(
        w for w in db.query(WORKFLOWS, "workspace_id", ws_id)
        if w["name"] == "Support Triage"
    )
    assert any(n["type"] == "approval" for n in triage["dag_definition"]["nodes"])

    # Second refresh: nothing created, nothing duplicated.
    again = await demo_service.seed_public_content(db)
    assert not again.get("presets_refreshed")
    assert len(db.query(EVAL_SUITES, "workspace_id", ws_id)) == 2
    assert len(db.query(AB_TESTS, "workspace_id", ws_id)) == 1
    assert len(_agents(db, ws_id)) == 9


@pytest.mark.asyncio
async def test_eval_run_defaults_to_linked_agent(
    client: AsyncClient, auth_headers: dict, test_workspace: dict
):
    ws_id = test_workspace["id"]
    agent = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents",
        json={"name": "Linked Agent"},
        headers=auth_headers,
    )
    assert agent.status_code == 201, agent.text
    suite = await client.post(
        f"/api/v1/workspaces/{ws_id}/evaluations/suites",
        json={
            "name": "Linked suite",
            "agent_id": agent.json()["id"],
            "test_cases": [{"input": "hi", "expected_output": "hello"}],
        },
        headers=auth_headers,
    )
    assert suite.status_code == 200, suite.text
    assert suite.json()["agent_id"] == agent.json()["id"]
    run = await client.post(
        f"/api/v1/workspaces/{ws_id}/evaluations/runs",
        json={"suite_id": suite.json()["id"]},
        headers=auth_headers,
    )
    # The run is accepted against the linked agent without the
    # caller naming one; execution itself is covered elsewhere.
    assert run.status_code in (200, 201), run.text
    assert run.json()["agent_id"] == agent.json()["id"]


@pytest.mark.asyncio
async def test_template_one_click_binds_real_tools(
    client: AsyncClient, auth_headers: dict, test_workspace: dict, db_session
):
    ws_id = test_workspace["id"]
    templates = await client.get(
        "/api/v1/templates", headers=auth_headers
    )
    assert templates.status_code == 200, templates.text
    reviewer = next(t for t in templates.json() if t["id"] == "code-reviewer")
    assert reviewer["tool_slugs"] == ["github-search", "write-code"]

    created = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents/from-template",
        json={"template_id": "code-reviewer"},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    agent = db_session.get(AGENTS, created.json()["id"])
    assert {"github-search", "write-code"} <= _tool_slugs(db_session, agent)

    research = await client.post(
        f"/api/v1/workspaces/{ws_id}/agents/from-template",
        json={"template_id": "research-agent"},
        headers=auth_headers,
    )
    assert research.status_code == 201, research.text
    agent = db_session.get(AGENTS, research.json()["id"])
    assert {"web-search", "web-extract"} <= _tool_slugs(db_session, agent)
    assert (agent.get("config") or {}).get("knowledge_enabled") is True


@pytest.mark.asyncio
async def test_all_four_preset_agents_seed_active(db_session):
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    agents = _agents(db, str(ws["id"]))
    assert {
        "Support Hero", "Brief Writer", "Research Analyst", "Code Reviewer",
    } <= set(agents)
    assert len(agents) == 9
    for name, agent in agents.items():
        assert agent["status"] == "active", name


@pytest.mark.asyncio
async def test_backfill_activates_draft_presets_only(db_session):
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    ws_id = str(ws["id"])
    agents = _agents(db, ws_id)
    # Pre-fix seed state: Code Reviewer stuck in draft. A paused
    # preset and a draft non-preset agent were set that way on
    # purpose and must stay.
    reviewer = agents["Code Reviewer"]
    reviewer["status"] = "draft"
    db.set(AGENTS, reviewer["id"], dict(reviewer))
    brief = agents["Brief Writer"]
    brief["status"] = "paused"
    db.set(AGENTS, brief["id"], dict(brief))
    from app.core.db import stamp

    custom = stamp({
        "workspace_id": ws_id, "name": "My Own Agent", "status": "draft",
        "model_provider": "openai", "model_name": "gpt-4o",
    })
    db.add(AGENTS, custom)
    stored = db.get(WORKSPACES, ws_id)
    stored["demo_presets_version"] = demo_service.DEMO_PRESETS_VERSION - 1
    db.set(WORKSPACES, ws_id, dict(stored))

    created = await demo_service._backfill_demo_presets(db, stored)

    agents = _agents(db, ws_id)
    assert agents["Code Reviewer"]["status"] == "active"
    assert "agent-active:Code Reviewer" in created
    assert agents["Brief Writer"]["status"] == "paused"
    assert agents["My Own Agent"]["status"] == "draft"
