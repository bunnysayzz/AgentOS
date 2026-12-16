#!/usr/bin/env python3
"""Seed a local-mode AgentOS backend for the demo capture.

Talks only to the local backend API (default http://127.0.0.1:8000/api/v1,
local mode: synthetic local user, no token, no real key anywhere).

Order of work:
  1. Wait for the backend, then POST /demo/seed. That is the product's
     own seed: Demo Workspace with Support Hero / Research Analyst /
     Brief Writer / Code Reviewer, the builtin order-status and
     knowledge-base tools (server-created, so they really execute),
     demo orders, workflows, prompts, memory and a budget. Creating
     those tools through the public API instead would be refused as
     forged builtin identity, and a custom copy would not execute.
  2. Point the workspace provider at the mock LLM (agentrouter slot,
     base_url = mock, dummy key). Every run below is then a real run
     through the real runtime; only the model is a local mock.
  3. Add what the demo seed does not have: a Reviewer agent, a canvas
     workflow whose prompts carry {{node.response}} click-to-map
     tokens, a refund-policy knowledge document (v0.4.23 endpoint,
     memory-entry fallback on older builds), a budget cap, and a
     pending invite. Connector catalog is read only, never connected.
  4. Run agents and the workflow a few times so dashboard, telemetry
     and budget attribution have real rows to show.

Idempotent-ish: existing agents/workflows/documents are reused by
name, runs are skipped when enough completed runs already exist.
Every step prints; a hard failure exits non-zero with the API error.
IDs land in seed.json next to this script (SEED_JSON overrides).
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API = os.environ.get("AGENTOS_API", "http://127.0.0.1:8000/api/v1").rstrip("/")
MOCK_LLM_URL = os.environ.get("MOCK_LLM_URL", "http://127.0.0.1:8899/v1").rstrip("/")
SEED_JSON = Path(os.environ.get("SEED_JSON", Path(__file__).with_name("seed.json")))
PROVIDER = "agentrouter"
MODEL = "deepseek/deepseek-v4-flash"

REFUND_POLICY = """# Refund Policy

Refunds are processed within 5 business days of approval, back to the
original payment method. The customer gets an email when the refund
is approved and again when the bank settles it.

## Gold tier

VIP customers (tier gold and above) get priority support and 48-hour
refunds. The 48 hours start when support approves the refund, not
when the ticket is opened.

## Damaged or wrong items

Damaged or wrong items are refunded in full, including shipping,
once a photo of the damage is attached to the ticket. No return
pickup is needed for items under $50.

## Order tracking

