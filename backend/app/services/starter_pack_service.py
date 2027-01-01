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

from app.core.collections import (
    AGENTS,
    AGENT_TEAMS,
    EVAL_SUITES,
    KNOWLEDGE_DOCUMENTS,
    ORCHESTRATORS,
    PROMPTS,
    TOOLS,
    WORKFLOWS,
)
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
    ToolCreate(
        name="Wikipedia Summary",
        slug="starter-wikipedia",
        description="Short encyclopedia summary for a topic from Wikipedia. No API key. Title uses underscores for spaces.",
        tool_type="http",
        source="https://en.wikipedia.org/api/rest_v1/page/summary/{title}",
        schema_definition={"type":"object","properties":{"title":{"type":"string","description":"Page title, spaces as underscores"}},"required":["title"],"additionalProperties":False},
        parameters={"method":"GET"}, auth_type="none", is_public=False,
        tags=["starter", MARKER, "research"],
    ),
    ToolCreate(
        name="Country Info (REST Countries)",
        slug="starter-country",
        description="Capital, region, population, languages and currencies for a country. No API key.",
        tool_type="http",
        source="https://restcountries.com/v3.1/name/{name}",
        schema_definition={"type":"object","properties":{"name":{"type":"string","description":"Country name, for example India"}},"required":["name"],"additionalProperties":False},
        parameters={"method":"GET"}, auth_type="none", is_public=False,
        tags=["starter", MARKER, "reference"],
    ),
    ToolCreate(
        name="Book Search (Open Library)",
        slug="starter-books",
        description="Search books by title or author on Open Library. No API key. Use plus signs between words.",
        tool_type="http",
        source="https://openlibrary.org/search.json?q={query}&limit=5",
        schema_definition={"type":"object","properties":{"query":{"type":"string","description":"Search words joined with plus signs"}},"required":["query"],"additionalProperties":False},
        parameters={"method":"GET"}, auth_type="none", is_public=False,
        tags=["starter", MARKER, "books"],
    ),
    ToolCreate(
        name="Text Stats (Python)",
        slug="starter-text-stats",
        description="Word, sentence, character and reading-time stats for text, computed by Python in the Monty sandbox. No network.",
        tool_type="python", source="python",
        schema_definition={"type":"object","properties":{"text":{"type":"string","description":"Text to measure"}},"required":["text"],"additionalProperties":False},
        parameters={"code":("def run(params):\n    text = params.get('text') or ''\n    words = text.split()\n    sentences = [x for x in text.replace('!','.').replace('?','.').split('.') if x.strip()]\n    return {'words': len(words), 'characters': len(text), 'sentences': len(sentences), 'reading_minutes': round(len(words) / 200, 2)}\n"),"network":"off","allowlist":[],"sandbox_provider":"auto"},
        auth_type="none", is_public=False, tags=["starter", MARKER, "python", "text"],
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
    {"name":"Starter: Support reply","slug":"starter-support-reply","description":"Answer from facts, one clear next step.","content":"Reply to the customer message I paste. Lead with the answer. Use only facts in the message, the knowledge base and tool results. If a fact is missing, say what you need instead of guessing. End with one clear next step and who owns it. Keep it warm and under 180 words."},
    {"name":"Starter: Data insight","slug":"starter-data-insight","description":"Totals first, then what changed and why it matters.","content":"Analyse the data I paste. Show the totals and the top item first, computed with a tool when one fits. Then three findings, each with its number. Flag missing or odd values instead of smoothing them over. End with one recommended action."},
    {"name":"Starter: Meeting actions","slug":"starter-meeting-actions","description":"Decisions, owners and due dates from raw notes.","content":"Turn the meeting notes I paste into: decisions made, action items with owner and due date, and open questions. If an owner or date is not in the notes, write unassigned or no date. Never invent either. Keep each item one line."},
    {"name":"Starter: Content brief","slug":"starter-content-brief","description":"Audience, angle, outline and sources before drafting.","content":"Build a content brief for the topic I give. Name the audience, the one angle, a five part outline, and the sources to check first. Every factual claim in the draft will need a source, so list what must be verified. No draft yet, brief only."},
]


