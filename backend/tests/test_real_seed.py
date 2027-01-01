"""Tests for real seed content, the public-list validation skip, and /config.js.

Covers the demo seeder extension (real agents, workflows, public tools
and prompts, gallery publishing, eval suite, A/B test, budget, IaC
artifact), the repair helper for the legacy bad public tool row, and the
runtime Firebase config endpoint.
"""

from pathlib import Path

import uuid

import pytest
import yaml
from httpx import AsyncClient

from app.core.db import FirestoreDB
from app.schemas.tool import ToolResponse
from app.services import ab_testing, budget_service, demo_service, eval_service
from app.services import tool_service

BAD_TOOL_ROW = {
    "id": "not-a-uuid",
    "workspace_id": "also-not-a-uuid",
    "name": "Legacy Broken Tool",
    "slug": "legacy-broken-tool",
    "description": "A legacy row written before the schema was strict.",
    "tool_type": "builtin",
    "auth_type": "none",
    "is_public": True,
    "is_active": True,
}


@pytest.mark.asyncio
async def test_seed_demo_creates_real_content(client: AsyncClient, auth_headers: dict):
    """The demo workspace now has real agents, workflows, gallery, eval, AB, budget, IaC."""
    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    assert resp.status_code == 201, resp.text
    ws_id = resp.json()["id"]

    agents = await client.get(f"/api/v1/workspaces/{ws_id}/agents", headers=auth_headers)
    agent_names = [a["name"] for a in agents.json()]
    assert agent_names.count("Support Hero") == 1
    for name in ("Support Hero", "Brief Writer", "Research Analyst", "Code Reviewer"):
        assert name in agent_names
    research = next(a for a in agents.json() if a["name"] == "Research Analyst")
    assert research["model_provider"] == "agentrouter"
    assert research["model_name"] == "deepseek/deepseek-v4-flash"

    workflows = await client.get(f"/api/v1/workspaces/{ws_id}/workflows", headers=auth_headers)
    workflow_names = [w["name"] for w in workflows.json()]
    for name in ("Support Triage", "Research Brief", "Weekly Digest"):
        assert name in workflow_names

    # Gallery: the two flagship agents are published and listed publicly.
    gallery = await client.get("/api/v1/gallery")
    assert gallery.status_code == 200, gallery.text
    gallery_names = [g["name"] for g in gallery.json()]
    assert "Support Hero" in gallery_names
    assert "Research Analyst" in gallery_names

    # Public tools and prompts, no sign-in needed.
    tools = await client.get("/api/v1/tools/public")
    assert tools.status_code == 200, tools.text
    tool_slugs = [t["slug"] for t in tools.json()]
    for slug in ("web-search", "calculator", "current-datetime"):
        assert slug in tool_slugs
    for tool in tools.json():
        ToolResponse.model_validate(tool)

    prompts = await client.get("/api/v1/prompts/public")
    assert prompts.status_code == 200, prompts.text
    prompt_slugs = [p["slug"] for p in prompts.json()]
    for slug in ("support-reply-public", "meeting-notes-to-actions", "explain-like-i-am-five"):
        assert slug in prompt_slugs

    # Evaluation suite with real cases, A/B test with two variants, budget, IaC artifact.
    suites = await client.get(
        f"/api/v1/workspaces/{ws_id}/evaluations/suites", headers=auth_headers
    )
    assert suites.status_code == 200, suites.text
    assert len(suites.json()) == 2
    assert max(len(s["test_cases"]) for s in suites.json()) >= 8

    ab_tests = await client.get(
        f"/api/v1/workspaces/{ws_id}/ab-tests", headers=auth_headers
    )
    assert ab_tests.status_code == 200, ab_tests.text
    assert len(ab_tests.json()) == 1

    artifacts = await client.get(
        f"/api/v1/workspaces/{ws_id}/artifacts", headers=auth_headers
    )
    assert artifacts.status_code == 200, artifacts.text
    assert any(a["name"] == "demo-workspace-iac.yaml" for a in artifacts.json())


