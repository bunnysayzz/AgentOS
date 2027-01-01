"""Starter pack for a fresh Personal workspace (batch 12, #447).

One click creates real, working pieces in the caller's own workspace:
HTTP tools on verified no-key endpoints (Open-Meteo weather,
Frankfurter currency, QRServer QR), one Python code tool that runs
on the Monty sandbox with no key (orders summary), agents bound to
those tools plus
the public builtins, detailed prompt templates, and one workflow.
Idempotent: every piece carries the starter-pack marker and a second
run reuses what exists instead of duplicating. This is not a copy of
the guest demo; the demo workspace is refused here and guests never
reach the endpoint.
"""

from __future__ import annotations

from app.core.collections import AGENTS, PROMPTS, TOOLS, WORKFLOWS
from app.core.db import AnyDB
from app.schemas.agent import AgentCreate
from app.schemas.prompt import PromptCreate
from app.schemas.tool import ToolCreate
from app.schemas.workflow import WorkflowCreate

MARKER = "starter-pack-v1"


class StarterPackError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


_TOOLS = [
    ToolCreate(
        name="Weather (Open-Meteo)",
        slug="starter-weather",
        description="Current weather for latitude/longitude from Open-Meteo. "
                    "No API key. Returns temperature, humidity, weather code, wind.",
        tool_type="http",
        source="https://api.open-meteo.com/v1/forecast?latitude={latitude}"
               "&longitude={longitude}"
               "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
        schema_definition={
            "type": "object",
            "properties": {
                "latitude": {"type": "number", "description": "Latitude, for example 28.61 for Delhi"},
                "longitude": {"type": "number", "description": "Longitude, for example 77.20 for Delhi"},
            },
            "required": ["latitude", "longitude"],
            "additionalProperties": False,
        },
        parameters={"method": "GET"},
        auth_type="none",
        is_public=False,
        tags=["starter", MARKER, "weather"],
    ),
    ToolCreate(
        name="Currency Rates (Frankfurter)",
        slug="starter-currency",
        description="Latest exchange rates from Frankfurter (ECB reference rates). "
                    "No API key. base is the from currency, symbols the to list.",
        tool_type="http",
        source="https://api.frankfurter.dev/v1/latest?base={base}&symbols={symbols}",
        schema_definition={
            "type": "object",
            "properties": {
                "base": {"type": "string", "description": "Base currency code, for example USD"},
                "symbols": {"type": "string", "description": "Comma separated target codes, for example INR,EUR"},
            },
            "required": ["base", "symbols"],
            "additionalProperties": False,
        },
        parameters={"method": "GET"},
        auth_type="none",
        is_public=False,
        tags=["starter", MARKER, "currency"],
    ),
    ToolCreate(
        name="QR Code (QRServer)",
        slug="starter-qr",
        description="QR code image URL for text or a link from QRServer. "
                    "No API key. Returns the image response for the data.",
        tool_type="http",
        source="https://api.qrserver.com/v1/create-qr-code/?size=240x240&data={data}",
        schema_definition={
            "type": "object",
            "properties": {
                "data": {"type": "string", "description": "Text or URL to encode (URL-encode spaces as %20)"},
            },
            "required": ["data"],
            "additionalProperties": False,
        },
        parameters={"method": "GET"},
        auth_type="none",
        is_public=False,
        tags=["starter", MARKER, "qr"],
    ),
    ToolCreate(
        name="Orders Summary (Python)",
        slug="starter-orders-summary",
        description="Summarize orders by city with Python code running in the "
                    "Monty sandbox on this server. No API key, no network. "
                    "Pass orders as a list of {city, amount} and get per-city "
                    "totals, the top city and the grand total back.",
        tool_type="python",
        source="python",
        schema_definition={
            "type": "object",
            "properties": {
                "orders": {
                    "type": "array",
                    "description": "Orders to summarize, each {city, amount}",
                    "items": {
                        "type": "object",
                        "properties": {
                            "city": {"type": "string"},
                            "amount": {"type": "number"},
                        },
                        "required": ["city", "amount"],
                    },
                },
            },
            "required": ["orders"],
            "additionalProperties": False,
        },
        parameters={
            "code": (
                "def run(params):\n"
                "    totals = {}\n"
                "    for order in params.get('orders') or []:\n"
                "        city = order['city']\n"
                "        totals[city] = totals.get(city, 0) + order['amount']\n"
                "    top = max(totals, key=lambda c: totals[c]) if totals else None\n"
                "    return {'totals': totals, 'top_city': top,\n"
                "            'grand_total': sum(totals.values()),\n"
                "            'order_count': len(params.get('orders') or [])}\n"
            ),
            "network": "off",
            "allowlist": [],
            "sandbox_provider": "auto",
        },
        auth_type="none",
        is_public=False,
        tags=["starter", MARKER, "python", "orders"],
    ),
]

