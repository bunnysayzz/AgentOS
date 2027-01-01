"""Demo preset completeness: everything prebuilt, guest safe.

Regression: the guest demo had agents, 3 workflows, prompts, tools,
memory and one artifact, but no agent teams, no orchestrators, no
knowledge documents and no MCP example, so whole pages sat empty for
guests. The seed now builds all of it, backfills demo workspaces that
were seeded before the presets existed, and keeps every guest surface
read only: the MCP example is disabled with no secret, connectors
stay disconnected with no fake credentials, and workflow nodes are
agent only so a run never needs an external write.
"""

import pytest
from httpx import AsyncClient

from app.core.collections import (
    AGENT_TEAMS,
    ARTIFACTS,
    CUSTOM_MCP_SERVERS,
    KNOWLEDGE_CHUNKS,
    KNOWLEDGE_DOCUMENTS,
    MEMORY,
    ORCHESTRATORS,
    WORKFLOWS,
    WORKSPACES,
)
from app.services import demo_service

EXPECTED_WORKFLOWS = {
    "Support Triage", "Research Brief", "Weekly Digest",
    "Code Review Pipeline", "Content Pipeline", "Incident Escalation",
    "Data Insight", "Content Campaign", "Meeting to Actions",
    "Sales Outreach Draft",
}
EXPECTED_TEAMS = {"Support Squad", "Delivery Squad", "Content Squad", "Data Squad"}
EXPECTED_ORCHESTRATORS = {
    "Research to Brief Orchestrator", "Incident Response Orchestrator",
    "Customer Support Desk",
}
EXPECTED_DOCS = {
    "Support Playbook", "Refund and VIP Policy", "Incident Runbook",
    "Product FAQ", "Shipping and Returns", "Billing Guide",
    "Support Desk Guide",
}


async def _demo(client: AsyncClient) -> dict:
    resp = await client.get("/api/v1/demo/workspace")
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_guest_demo_is_complete_and_read_only(client: AsyncClient):
    demo = await _demo(client)
    ws_id = demo["id"]
    counts = demo["counts"]
    assert counts["agents"] == 9
    assert counts["workflows"] == 10
    assert counts["agent_teams"] == 4
    assert counts["orchestrators"] == 3
    assert counts["knowledge_documents"] == 7
    assert counts["mcp_servers"] == 1
    assert counts["connector_connections"] == 0
    assert counts["eval_suites"] == 2
    assert counts["schedules"] == 2
    assert counts["prompts"] >= 15
    support = next(a for a in demo["published_agents"] if a["name"] == "Support Hero")
    assert any("ORD-1234" in sample for sample in support["try_samples"])
    assert counts["memory_entries"] >= 6
    assert counts["artifacts"] >= 3

    workflows = await client.get(f"/api/v1/workspaces/{ws_id}/workflows")
    assert workflows.status_code == 200, workflows.text
    by_name = {w["name"]: w for w in workflows.json()}
    assert set(by_name) == EXPECTED_WORKFLOWS
    for name in ("Code Review Pipeline", "Content Pipeline", "Incident Escalation"):
        nodes = by_name[name]["dag_definition"]["nodes"]
        assert len(nodes) >= 3, name
        # Agent nodes only: no webhook or connector node a guest run
        # would need credentials for.
        assert all(n["type"] == "agent" for n in nodes), name
        assert all(len(n["config"]["prompt"]) > 350 for n in nodes), name

    teams = await client.get(f"/api/v1/workspaces/{ws_id}/teams")
    assert teams.status_code == 200, teams.text
    team_rows = teams.json()["teams"]
    assert {t["name"] for t in team_rows} == EXPECTED_TEAMS
    for team in team_rows:
        assert team["supervisor_agent_id"]
        assert len(team["members"]) >= 2
        assert all(m["role"] and m["description"] for m in team["members"])
        assert team["supervisor_agent_id"] not in {
            m["agent_id"] for m in team["members"]
        }

    orchestrators = await client.get(f"/api/v1/workspaces/{ws_id}/orchestrators")
    assert orchestrators.status_code == 200, orchestrators.text
    orch_rows = orchestrators.json()["orchestrators"]
    assert {o["name"] for o in orch_rows} == EXPECTED_ORCHESTRATORS
    assert {o["strategy"] for o in orch_rows} == {"sequential", "parallel"}
    for orch in orch_rows:
        assert len(orch["members"]) >= 3
        assert all(m["role"] and m["description"] for m in orch["members"])

    docs = await client.get(f"/api/v1/workspaces/{ws_id}/knowledge/documents")
    assert docs.status_code == 200, docs.text
    assert {d["name"] for d in docs.json()["documents"]} == EXPECTED_DOCS
    search = await client.get(
        f"/api/v1/workspaces/{ws_id}/knowledge/search",
        params={"q": "refund business days"},
    )
    assert search.status_code == 200, search.text
    assert search.json()["sufficient"] is True
    assert search.json()["citations"]

    mcp = await client.get(f"/api/v1/workspaces/{ws_id}/mcp-servers")
    assert mcp.status_code == 200, mcp.text
    assert len(mcp.json()) == 1
    example = mcp.json()[0]
    assert "disabled" in example["name"]
    assert "not connected" in example["name"]
    assert example["enabled"] is False
    assert example["has_auth_token"] is False
    assert example["tool_count"] is None
    assert "encrypted" not in str(example)

    connectors = await client.get(f"/api/v1/workspaces/{ws_id}/connectors")
    assert connectors.status_code == 200, connectors.text
    catalog = connectors.json()["connectors"]
    assert catalog, "connector catalog must be guest visible"
    # Disconnected example only: no seeded connection, no credentials.
    assert all(not c["connected"] and not c["connections"] for c in catalog)

    # Every write stays closed to guests.
    for method, path, body in [
        ("post", f"/api/v1/workspaces/{ws_id}/teams", {"name": "x"}),
        ("post", f"/api/v1/workspaces/{ws_id}/orchestrators", {"name": "x"}),
        (
            "post",
            f"/api/v1/workspaces/{ws_id}/knowledge/documents",
            {"name": "x.md", "content": "hello"},
        ),
        (
            "post",
            f"/api/v1/workspaces/{ws_id}/mcp-servers",
            {"name": "x", "url": "https://example.com/mcp"},
        ),
        (
            "post",
            f"/api/v1/workspaces/{ws_id}/connectors/github/connect",
            {"credentials": {}},
        ),
    ]:
        resp = await getattr(client, method)(path, json=body)
        assert resp.status_code in (401, 403), (path, resp.status_code, resp.text)


