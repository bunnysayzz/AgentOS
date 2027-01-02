"""Dashboard counts interconnection tests: the numbers must agree.

Every test here proves that two surfaces agree about the same workspace,
instead of testing one function in isolation:

- the dashboard workspace tally equals the list pages (agents,
  workflows, prompts, tools, teams) for the same workspace, on every
  load, and never leaks another workspace's runs or calls;
- the workspace the dashboard reports is the stable default (the
  oldest own workspace), not whichever workspace was touched last;
- the team count on the dashboard equals the Teams page list;
- cloning the same gallery agent twice returns the same draft instead
  of stacking identically-named drafts;
- the hourly demo reset never leaves a partial demo workspace behind.
"""

import pytest

from app.core.db import now_iso, stamp
from app.schemas.agent import AgentCreate
from app.services import (
    agent_service,
    agent_team_service,
    dashboard_service,
    demo_service,
)
from app.services.read_cache import clear_read_cache


async def _make_agent(db_session, ws_id, name="Agent One"):
    return await agent_service.create_agent(
        db_session,
        ws_id,
        AgentCreate(
            name=name,
            description="test agent",
            system_prompt="Be helpful.",
            model_provider="agentrouter",
            model_name="deepseek/deepseek-v4-flash",
            temperature=0.5,
            max_tokens=100,
            tool_ids=[],
        ),
    )