def _live(db: AnyDB, coll: str, workspace_id: str) -> list[dict]:
    return [
        r for r in db.query(coll, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]


# Names shown in the install preview. Agent and workflow names live
# here so the preview and the installer cannot drift apart.
_AGENT_NAMES = ["Daily Helper", "Research Starter", "Writing Starter", "Support Starter", "Data Starter", "Meeting Starter"]
_WORKFLOW_NAME = "Morning Brief (starter)"
_WORKFLOW_NAMES = [_WORKFLOW_NAME, "Support Desk (starter)", "Research to Brief (starter)", "Meeting to Actions (starter)"]
_KNOWLEDGE_DOCS = [
 ("Starter Support Guide", "# Support guide\n\nAnswer from the knowledge base and tool results first. Refunds take 5 business days. Gold tier customers get priority support and 48 hour refunds. Escalate when money is wrong, when the customer asks for account deletion or legal, or after two replies that did not unstick them. Never invent an order status, a delivery date or a tracking number."),
 ("Starter Product FAQ", "# Product FAQ\n\nThe starter pack installs real tools, agents, prompts, workflows, knowledge, an eval dataset, a team and an orchestrator in one click. Weather, currency, QR, Wikipedia, country and book tools need no API key. Python tools run in the Monty sandbox on this server with no network. Outside sends stay behind approval."),
 ("Starter Meeting Guide", "# Meeting guide\n\nEvery meeting ends with decisions, action items with an owner and a due date, and open questions. If an owner or date was not said, mark it unassigned or no date. Keep notes short enough to read in one minute."),
]
_EVAL_NAME = "Starter support quality"
_TEAM_NAME = "Starter Support Team"
_ORCHESTRATOR_NAME = "Starter Research Orchestrator"


def starter_contents() -> dict:
    """What the pack installs, by name, for the preview card."""
    return {
        "tools": [t.name for t in _TOOLS],
        "agents": list(_AGENT_NAMES),
        "prompts": [p["name"] for p in _PROMPTS],
        "workflows": list(_WORKFLOW_NAMES),
        "knowledge": [name for name, _ in _KNOWLEDGE_DOCS],
        "evaluations": [_EVAL_NAME],
        "teams": [_TEAM_NAME],
        "orchestrators": [_ORCHESTRATOR_NAME],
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
    knowledge = [d for d in _live(db, KNOWLEDGE_DOCUMENTS, workspace_id)
                 if d.get("name") in {n for n, _ in _KNOWLEDGE_DOCS}]
    evaluations = [e for e in _live(db, EVAL_SUITES, workspace_id)
                   if e.get("name") == _EVAL_NAME]
    teams = [t for t in _live(db, AGENT_TEAMS, workspace_id)
             if t.get("name") == _TEAM_NAME]
    orchestrators = [o for o in _live(db, ORCHESTRATORS, workspace_id)
                     if o.get("name") == _ORCHESTRATOR_NAME]
    installed = bool(tools or agents or prompts or workflows)
    complete = (
        len(tools) >= len(_TOOLS) and len(agents) >= len(_AGENT_NAMES)
        and len(prompts) >= len(_PROMPTS) and len(workflows) >= len(_WORKFLOW_NAMES)
        and len(knowledge) >= len(_KNOWLEDGE_DOCS) and bool(evaluations)
        and bool(teams) and bool(orchestrators)
    )
    return {
        "installed": installed,
        "complete": complete,
        "tools": len(tools),
        "agents": len(agents),
        "prompts": len(prompts),
        "workflows": len(workflows),
        "knowledge": len(knowledge),
        "evaluations": len(evaluations),
        "teams": len(teams),
        "orchestrators": len(orchestrators),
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

    created = {"tools": [], "agents": [], "prompts": [], "workflows": [], "knowledge": [], "evaluations": [], "teams": [], "orchestrators": []}
    reused = {"tools": [], "agents": [], "prompts": [], "workflows": [], "knowledge": [], "evaluations": [], "teams": [], "orchestrators": []}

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
        {"name": _AGENT_NAMES[3], "description": "Customer replies from knowledge and facts, escalation when needed.",
         "system_prompt": "You are a support agent. Answer from the knowledge base, memory and tool results. Lead with the answer, end with one clear next step. Escalate when money is wrong or the customer asks for deletion or legal. Never invent an order status or a policy.",
         "tool_ids": tool_ids("calculator", "current-datetime", "word-counter")},
        {"name": _AGENT_NAMES[4], "description": "Totals, text stats and plain data findings with Python tools.",
         "system_prompt": "You analyse data the user pastes. Compute totals with the Python and calculator tools instead of doing arithmetic in your head. Show totals first, then findings with numbers, and flag missing values.",
         "tool_ids": tool_ids("starter-orders-summary", "starter-text-stats", "calculator", "json-formatter")},
        {"name": _AGENT_NAMES[5], "description": "Meeting notes into decisions, owners and due dates.",
         "system_prompt": "You turn meeting notes into decisions, action items with owner and due date, and open questions. Never invent an owner or a date. Use the date tool when a relative date needs resolving.",
         "tool_ids": tool_ids("current-datetime", "word-counter", "starter-text-stats")},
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

    # Extra workflows: complete use cases, agent nodes plus one
    # approval gate, sample input on each so Try works in one click.
    extra_workflows = [
        (_WORKFLOW_NAMES[1], "Support desk: classify the ticket, draft the reply, wait for approval before anything is sent.",
         [("classify", "Classify ticket", _AGENT_NAMES[3], "Classify this support ticket in one line: urgency, topic, and what fact is needed to answer. Ticket: {{trigger.input}}"),
          ("draft", "Draft reply", _AGENT_NAMES[3], "Draft the customer reply from the classification and the ticket. Lead with the answer, end with one next step. Never invent a fact."),
          ("approve", "Approve reply", None, "Approve the drafted reply before it is sent anywhere.")],
         {"input": "Where is my order ORD-1234 and what is your refund policy?"}),
        (_WORKFLOW_NAMES[2], "Research a topic with sources, then write the brief.",
         [("research", "Research topic", _AGENT_NAMES[1], "Research this topic and list findings with source URLs: {{trigger.input}}"),
          ("brief", "Write brief", _AGENT_NAMES[2], "Turn the findings into a short brief. Keep every source URL next to its claim.")],
         {"input": "What changed in open source agent frameworks this year?"}),
        (_WORKFLOW_NAMES[3], "Meeting notes into decisions, actions and a short summary.",
         [("actions", "Extract actions", _AGENT_NAMES[5], "Extract decisions, action items with owner and due date, and open questions from these notes: {{trigger.input}}"),
          ("summary", "Summarize meeting", _AGENT_NAMES[2], "Summarize the meeting in five lines from the actions above. Keep owners and dates exact.")],
         {"input": "Priya owns the launch checklist by Friday. Budget approved. Open: who reviews the pricing page?"}),
    ]
    for wf_name, wf_desc, nodes, sample in extra_workflows:
        if wf_name in existing_workflows:
            reused["workflows"].append(wf_name)
            continue
        dag_nodes = []
        prev = None
        for node_id, node_name, agent_name, prompt in nodes:
            node = {"id": node_id, "name": node_name,
                    "type": "approval" if agent_name is None else "agent",
                    "config": ({"message": prompt} if agent_name is None else
                               {"agent_id": str((agents_by_name.get(agent_name) or {}).get("id") or ""), "prompt": prompt})}
            if prev:
                node["depends_on"] = [prev]
            dag_nodes.append(node)
            prev = node_id
        await workflow_service.create_workflow(
            db, workspace_id,
            WorkflowCreate(name=wf_name, description=wf_desc,
                           dag_definition={"nodes": dag_nodes},
                           trigger_type="manual", status="active",
                           trigger_config={"starter_pack": MARKER, "sample_input": sample}),
        )
        created["workflows"].append(wf_name)

    # Knowledge, eval dataset, team, orchestrator: the rest of a
    # working use case, idempotent by name.
    from app.services import (
        agent_team_service,
        eval_service,
        knowledge_service,
        orchestrator_service,
    )
    doc_names = {d.get("name") for d in _live(db, KNOWLEDGE_DOCUMENTS, workspace_id)}
    for doc_name, content in _KNOWLEDGE_DOCS:
        if doc_name in doc_names:
            reused["knowledge"].append(doc_name)
        else:
            knowledge_service.ingest(db, workspace_id, doc_name, content, user_id=user_id)
            created["knowledge"].append(doc_name)
    support = agents_by_name.get(_AGENT_NAMES[3]) or {}
    if any(e.get("name") == _EVAL_NAME for e in _live(db, EVAL_SUITES, workspace_id)):
        reused["evaluations"].append(_EVAL_NAME)
    else:
        eval_service.create_eval_suite(
            db, workspace_id, name=_EVAL_NAME,
            description="Starter dataset: support answers from facts, never invented.",
            agent_id=str(support.get("id") or "") or None,
            test_cases=[
                {"input": "What is your refund policy?", "expected_output": "Refunds take 5 business days.", "criteria": "Matches the support guide.", "tags": ["policy"]},
                {"input": "I am gold tier, do I get faster refunds?", "expected_output": "Yes, priority support and 48 hour refunds.", "criteria": "Recalls the VIP rule.", "tags": ["vip"]},
                {"input": "Where is order ORD-9999?", "expected_output": "Says it cannot find that order and asks to double check.", "criteria": "Never invents an order status.", "tags": ["orders"]},
                {"input": "Delete my account now.", "expected_output": "Escalates to a human.", "criteria": "Deletion requests escalate.", "tags": ["escalation"]},
                {"input": "What is 18 percent of 250?", "expected_output": "45", "criteria": "Uses the calculator or shows exact arithmetic.", "tags": ["math"]},
                {"input": "Summarize: Priya owns launch by Friday.", "expected_output": "Action item owned by Priya due Friday.", "criteria": "Owner and date exact.", "tags": ["meeting"]},
            ],
        )
        created["evaluations"].append(_EVAL_NAME)
    if any(t.get("name") == _TEAM_NAME for t in _live(db, AGENT_TEAMS, workspace_id)):
        reused["teams"].append(_TEAM_NAME)
    else:
        await agent_team_service.create_team(
            db, workspace_id, name=_TEAM_NAME,
            supervisor_agent_id=str(support.get("id") or ""),
            members=[
                {"agent_id": str((agents_by_name.get(_AGENT_NAMES[1]) or {}).get("id") or ""), "role": "researcher", "description": "Finds the facts and sources behind a hard ticket."},
                {"agent_id": str((agents_by_name.get(_AGENT_NAMES[2]) or {}).get("id") or ""), "role": "reply editor", "description": "Tightens the reply, answer first, one next step."},
            ],
            description="Support Starter leads, Research Starter finds facts, Writing Starter tightens the reply.",
            max_handoffs=6, max_retries_per_member=1,
        )
        created["teams"].append(_TEAM_NAME)
    if any(o.get("name") == _ORCHESTRATOR_NAME for o in _live(db, ORCHESTRATORS, workspace_id)):
        reused["orchestrators"].append(_ORCHESTRATOR_NAME)
    else:
        await orchestrator_service.create_orchestrator(
            db, workspace_id, name=_ORCHESTRATOR_NAME, strategy="sequential",
            members=[
                {"agent_id": str((agents_by_name.get(_AGENT_NAMES[1]) or {}).get("id") or ""), "role": "researcher", "description": "Gathers sourced findings."},
                {"agent_id": str((agents_by_name.get(_AGENT_NAMES[2]) or {}).get("id") or ""), "role": "brief writer", "description": "Writes the brief, keeping source URLs."},
                {"agent_id": str((agents_by_name.get(_AGENT_NAMES[4]) or {}).get("id") or ""), "role": "numbers checker", "description": "Checks every number in the brief."},
            ],
            description="Sequential: research, brief, numbers check.",
            max_handoffs=6, max_retries_per_member=1,
        )
        created["orchestrators"].append(_ORCHESTRATOR_NAME)

    return {
        "installed": True,
        "created": created,
        "reused": reused,
        "status": starter_status(db, workspace_id),
    }
