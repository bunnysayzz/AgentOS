"""Demo workspace API - one-click first-run experience + public guest demo.

Signed-in users get their own demo workspace via POST /demo/seed (as
before). Guests get the one public demo workspace via GET /demo/workspace
(auto-seeded on first visit, read-only) and can chat with its published
agents via POST /demo/chat (capped, demo provider key only). Demo chat
runs through the shared agent runtime, so the agent keeps its tools
and the run is traced like any other run.
"""

import json
import threading
import time
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import get_current_active_user, require_superuser
from app.core.database import get_db
from app.core.enums import LLMProvider
from app.core.rate_limit import client_ip
from app.core.rows import UserRow
from app.schemas.mcp import ChatCompletionResponse, ChatMessage
from app.services import agent_service, demo_service, mcp_service
from app.services.provider_service import (
    env_api_key_for_provider,
    get_api_key_for_provider,
    get_provider_config,
)

router = APIRouter(prefix="/demo", tags=["Demo"])

# ─── Guest chat caps ────────────────────────────────────────────────
# The demo runs on the operator's env-configured provider key, so guest
# chat is hard-capped per IP: 5 messages a minute, 20 an hour. A guest
# key sent as X-Demo-Api-Key is used for that one request only and never
# stored; when no demo key is configured the endpoint answers 503
# instead of faking a reply.
GUEST_CHAT_PER_MINUTE = 5
GUEST_CHAT_PER_HOUR = 20
GUEST_CHAT_MAX_MESSAGES = 10
GUEST_CHAT_MAX_CHARS = 2000
GUEST_CHAT_MAX_TOKENS = 1024

_chat_hits: dict[str, list[float]] = {}
_chat_hits_lock = threading.Lock()


def _guest_ip(request: Request) -> str:
    """Client IP from the trusted proxy hop, never a spoofed XFF entry."""
    return client_ip(request)


def _check_guest_chat_cap(ip: str, per_minute: int, per_hour: int) -> tuple[int, int]:
    """Sliding-window cap for guest chat; raises 429 when exceeded.

    Returns (remaining_this_minute, remaining_this_hour) after recording
    this hit, so the endpoint can surface them to the UI in headers.
    """
    now = time.monotonic()
    with _chat_hits_lock:
        if len(_chat_hits) > 5000:  # bound memory on a public endpoint
            _chat_hits.clear()
        hits = [t for t in _chat_hits.get(ip, []) if now - t < 3600]
        if len([t for t in hits if now - t < 60]) >= per_minute:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Demo chat limit reached: {per_minute} messages a minute. Wait a bit and try again.",
            )
        if len(hits) >= per_hour:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Demo chat limit reached: {per_hour} messages an hour per visitor.",
            )
        hits.append(now)
        _chat_hits[ip] = hits
        return per_minute - len([t for t in hits if now - t < 60]), per_hour - len(hits)


class DemoChatRequest(BaseModel):
    """Guest chat with one published demo agent."""

    agent_id: UUID
    messages: list[ChatMessage] = Field(min_length=1, max_length=GUEST_CHAT_MAX_MESSAGES)
    # True streams the reply token by token over SSE (#466); the
    # default keeps the plain JSON completion for API callers.
    stream: bool = False


def _terminal_receipt(event: dict, remaining: tuple[int, int] | None) -> dict:
    """Duration + post-message quota for a terminal demo event (#560)."""
    usage = event.get("usage") or {}
    out: dict = {"duration_ms": event.get("duration_ms", usage.get("duration_ms"))}
    if remaining is not None:
        out["remaining_minute"], out["remaining_hour"] = remaining
    return out