async def _make_workspace(client, auth_headers, name):
    resp = await client.post(
        "/api/v1/workspaces/", json={"name": name}, headers=auth_headers
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def test_workspace_stats_match_list_pages(
    client, auth_headers, test_workspace, db_session
):
    """Dashboard tally == list pages for the same workspace, no leakage."""
    ws_a = test_workspace["id"]
    agent = await _make_agent(db_session, ws_a)
    member = await _make_agent(db_session, ws_a, "Agent Two")
    await client.post(
        f"/api/v1/workspaces/{ws_a}/workflows",
        json={
            "name": "Flow A",
            "trigger_type": "manual",
            "dag_definition": {"nodes": [], "edges": []},
        },
        headers=auth_headers,
    )
    await client.post(
        f"/api/v1/workspaces/{ws_a}/prompts",
        json={"name": "Prompt A", "content": "hello {{name}}"},
        headers=auth_headers,
    )
    await client.post(
        f"/api/v1/workspaces/{ws_a}/tools",
        json={"name": "Tool A"},
        headers=auth_headers,
    )
    team = await agent_team_service.create_team(
        db_session, ws_a, "Team A", str(agent["id"]),
        [{"agent_id": str(member["id"]), "role": "member"}],
    )
    assert team["id"]

    # Two ledger rows + one run row with tokens, all in workspace A.
    # The ledger rows join the run by trace id, so the run totals the
    # Dashboard reads from the ledger are the seeded ones.
    run_row = {
        "workspace_id": ws_a,
        "agent_id": str(agent["id"]),
        "agent_name": "Agent One",
        "status": "completed",
        "total_tokens": 291,
        "cost_usd": 0.013,
    }
    db_session.add("agent_runs", stamp(run_row))
    for tokens, cost in ((100, 0.004), (191, 0.009)):
        db_session.add(
            "llm_calls",
            stamp({
                "workspace_id": ws_a,
                "agent_id": str(agent["id"]),
                "model_name": "deepseek/deepseek-v4-flash",
                "prompt_tokens": tokens // 2,
                "completion_tokens": tokens - tokens // 2,
                "total_tokens": tokens,
                "cost_usd": cost,
                "trace_id": str(run_row["id"]),
            }),
        )
    ws_b = await _make_workspace(client, auth_headers, "Empty Workspace")

    stats_a = (
        await client.get(
            f"/api/v1/dashboard/stats?workspace_id={ws_a}&days=7",
            headers=auth_headers,
        )
    ).json()
    ws = stats_a["workspace"]
    agents = await client.get(
        f"/api/v1/workspaces/{ws_a}/agents", headers=auth_headers
    )
    workflows = await client.get(
        f"/api/v1/workspaces/{ws_a}/workflows", headers=auth_headers
    )
    prompts = await client.get(
        f"/api/v1/workspaces/{ws_a}/prompts", headers=auth_headers
    )
    tools = await client.get(
        f"/api/v1/workspaces/{ws_a}/tools", headers=auth_headers
    )
    assert ws["agent_count"] == len(agents.json())
    assert ws["workflow_count"] == len(workflows.json())
    assert ws["prompt_count"] == len(prompts.json())
    assert ws["tool_count"] == len(tools.json())
    teams = await client.get(
        f"/api/v1/workspaces/{ws_a}/teams", headers=auth_headers
    )
    # The teams list is paginated: the count lives in "total".
    assert ws["team_count"] == teams.json()["total"]
    assert ws["team_count"] == 1
    # Ledger and runs agree: the 7-day calls are the two ledger rows,
    # and Recent runs shows the run with its tokens and cost.
    assert ws["call_count"] == 2
    assert ws["total_tokens"] == 291
    assert ws["total_cost_usd"] == pytest.approx(0.013)
    assert len(ws["recent_runs"]) == 1
    assert ws["recent_runs"][0]["total_tokens"] == 291
    assert ws["recent_runs"][0]["cost_usd"] == pytest.approx(0.013)

    # B3: soft-deleted rows are dropped by the list pages, so the
    # dashboard tally must drop them too - the raw aggregate used to
    # keep counting a deleted prompt / artifact after the list had
    # already hidden it, so the cards disagreed with the lists.
    db_session.add(
        "prompts",
        stamp({
            "workspace_id": ws_a, "name": "Prompt Deleted",
            "slug": "prompt-deleted", "deleted_at": now_iso(),
        }),
    )
    db_session.add(
        "artifacts",
        stamp({
            "workspace_id": ws_a, "name": "Artifact Deleted",
            "deleted_at": now_iso(),
        }),
    )
    # B3: a failed run is invisible in usage unless it is counted: the
    # failed provider attempt carries estimated tokens for a call that
    # never happened, so it stays out of the token total, but it must
    # show up as a failed call instead of vanishing.
    failed_run = {
        "workspace_id": ws_a,
        "agent_id": str(agent["id"]),
        "agent_name": "Agent One",
        "status": "failed",
        "total_tokens": 0,
        "cost_usd": 0.0,
    }
    db_session.add("agent_runs", stamp(failed_run))
    db_session.add(
        "llm_calls",
        stamp({
            "workspace_id": ws_a,
            "agent_id": str(agent["id"]),
            "model_name": "deepseek/deepseek-v4-flash",
            "prompt_tokens": 250,
            "completion_tokens": 250,
            "total_tokens": 500,
            "cost_usd": 0.0,
            "is_error": True,
            "trace_id": str(failed_run["id"]),
        }),
    )
    # The rows above were seeded straight into the store, bypassing
    # the API, so the read cache still holds the first load: drop it
    # so the second load recomputes from the new rows. This test proves
    # the tally math, not cache freshness.
    clear_read_cache()
    stats_a2 = (
        await client.get(
            f"/api/v1/dashboard/stats?workspace_id={ws_a}&days=7",
            headers=auth_headers,
        )
    ).json()
    ws2 = stats_a2["workspace"]
    # The deleted rows change nothing: the tally still equals the lists.
    assert ws2["prompt_count"] == len(prompts.json()) == 1
    artifacts = await client.get(
        f"/api/v1/workspaces/{ws_a}/artifacts", headers=auth_headers
    )
    assert ws2["artifact_count"] == len(artifacts.json()) == 0
    # The phantom 500 estimated tokens stay out of every total, but
    # the failed attempt is counted and labelled, top level and
    # workspace block alike, and the failed run shows its failed call
    # next to its 0 tokens instead of looking like it never ran.
    assert ws2["call_count"] == 2
    assert ws2["failed_call_count"] == 1
    assert stats_a2["failed_call_count"] == 1
    assert ws2["total_tokens"] == 291
    failed = next(r for r in ws2["recent_runs"] if r["status"] == "failed")
    assert failed["total_tokens"] == 0
    assert failed["failed_calls"] == 1
    completed = next(r for r in ws2["recent_runs"] if r["status"] == "completed")
    assert completed["total_tokens"] == 291
    assert completed["failed_calls"] == 0

    # Workspace B shows zeros and none of A's runs or calls leak in.
    stats_b = (
        await client.get(
            f"/api/v1/dashboard/stats?workspace_id={ws_b['id']}&days=7",
            headers=auth_headers,
        )
    ).json()
    assert stats_b["workspace"]["call_count"] == 0
    assert stats_b["workspace"]["total_tokens"] == 0
    assert stats_b["workspace"]["recent_runs"] == []
    assert stats_b["workspace"]["team_count"] == 0


async def test_default_workspace_is_stable_oldest(
    client, auth_headers, test_workspace, db_session
):
    """No workspace_id means Personal, every load.

    Regression: the fallback used the first row of a list sorted by
    updated_at DESC, so whichever workspace was touched last became
    the dashboard default and the numbers changed between loads. The
    default is now Personal by rule, ensured on first access even
    when older workspaces exist.
    """
    older = test_workspace
    newer = await _make_workspace(client, auth_headers, "Newer Workspace")
    # Touch the newer workspace again so its updated_at is newest.
    db_session.set(
        "workspaces", newer["id"],
        {**newer, "updated_at": now_iso()},
    )
    for _ in range(2):
        data = (
            await client.get("/api/v1/dashboard/stats", headers=auth_headers)
        ).json()
        personal = next(w for w in data["workspaces"] if w["name"] == "Personal")
        assert data["first_ws"] == personal["id"]
        assert data["first_ws"] != older["id"]
        assert data["workspace"] is not None


async def test_gallery_clone_dedupes(client, auth_headers, test_workspace, db_session):
    """Cloning the same gallery agent twice returns the same draft.

    The source agent lives in a second workspace, so the target
    workspace (the stable default, the oldest own one) holds exactly
    one clone after two clone calls.
    """
    source_ws = await _make_workspace(client, auth_headers, "Source Workspace")
    agent = await _make_agent(db_session, source_ws["id"], "Research Analyst")
    agent["status"] = "active"
    db_session.set("agents", agent["id"], agent)
    await agent_service.set_published(db_session, agent, True)

    first = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone", headers=auth_headers
    )
    assert first.status_code == 201, first.text
    second = await client.post(
        f"/api/v1/gallery/{agent['id']}/clone", headers=auth_headers
    )
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]

    # The clone lands in Personal, the signed-in default workspace.
    listing = await client.get("/api/v1/workspaces/", headers=auth_headers)
    personal = next(w for w in listing.json() if w["name"] == "Personal")
    agents = await client.get(
        f"/api/v1/workspaces/{personal['id']}/agents", headers=auth_headers
    )
    clones = [a for a in agents.json() if a.get("name") == "Research Analyst"]
    assert len(clones) == 1