Orders leave the Mumbai hub the same morning they are packed and
usually arrive within 3 business days. A tracking update is sent
when the order is out for delivery.
"""


def log(step, message):
    print(f"[seed] {step}: {message}", flush=True)


class ApiError(Exception):
    def __init__(self, method, path, status, body):
        super().__init__(f"{method} {path} -> HTTP {status}: {body[:400]}")
        self.status = status
        self.body = body


def call(method, path, body=None, timeout=120):
    req = urllib.request.Request(
        API + path,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raise ApiError(method, path, exc.code, exc.read().decode("utf-8", "replace")) from None
    except urllib.error.URLError as exc:
        raise ApiError(method, path, 0, f"connection failed: {exc.reason}") from None


def wait_for_backend():
    root = API[: -len("/api/v1")] if API.endswith("/api/v1") else API
    for attempt in range(60):
        try:
            req = urllib.request.Request(root + "/health")
            with urllib.request.urlopen(req, timeout=5) as resp:
                if resp.status == 200:
                    log("backend", f"healthy at {root} (attempt {attempt + 1})")
                    return
        except Exception:
            pass
        time.sleep(2)
    raise SystemExit(f"[seed] FAIL: backend never became healthy at {root}/health")


def find_workspace():
    """Demo seed first, then reuse whatever workspace the local user has."""
    try:
        _, seeded = call("POST", "/demo/seed")
        log("workspace", f"demo seed -> {seeded.get('name')} ({seeded.get('id')})")
        return seeded["id"], seeded.get("name") or "Demo Workspace"
    except ApiError as exc:
        log("workspace", f"demo seed unavailable ({exc}); falling back to list")

    _, workspaces = call("GET", "/workspaces")
    workspaces = workspaces or []
    for wanted in (
        lambda w: w.get("is_personal"),
        lambda w: w.get("name") == "Personal",
        lambda w: not w.get("is_demo"),
        lambda w: True,
    ):
        for ws in workspaces:
            if wanted(ws):
                log("workspace", f"reusing {ws.get('name')} ({ws.get('id')})")
                return ws["id"], ws.get("name") or ""
    _, created = call(
        "POST",
        "/workspaces",
        {"name": "Demo Workspace", "description": "Seeded for the demo capture."},
    )
    log("workspace", f"created {created.get('name')} ({created.get('id')})")
    return created["id"], created.get("name") or "Demo Workspace"


def point_provider_at_mock(ws_id):
    _, resp = call(
        "PUT",
        f"/workspaces/{ws_id}/providers/{PROVIDER}",
        {
            "provider": PROVIDER,
            # Dummy value, only ever sent to the local mock. Not a key.
            "api_key": "demo-mock-key-not-real",
            "default_model": MODEL,
            "base_url": MOCK_LLM_URL,
        },
    )
    log("provider", f"{PROVIDER} -> {MOCK_LLM_URL} model {MODEL} ({resp})")
    try:
        _, test = call("POST", f"/workspaces/{ws_id}/providers/{PROVIDER}/test")
        log("provider", f"connection test: {test}")
    except ApiError as exc:
        log("provider", f"connection test failed (continuing): {exc}")


def ensure_tools(ws_id):
    _, tools = call("GET", f"/workspaces/{ws_id}/tools")
    by_base = {}
    for tool in tools or []:
        slug = tool.get("slug") or ""
        for base in ("get-order-status", "search-knowledge-base"):
            if slug == base or slug.startswith(base + "-"):
                by_base[base] = tool
    log("tools", f"found {sorted(by_base)} of get-order-status/search-knowledge-base")
    if len(by_base) < 2:
        log(
            "tools",
            "WARNING: builtin demo tools missing (demo seed did not run?). "
            "Support Hero runs will answer without a tool call.",
        )
    return by_base


def ensure_agents(ws_id, tools):
    _, agents = call("GET", f"/workspaces/{ws_id}/agents")
    by_name = {a["name"]: a for a in agents or []}
    order_tool = tools.get("get-order-status", {}).get("id")
    kb_tool = tools.get("search-knowledge-base", {}).get("id")
    wanted = [
        (
            "Support Hero",
            "Answers customer questions from the knowledge base and order lookup.",
            "You are Support Hero, a friendly customer-support assistant. "
            "Use the order-status tool for order questions and the "
            "knowledge base for policy questions. Keep replies short "
            "and warm. Never invent order details.",
            [t for t in (order_tool, kb_tool) if t],
            0.4,
        ),
        (
            "Research Analyst",
            "Researches a topic and returns a sourced brief.",
            "You are Research Analyst. Return an executive summary, key "
            "findings with sources, and open questions. Never invent a source.",
            [kb_tool] if kb_tool else [],
            0.5,
        ),
        (
            "Brief Writer",
            "Turns raw notes into crisp executive briefs.",
            "You are Brief Writer. Convert notes into a tight executive "
            "brief: headline, key points, recommendation.",
            [],
            0.7,
        ),
        (
            "Reviewer",
            "Reviews drafts and diffs against the launch checklist.",
            "You are Reviewer. Check the draft for correctness, missing "
            "tests and unclear wording. Be direct and specific.",
            [],
            0.2,
        ),
    ]
    ids = {}
    for name, description, prompt, tool_ids, temperature in wanted:
        if name in by_name:
            ids[name] = by_name[name]["id"]
            log("agents", f"reuse {name} ({ids[name]})")
            continue
        _, created = call(
            "POST",
            f"/workspaces/{ws_id}/agents",
            {
                "name": name,
                "description": description,
                "system_prompt": prompt,
                "model_provider": PROVIDER,
                "model_name": MODEL,
                "temperature": temperature,
                "max_tokens": 1024,
                "tool_ids": tool_ids,
            },
        )
        ids[name] = created["id"]
        log("agents", f"created {name} ({ids[name]}) tools={tool_ids}")
    return ids


def ensure_workflow(ws_id, agent_ids):
    """Canvas workflow with click-to-map tokens already in the prompts.

    Node prompts reference upstream outputs as {{classify.response}}
    and {{research.response}}: the same token shape the inspector's
    Map a field picker inserts, so the canvas scene can show a token,
    then map another field next to it. The text sits in both
    config.input (the field the inspector edits, with the picker) and
    config.prompt (the template the engine renders for agent nodes).
    """
    name = "Launch Brief Pipeline"
    _, workflows = call("GET", f"/workspaces/{ws_id}/workflows")
    for wf in workflows or []:
        if wf.get("name") == name:
            log("workflow", f"reuse {name} ({wf['id']})")
            return wf["id"]
    dag = {
        "nodes": [
            {
                "id": "classify",
                "name": "Classify ticket",
                "type": "agent",
                "position": {"x": 0, "y": 120},
                "config": {
                    "agent_id": agent_ids["Support Hero"],
                    "input": "Classify this ticket as billing, product or other: {{trigger.input}}",
                    "prompt": "Classify this ticket as billing, product or other: {{trigger.input}}",
                },
            },
            {
                "id": "research",
                "name": "Research topic",
                "type": "agent",
                "position": {"x": 340, "y": 120},
                "config": {
                    "agent_id": agent_ids["Research Analyst"],
                    "input": "Research the topic behind this classification: {{classify.response}}",
                    "prompt": "Research the topic behind this classification: {{classify.response}}",
                },
                "depends_on": ["classify"],
            },
            {
                "id": "brief",
                "name": "Write brief",
                "type": "agent",
                "position": {"x": 680, "y": 120},
                "config": {
                    "agent_id": agent_ids["Brief Writer"],
                    "input": "Turn these findings into a tight executive brief: {{research.response}}",
                    "prompt": "Turn these findings into a tight executive brief: {{research.response}}",
                },
                "depends_on": ["research"],
            },
            {
                "id": "review",
                "name": "Review brief",
                "type": "agent",
                "position": {"x": 1020, "y": 120},
                "config": {
                    "agent_id": agent_ids["Reviewer"],
                    "input": "Review this brief against the launch checklist: {{brief.response}}",
                    "prompt": "Review this brief against the launch checklist: {{brief.response}}",
                },
                "depends_on": ["brief"],
            },
        ],
        "edges": [
            {"source": "trigger", "target": "classify"},
            {"source": "classify", "target": "research"},
            {"source": "research", "target": "brief"},
            {"source": "brief", "target": "review"},
        ],
    }
    _, created = call(
        "POST",
        f"/workspaces/{ws_id}/workflows",
        {
            "name": name,
            "description": (
                "Classifies a ticket, researches it, writes a brief and "
                "reviews it. Each step maps the previous step's output."
            ),
            "trigger_type": "manual",
            "dag_definition": dag,
        },
    )
    log("workflow", f"created {name} ({created['id']})")
    return created["id"]


def ensure_knowledge(ws_id):
    """Refund-policy document. v0.4.23 knowledge endpoint, else memory."""
    try:
        _, listed = call("GET", f"/workspaces/{ws_id}/knowledge/documents")
        docs = (listed or {}).get("documents") or []
        for doc in docs:
            if doc.get("name") == "refund-policy.md":
                log("knowledge", f"reuse refund-policy.md ({doc.get('id')})")
                return {"document_id": doc.get("id"), "via": "knowledge"}
        _, created = call(
            "POST",
            f"/workspaces/{ws_id}/knowledge/documents",
            {"name": "refund-policy.md", "content": REFUND_POLICY},
        )
        doc_id = created.get("id") or (created.get("document") or {}).get("id")
        log("knowledge", f"ingested refund-policy.md ({doc_id}): {str(created)[:200]}")
        _, search = call(
            "GET", f"/workspaces/{ws_id}/knowledge/search?q=refund%20policy"
        )
        log(
            "knowledge",
            f"test search citations={len((search or {}).get('citations') or [])} "
            f"sufficient={(search or {}).get('sufficient')}",
        )
        return {"document_id": doc_id, "via": "knowledge"}
    except ApiError as exc:
        if exc.status != 404:
            raise
        log("knowledge", "knowledge endpoint 404 (pre-v0.4.23 build), using memory entry")

    _, entries = call("GET", f"/workspaces/{ws_id}/memory?limit=100")
    for entry in entries or []:
        if "refund policy" in (entry.get("content") or "").lower():
            log("knowledge", "refund policy already in memory, reusing")
            return {"document_id": None, "via": "memory"}
    _, created = call(
        "POST",
        f"/workspaces/{ws_id}/memory",
        {
            "role": "user",
            "content": (
                "Refund policy: refunds are processed within 5 business "
                "days of approval. Gold-tier and above customers get "
                "priority support and 48-hour refunds."
            ),
            "memory_type": "fact",
            "session_id": "demo-knowledge",
            "metadata": {"source": "seed", "topic": "refund policy"},
            "pinned": True,
        },
    )
    log("knowledge", f"memory entry created ({created.get('id')})")
    return {"document_id": None, "via": "memory"}


def set_budget(ws_id, agent_ids):
    per_agent = {}
    if agent_ids.get("Support Hero"):
        per_agent[agent_ids["Support Hero"]] = 10.0
    _, resp = call(
        "PATCH",
        f"/workspaces/{ws_id}/budget",
        {
            "monthly_limit_usd": 25.0,
            "daily_limit_usd": 5.0,
            "alert_threshold_pct": 80,
            "hard_limit": True,
            "per_agent_limits": per_agent or None,
        },
    )
    log("budget", f"cap set monthly=25 daily=5 hard_limit=true -> {str(resp)[:200]}")


def show_connector_catalog(ws_id):
    """Read-only: the capture shows the catalog, it never connects one."""
    _, catalog = call("GET", f"/workspaces/{ws_id}/connectors")
    items = catalog if isinstance(catalog, list) else (catalog or {}).get("connectors") or []
    names = [c.get("name") for c in items if isinstance(c, dict)]
    log("connectors", f"catalog has {len(items)} connectors: {names[:12]}")
    return names


def try_second_member(ws_id):
    """Add a second member if the API allows it, else log and move on.

    Local mode has one synthetic user, and personal/demo workspaces
    refuse added members, so this normally skips. A pending invite is
    created instead so the Members scene shows a real invite row,
    labelled pending, not a fake member.
    """
    try:
        _, members = call("GET", f"/workspaces/{ws_id}/members")
        log("members", f"current members: {len(members or [])} -> {members}")
    except ApiError as exc:
        log("members", f"list failed (continuing): {exc}")
        members = []
    if len(members or []) >= 2:
        log("members", "already has a second member, nothing to do")
        return {"member_added": False, "reason": "already present"}

    try:
        _, invite = call(
            "POST",
            f"/workspaces/{ws_id}/team/invites",
            {"email": "teammate@example.com", "role": "member"},
        )
        # Never print the one-time invite token.
        safe = {k: v for k, v in (invite or {}).items() if "token" not in k}
        log("members", f"second member not addable in local mode; pending invite created: {safe}")
        return {"member_added": False, "invite": safe}
    except ApiError as exc:
        log("members", f"skip: invite refused too ({exc})")
        return {"member_added": False, "reason": str(exc)}


def run_agent(ws_id, agent_id, label, prompt):
    _, run = call(
        "POST",
        f"/workspaces/{ws_id}/agents/{agent_id}/runs",
        {"input": prompt, "mode": "sync"},
        timeout=180,
    )
    status = (run or {}).get("status")
    output = str((run or {}).get("output") or (run or {}).get("error") or "")[:160]
    log("runs", f"{label}: status={status} output={output!r}")
    return run


def seed_runs(ws_id, agent_ids, workflow_id):
    """A few real runs so dashboard/telemetry/budget are not empty."""
    support = agent_ids["Support Hero"]
    try:
        _, existing = call("GET", f"/workspaces/{ws_id}/agents/{support}/runs")
        rows = existing.get("runs") if isinstance(existing, dict) else existing
        done = [
            r for r in (rows or [])
            if isinstance(r, dict) and r.get("status") in ("completed", "succeeded")
        ]
    except ApiError:
        done = []
    if len(done) >= 4:
        log("runs", f"{len(done)} completed Support Hero runs already exist, skipping")
        return {"skipped": True, "existing_completed": len(done)}

    runs = []
    plan = [
        ("Support Hero", "Where is my order ORD-1234?"),
        ("Support Hero", "What is your refund policy?"),
        ("Support Hero", "Can you check order ORD-1234 for me?"),
        ("Research Analyst", "Research why support tickets cluster on refunds."),
        ("Brief Writer", "Write an executive brief: shipped v1.2, fixed checkout latency, onboarded 3 enterprise teams."),
        ("Reviewer", "Review this launch brief draft for gaps before we ship."),
    ]
    for label, prompt in plan:
        try:
            run = run_agent(ws_id, agent_ids[label], label, prompt)
            runs.append({"agent": label, "id": (run or {}).get("run_id") or (run or {}).get("id"), "status": (run or {}).get("status")})
        except ApiError as exc:
            log("runs", f"{label} run FAILED (continuing): {exc}")
            runs.append({"agent": label, "error": str(exc)})

    # One workflow execution, started and polled to a terminal state.
    # A fresh workflow is a draft: test runs may start from draft,
    # live runs need ACTIVE, so is_test=true is the honest path here.
    try:
        _, execution = call(
            "POST",
            f"/workspaces/{ws_id}/workflows/{workflow_id}/execute",
            {
                "input_data": {"input": "Customer asks where order ORD-1234 is and whether a refund is possible."},
                "is_test": True,
            },
        )
        exec_id = execution["id"]
        log("runs", f"workflow execution created ({exec_id}) status={execution.get('status')}")
        call("POST", f"/workspaces/{ws_id}/workflows/{workflow_id}/executions/{exec_id}/start")
        deadline = time.time() + 180
        status = "pending"
        while time.time() < deadline:
            _, current = call(
                "GET", f"/workspaces/{ws_id}/workflows/{workflow_id}/executions/{exec_id}"
            )
            status = (current or {}).get("status")
            if status in ("completed", "succeeded", "failed", "cancelled"):
                break
            time.sleep(3)
        log("runs", f"workflow execution {exec_id} finished status={status}")
        runs.append({"workflow_execution": exec_id, "status": status})
    except ApiError as exc:
        log("runs", f"workflow run FAILED (continuing): {exc}")
        runs.append({"workflow_error": str(exc)})
    return {"runs": runs}


def main():
    wait_for_backend()
    ws_id, ws_name = find_workspace()
    point_provider_at_mock(ws_id)
    tools = ensure_tools(ws_id)
    agent_ids = ensure_agents(ws_id, tools)
    workflow_id = ensure_workflow(ws_id, agent_ids)
    knowledge = ensure_knowledge(ws_id)
    set_budget(ws_id, agent_ids)
    connector_names = show_connector_catalog(ws_id)
    members = try_second_member(ws_id)
    runs = seed_runs(ws_id, agent_ids, workflow_id)

    seed = {
        "api": API,
        "mock_llm_url": MOCK_LLM_URL,
        "workspace_id": ws_id,
        "workspace_name": ws_name,
        "provider": PROVIDER,
        "model": MODEL,
        "tools": {base: tool.get("id") for base, tool in tools.items()},
        "agents": agent_ids,
        "workflow_id": workflow_id,
        "workflow_name": "Launch Brief Pipeline",
        "knowledge": knowledge,
        "connectors": connector_names,
        "members": members,
        "runs": runs,
    }
    SEED_JSON.write_text(json.dumps(seed, indent=2) + "\n")
    log("done", f"seed written to {SEED_JSON}")
    print(json.dumps(seed, indent=2))


if __name__ == "__main__":
    try:
        main()
    except ApiError as exc:
        print(f"[seed] FAIL: {exc}", file=sys.stderr)
        sys.exit(1)