@pytest.mark.asyncio
async def test_seed_demo_budget_and_ab_variants(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    """Budget values and A/B variants are real, not placeholders."""
    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    ws_id = resp.json()["id"]

    budget = budget_service.get_budget_settings(db_session, ws_id)
    assert budget["monthly_limit_usd"] == 25.0
    assert budget["daily_limit_usd"] == 5.0
    assert budget["alert_threshold_pct"] == 80

    tests = ab_testing.list_ab_tests(db_session, ws_id)
    assert len(tests) == 1
    variants = ab_testing.list_variants(db_session, tests[0]["id"])
    assert len(variants) == 2
    assert variants[0]["is_control"] is True
    assert "warm" in variants[0]["name"].lower()

    suites = eval_service.list_eval_suites(db_session, ws_id)
    assert suites[0]["test_cases"][0]["criteria"]


@pytest.mark.asyncio
async def test_public_tools_list_skips_bad_row(client: AsyncClient, db_session: FirestoreDB):
    """One legacy bad row must not 500 /tools/public; good rows still list."""
    await demo_service.seed_public_content(db_session)
    db_session.set("tools", BAD_TOOL_ROW["id"], dict(BAD_TOOL_ROW))

    resp = await client.get("/api/v1/tools/public")
    assert resp.status_code == 200, resp.text
    slugs = [t["slug"] for t in resp.json()]
    assert "web-search" in slugs
    assert "legacy-broken-tool" not in slugs


@pytest.mark.asyncio
async def test_repair_public_tool_rows(db_session: FirestoreDB):
    """Dry run reports without writing; apply fixes the row in place."""
    db_session.set("tools", BAD_TOOL_ROW["id"], dict(BAD_TOOL_ROW))

    dry = tool_service.repair_public_tool_rows(db_session, dry_run=True)
    assert dry["checked"] == 1
    assert dry["repaired"] == 1
    assert dry["rows"][0]["slug"] == "legacy-broken-tool"
    # Dry run wrote nothing: the row still fails validation.
    with pytest.raises(Exception):
        ToolResponse.model_validate(db_session.get("tools", BAD_TOOL_ROW["id"]))

    applied = tool_service.repair_public_tool_rows(db_session, dry_run=False)
    assert applied["repaired"] == 1
    fixed_id = applied["rows"][0]["new_id"]
    fixed = db_session.get("tools", fixed_id)
    assert fixed is not None
    assert db_session.get("tools", BAD_TOOL_ROW["id"]) is None
    ToolResponse.model_validate(fixed)
    assert fixed["source"] == "builtin"
    assert fixed["version"] == 1
    assert fixed["workspace_id"] is None


@pytest.mark.asyncio
async def test_seed_public_content_is_idempotent(db_session: FirestoreDB):
    """Seeding public content twice creates nothing the second time."""
    first = await demo_service.seed_public_content(db_session)
    assert len(first["tools_created"]) == 10
    assert len(first["prompts_created"]) == 6
    second = await demo_service.seed_public_content(db_session)
    assert second["tools_created"] == []
    assert second["prompts_created"] == []


@pytest.mark.asyncio
async def test_seed_heals_stale_public_tool_rows(db_session: FirestoreDB):
    """A soft-deleted or invalid public tool row no longer blocks the seed.

    Regression for live: Web Search shipped in code but never appeared
    in the Tools tab because a stale row held its slug while failing
    validation (or sitting soft-deleted), so the seed skipped it and
    the lists dropped it.
    """
    await demo_service.seed_public_content(db_session)
    row = await tool_service.get_tool_by_slug(db_session, "web-search")
    assert row is not None
    row["deleted_at"] = "2026-12-08T10:00:00+00:00"
    db_session.set("tools", row["id"], dict(row))
    assert await tool_service.get_tool_by_slug(db_session, "web-search") is None
    calc = await tool_service.get_tool_by_slug(db_session, "calculator")
    del calc["version"]
    db_session.set("tools", calc["id"], dict(calc))

    created = await demo_service.seed_public_content(db_session)
    assert "web-search" in created["tools_created"]
    assert "calculator" in (created.get("tools_repaired") or [])

    healed = await tool_service.get_tool_by_slug(db_session, "web-search")
    assert healed is not None
    assert not healed.get("deleted_at")
    fixed_calc = await tool_service.get_tool_by_slug(db_session, "calculator")
    assert fixed_calc is not None
    assert fixed_calc.get("version") == 1
    # No stale duplicate lingers behind the fresh row.
    rows = db_session.query("tools", "slug", "web-search")
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_seed_moves_workspace_squatter_aside(db_session: FirestoreDB):
    """A workspace tool squatting a public slug moves aside for the public row.

    Regression for live: a workspace-scoped row held slug "web-search",
    so the seed skipped the public row while the public list never showed
    it. Renaming keeps the squatter's id, so agents bound to it keep working.
    """
    squatter_id = str(uuid.uuid4())
    ws_id = str(uuid.uuid4())
    db_session.set("tools", squatter_id, {
        "id": squatter_id,
        "workspace_id": ws_id,
        "name": "Web Search",
        "slug": "web-search",
        "description": "Workspace copy of web search.",
        "tool_type": "custom",
        "source": "https://example.com/search",
        "schema_definition": {"type": "object", "properties": {"query": {"type": "string"}}},
        "auth_type": "none",
        "is_public": False,
        "is_active": True,
        "version": 1,
        "created_at": "2026-12-08T10:00:00+00:00",
        "updated_at": "2026-12-08T10:00:00+00:00",
    })
    created = await demo_service.seed_public_content(db_session)
    assert "web-search" in created["tools_created"]
    renamed = created.get("tools_renamed") or []
    assert len(renamed) == 1
    assert renamed[0]["slug"] == "web-search"
    assert renamed[0]["id"] == squatter_id
    squatter = db_session.get("tools", squatter_id)
    assert squatter is not None
    assert squatter["slug"] == renamed[0]["new_slug"]
    assert squatter["slug"] != "web-search"
    assert squatter["slug"].startswith("web-search-ws-")
    public = await tool_service.get_tool_by_slug(db_session, "web-search")
    assert public is not None
    assert public["is_public"] is True
    assert public["id"] != squatter_id


@pytest.mark.asyncio
async def test_config_js_serves_runtime_values_without_secrets(
    client: AsyncClient, monkeypatch
):
    """GET /config.js returns public Firebase values and never secrets."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "VITE_FIREBASE_API_KEY", "runtime-key-123")
    monkeypatch.setattr(settings, "VITE_FIREBASE_PROJECT_ID", "runtime-project")

    resp = await client.get("/config.js")
    assert resp.status_code == 200, resp.text
    assert "application/javascript" in resp.headers["content-type"]
    assert resp.text.startswith("window.__AGENTOS_ENV__ = ")
    assert "runtime-key-123" in resp.text
    assert "runtime-project" in resp.text
    for secret_name in ("SECRET_KEY", "ENCRYPTION_KEY", "AGENTROUTER_API_KEY", "SERVICE_ACCOUNT"):
        assert secret_name not in resp.text


@pytest.mark.asyncio
async def test_iac_example_file_imports_cleanly(
    client: AsyncClient, auth_headers: dict, db_session: FirestoreDB
):
    """examples/support-triage-iac.yaml dry-run imports 1 of each resource."""
    manifest = yaml.safe_load(
        (Path(__file__).parents[2] / "examples" / "support-triage-iac.yaml").read_text()
    )
    assert manifest["agentos_version"] == "1.0"

    resp = await client.post("/api/v1/demo/seed", headers=auth_headers)
    ws_id = resp.json()["id"]
    imported = await client.post(
        f"/api/v1/workspaces/{ws_id}/iac/import",
        json={"manifest": manifest, "dry_run": True},
        headers=auth_headers,
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["would_import"] == {
        "agents": 1,
        "workflows": 1,
        "prompts": 1,
        "tools": 1,
    }