_PROMPTS = [
    {
        "name": "Starter: Daily brief",
        "slug": "starter-daily-brief",
        "description": "Weather, currency and one priority, in that order.",
        "content": (
            "Write my daily brief.\n\n"
            "Use the weather tool for the city I name (ask for latitude and "
            "longitude only if you cannot infer the city), the currency tool "
            "for any rate I ask about, and the calculator for any arithmetic. "
            "Never invent a temperature or a rate: if a tool fails, say which "
            "one and what it returned.\n\n"
            "Output, in order:\n"
            "1. Weather in one line with the numbers the tool returned.\n"
            "2. Currency in one line per pair, with the rate and date.\n"
            "3. One suggested priority for today, based only on what I told you.\n\n"
            "Keep it under 150 words. No filler, no motivational lines."
        ),
    },
    {
        "name": "Starter: Research note",
        "slug": "starter-research-note",
        "description": "Search, read, cite. Claims without a source are marked.",
        "content": (
            "Research the topic I give you and write a short note.\n\n"
            "Search first, then read the best two or three pages. Every "
            "factual claim needs a source URL next to it. If sources "
            "disagree, say so and show both numbers. If you find nothing "
            "solid, say that plainly instead of filling space.\n\n"
            "Output:\n"
            "- Answer in 3 to 5 lines.\n"
            "- Evidence: bullet list, claim then source URL.\n"
            "- Open questions: what you could not verify.\n\n"
            "Dates matter: prefer the newest source and name its date."
        ),
    },
    {
        "name": "Starter: Rewrite plainly",
        "slug": "starter-rewrite-plainly",
        "description": "Same meaning, plain words, shorter.",
        "content": (
            "Rewrite the text I paste in plain, direct language.\n\n"
            "Rules:\n"
            "- Keep every fact, number, name and deadline exactly.\n"
            "- Short sentences. Active voice. No corporate filler.\n"
            "- Cut anything that repeats an earlier point.\n"
            "- If a sentence is ambiguous, keep the ambiguity and flag it "
            "in brackets instead of guessing.\n\n"
            "Output the rewrite first, then one line listing what you cut "
            "and why. Word count of both versions at the end; use the word "
            "counter tool when it is available."
        ),
    },
]