@pytest.mark.asyncio
async def test_guest_knowledge_and_mcp_stay_closed_on_real_workspaces(
    client: AsyncClient, auth_headers: dict
):
    """The demo read carve-out must not leak a real workspace."""
    seeded = await client.post("/api/v1/demo/seed", headers=auth_headers)
    assert seeded.status_code == 201, seeded.text
    own_id = seeded.json()["id"]
    for path in (
        f"/api/v1/workspaces/{own_id}/knowledge/documents",
        f"/api/v1/workspaces/{own_id}/knowledge/search?q=refund",
        f"/api/v1/workspaces/{own_id}/mcp-servers",
    ):
        resp = await client.get(path)
        assert resp.status_code == 403, (path, resp.status_code, resp.text)


@pytest.mark.asyncio
async def test_backfill_restores_presets_on_already_seeded_demo(db_session):
    """A demo seeded before the presets existed gains them on refresh.

    Simulates the live store: seed, strip every preset item and the
    version flag, then run the startup seed. Everything comes back
    exactly once; a second refresh creates nothing.
    """
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    ws_id = str(ws["id"])

    for coll in (AGENT_TEAMS, ORCHESTRATORS, CUSTOM_MCP_SERVERS):
        for row in db.query(coll, "workspace_id", ws_id):
            db.delete(coll, str(row["id"]))
    for row in db.query(WORKFLOWS, "workspace_id", ws_id):
        if row["name"] in EXPECTED_WORKFLOWS - {
            "Support Triage",
            "Research Brief",
            "Weekly Digest",
        }:
            db.delete(WORKFLOWS, str(row["id"]))
    for coll in (KNOWLEDGE_DOCUMENTS, KNOWLEDGE_CHUNKS):
        for row in db.query(coll, "workspace_id", ws_id):
            db.delete(coll, str(row["id"]))
    for row in db.query(ARTIFACTS, "workspace_id", ws_id):
        if row["name"] != "demo-workspace-iac.yaml":
            db.delete(ARTIFACTS, str(row["id"]))
    extra_memory = {
        content for _t, content, _topic in demo_service.DEMO_EXTRA_MEMORY
    }
    for row in db.query(MEMORY, "workspace_id", ws_id):
        if row.get("content") in extra_memory:
            db.delete(MEMORY, str(row["id"]))
    stored = db.get(WORKSPACES, ws_id)
    stored.pop("demo_presets_version", None)
    db.set(WORKSPACES, ws_id, dict(stored))

    summary = await demo_service.demo_workspace_summary(db)
    assert summary["counts"]["agent_teams"] == 0
    assert summary["counts"]["workflows"] == 3

    result = await demo_service.seed_public_content(db)
    created = result.get("presets_refreshed") or []
    assert any(name.startswith("preset:team:") for name in created), created
    assert any(name.startswith("preset:orchestrator:") for name in created), created
    assert any(name.startswith("preset:knowledge:") for name in created), created
    assert "preset:mcp:example" in created

    summary = await demo_service.demo_workspace_summary(db)
    counts = summary["counts"]
    assert counts["workflows"] == 10
    assert counts["agent_teams"] == 4
    assert counts["orchestrators"] == 3
    assert counts["knowledge_documents"] == 7
    assert counts["mcp_servers"] == 1
    assert counts["connector_connections"] == 0
    assert counts["memory_entries"] >= 6
    assert counts["artifacts"] >= 3

    again = await demo_service.seed_public_content(db)
    assert not again.get("presets_refreshed")
    summary = await demo_service.demo_workspace_summary(db)
    assert summary["counts"]["agent_teams"] == 4
    assert summary["counts"]["workflows"] == 10


@pytest.mark.asyncio
async def test_reset_demo_workspace_clears_preset_rows(db_session):
    """Hourly reset deletes the preset rows too, no orphans pile up."""
    db = db_session
    ws = await demo_service.seed_public_demo_workspace(db)
    old_id = str(ws["id"])
    new = await demo_service.reset_demo_workspace(db)
    assert str(new["id"]) != old_id
    for coll in (
        AGENT_TEAMS,
        ORCHESTRATORS,
        CUSTOM_MCP_SERVERS,
        KNOWLEDGE_DOCUMENTS,
        KNOWLEDGE_CHUNKS,
    ):
        assert db.query(coll, "workspace_id", old_id) == [], coll
    summary = await demo_service.demo_workspace_summary(db)
    assert summary["counts"]["agent_teams"] == 4
    assert summary["counts"]["knowledge_documents"] == 7