async def test_demo_reset_never_leaves_partial_counts(db_session):
    """Reset twice: one complete demo workspace, same counts each time."""
    before = await demo_service.seed_public_demo_workspace(db_session)
    before_counts = await dashboard_service.get_workspace_resource_counts(
        db_session, str(before["id"])
    )
    await demo_service.reset_demo_workspace(db_session)
    after = await demo_service.get_demo_workspace(db_session)
    assert after is not None
    assert str(after["id"]) != str(before["id"])
    after_counts = await dashboard_service.get_workspace_resource_counts(
        db_session, str(after["id"])
    )
    # Counts agree; the cache-stamp keys (stale/cached_at) differ per
    # fetch by design, so they are compared out.
    assert {
        k: v for k, v in after_counts.items() if k not in ("stale", "cached_at")
    } == {
        k: v for k, v in before_counts.items() if k not in ("stale", "cached_at")
    }
    assert after_counts["agent_count"] == 9
    assert after_counts["workflow_count"] == 10
    demos = [
        r for r in db_session.query("workspaces", "is_demo", True)
        if not r.get("deleted_at")
    ]
    assert len(demos) == 1


async def test_stats_concurrent_calls_agree(db_session, test_user, test_workspace):
    """Parallel stats reads return identical payloads.

    The stats endpoints overlap their Firestore reads in worker threads;
    concurrent calls must never mix up rows or raise from shared state.
    """
    import asyncio

    from app.services import telemetry_service

    ws_id = test_workspace["id"]
    await _make_agent(db_session, ws_id)

    results = await asyncio.gather(
        *[
            dashboard_service.get_dashboard_stats(
                db_session, user=test_user, workspace_id=ws_id, days=7
            )
            for _ in range(8)
        ]
    )
    first = results[0]
    assert first["workspace"]["agent_count"] == 1
    for other in results[1:]:
        assert other == first

    tele = await asyncio.gather(
        *[
            telemetry_service.get_workspace_stats(db_session, ws_id, days=7)
            for _ in range(8)
        ]
    )
    for other in tele[1:]:
        assert other == tele[0]


async def test_provider_without_key_does_not_count_as_configured(db_session):
    """An active provider row with no usable key is not ready.

    The public demo seeds exactly that shape, and the dashboard used to
    count it while demo chat answered no key.
    """
    from app.services import provider_service

    await demo_service.seed_public_demo_workspace(db_session)
    db_session.set(
        provider_service.PROVIDER_CONFIGS,
        "agentrouter",
        {"provider": "agentrouter", "is_active": True, "encrypted_api_key": ""},
    )
    provider_service.invalidate_provider_cache()
    clear_read_cache()
    stats = await dashboard_service.get_dashboard_stats(
        db_session, {"id": "guest", "is_guest": True}
    )
    assert stats["configured_providers"] == 0
    assert stats["key_count"] == 0


def test_available_model_count_never_zero_with_ready_provider(monkeypatch):
    """#560: demo showed 1 provider / 0 models while chat worked,
    because the demo provider has no registry rows. The count is
    registry models of ready providers plus their default models."""
    from app.services import dashboard_service

    monkeypatch.setattr(
        dashboard_service, "_provider_ready", lambda c: bool(c.get("ready"))
    )
    ready = {"provider": "cloudflare", "default_model": "@cf/meta/llama-3.1-8b-instruct", "ready": True}
    # No registry rows at all: the default model still counts.
    assert dashboard_service._available_model_count([], [ready]) == 1
    # Registry rows for other providers do not inflate the count.
    models = [
        {"provider": "openai", "model_name": "gpt-4o"},
        {"provider": "cloudflare", "model_name": "@cf/meta/llama-3.1-8b-instruct"},
        {"provider": "cloudflare", "model_name": "@cf/other"},
    ]
    assert dashboard_service._available_model_count(models, [ready]) == 2
    # No ready provider: catalog size, worded as needing a key.
    assert dashboard_service._available_model_count(models, []) == 3