def _live(db: AnyDB, coll: str, workspace_id: str) -> list[dict]:
    return [
        r for r in db.query(coll, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]


# Names shown in the install preview. Agent and workflow names live
# here so the preview and the installer cannot drift apart.
_AGENT_NAMES = ["Daily Helper", "Research Starter", "Writing Starter"]
_WORKFLOW_NAME = "Morning Brief (starter)"


def starter_contents() -> dict:
    """What the pack installs, by name, for the preview card."""
    return {
        "tools": [t.name for t in _TOOLS],
        "agents": list(_AGENT_NAMES),
        "prompts": [p["name"] for p in _PROMPTS],
        "workflows": [_WORKFLOW_NAME],
    }


def starter_status(db: AnyDB, workspace_id: str) -> dict:
    tools = [t for t in _live(db, TOOLS, workspace_id)
             if MARKER in (t.get("tags") or [])]
    agents = [a for a in _live(db, AGENTS, workspace_id)
              if (a.get("config") or {}).get("starter_pack") == MARKER]
    prompts = [p for p in _live(db, PROMPTS, workspace_id)
               if MARKER in (p.get("tags") or [])]
    workflows = [w for w in _live(db, WORKFLOWS, workspace_id)
                 if (w.get("trigger_config") or {}).get("starter_pack") == MARKER]
    installed = bool(tools or agents or prompts or workflows)
    return {
        "installed": installed,
        "complete": bool(tools and agents and prompts and workflows),
        "tools": len(tools),
        "agents": len(agents),
        "prompts": len(prompts),
        "workflows": len(workflows),
        "contents": starter_contents(),
    }


async def install_starter_pack(db: AnyDB, workspace: dict,
                               user_id: str | None = None,
                               allow_demo: bool = False) -> dict:
    # allow_demo is the hosted demo seed only: guests get the same
    # weather, currency, QR and Python utilities to try. The public
    # endpoint never passes it.
    if workspace.get("is_demo") and not allow_demo:
        raise StarterPackError(
            "The starter pack installs into your own workspace, not the guest demo.",
            status_code=403,
        )
    workspace_id = str(workspace["id"])
    from app.services import (
        agent_service,
        demo_service,
        prompt_service,
        tool_service,
        workflow_service,
    )

    created = {"tools": [], "agents": [], "prompts": [], "workflows": []}
    reused = {"tools": [], "agents": [], "prompts": [], "workflows": []}

    # Public builtins (calculator, web search, ...) so starter agents
    # bind real tools even on a brand new self-host.
    public = await demo_service._ensure_public_tools(db)

    existing_tools = {t.get("slug"): t for t in _live(db, TOOLS, workspace_id)}
    tools_by_slug: dict[str, dict] = {}
    for tool_in in _TOOLS:
        row = existing_tools.get(tool_in.slug)
        if row is None:
            row = await tool_service.create_tool(
                db, tool_in, workspace_id=workspace_id, server_managed=True
            )
            created["tools"].append(tool_in.slug)
        else:
            reused["tools"].append(tool_in.slug)
        tools_by_slug[tool_in.slug] = row

    def tool_ids(*slugs: str) -> list[str]:
        ids = []
        for slug in slugs:
            row = tools_by_slug.get(slug) or public.get(slug)
            if row is not None:
                ids.append(str(row["id"]))
        return ids

    existing_prompts = {p.get("slug"): p for p in _live(db, PROMPTS, workspace_id)}
    for prompt in _PROMPTS:
        if prompt["slug"] in existing_prompts:
            reused["prompts"].append(prompt["slug"])
            continue
        await prompt_service.create_prompt(
            db,
            PromptCreate(
                name=prompt["name"], slug=prompt["slug"],
                description=prompt["description"],
                tags=["starter", MARKER],
                initial_content=prompt["content"],
            ),
            workspace_id=workspace_id,
        )
        created["prompts"].append(prompt["slug"])

    agent_defs = [
        {
            "name": _AGENT_NAMES[0],
            "description": "Weather, currency, time and quick maths with real tools.",
            "system_prompt": (
                "You are a practical daily helper. Use the weather tool for "
                "weather (latitude and longitude), the currency tool for "
                "exchange rates, the calculator for arithmetic and the date "
                "tool for time. Never invent a temperature, rate or result: "
                "if a tool fails, say which one and what it returned. Answer "
                "in short lines with the numbers first."
            ),
            "tool_ids": tool_ids("starter-weather", "starter-currency",
                                 "calculator", "current-datetime"),
        },
        {
            "name": _AGENT_NAMES[1],
            "description": "Searches and reads pages, cites every claim.",
            "system_prompt": (
                "You research topics with web search and web extract. Every "
                "factual claim carries a source URL. Prefer the newest "
                "source and name its date. When sources disagree, show both. "
                "When nothing solid turns up, say so plainly."
            ),
            "tool_ids": tool_ids("web-search", "web-extract", "word-counter"),
        },
        {
            "name": _AGENT_NAMES[2],
            "description": "Plain rewrites and JSON/text utilities.",
            "system_prompt": (
                "You rewrite text plainly and directly, keeping every fact, "
                "number and name exact. Short sentences, active voice, no "
                "filler. Use the word counter and JSON formatter tools when "
                "counts or formatting matter."
            ),
            "tool_ids": tool_ids("word-counter", "json-formatter", "starter-qr"),
        },
    ]
    existing_agents = {a.get("name"): a for a in _live(db, AGENTS, workspace_id)}
    agents_by_name: dict[str, dict] = {}
    for definition in agent_defs:
        row = existing_agents.get(definition["name"])
        if row is not None and (row.get("config") or {}).get("starter_pack") == MARKER:
            reused["agents"].append(definition["name"])
        elif row is not None:
            # A user agent with the same name is theirs; never touch it.
            reused["agents"].append(definition["name"])
        else:
            row = await agent_service.create_agent(
                db, workspace_id,
                AgentCreate(
                    name=definition["name"],
                    description=definition["description"],
                    system_prompt=definition["system_prompt"],
                    tool_ids=definition["tool_ids"],
                    config={"starter_pack": MARKER},
                ),
            )
            # Starter agents start active, ready to chat.
            row["status"] = "active"
            db.set(AGENTS, str(row["id"]), row)
            created["agents"].append(definition["name"])
        agents_by_name[definition["name"]] = row

    existing_workflows = {w.get("name"): w for w in _live(db, WORKFLOWS, workspace_id)}
    workflow_name = _WORKFLOW_NAME
    if workflow_name in existing_workflows:
        reused["workflows"].append(workflow_name)
    else:
        daily = agents_by_name.get(_AGENT_NAMES[0]) or {}
        currency = tools_by_slug.get("starter-currency") or {}
        dag = {
            "nodes": [
                {
                    "id": "rate", "name": "USD to INR rate", "type": "tool",
                    "config": {
                        "tool_id": str(currency.get("id") or ""),
                        "input": {"base": "USD", "symbols": "INR"},
                    },
                },
                {
                    "id": "brief", "name": "Write the brief", "type": "agent",
                    "config": {
                        "agent_id": str(daily.get("id") or ""),
                        "prompt": (
                            "Write a two line morning brief. The currency tool "
                            "result is in the run context; quote the USD to INR "
                            "rate exactly as returned. Then ask me which city "
                            "to check weather for. Never invent a rate."
                        ),
                    },
                },
            ],
            "edges": [
                {"source": "trigger", "target": "rate"},
                {"source": "rate", "target": "brief"},
            ],
        }
        await workflow_service.create_workflow(
            db, workspace_id,
            WorkflowCreate(
                name=workflow_name,
                description="Starter workflow: live USD to INR rate, then a "
                            "Daily Helper brief. Edit the tool node for your pair.",
                dag_definition=dag,
                trigger_type="manual",
                trigger_config={"starter_pack": MARKER, "sample_input": {"input": "Morning brief for Delhi, USD to INR"}},
            ),
        )
        created["workflows"].append(workflow_name)

    return {
        "installed": True,
        "created": created,
        "reused": reused,
        "status": starter_status(db, workspace_id),
    }