def _demo_stream_event(event: dict, remaining: tuple[int, int] | None = None) -> dict | None:
    """One runtime event, trimmed to what a guest may see (#466).

    Tool args and outputs stay server-side; the guest gets the tool
    name and whether it worked. Terminal events keep run id and
    usage so the chat can show a receipt for completed, failed and
    paused runs alike, not only for replies that landed. Terminal
    events also carry the post-message guest quota (#560): the
    response headers are set before the run starts, so the header
    line in the chat could keep showing the pre-message counts.
    """
    kind = event.get("type")
    run_id = event.get("run_id")
    if kind == "run_started":
        return {"type": kind, "run_id": run_id, "status": "running"}
    if kind == "model_delta":
        return {"type": kind, "run_id": run_id, "content": event.get("content") or ""}
    if kind == "tool_call_started":
        return {"type": kind, "run_id": run_id, "tool": event.get("tool")}
    if kind == "tool_call_completed":
        return {"type": kind, "run_id": run_id, "tool": event.get("tool"), "ok": bool(event.get("ok"))}
    if kind == "run_completed":
        return {
            "type": kind, "run_id": run_id, "status": "completed",
            "output": event.get("output") or "", "usage": event.get("usage") or {},
            **_terminal_receipt(event, remaining),
        }
    if kind == "run_paused":
        return {
            "type": kind, "run_id": run_id,
            "status": event.get("status") or "awaiting_approval",
            "error": (
                "This run is waiting for approval of a tool call "
                f"(run {run_id}). Demo guests can't approve tool calls: "
                "sign in and run it in your own workspace, or ask "
                "something that doesn't need that tool."
            ),
            "usage": event.get("usage") or {},
            **_terminal_receipt(event, remaining),
        }
    if kind == "run_failed":
        return {
            "type": kind, "run_id": run_id,
            "status": event.get("status") or "failed",
            "error": (
                "Demo chat is unavailable: the configured provider did not "
                "answer. Sign in and add your own provider key, or paste "
                "your own key in the chat box to use it for this session only."
            ),
            "usage": event.get("usage") or {},
            **_terminal_receipt(event, remaining),
        }
    return None


