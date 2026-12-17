"""Preset prompts must stay detailed, structured and wired into the seed.

Regression: demo and gallery agents shipped one line system prompts
("Convert the user's notes into a tight executive brief") and saved
prompts were two lines, so cloned agents behaved badly and new users
had no good example to copy.
"""

import pytest

from app.services import demo_service, preset_prompts
from app.services.agent_templates import AGENT_TEMPLATES

AGENT_SECTIONS = ("# Role", "# Goal", "# Workflow", "# Hard rules", "# Output format", "# Example", "# Edge cases")


def test_demo_agent_prompts_are_detailed_and_structured():
    assert set(preset_prompts.DEMO_AGENT_PROMPTS) == {
        "Support Hero",
        "Brief Writer",
        "Research Analyst",
        "Code Reviewer",
    }
    for name, prompt in preset_prompts.DEMO_AGENT_PROMPTS.items():
        assert len(prompt) > 1800, name
        for section in AGENT_SECTIONS:
            assert section in prompt, (name, section)
        assert "never invent" in prompt.lower(), name


def test_gallery_template_prompts_are_detailed_and_structured():
    assert {t["id"] for t in AGENT_TEMPLATES} == set(preset_prompts.TEMPLATE_PROMPTS)
    for template in AGENT_TEMPLATES:
        prompt = template["system_prompt"]
        assert len(prompt) > 1500, template["id"]
        for section in AGENT_SECTIONS:
            assert section in prompt, (template["id"], section)


def test_saved_prompts_are_detailed_with_variables():
    public_slugs = {p.slug for p in demo_service.PUBLIC_PROMPTS}
    assert public_slugs == set(preset_prompts.PUBLIC_PROMPT_CONTENT)
    for prompt in demo_service.PUBLIC_PROMPTS:
        content = prompt.initial_content or ""
        assert len(content) > 700, prompt.slug
        assert "{{" in content, prompt.slug
        assert "never invent" in content.lower() or "not provided" in content.lower() or "do not invent" in content.lower(), prompt.slug
    for slug, content in preset_prompts.DEMO_PROMPT_CONTENT.items():
        assert len(content) > 500, slug
        assert "{{" in content, slug


def test_workflow_node_prompts_are_detailed():
    assert set(preset_prompts.WORKFLOW_NODE_PROMPTS) == {
        "Support Triage",
        "Research Brief",
        "Weekly Digest",
        "Code Review Pipeline",
        "Content Pipeline",
        "Incident Escalation",
    }
    for workflow, nodes in preset_prompts.WORKFLOW_NODE_PROMPTS.items():
        for node_id, prompt in nodes.items():
            assert len(prompt) > 350, (workflow, node_id)
            assert "{{input}}" in prompt, (workflow, node_id)
            assert "never" in prompt.lower(), (workflow, node_id)


