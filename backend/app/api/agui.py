"""AG-UI event stream (batch 12, #412 remainder).

External access stays GraphQL and MCP for data, plus this one
documented exception: AG-UI is an SSE event protocol, so it cannot
ride GraphQL polling without breaking the standard. It mounts at
/ag-ui (outside the internal REST prefix), is API-key gated like
MCP, and runs through the same budget and approval gate as UI runs.
A parked approval ends the stream with a CUSTOM event naming the
run to approve in AgentOS; AG-UI clients never approve writes.
"""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from app.core.database import get_db
from app.core.db import AnyDB

router = APIRouter(prefix="/ag-ui", tags=["AG-UI"])


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, default=str)}\n\n"


def translate_event(event: dict, thread_id: str, run_id: str,
                    message_id: str,
                    include_output: bool = True) -> list[dict]:
    """AgentOS stream event -> AG-UI events."""
    kind = event.get("type")
    if kind == "run_started":
        return [{"type": "RUN_STARTED", "threadId": thread_id,
                 "runId": str(event.get("run_id") or run_id)}]
    if kind == "model_delta":
        delta = event.get("delta") or event.get("content") or ""
        if not delta:
            return []
        return [{"type": "TEXT_MESSAGE_CONTENT", "messageId": message_id,
                 "delta": str(delta)}]
    if kind == "tool_call_started":
        tool_call_id = str(event.get("tool_call_id") or event.get("id")
                           or uuid.uuid4())
        return [
            {"type": "TOOL_CALL_START", "toolCallId": tool_call_id,
             "toolCallName": str(event.get("tool") or event.get("name") or "tool"),
             "parentMessageId": message_id},
            {"type": "TOOL_CALL_ARGS", "toolCallId": tool_call_id,
             "delta": json.dumps(event.get("args") or {}, default=str)},
            {"type": "TOOL_CALL_END", "toolCallId": tool_call_id},
        ]
    if kind == "tool_call_completed":
        return [{"type": "TOOL_CALL_RESULT",
                 "messageId": str(uuid.uuid4()),
                 "toolCallId": str(event.get("tool_call_id") or ""),
                 "content": json.dumps(event.get("result") or {}, default=str)[:8000],
                 "role": "tool"}]
    if kind == "run_completed":
        out = []
        output = event.get("output") or ""
        if output and include_output:
            out.append({"type": "TEXT_MESSAGE_CONTENT",
                        "messageId": message_id, "delta": str(output)})
        out.append({"type": "TEXT_MESSAGE_END", "messageId": message_id})
        out.append({"type": "RUN_FINISHED", "threadId": thread_id,
                    "runId": str(event.get("run_id") or run_id),
                    "result": {"usage": event.get("usage"),
                               "receipts": event.get("receipts")}})
        return out
    if kind == "run_paused":
        return [
            {"type": "CUSTOM", "name": "agentos.approval_required",
             "value": {"runId": str(event.get("run_id") or run_id),
                       "pendingApproval": event.get("pending_approval"),
                       "note": "Approve or reject in AgentOS, then poll "
                               "the run. AG-UI clients cannot approve writes."}},
            {"type": "RUN_FINISHED", "threadId": thread_id,
             "runId": str(event.get("run_id") or run_id),
             "result": {"status": "awaiting_approval"}},
        ]
    if kind == "run_failed":
        return [{"type": "RUN_ERROR",
                 "message": "Run failed. Check the run in AgentOS for detail.",
                 "code": str(event.get("status") or "failed")}]
    return [{"type": "CUSTOM", "name": f"agentos.{kind}", "value": event}]


@router.post("/{workspace_id}/{agent_id}")
async def agui_run(
    workspace_id: str,
    agent_id: str,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Run one agent, streaming AG-UI events. API key required
    (write scope); the key owner must belong to the workspace."""
    from app.services import agent_service, api_key_service, workspace_service

    api_key = request.headers.get("x-api-key") or ""
    auth = request.headers.get("authorization") or ""
    if not api_key and auth.lower().startswith("bearer "):
        api_key = auth[7:].strip()
    try:
        key_row = api_key_service.verify_api_key(db, api_key, ["write"])
    except api_key_service.ApiKeyInsufficientScopeError as exc:
        raise HTTPException(status_code=403, detail=exc.message)
    if key_row is None:
        raise HTTPException(
            status_code=401,
            detail="AG-UI needs a valid AgentOS API key (X-API-Key).",
        )
    membership = await workspace_service.get_workspace_membership(
        db, str(key_row.get("user_id")), str(workspace_id)
    )
    if membership is None:
        raise HTTPException(status_code=403, detail="API key owner is not in this workspace.")
    if str(membership.get("role") or "").lower() == "viewer":
        raise HTTPException(
            status_code=403,
            detail="Viewers cannot run agents. Member role or above required.")
    agent = await agent_service.get_agent_by_id(db, str(agent_id))
    if agent is None or str(agent.get("workspace_id")) != str(workspace_id):
        raise HTTPException(status_code=404, detail="Agent not found.")
    body = await request.json()
    messages = body.get("messages") or []
    user_text = ""
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            user_text = content if isinstance(content, str) else json.dumps(content)
            break
    if not user_text.strip():
        raise HTTPException(status_code=400, detail="AG-UI input needs a user message.")
    thread_id = str(body.get("threadId") or uuid.uuid4())
    run_id = str(body.get("runId") or uuid.uuid4())
    message_id = str(uuid.uuid4())

    async def stream():
        from app.services import agent_runtime

        yield _sse({"type": "TEXT_MESSAGE_START", "messageId": message_id,
                    "role": "assistant"})
        sent_text = False
        try:
            async for event in agent_runtime.run_agent_stream(
                db, agent, user_text,
                session_id=thread_id,
                user_id=str(key_row.get("user_id")),
                trigger_source="ag-ui",
                stream_deltas=True,
            ):
                if event.get("type") == "model_delta" and event.get("content"):
                    sent_text = True
                for translated in translate_event(
                        event, thread_id, run_id, message_id,
                        include_output=not sent_text):
                    yield _sse(translated)
        except Exception as exc:  # noqa: BLE001 - stream must end clean
            yield _sse({"type": "RUN_ERROR", "message": "Run failed. Check the run in AgentOS for detail.",
                        "code": "run_error"})

    return StreamingResponse(
        stream(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