@router.post("/seed", status_code=201)
async def seed_demo(
    db=Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Create (or return) a populated demo workspace for the current user."""
    workspace = await demo_service.seed_demo_workspace(db, current_user)
    return {
        "id": workspace["id"],
        "name": workspace.get("name"),
        "slug": workspace.get("slug"),
        "message": "Demo workspace loaded - explore the agents, workflow, prompts and tools.",
    }


@router.get("/workspace")
async def get_public_demo_workspace(db=Depends(get_db)):
    """Public: the demo workspace guests read (auto-seeded on first visit).

    No auth. Returns the workspace summary (counts + published agents).
    The first visit seeds it, so this is the call the frontend's "Load
    demo workspace" button makes - it never 404s and never needs a login.
    Seeding takes a few seconds once; later calls are a single read.
    When the operator turned demo mode off, this answers 403.
    """
    from app.core import deployment

    if not deployment.is_demo_enabled(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo mode is disabled on this deployment. Sign in to create your own workspace.",
        )
    try:
        summary = await demo_service.demo_workspace_summary(db)
        if summary is None:
            await demo_service.ensure_demo_workspace(db)
            summary = await demo_service.demo_workspace_summary(db)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Demo workspace is not available right now: {e}",
        )
    if summary is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Demo workspace could not be seeded. Sign in to create your own workspace.",
        )
    return summary


@router.post("/chat")
async def demo_chat(
    body: DemoChatRequest,
    request: Request,
    response: Response,
    db=Depends(get_db),
):
    """Public: chat with one published demo agent (guest, capped).

    Read-only: the agent runs with a capped token budget and the
    operator's env-configured demo provider key, through the shared
    runtime, so its tools apply and the run is recorded in the trace
    store with tokens and cost. The guest's messages are not stored in
    memory; the provider call is recorded in the operator's own LLM-call
    telemetry (cost tracking) like any other completion. When no demo
    provider key is configured this answers 503 with a clear message
    instead of faking a reply, unless the guest sends their own key for
    the session (``X-Demo-Api-Key`` header): that key is used for this
    request only and is never stored anywhere.
    """
    from app.core import deployment

    if not deployment.is_demo_enabled(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Demo mode is disabled on this deployment. Sign in to use your own agents.",
        )
    values = deployment.effective_values(db)
    per_minute = int(values.get("guest_chat_per_minute") or GUEST_CHAT_PER_MINUTE)
    per_hour = int(values.get("guest_chat_per_hour") or GUEST_CHAT_PER_HOUR)
    remaining_minute, remaining_hour = _check_guest_chat_cap(
        _guest_ip(request), per_minute, per_hour
    )
    # Surface the caps to the demo chat UI (remaining counts per visitor).
    response.headers["X-Demo-Chat-Remaining-Minute"] = str(remaining_minute)
    response.headers["X-Demo-Chat-Remaining-Hour"] = str(remaining_hour)

    demo = await demo_service.get_demo_workspace(db)
    if demo is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Demo workspace is not seeded yet. Try again in a moment.",
        )

    agent = await agent_service.get_published_agent_by_id(db, str(body.agent_id))
    if agent is None or str(agent.get("workspace_id") or "") != str(demo["id"]):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Agent not found or not published in the demo workspace",
        )

    # The demo key is the operator's env-configured provider key, read from
    # the stored provider config (seeded from env at startup). A guest may
    # instead send their own key for this request only (X-Demo-Api-Key):
    # it is used for this one call and never stored.
    byok_key = (request.headers.get("x-demo-api-key") or "").strip() or None
    try:
        provider = LLMProvider(str(agent.get("model_provider") or "openai"))
    except ValueError:
        provider = LLMProvider.OPENAI
    config = await get_provider_config(db, provider)
    if not byok_key and (not config or not config.get("is_active") or not get_api_key_for_provider(config)):
        # Env fallback (#493): the operator key is in env but the
        # stored row is missing/unusable. Use it for this request
        # (server-side only, caps above still apply) and heal the
        # stored row so dashboard/health agree afterwards.
        env_key = env_api_key_for_provider(provider)
        if env_key:
            byok_key = env_key
            try:
                from app.schemas.mcp import ProviderConfigCreate
                from app.services import provider_service as _ps

                await _ps.upsert_provider_config(
                    db,
                    ProviderConfigCreate(
                        provider=provider,
                        api_key=env_key,
                        base_url=_ps.env_base_url_for_provider(provider),
                        default_model=str(agent.get("model_name") or "") or None,
                    ),
                )
            except Exception:
                pass  # the request still runs on the env key
    if not byok_key and (not config or not config.get("is_active") or not get_api_key_for_provider(config)):
        # Cloudflare fallback: demo agents seeded on a provider this
        # deployment never configured (openai with no key) used to 503
        # here before the runtime fallback chain ever ran. When the
        # operator set CLOUDFLARE_API_TOKEN plus CLOUDFLARE_ACCOUNT_ID,
        # seed that provider (never overwriting a configured row) and
        # let the runtime chain serve the chat from Workers AI. Caps
        # above still apply. No byok_key: that override would be sent
        # to the agent's named provider, not to Cloudflare.
        cf_key = env_api_key_for_provider(LLMProvider.CLOUDFLARE)
        from app.services import provider_service as _ps

        cf_url = _ps.env_base_url_for_provider(LLMProvider.CLOUDFLARE)
        cf_config = await get_provider_config(db, LLMProvider.CLOUDFLARE)
        cf_ready = bool(
            cf_config
            and cf_config.get("is_active")
            and get_api_key_for_provider(cf_config)
        )
        if not cf_ready and cf_key and cf_url:
            try:
                from app.schemas.mcp import ProviderConfigCreate

                await _ps.upsert_provider_config(
                    db,
                    ProviderConfigCreate(
                        provider=LLMProvider.CLOUDFLARE,
                        api_key=cf_key,
                        base_url=cf_url,
                        default_model="@cf/meta/llama-3.1-8b-instruct",
                    ),
                )
                cf_ready = True
            except Exception:
                cf_ready = False
        if not cf_ready:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Demo chat is unavailable: a provider is named for this "
                    "demo, but it is not configured with a usable provider "
                    "key on this deployment. Sign in and add your own "
                    "provider key, or paste your own key in the chat box "
                    "to use it for this session only."
                ),
            )

    for msg in body.messages:
        if msg.role not in ("user", "assistant"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Demo chat only accepts user and assistant messages.",
            )
        if len(msg.content or "") > GUEST_CHAT_MAX_CHARS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"One message is over {GUEST_CHAT_MAX_CHARS} characters.",
            )

    # Demo chat runs through the same runtime as every other agent run,
    # so the agent keeps its tools (the demo Research Analyst has the
    # knowledge-base search tool bound, and the old tools=None call
    # answered from model knowledge alone) and the run lands in the trace
    # store with its tokens and cost, visible on Dashboard and Telemetry
    # like any run.
    # Guest turns are not stored as session memory: one shared session
    # would leak one visitor's chat into another's.
    from datetime import datetime, timezone

    from app.services import agent_runtime

    last_message = body.messages[-1]
    history = body.messages[-GUEST_CHAT_MAX_MESSAGES:-1]
    max_tokens = min(
        int(agent.get("max_tokens") or GUEST_CHAT_MAX_TOKENS),
        GUEST_CHAT_MAX_TOKENS,
    )
    if body.stream:
        # SSE variant (#466): same caps, same runtime, same trace,
        # but provider chunks reach the guest as they arrive and the
        # terminal event carries the receipt even when the run fails
        # or parks. Validation above already ran, so a bad request
        # still answers a plain HTTP error, never a broken stream.
        async def _event_source():
            completed = False
            async for event in agent_runtime.run_agent_stream(
                db,
                agent,
                last_message.content or "",
                user_id=None,
                store_memory=False,
                history=history,
                max_tokens_per_call=max_tokens,
                api_key_override=byok_key,
                budget_overrides={"max_turns": 5},
                stream_deltas=True,
                approval_unavailable_reason=(
                    "This tool needs approval before it runs, and demo "
                    "guests cannot approve tool calls. Sign up free and "
                    "run it in your own workspace, where you approve "
                    "your own writes. Tell the user that plainly."
                ),
            ):
                trimmed = _demo_stream_event(event, (remaining_minute, remaining_hour))
                if trimmed is None:
                    continue
                if trimmed["type"] == "run_completed":
                    completed = True
                yield f"data: {json.dumps(trimmed, default=str)}\n\n"
            if completed and not byok_key:
                try:
                    from app.services import provider_service

                    provider_service.mark_provider_success(db, provider)
                except Exception:  # noqa: BLE001 - health stamp never fails chat
                    pass

        return StreamingResponse(
            _event_source(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "X-Demo-Chat-Remaining-Minute": str(remaining_minute),
                "X-Demo-Chat-Remaining-Hour": str(remaining_hour),
            },
        )
    try:
        result = await agent_runtime.run_agent(
            db,
            agent,
            last_message.content or "",
            user_id=None,
            store_memory=False,
            history=history,
            max_tokens_per_call=max_tokens,
            api_key_override=byok_key,
            budget_overrides={"max_turns": 5},
            approval_unavailable_reason=(
                    "This tool needs approval before it runs, and demo "
                    "guests cannot approve tool calls. Sign up free and "
                    "run it in your own workspace, where you approve "
                    "your own writes. Tell the user that plainly."
                ),
        )
    except mcp_service.MCPError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    if result.get("status") != "completed":
        run_status = result.get("status")
        if run_status in ("awaiting_approval", "paused"):
            # The run is parked waiting for an approval, not broken. A
            # 503 says the service failed and sends the guest nowhere;
            # a 409 says the run is waiting and how to proceed, and
            # the run id lets the guest (or the owner) pick it up
            # again. Demo guests cannot approve tool calls, so the way
            # forward is signing in to run it in their own workspace,
            # or asking something that does not need that tool.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "This run is waiting for approval of a tool call "
                    f"(run {result.get('run_id')}). Demo guests can't "
                    "approve tool calls: sign in and run it in your own "
                    "workspace, or ask something that doesn't need that tool."
                ),
            )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Demo chat is unavailable: the configured provider did not "
                "answer. Sign in and add your own provider key, or paste "
                "your own key in the chat box to use it for this session only."
            ),
        )
    usage = result.get("usage") or {}
    if not byok_key:
        # A completed demo chat proves the stored provider key works.
        # Record it so provider health stops reading degraded or
        # unverified right after a successful reply. A guest BYOK key
        # proves nothing about the stored config, so it never stamps.
        try:
            from app.services import provider_service

            provider_service.mark_provider_success(
                db, result.get("provider") or provider
            )
        except Exception:  # noqa: BLE001 - health stamp never fails chat
            pass
    return ChatCompletionResponse(
        run_id=str(result.get("run_id")) if result.get("run_id") else None,
        id=f"chatcmpl-{result.get('run_id')}",
        model=result.get("model") or str(agent.get("model_name") or "gpt-4o-mini"),
        provider=LLMProvider(result.get("provider") or agent.get("model_provider") or "openai"),
        choices=[{
            "index": 0,
            "message": {"role": "assistant", "content": result.get("output") or ""},
            "finish_reason": "stop",
        }],
        usage={
            "prompt_tokens": usage.get("prompt_tokens") or 0,
            "completion_tokens": usage.get("completion_tokens") or 0,
            "total_tokens": usage.get("total_tokens") or 0,
            "duration_ms": usage.get("duration_ms"),
        },
        cost_usd=usage.get("cost_usd") or 0.0,
        duration_ms=usage.get("duration_ms"),
        created=datetime.now(timezone.utc),
    )


@router.post("/reset", status_code=200)
async def reset_demo(
    db=Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Re-seed the public demo workspace from scratch (superuser only).

    Deletes the demo workspace and everything the seeder owns in it, then
    re-seeds. This is what the hourly reset job calls; operators can also
    call it by hand after editing seed content.
    """
    workspace = await demo_service.reset_demo_workspace(db)
    return {
        "id": workspace["id"],
        "name": workspace.get("name"),
        "slug": workspace.get("slug"),
        "message": "Demo workspace reset to seed state.",
    }