@pytest.mark.asyncio
async def test_refresh_updates_stale_public_and_demo_presets(db_session):
    """A store seeded with the old one liners is refreshed on seed.

    Public prompts get a new version, demo agents and workflow nodes
    get the current template text, and a second refresh is a no op.
    """
    from app.core.collections import AGENTS, PROMPTS, WORKFLOWS
    from app.schemas.prompt import PromptCreate
    from app.services import prompt_service

    db = db_session
    stale = await prompt_service.create_prompt(
        db,
        PromptCreate(
            name="Meeting Notes to Actions",
            slug="meeting-notes-to-actions",
            description="old",
            prompt_type="template",
            is_public=True,
            initial_content="Turn notes into actions: {{notes}}",
        ),
        workspace_id=None,
    )
    ws = await demo_service.seed_public_demo_workspace(db)
    # Simulate the old seed: shrink one agent, one workflow node and
    # one demo prompt back to one liners.
    agent = next(
        a for a in db.query(AGENTS, "workspace_id", str(ws["id"]))
        if a["name"] == "Brief Writer"
    )
    agent["system_prompt"] = "You are Brief Writer. Convert notes."
    db.set(AGENTS, agent["id"], dict(agent))
    workflow = next(
        w for w in db.query(WORKFLOWS, "workspace_id", str(ws["id"]))
        if w["name"] == "Support Triage"
    )
    workflow["dag_definition"]["nodes"][0]["config"]["prompt"] = "Classify: {{input}}"
    db.set(WORKFLOWS, workflow["id"], dict(workflow))
    # Seeding the demo already refreshed the stale public prompt once;
    # shrink it again so this test exercises the refresh itself.
    from app.schemas.prompt import PromptVersionCreate

    stale = db.get(PROMPTS, str(stale["id"]))
    await prompt_service.create_version(
        db, stale, PromptVersionCreate(content="old one liner {{notes}}")
    )

    result = await demo_service.seed_public_content(db)
    refreshed = result.get("presets_refreshed") or []
    assert "prompt:meeting-notes-to-actions" in refreshed
    assert "agent:Brief Writer" in refreshed
    assert "workflow:Support Triage" in refreshed

    current = await prompt_service.get_current_version(db, db.get(PROMPTS, str(stale["id"])))
    assert current["content"] == preset_prompts.PUBLIC_PROMPT_CONTENT["meeting-notes-to-actions"]
    agent_after = db.get(AGENTS, str(agent["id"]))
    assert agent_after["system_prompt"] == preset_prompts.DEMO_AGENT_PROMPTS["Brief Writer"]
    workflow_after = db.get(WORKFLOWS, str(workflow["id"]))
    assert (
        workflow_after["dag_definition"]["nodes"][0]["config"]["prompt"]
        == preset_prompts.WORKFLOW_NODE_PROMPTS["Support Triage"]["classify"]
    )
    # The demo workspace prompts seeded fresh already match; nothing in
    # a user workspace was touched because refresh only reads is_demo.
    demo_prompts = db.query(PROMPTS, "workspace_id", str(ws["id"]))
    assert demo_prompts

    again = await demo_service.seed_public_content(db)
    assert not again.get("presets_refreshed")


@pytest.mark.asyncio
async def test_refresh_reaches_published_gallery_agents(db_session):
    """Live gallery agents were published from a seeded demo copy and
    kept the old one liners; refresh must reach them, but a long
    user edited prompt with a preset name stays untouched."""
    from app.core.collections import AGENTS
    from app.core.db import stamp

    db = db_session
    stale = stamp({
        "workspace_id": "some-user-workspace",
        "name": "Brief Writer",
        "system_prompt": "You are Brief Writer. Convert notes.",
        "published": True,
        "status": "active",
    })
    db.add(AGENTS, stale)
    edited = stamp({
        "workspace_id": "some-user-workspace",
        "name": "Support Hero",
        "system_prompt": "My own long prompt. " * 60,
        "published": True,
        "status": "active",
    })
    db.add(AGENTS, edited)

    result = await demo_service.seed_public_content(db)
    assert "agent:Brief Writer" in (result.get("presets_refreshed") or [])
    assert db.get(AGENTS, str(stale["id"]))["system_prompt"] == (
        preset_prompts.DEMO_AGENT_PROMPTS["Brief Writer"]
    )
    assert db.get(AGENTS, str(edited["id"]))["system_prompt"].startswith(
        "My own long prompt."
    )


@pytest.mark.asyncio
async def test_refresh_republishes_gallery_snapshot(db_session):
    """The gallery serves a frozen snapshot: refreshing only the live
    row left the old one liner on show. Refresh must republish."""
    from app.core.collections import AGENTS
    from app.core.db import stamp
    from app.services import agent_service

    db = db_session
    agent = stamp({
        "workspace_id": "some-user-workspace",
        "name": "Brief Writer",
        "description": "Turns raw notes into crisp executive briefs.",
        "system_prompt": "You are Brief Writer. Convert notes.",
        "model_provider": "agentrouter",
        "model_name": "deepseek/deepseek-v4-flash",
        "temperature": 0.5,
        "max_tokens": 2048,
        "tool_ids": [],
        "status": "active",
        "published": False,
    })
    db.add(AGENTS, agent)
    await agent_service.set_published(db, agent, True)
    assert len(agent_service.get_latest_snapshot(db, agent["id"])["system_prompt"]) < 600

    await demo_service.seed_public_content(db)

    snap = agent_service.get_latest_snapshot(db, agent["id"])
    assert snap["system_prompt"] == preset_prompts.DEMO_AGENT_PROMPTS["Brief Writer"]
    view = await agent_service.get_published_agent_by_id(db, str(agent["id"]))
    assert view["system_prompt"] == preset_prompts.DEMO_AGENT_PROMPTS["Brief Writer"]
