"""AgentOS Studio - FastAPI Application Entry Point."""

import asyncio
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

logger = logging.getLogger(__name__)

from app.api import router as api_router
from app.core.collections import DEPLOYMENT_SETTINGS
from app.core.config import settings
from app.core.db import AnyDB, make_db

# ─── Deployment config validation (fail fast, before serving) ────────
# An invalid AGENTOS_MODE / AGENTOS_AUTH_MODE or a local-mode bind on
# 0.0.0.0 without the explicit risk flag must kill startup with a clear
# error, never serve a deployment the operator did not ask for. SSO is
# an extra login path (AGENTOS_SSO_*), not an auth mode, so "sso" is
# still not a valid AGENTOS_AUTH_MODE value (see config.py).
settings.mode  # raises ValueError on an unknown mode
settings.effective_auth_mode  # raises ValueError on an unknown auth mode
settings.validate_local_mode_bind()

# Auth is Firebase-owned, so there is no server-side admin password to set:
# AGENTOS_ADMIN_PASSWORD would silently do nothing. Refuse it loudly.
import os as _os

if _os.environ.get("AGENTOS_ADMIN_PASSWORD"):
    raise RuntimeError(
        "AGENTOS_ADMIN_PASSWORD is set but AgentOS does not manage passwords: "
        "sign-in passwords live in Firebase Auth. Use AGENTOS_ADMIN_EMAIL to "
        "nominate the admin (headless bootstrap) and create the password by "
        "signing up with that email in Firebase. Unset AGENTOS_ADMIN_PASSWORD."
    )


# ─── Sentry error tracking (env-gated) ────────────────────────────────
# Unhandled exceptions in production get reported with full stack traces;
# local dev (no SENTRY_DSN) is untouched. Toggle via env, never hardcoded.
if settings.SENTRY_DSN:
    import sentry_sdk

    sentry_sdk.init(
        dsn=settings.SENTRY_DSN,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        environment="production" if not settings.DEBUG else "development",
        release=settings.VERSION,
        # Don't send raw API keys / secrets stored in request bodies.
        send_default_pii=False,
    )


def _frontend_dist_dir() -> Path | None:
    """Resolve the built frontend directory, if it exists.

    Supports both a configured FRONTEND_DIST env var (absolute or relative to
    the repo root) and the default ``frontend/dist`` inside the repo. When the
    build is absent (e.g. API-only mode or tests), returns None so the app
    simply doesn't serve the SPA.
    """
    repo_root = Path(__file__).resolve().parents[2]
    configured = (settings.FRONTEND_DIST or "").strip()
    if configured:
        candidate = Path(configured)
        if not candidate.is_absolute():
            candidate = repo_root / candidate
        return candidate if candidate.is_dir() else None

    default = repo_root / "frontend" / "dist"
    return default if default.is_dir() else None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan with startup and shutdown events.

    All startup warmups are best-effort and run as BOUNDED BACKGROUND TASKS in
    worker threads - they are never awaited inline. Firestore calls are
    synchronous and can retry for 10+ minutes when a credential is dead
    (expired/revoked refresh token). Awaiting them here was the root cause of
    Render "Port scan timeout" deploy failures: the server never got a chance
    to bind its port. With this design the port binds immediately and a broken
    credential only degrades data endpoints, never startup.
    """
    warmup_tasks = [
        _spawn_bounded_warmup("schema version gate", _schema_gate_sync),
        _spawn_bounded_warmup("model registry seed", _seed_models_sync),
        _spawn_bounded_warmup("public content seed", _seed_public_content_sync),
        _spawn_bounded_warmup("demo workspace seed", _seed_demo_workspace_sync),
        _spawn_bounded_warmup("execution reaper", _reap_sync),
        _spawn_bounded_warmup("agentrouter provider seed", _seed_agentrouter_sync),
        _spawn_bounded_warmup("deployment bootstrap", _deployment_bootstrap_sync),
        _spawn_bounded_warmup("clone dedupe", _dedupe_cloned_agents_sync),
        _spawn_bounded_warmup("logs startup", _logs_startup_sync),
    ]
    if not settings.is_local_mode:
        # Firebase cert warmup fetches Google signing certs - meaningless
        # without Firebase, so local mode skips it entirely.
        warmup_tasks.insert(
            1, _spawn_bounded_warmup("firebase cert warmup", _warm_certs_sync)
        )

    # Cron scheduler for schedule-triggered workflows (runs while the process
    # is alive; cancelled cleanly on shutdown).
    scheduler_task = None
    scheduler_error = None
    if settings.SCHEDULER_ENABLED:
        try:
            from app.core.scheduler import run_scheduler

            scheduler_task = asyncio.create_task(
                run_scheduler(make_db(), settings.SCHEDULER_INTERVAL_SECONDS)
            )
        except Exception as e:
            scheduler_error = str(e)
            print(f"⚠️  Workflow scheduler skipped: {e}")
    # Recorded on app.state so /health/features can report the real
    # scheduler state instead of guessing from the setting alone. None
    # (with scheduler_error) means the lifespan ran but no task started;
    # the attribute being absent means the lifespan never ran.
    app.state.scheduler_task = scheduler_task
    app.state.scheduler_error = scheduler_error

    # Durable queue recovery on the main loop: jobs queued or leased
    # by the previous process dispatch now, not at the next scheduler
    # tick. Best-effort and bounded by the queue's own claim/lease
    # rules; the scheduler tick keeps recovering after this.
    if settings.RUN_QUEUE_ENABLED:
        async def _recover_queue():
            try:
                from app.services import run_queue

                await run_queue.recover_once(make_db())
            except Exception as e:
                print(f"⚠️  Run queue recovery skipped: {e}")

        asyncio.create_task(_recover_queue())

    # Hourly demo reset: the public demo workspace is re-seeded to seed
    # state every hour, so the guest banner's "data resets hourly" is
    # literally true. Guests are read-only and non-members cannot mutate
    # the demo workspace, so in practice this only repairs operator drift.
    # Skipped in local mode (no demo) and under pytest.
    demo_reset_task = None
    if not settings.is_local_mode and "pytest" not in sys.modules:
        demo_reset_task = asyncio.create_task(_demo_reset_loop())

    # MCP server session manager: the MCPServer app mounted at /mcp has its
    # own lifespan (session_manager.run()), but FastAPI's custom lifespan
    # replaces the router lifespan that would have run it, so without this
    # every /mcp request 500s with "Task group is not initialized".
    # streamable_http_path="/" in the mount call below puts the route at /mcp.
    mcp_cm = None
    if settings.MCP_ENABLED:
        try:
            from app.services.mcp_server import mcp as agentos_mcp

            mcp_cm = agentos_mcp.session_manager.run()
            await mcp_cm.__aenter__()
        except Exception as e:
            print(f"⚠️  MCP session manager skipped: {e}")
            mcp_cm = None

    # Code runner pool (Monty): Python tools run on this server with
    # no external key. Best-effort start; run() also starts lazily,
    # so a pool hiccup here never blocks boot.
    try:
        from app.services.code_runner import get_code_runner

        await get_code_runner().start()
        app.state.code_runner = get_code_runner()
    except Exception as e:
        print(f"⚠️  Code runner pool skipped: {e}")
        app.state.code_runner = None

    yield

    if getattr(app.state, "code_runner", None) is not None:
        try:
            await app.state.code_runner.stop()
        except Exception:
            pass

    if mcp_cm is not None:
        try:
            await mcp_cm.__aexit__(None, None, None)
        except Exception:
            pass

    if demo_reset_task:
        demo_reset_task.cancel()
    if scheduler_task:
        scheduler_task.cancel()
    for task in warmup_tasks:
        task.cancel()


async def _demo_reset_loop() -> None:
    """Re-seed the public demo workspace once an hour while serving.

    Sleeps to the next wall-clock hour boundary, not a flat 3600s: a
    flat sleep restarts on every deploy, so on a busy night of deploys
    the reset never fires at all.
    """
    from app.core import deployment
    from app.services import demo_service

    while True:
        try:
            await asyncio.sleep(demo_service.seconds_until_next_hour())
            db = make_db()
            if deployment.is_demo_reset_enabled(db):
                await demo_service.reset_demo_workspace(db)
                print("🔄 Demo workspace reset to seed state (hourly)")
        except asyncio.CancelledError:
            return
        except Exception as e:
            print(f"⚠️  Hourly demo reset skipped: {e}")


def _spawn_bounded_warmup(label: str, fn) -> asyncio.Task:
    """Run a startup warmup off the event loop, hard-bounded by a timeout.

    Firestore calls are synchronous (google-cloud-firestore) and block the
    calling thread - with a dead/expired credential gRPC retries for minutes.
    Running the work in ``to_thread`` and bounding it with ``wait_for`` means
    startup NEVER blocks on Firebase, and a hung warmup is abandoned instead of
    stalling the whole service (the Render "Port scan timeout" failure mode).
    """
    timeout = settings.STARTUP_WARMUP_TIMEOUT_SECONDS

    async def runner():
        try:
            await asyncio.wait_for(asyncio.to_thread(fn), timeout=timeout)
            print(f"✅ {label} complete")
        except asyncio.TimeoutError:
            print(f"⚠️  {label} timed out after {timeout:.0f}s - continuing without it")
        except Exception as e:
            print(f"⚠️  {label} skipped: {e}")

    return asyncio.create_task(runner())


def _schema_gate_sync() -> None:
    """Boot schema check: migrate older data, stamp, refuse newer.

    Bounded warmup like the rest, so a slow store never blocks the
    port bind. Refusal is enforced on the request path (schema gate
    middleware + /ready), not by killing the process: /health stays
    up so the operator can see the instance and read the log line.
    A store error here just logs; the middleware check fails open
    while the store is unreachable and retries on its cache expiry.
    """
    from app.core import schema_gate

    verdict = schema_gate.migrate_and_stamp(
        make_db(),
        settings.VERSION,
        allow_newer=settings.AGENTOS_ALLOW_NEWER_SCHEMA,
    )
    reset_schema_gate_cache()
    print(
        f"\U0001f9ed Schema gate: {verdict['status']} "
        f"(stored {verdict['stored']}, supported {verdict['supported']})"
    )


def _deployment_bootstrap_sync() -> None:
    """First-boot deployment chores (best-effort, bounded like other warmups).

    - ``AGENTOS_RESET_SETTINGS_ON_START=true`` wipes the stored deployment
      settings once (lock-out recovery; the operator must unset it after).
    - ``AGENTOS_ADMIN_EMAIL`` headless bootstrap: nominate the admin, close
      signup (unless the operator set it otherwise), mark setup complete.
    - Otherwise, when setup is incomplete, print the setup token so the
      operator can unlock /setup (Grist boot-key pattern).
    """
    import os

    from app.core import deployment, setup_token

    db = make_db()
    if settings.AGENTOS_RESET_SETTINGS_ON_START:
        deployment.reset_stored_settings(db)
        print(
            "⚠️  AGENTOS_RESET_SETTINGS_ON_START: stored deployment settings wiped - unset the flag now"
        )
    if settings.is_local_mode:
        return
    if deployment.is_setup_completed(db):
        return
    admin_email = (settings.AGENTOS_ADMIN_EMAIL or "").strip().lower()
    if admin_email and "@" in admin_email:
        stored = deployment.get_stored_settings(db)
        stored["admin_email"] = admin_email
        if settings.AGENTOS_ADMIN_NAME:
            stored["admin_name"] = settings.AGENTOS_ADMIN_NAME.strip()
        if (
            deployment._env_value("registration_open") is None
            and "registration_open" not in deployment.load_config_file()
        ):
            stored["registration_open"] = False
        db.set(deployment.DEPLOYMENT_SETTINGS, deployment.DEPLOYMENT_DOC_ID, stored)
        deployment.mark_setup_completed(db)
        print(
            f"✅ Headless setup: admin nominated ({admin_email}), signup closed, setup complete"
        )
        return
    token = setup_token.get_setup_token()
    print(
        "🔑 First-run setup is incomplete - open /setup with this token "
        f"(or set AGENTOS_SETUP_TOKEN): {token} "
        f"[source: {setup_token.token_source()}]"
    )


def _seed_models_sync() -> None:
    """Best-effort seed of the LLM model registry (sync Firestore calls).

    Idempotent upsert of the canonical catalog: missing models are added,
    present ones get prices/context refreshed, retired ones deprecated.
    Safe to run on every boot - it never wipes custom rows.
    """
    import asyncio as _asyncio

    try:
        from app.services.mcp_service import seed_default_models

        _asyncio.run(seed_default_models(make_db()))
    except Exception as e:
        print(f"⚠️  Model registry seed skipped: {e}")


def _seed_public_content_sync() -> None:
    """Best-effort seed of the public builtin tools and prompts.

    Idempotent: only rows missing from the store are created, and the
    web-search schema is refreshed once when it predates the provider
    options. This is what carries a new public tool to an existing
    deploy: the demo seed only runs when a demo workspace is created,
    so without this a tool added in code never reaches a live database
    (that is how Web Search shipped in code but never showed up in the
    agent Tools tab).
    """
    import asyncio as _asyncio

    try:
        from app.services import demo_service

        _asyncio.run(demo_service.seed_public_content(make_db()))
    except Exception as e:
        print(f"⚠️  Public content seed skipped: {e}")


def _seed_demo_workspace_sync() -> None:
    """Seed the public demo workspace at boot when demo mode is on.

    The demo used to seed lazily on the first guest hit, so on an
    ephemeral demo deploy /health/features reported demo "missing"
    after every restart until a guest arrived, even though the demo
    itself worked. Seeding in a bounded warmup keeps health honest
    from boot and makes the first guest hit a plain read. Idempotent:
    an existing demo workspace is returned, never duplicated. Skipped
    when the operator turned demo mode off.
    """
    import asyncio as _asyncio

    try:
        from app.core import deployment
        from app.services import demo_service

        db = make_db()
        if not deployment.is_demo_enabled(db):
            return
        _asyncio.run(demo_service.ensure_demo_workspace(db))
    except Exception as e:
        print(f"⚠️  Demo workspace seed skipped: {e}")


def _seed_agentrouter_sync() -> None:
    """Auto-seed providers from env vars (AGENTROUTER_API_KEY, etc.)."""
    import asyncio as _asyncio

    from app.core.config import settings
    from app.core.enums import LLMProvider
    from app.schemas.mcp import ProviderConfigCreate
    from app.services import provider_service
    from app.services.provider_metadata import (
        cloudflare_workers_ai_base_url,
        get_provider_metadata,
    )

    db = make_db()
    seeded = 0

    # Map of env var -> (LLMProvider, base_url override, default_model override)
    env_providers = [
        (
            settings.AGENTROUTER_API_KEY,
            LLMProvider.AGENTROUTER,
            settings.AGENTROUTER_BASE_URL,
            "deepseek/deepseek-v4-flash",
        ),
        (settings.OPENAI_API_KEY, LLMProvider.OPENAI, None, None),
        (settings.ANTHROPIC_API_KEY, LLMProvider.ANTHROPIC, None, None),
        (settings.GOOGLE_API_KEY, LLMProvider.GOOGLE, None, None),
        (settings.GROQ_API_KEY, LLMProvider.GROQ, None, None),
        (settings.MISTRAL_API_KEY, LLMProvider.MISTRAL, None, None),
        (settings.CEREBRAS_API_KEY, LLMProvider.CEREBRAS, None, None),
        (settings.DEEPSEEK_API_KEY, LLMProvider.DEEPSEEK, None, None),
        (settings.XAI_API_KEY, LLMProvider.XAI, None, None),
        (settings.COHERE_API_KEY, LLMProvider.COHERE, None, None),
        (settings.PERPLEXITY_API_KEY, LLMProvider.PERPLEXITY, None, None),
        (settings.TOGETHER_API_KEY, LLMProvider.TOGETHERAI, None, None),
        (settings.FIREWORKS_API_KEY, LLMProvider.FIREWORKS, None, None),
        (settings.DEEPINFRA_API_KEY, LLMProvider.DEEPINFRA, None, None),
        (settings.HUGGINGFACE_API_KEY, LLMProvider.HUGGINGFACE, None, None),
        (settings.OPENROUTER_API_KEY, LLMProvider.OPENROUTER, None, None),
        (
            settings.CLOUDFLARE_API_TOKEN,
            LLMProvider.CLOUDFLARE,
            cloudflare_workers_ai_base_url(settings.CLOUDFLARE_ACCOUNT_ID),
            None,
        ),
        (settings.NVIDIA_API_KEY, LLMProvider.NVIDIA_NIM, None, None),
        (settings.NOVITA_API_KEY, LLMProvider.NOVITA, None, None),
        (settings.SAMBANOVA_API_KEY, LLMProvider.SAMBANOVA, None, None),
        (settings.HYPERBOLIC_API_KEY, LLMProvider.HYPERBOLIC, None, None),
        (settings.DATABRICKS_TOKEN, LLMProvider.DATABRICKS, None, None),
        (settings.DIGITALOCEAN_ACCESS_TOKEN, LLMProvider.DIGITALOCEAN, None, None),
        (settings.MOONSHOT_API_KEY, LLMProvider.MOONSHOTAI, None, None),
        (settings.VENICE_API_KEY, LLMProvider.VENICE, None, None),
        (settings.POOLSIDE_API_KEY, LLMProvider.POOLSIDE, None, None),
        (settings.IOINTELLIGENCE_API_KEY, LLMProvider.IO_NET, None, None),
        (settings.NEBIUS_API_KEY, LLMProvider.NEBIUS, None, None),
        (settings.SCALEWAY_API_KEY, LLMProvider.SCALEWAY, None, None),
        (settings.OVHCLOUD_API_KEY, LLMProvider.OVHCLOUD, None, None),
        (settings.HELICONE_API_KEY, LLMProvider.HELICONE, None, None),
        (settings.MODAL_PROXY_TOKEN, LLMProvider.MODAL, None, None),
        (settings.BASETEN_API_KEY, LLMProvider.BASETEN, None, None),
        (settings.CORTECS_API_KEY, LLMProvider.CORTECS, None, None),
        (settings.LLAMA_API_KEY, LLMProvider.LLAMA, None, None),
        (settings.OLLAMA_API_KEY, LLMProvider.OLLAMA_CLOUD, None, None),
        (settings.OPENCODE_API_KEY, LLMProvider.OPENCODE, None, None),
        (settings.UPSTAGE_API_KEY, LLMProvider.UPSTAGE, None, None),
        (settings.SILICONFLOW_API_KEY, LLMProvider.SILICONFLOW, None, None),
        (settings.DASHSCOPE_API_KEY, LLMProvider.ALIBABA, None, None),
        (settings.ZHIPU_API_KEY, LLMProvider.Z_AI, None, None),
        (settings.STEPFUN_API_KEY, LLMProvider.STEPFUN, None, None),
        (settings.FRIENDLI_TOKEN, LLMProvider.FRIENDLI, None, None),
        (settings.CRUSOE_API_KEY, LLMProvider.CRUSOE, None, None),
        (settings.MEGANOVA_API_KEY, LLMProvider.MEGANOVA, None, None),
        (settings.CHUTES_API_KEY, LLMProvider.CHUTES, None, None),
        (settings.KILO_API_KEY, LLMProvider.KILO, None, None),
        (settings.AI_302_API_KEY, LLMProvider.AI_302, None, None),
        (settings.ABACUS_API_KEY, LLMProvider.ABACUS, None, None),
        (settings.REGOLO_API_KEY, LLMProvider.REGOLO, None, None),
        (settings.REQUESTY_API_KEY, LLMProvider.REQUESTY, None, None),
        (settings.ZENMUX_API_KEY, LLMProvider.ZENMUX, None, None),
        (settings.SARVAM_API_KEY, LLMProvider.SARVAM, None, None),
        (settings.SCX_API_KEY, LLMProvider.SCX_AI, None, None),
        (settings.INFERENCE_API_KEY, LLMProvider.INFERENCE, None, None),
        (settings.GITHUB_TOKEN, LLMProvider.GITHUB_COPILOT, None, None),
        (settings.GITLAB_TOKEN, LLMProvider.GITLAB, None, None),
    ]

    # SAFETY: First do a dry-run to check if ANY providers already exist.
    # If Firestore is unreachable or slow, we MUST NOT seed - creating fresh
    # configs would overwrite the user's manually-configured keys.
    try:
        all_configs = _asyncio.run(provider_service.list_provider_configs(db))
        configured_slugs = {
            c.get("provider") for c in all_configs if c.get("encrypted_api_key")
        }
    except Exception as e:
        print(f"⚠️  Provider auto-seed skipped: Firestore unreachable ({e})")
        return

    # Heal stored configs the app itself made stale. Keys are never touched:
    # only the AgentRouter base URL (re-declared by env, the old
    # deepseek-console host is a deleted Heroku app) and a default model
    # the provider shut down (Groq's llama-3.3-70b-versatile). Without this
    # a seeded config keeps calling a dead host / dead model on every boot
    # until someone re-saves the provider by hand.
    for cfg in all_configs:
        slug = cfg.get("provider")
        if not slug:
            continue
        try:
            existing_enum = LLMProvider(slug)
        except ValueError:
            continue
        if slug == LLMProvider.AGENTROUTER.value and settings.AGENTROUTER_BASE_URL:
            if provider_service.heal_provider_base_url(
                db, existing_enum, settings.AGENTROUTER_BASE_URL
            ):
                print(f"🔧 Healed {slug} base URL from env vars")
        # A Cloudflare row stored with the metadata placeholder URL can
        # never work. Heal only that placeholder from the env account
        # id; a real configured URL and the key stay untouched.
        if slug == LLMProvider.CLOUDFLARE.value and "{account_id}" in str(
            cfg.get("base_url") or ""
        ):
            cf_url = cloudflare_workers_ai_base_url(settings.CLOUDFLARE_ACCOUNT_ID)
            if cf_url and provider_service.heal_provider_base_url(
                db, existing_enum, cf_url
            ):
                print(f"🔧 Healed {slug} base URL from env vars")
        if provider_service.heal_retired_default_model(db, existing_enum):
            print(f"🔧 Healed {slug} retired default model")

    for api_key, provider_enum, base_url_override, default_model in env_providers:
        api_key = (api_key or "").strip()
        if not api_key:
            continue

        # NEVER overwrite a provider the user already configured
        if provider_enum.value in configured_slugs:
            continue

        meta = get_provider_metadata(provider_enum)
        base_url = base_url_override or meta.get("base_url") or None
        default_model = default_model or meta.get("default_model") or None

        # AgentRouter has no default proxy any more: without a base URL
        # the seeded config would point nowhere, so skip it and say so
        # instead of writing a broken provider row.
        # Cloudflare metadata base_url is a placeholder template with
        # {account_id} in it. Without the env account id the override
        # is None and the placeholder must never be stored.
        if provider_enum == LLMProvider.CLOUDFLARE and not base_url_override:
            print(
                "⚠️  CLOUDFLARE_API_TOKEN is set but CLOUDFLARE_ACCOUNT_ID "
                "is not - skipping the Cloudflare seed. Set "
                "CLOUDFLARE_ACCOUNT_ID to enable Workers AI."
            )
            continue
        if provider_enum == LLMProvider.AGENTROUTER and not base_url:
            print(
                "⚠️  AGENTROUTER_API_KEY is set but AGENTROUTER_BASE_URL "
                "is not - skipping the AgentRouter seed. Set "
                "AGENTROUTER_BASE_URL to your proxy URL to enable it."
            )
            continue

        try:
            _asyncio.run(
                provider_service.upsert_provider_config(
                    db,
                    ProviderConfigCreate(
                        provider=provider_enum,
                        api_key=api_key,
                        base_url=base_url,
                        default_model=default_model,
                    ),
                )
            )
        except Exception as e:
            # One provider failing to seed (SSRF DNS check, store
            # hiccup) must not skip every later provider (#493).
            print(f"Provider seed skipped for {provider_enum.value}: {e}")
            continue
        seeded += 1

    if seeded:
        print(f"✅ Seeded {seeded} provider(s) from env vars")


def _warm_certs_sync() -> None:
    """Warm the Firebase ID-token signing-cert cache (network call)."""
    from app.core.firebase import _fetch_firebase_certs

    _fetch_firebase_certs()


def _logs_startup_sync() -> None:
    """Register the log delivery worker, recover the outbox, prune
    retention and emit the startup event. Best-effort like every
    warmup: logging must never block boot."""
    try:
        from app.services import log_service

        log_service.register_db_factory(make_db)
        db = make_db()
        log_service.recover_outbox(db)
        log_service.prune(db)
        log_service.emit(
            db, "app.started", component="app",
            message=f"AgentOS {settings.VERSION} started",
            attributes={"mode": settings.AGENTOS_MODE},
        )
    except Exception as e:  # noqa: BLE001
        print(f"Logs startup skipped: {e}")


def _reap_sync() -> None:
    """Reap executions orphaned by a previous process restart."""
    import asyncio as _asyncio

    _asyncio.run(_reap_orphaned_executions())


def _dedupe_cloned_agents_sync() -> None:
    """One-time repair for duplicate gallery clones (see agent_service).

    Runs on every startup but is idempotent: after the first run there
    are no duplicate groups left and it removes nothing.
    """
    from app.services import agent_service

    result = agent_service.dedupe_cloned_agents(make_db())
    if result["removed"]:
        print(
            f"🧹 Clone dedupe: removed {result['removed']} duplicate "
            f"clone(s) in {result['groups']} group(s)"
        )


async def _reap_orphaned_executions(db: AnyDB | None = None) -> None:
    """Recover executions still in-flight from before a restart.

    Resumable rows are requeued on the durable run queue (agent runs
    resume from their checkpoint, workflow executions from their
    snapshot) instead of being failed outright: a deploy is not a
    user error. Only rows that cannot be rebuilt (no agent, no
    input, workflow and snapshot both gone, child/gateway rows) are
    failed, with the same telemetry and webhook the old reaper sent.
    Approval-parked and paused runs are left alone, and a run waiting
    on an approval decision is parked, never auto-approved.

    Pass a ``db`` handle for tests; defaults to the live wrapper.
    Targeted status queries only: in-flight rows, never full scans.
    """
    from datetime import datetime, timedelta, timezone

    from app.core.enums import ExecutionStatus, WorkflowExecutionStatus
    from app.services import agent_service, run_queue, workflow_service

    db = db or make_db()
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    reaped = 0
    requeued = 0

    from app.services import agent_runtime, outbound_webhooks, run_store
    from app.services.execution_engine import schedule

    def _idle(row: dict) -> bool:
        # started_at (falling back to created_at for never-started
        # PENDING rows), so a long-queued run that only just began
        # is not touched.
        return (row.get("started_at") or row.get("created_at") or "") < cutoff

    for status in (ExecutionStatus.PENDING.value, ExecutionStatus.RUNNING.value):
        for row in db.query(run_store.RUNS, "status", status):
            if not _idle(row):
                continue
            if row.get("pending_approval") and not row.get("approval_decision"):
                row["status"] = ExecutionStatus.AWAITING_APPROVAL.value
                run_store.save_run(db, row)
                continue
            desc = run_queue.orphan_descriptor_for_run(row)
            agent = None
            if desc is not None:
                agent = await agent_service.get_agent_by_id(db, str(row["agent_id"]))
                if agent is None or agent.get("deleted_at"):
                    desc = None
            if desc is not None:
                if run_queue.active_job(db, desc["kind"], desc["target_id"]) is None:
                    job = run_queue.enqueue(db, desc)
                    if job is not None:
                        schedule(
                            db,
                            lambda job=job: run_queue.dispatch(db, job),
                            job=desc,
                        )
                        requeued += 1
                continue
            if row.get("parent_run_id"):
                # Child runs are driven by their parent; the parent
                # recovery re-delegates or fails honestly. Failing the
                # child here would race that.
                continue
            error = "Execution interrupted by service restart"
            run_store.finish_run(
                db, row, ExecutionStatus.FAILED.value,
                error_message=error,
            )
            try:
                if agent is None and row.get("agent_id"):
                    agent = await agent_service.get_agent_by_id(db, str(row["agent_id"]))
                if agent is not None:
                    await agent_runtime._record_run_telemetry(db, row, agent, "failed", error)
            except Exception:  # noqa: BLE001 - reaper telemetry never fails the reap
                pass
            try:
                if row.get("workspace_id"):
                    await outbound_webhooks.notify_run_finished(
                        db, str(row["workspace_id"]), "run.failed",
                        {
                            "run_id": str(row["id"]),
                            "id": str(row["id"]),
                            "status": "failed",
                            "error": error,
                            "agent_id": str(row.get("agent_id") or ""),
                        },
                    )
            except Exception:  # noqa: BLE001 - reaper webhook never fails the reap
                pass
            reaped += 1

    for status in (
        WorkflowExecutionStatus.PENDING.value,
        WorkflowExecutionStatus.RUNNING.value,
    ):
        for row in db.query(workflow_service.WORKFLOW_EXECUTIONS, "status", status):
            if not _idle(row):
                continue
            workflow = await workflow_service.get_workflow_by_id(
                db, str(row.get("workflow_id") or "")
            )
            has_snapshot = bool((row.get("run_definition") or {}).get("dag_definition"))
            if workflow is not None or has_snapshot:
                desc = run_queue.descriptor(
                    "workflow_execution", str(row["id"]),
                    (row.get("run_definition") or {}).get("workspace_id")
                    or (workflow or {}).get("workspace_id"),
                    {"from_node": row.get("from_node")},
                )
                if run_queue.active_job(db, desc["kind"], desc["target_id"]) is None:
                    job = run_queue.enqueue(db, desc)
                    if job is not None:
                        schedule(
                            db,
                            lambda job=job: run_queue.dispatch(db, job),
                            job=desc,
                        )
                        requeued += 1
                continue
            error = "Execution interrupted by service restart"
            await workflow_service.fail_execution(db, row, error)
            try:
                from app.services.execution_engine import _workflow_finish_totals

                totals = await _workflow_finish_totals(db, row)
                row["total_tokens"] = totals["total_tokens"]
                row["total_cost_usd"] = totals["total_cost_usd"]
                db.set(workflow_service.WORKFLOW_EXECUTIONS, row["id"], row)
            except Exception:  # noqa: BLE001 - totals never fail the reap
                pass
            await workflow_service.emit_execution_event(
                db, row, WorkflowExecutionStatus.FAILED.value, error,
            )
            reaped += 1

    if requeued:
        print(f"♻️  Requeued {requeued} orphaned execution(s) on the durable run queue")
    if reaped:
        print(f"♻️  Reaped {reaped} orphaned execution(s) from the previous run")

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description="Production-grade IDE for agentic AI systems",
    lifespan=lifespan,
    # Interactive docs and the OpenAPI schema are a full API map:
    # DEBUG installs only, never a public production surface.
    docs_url="/docs" if settings.DEBUG else None,
    redoc_url="/redoc" if settings.DEBUG else None,
    openapi_url="/openapi.json" if settings.DEBUG else None,
)


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    """Unhandled route errors answer JSON, not a plain-text 500.

    Starlette's default 500 body is plain text, so the dashboard error
    card could never show the server message for a genuine 500. This
    matches the {"detail": ...} shape the HTTPException paths already
    use, so one error card covers both. HTTPException never reaches
    here: FastAPI handles it first. The message stays generic on
    purpose; the stack trace goes to the server log, not the client.
    """
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


# Firestore quota exhaustion (issue 35): the free Spark plan's daily
# quota resets at 13:30 IST, and a hit used to land here as a generic
# 500, which the dashboard showed as a raw error dump. Answer 429 with
# the reset time instead, on every REST route at once (dashboard stats
# and all list endpoints share this handler). The stack trace stays in
# the server log; a full traceback per request during an outage is
# noise, so this logs one warning line. The generic handler above
# never sees a quota error: Starlette matches the most specific
# registered handler first.
from app.core.quota import ResourceExhausted as _QuotaExc, quota_exhausted_message

if _QuotaExc is not None:  # pragma: no branch - always true with firestore installed

    @app.exception_handler(_QuotaExc)
    async def _quota_exhausted_handler(request: Request, exc: Exception):
        logger.warning(
            "firestore quota exhausted on %s %s: %s",
            request.method,
            request.url.path,
            exc,
        )
        return JSONResponse(status_code=429, content={"detail": quota_exhausted_message()})


# CORS middleware. This governs browser access to the external
# GraphQL/MCP surfaces only: the REST gate below refuses cross-origin
# /api/v1 requests outright, whatever CORS_ORIGINS contains, and it
# runs outside this middleware so a REST preflight is refused too.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Rate limiting (per-IP sliding window; in-memory, single-instance safe)
from app.core.rate_limit import RateLimitMiddleware

app.add_middleware(RateLimitMiddleware)

# Security hardening headers (CSP, X-Frame-Options, HSTS, nosniff, …)
from app.core.security_headers import SecurityHeadersMiddleware

app.add_middleware(SecurityHeadersMiddleware)


# ─── Fail-closed first-run gate ───────────────────────────────────────
# In first-admin (server) mode with setup incomplete, the API answers 409
# SETUP_REQUIRED for everything except the setup endpoints themselves
# (Agno prd lesson: never silently serve an open instance). The SPA
# redirects to /setup on this status. Local/demo/shared modes are
# unaffected. The check is cached 60s and fails OPEN on a DB error: a
# Firebase outage must not brick the app, it only delays the gate.
# /graphql is gated the same way as /api/v1, so an unconfigured
# deployment answers 409 there too, except an operation made only
# of setupStatus / completeSetup, the twins of the two REST
# exceptions.
import time as _time

_setup_gate_cache: dict = {"ts": 0.0, "required": False}


def _setup_gate_required() -> bool:
    if settings.is_local_mode or settings.effective_auth_mode != "first-admin":
        return False
    now = _time.monotonic()
    if now - _setup_gate_cache["ts"] < 60:
        return _setup_gate_cache["required"]
    required = False
    try:
        from app.core import deployment

        required = not deployment.is_setup_completed(make_db())
    except Exception as e:
        print(f"⚠️  Setup-gate check skipped (DB unreachable): {e}")
        required = False
    _setup_gate_cache.update({"ts": now, "required": required})
    return required


async def _graphql_pre_setup_allowed(request: Request) -> bool:
    """True when a /graphql operation only asks for setup fields.

    Pre-setup, REST allows exactly setup status and setup itself, so
    GraphQL allows exactly ``setupStatus`` and ``completeSetup``.
    The document is parsed and every root field must be on that
    list; anything else, or anything unparsable, stays gated. The
    body is replayed for the downstream handler after reading it.
    """
    from app.graphql.operation import PRE_SETUP_FIELDS, operation_fields_allowed

    if request.method == "GET":
        return operation_fields_allowed(
            request.query_params.get("query"),
            request.query_params.get("operationName"),
            PRE_SETUP_FIELDS,
        )
    body = await request.body()

    async def _receive():
        return {"type": "http.request", "body": body, "more_body": False}

    request._receive = _receive  # noqa: SLF001 - body replay for downstream
    try:
        import json as _json

        payload = _json.loads(body or b"{}")
    except Exception:
        return False
    entries = payload if isinstance(payload, list) else [payload]
    if not entries:
        return False
    return all(
        isinstance(entry, dict)
        and operation_fields_allowed(
            entry.get("query"), entry.get("operationName"), PRE_SETUP_FIELDS
        )
        for entry in entries
    )


from app.services.auth_service import EmailChangeNotAllowedError as _EmailChangeError
from app.services.hosted_service import HostedError as _HostedError


@app.exception_handler(_HostedError)
async def _hosted_error_handler(request: Request, exc: _HostedError):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message})


@app.exception_handler(_EmailChangeError)
async def _email_change_handler(request: Request, exc: _EmailChangeError):
    return JSONResponse(status_code=400, content={"detail": exc.message})


def _is_session_only_path(method: str, path: str) -> bool:
    """REST operations an API key must never perform, any scope.

    Account security (2FA setup/disable/backup codes), profile
    update, invite accept/decline, workspace creation and provider
    probes (stored-key spend) need a signed-in session. Central
    path check so routes in files other work owns stay covered.
    """
    import re as _re

    prefix = settings.API_V1_PREFIX
    if not path.startswith(prefix + "/"):
        return False
    rest = path[len(prefix):].rstrip("/") or "/"
    if method == "POST" and rest in (
        "/auth/2fa/setup",
        "/auth/2fa/verify-setup",
        "/auth/2fa/disable",
        "/auth/2fa/backup-codes/regenerate",
        "/workspaces",
        "/invites/accept",
    ):
        return True
    if method == "PATCH" and _re.fullmatch(r"/users/[^/]+", rest):
        return True
    if method == "POST" and _re.fullmatch(
        r"/(invites/[^/]+/(accept|decline)|invites/by-id/[^/]+/decline"
        r"|workspaces/[^/]+/team/invites/accept)",
        rest,
    ):
        return True
    if method == "POST" and _re.fullmatch(
        r"/(mcp/providers/[^/]+/(fetch-models|test)"
        r"|workspaces/[^/]+/providers/[^/]+/(fetch-models|test))",
        rest,
    ):
        return True
    return False


# ─── REST is internal only ────────────────────────────────────────────
# Owner rule: REST (/api/v1) is not an exposed API. It is the
# frontend's own same-origin transport: signed-in session or guest
# demo, from this deployment's own origin, nothing else. External
# invocation is GraphQL (/graphql) and MCP (/mcp) with an API key.
# This gate enforces that on every REST route at once:
#
# - An API key on REST (X-API-Key header, or an agos_ Bearer token)
#   is refused 403, valid or not. Keys work on GraphQL/MCP only.
# - A cross-origin browser request (Origin or Referer on another
#   host, or Sec-Fetch-Site cross-site/same-site) is refused 403.
#   CORS_ORIGINS no longer opens REST to other origins; it only
#   governs browser access to the external GraphQL/MCP surfaces.
#
# Legitimately external triggers stay reachable, and they are
# webhooks/triggers, not the REST API: POST /api/v1/webhooks/{token}
# (the per-target token is the secret) and the public workflow form
# (GET/POST /api/v1/workflows/{id}/form[/submit], rate-limited).
# The SSO login/callback redirects arrive cross-site from the IdP by
# design, so they skip the origin check (never the API-key check);
# their state/code checks still run in the route. Health/readiness
# live outside /api/v1 and stay public. Guest demo and gallery
# routes are same-origin frontend traffic and keep working as such.


def _host_of_origin(value: str) -> str:
    """Lowercased host[:port] of an Origin/Referer value, or ""."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return ""
    return parts.netloc.lower()


def _own_hosts(request: Request) -> set[str]:
    """Hosts that count as this deployment's own origin.

    The Host header (what the browser actually addressed, proxy
    included) plus the canonical AGENTOS_PUBLIC_URL host when set.
    Scheme is not compared: behind a proxy the app may see http
    while the browser origin is https, and a browser cannot forge
    an Origin host, so host equality is the check that matters.
    """
    hosts = set()
    host = (request.headers.get("host") or "").strip().lower()
    if host:
        hosts.add(host)
    public_host = _host_of_origin(settings.public_url)
    if public_host:
        hosts.add(public_host)
    return hosts


def _is_external_trigger(method: str, rest: str) -> bool:
    """Webhook/form trigger paths that external systems may call."""
    import re as _re

    if method == "OPTIONS":
        # CORS preflight for a browser-based sender of the same paths.
        return bool(
            _re.fullmatch(r"/webhooks/[^/]+", rest)
            or _re.fullmatch(r"/workflows/[^/]+/form(/submit)?", rest)
        )
    if method == "POST" and _re.fullmatch(r"/webhooks/[^/]+", rest):
        return True
    # WhatsApp Meta webhook: signature-verified, no session. The
    # verify handshake is a GET from Meta with hub.* params.
    if method in ("GET", "POST") and _re.fullmatch(
        r"/connectors/whatsapp/webhook/[^/]+", rest
    ):
        return True
    if method == "GET" and _re.fullmatch(r"/workflows/[^/]+/form", rest):
        return True
    if method == "POST" and _re.fullmatch(r"/workflows/[^/]+/form/submit", rest):
        return True
    return False


@app.middleware("http")
async def rest_internal_only_gate(request: Request, call_next):
    path = request.url.path
    prefix = settings.API_V1_PREFIX
    if path in ("/demo/chat", "/demo/workspace"):
        rest = "/demo/chat" if path == "/demo/chat" else "/demo/workspace"
    elif path == prefix or path.startswith(prefix + "/"):
        rest = path[len(prefix):] or "/"
    else:
        return await call_next(request)

    if _is_external_trigger(request.method, rest):
        return await call_next(request)

    auth = request.headers.get("authorization") or ""
    bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    if request.headers.get("x-api-key") or bearer.startswith("agos_"):
        return JSONResponse(
            status_code=403,
            content={
                "detail": (
                    "API keys do not work on the internal REST API. "
                    "Use GraphQL (/graphql) or MCP (/mcp) with your API key."
                )
            },
        )

    # SSO redirects arrive from the identity provider cross-site.
    if not (
        request.method == "GET" and rest in ("/auth/sso/login", "/auth/sso/callback")
    ):
        own = _own_hosts(request)
        cross_origin = False
        origin = request.headers.get("origin")
        if origin and _host_of_origin(origin) not in own:
            cross_origin = True
        referer = request.headers.get("referer")
        if referer and _host_of_origin(referer) not in own:
            cross_origin = True
        fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if fetch_site in ("cross-site", "same-site"):
            cross_origin = True
        if cross_origin:
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        "The REST API is internal to this app and only "
                        "answers same-origin requests. External clients "
                        "use GraphQL (/graphql) or MCP (/mcp) with an "
                        "API key."
                    )
                },
            )
    return await call_next(request)


@app.middleware("http")
async def setup_gate(request: Request, call_next):
    path = request.url.path
    gated = path.startswith((settings.API_V1_PREFIX + "/", "/graphql"))
    if gated and path not in (
        f"{settings.API_V1_PREFIX}/admin/setup/status",
        f"{settings.API_V1_PREFIX}/admin/setup",
    ):
        if _setup_gate_required():
            if path.startswith("/graphql") and await _graphql_pre_setup_allowed(
                request
            ):
                response = await call_next(request)
                # Setup just completed: drop the cached gate verdict
                # so the next request is not 409d for up to a minute.
                _setup_gate_cache.update({"ts": 0.0, "required": False})
                return response
            from fastapi.responses import JSONResponse

            return JSONResponse(
                status_code=409,
                content={
                    "detail": "First-run setup is incomplete. Complete /setup first.",
                    "setup_required": True,
                },
            )
    response = await call_next(request)
    if path == f"{settings.API_V1_PREFIX}/admin/setup" and response.status_code < 300:
        _setup_gate_cache.update({"ts": 0.0, "required": False})
    return response


# ─── Schema version gate ──────────────────────────────────────
# Data stamped with a newer schema_version than this code supports
# (a rollback across a schema bump, or a restore from a newer
# backup) must not be served by old code: it would misread and then
# overwrite newer documents. The API answers 503 until the operator
# upgrades the code or restores a matching backup. /health is not
# gated, so the instance stays visible; /ready reports the verdict.
# The check is cached 60s and fails OPEN on a DB error, like the
# setup gate: an unreachable store degrades data endpoints anyway,
# it must not also brick the process. Only a proven too-new, invalid
# or not-yet-migrated stamp blocks. See app/core/schema_gate.py and
# docs/UPDATING.md.
_schema_gate_cache: dict = {"ts": None, "verdict": None}


def reset_schema_gate_cache() -> None:
    """Drop the cached gate verdict (boot stamp, tests)."""
    _schema_gate_cache.update({"ts": None, "verdict": None})


def _schema_verdict() -> dict | None:
    """Cached gate verdict, or None when the store cannot be read.

    A failed read is cached too: a dead store must not turn every
    request into a fresh connection attempt.
    """
    now = _time.monotonic()
    if _schema_gate_cache["ts"] is not None and now - _schema_gate_cache["ts"] < 60:
        return _schema_gate_cache["verdict"]
    verdict = None
    try:
        from app.core import schema_gate

        db, gen = _open_db()
        try:
            verdict = schema_gate.check_schema(
                db, allow_newer=settings.AGENTOS_ALLOW_NEWER_SCHEMA
            )
        finally:
            gen.close()
    except Exception as e:
        print(f"⚠️  Schema gate check skipped (DB unreachable): {e}")
        verdict = None
    _schema_gate_cache.update({"ts": now, "verdict": verdict})
    return verdict


@app.middleware("http")
async def schema_gate_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith((settings.API_V1_PREFIX + "/", "/graphql")):
        verdict = _schema_verdict()
        if verdict and verdict["status"] in ("too_new", "invalid", "needs_migration"):
            detail = verdict.get("detail") or (
                f"Stored data is at schema_version {verdict['stored']} and "
                f"this code supports {verdict['supported']}; migration has "
                "not completed yet. Check the boot log, or see docs/UPDATING.md."
            )
            return JSONResponse(
                status_code=503,
                content={
                    "detail": detail,
                    "schema_too_new": verdict["status"] == "too_new",
                    "schema_version_stored": verdict["stored"],
                    "schema_version_supported": verdict["supported"],
                },
            )
    return await call_next(request)


# ─── Real MCP protocol server ────────────────────────────────
# External MCP clients (Claude Desktop, Cursor, MCP Inspector…) connect at
# /mcp via the Streamable HTTP transport. Auth: Bearer API key, or the
# configured MCP_ACCESS_TOKEN shared secret.


def _request_origin(scope, headers) -> str:
    """Public origin of this deployment, derived from the request, never hardcoded.

    Behind a proxy (Heroku, Render) the app sees plain http, so the scheme
    comes from X-Forwarded-Proto when the proxy sets it. Only used to
    render a URL in the landing page, never for auth or rate limits
    (those resolve the client from the trusted proxy hop).
    """
    host = headers.get("host", "")
    if not host:
        return ""
    scheme = (
        headers.get("x-forwarded-proto", scope.get("scheme", "http") or "http")
        .split(",")[0]
        .strip()
        .lower()
        or "http"
    )
    if scheme not in ("http", "https"):
        scheme = "http"
    # Host is attacker-controlled: only a plain hostname[:port]
    # may be reflected into the page, never markup or quotes.
    import re as _re

    if not _re.fullmatch(r"[A-Za-z0-9.\-]+(:[0-9]{1,5})?", host):
        return ""
    return f"{scheme}://{host}"


def _mcp_html_page(origin: str) -> str:
    """Landing page for a browser GET on /mcp, with the config snippet
    pointing at this deployment's own URL. A hardcoded URL here would
    send every self-hoster's users to the wrong server."""
    mcp_url = f"{origin}/mcp" if origin else "/mcp"
    return """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>AgentOS MCP Server</title>
<style>body{font-family:system-ui,sans-serif;max-width:640px;margin:64px auto;padding:0 24px;color:#111}h1{font-size:28px}code{background:#f5f5f7;padding:2px 6px;border-radius:6px}pre{background:#f5f5f7;padding:16px;border-radius:12px;overflow:auto}a{color:#111}</style>
</head><body>
<h1>AgentOS MCP Server</h1>
<p>This URL is not a web page. It is a Model Context Protocol server, and it only speaks MCP over <code>POST</code>. Opening it in a browser is not a protocol call, so there is nothing to show here except this page.</p>
<h2>Connect a client</h2>
<p>Point an MCP client (Claude Desktop, Cursor, MCP Inspector) at this URL with the Streamable HTTP transport and a Bearer token. Claude Desktop config:</p>
<pre>{
  "mcpServers": {
    "agentos": {
      "url": "__MCP_URL__",
      "type": "http",
      "headers": {
        "Authorization": "Bearer YOUR_API_KEY"
      }
    }
  }
}</pre>
<h2>Auth</h2>
<p>Use an AgentOS API key (<code>agos_...</code>). Sign in to AgentOS, go to Settings &gt; API Keys, and create one. Operators can also set the <code>MCP_ACCESS_TOKEN</code> shared secret in the server env instead.</p>
<p>Full docs: <a href="https://github.com/bunnysayzz/AgentOS/blob/main/docs/MCP.md">docs/MCP.md</a></p>
</body></html>""".replace("__MCP_URL__", mcp_url)

_MCP_401_DETAIL = (
    "Unauthorized - provide a valid API key as a Bearer token "
    "(sign in to AgentOS, create one under Settings > API Keys), "
    "or set the MCP_ACCESS_TOKEN shared secret on the server"
)


def _mcp_auth_middleware(mcp_app):
    """ASGI middleware: require a valid Bearer API key (or MCP_ACCESS_TOKEN).

    A browser GET is not a protocol call: HTML browsers get a 200 landing
    page explaining the endpoint, other GETs get a 405 per the MCP spec
    (a server MUST answer 405 when it offers no GET SSE stream), and
    protocol calls without auth get a 401 that says how to get a key.

    Auth tries the shared token first; when it does not match, it falls
    back to ``agos_`` verification through the one verifier, whether or
    not the shared secret is set. A deploy that sets MCP_ACCESS_TOKEN
    no longer silently breaks API-key MCP access. A verified key stashes
    its owner id (and scopes) in contextvars so the tools scope to that
    user; the shared-token path has no user and gets no workspace access.
    """
    import hmac

    from starlette.responses import HTMLResponse, JSONResponse

    async def mcp_auth(scope, receive, send):
        if scope["type"] != "http":
            await mcp_app(scope, receive, send)
            return

        headers = {
            k.decode("latin1").lower(): v.decode("latin1")
            for k, v in scope.get("headers", [])
        }
        method = scope.get("method", "")
        accept = headers.get("accept", "")

        if method == "GET":
            if "text/html" in accept:
                # /mcp is also the Studio MCP page route (#491): a
                # browser navigation (deep link, reload) must serve
                # the SPA, not this endpoint landing page. MCP
                # protocol clients POST (or GET without text/html),
                # so they are unaffected. API-only deploys with no
                # frontend build keep the landing page.
                from starlette.responses import FileResponse

                dist = _frontend_dist_dir()
                index_html = dist / "index.html" if dist is not None else None
                if index_html is not None and index_html.is_file():
                    response = FileResponse(index_html)
                else:
                    response = HTMLResponse(
                        _mcp_html_page(_request_origin(scope, headers)),
                        status_code=200,
                    )
            else:
                response = JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {
                            "code": -32600,
                            "message": (
                                "Invalid Request: this MCP server does not "
                                "offer a GET stream. Use POST with a JSON-RPC "
                                "request and a Bearer API key."
                            ),
                        },
                    },
                    status_code=405,
                    headers={"Allow": "POST, OPTIONS"},
                )
            await response(scope, receive, send)
            return

        auth = headers.get("authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""

        shared = (settings.MCP_ACCESS_TOKEN or "").strip()
        key_user_id = None
        key_record = None
        # Shared token first (constant-time compare, never leak the
        # secret via timing), then the API key verifier. No branch on
        # whether the secret is set: a wrong shared token falls back
        # to the key, and no shared token at all still takes the key.
        if token and shared and hmac.compare_digest(token, shared):
            valid = True
        elif token.startswith("agos_"):  # cheap pre-check before touching the store
            from app.services import api_key_service

            db = make_db()
            record = api_key_service.verify_api_key(db, token)
            valid = record is not None
            if valid:
                key_user_id = record.get("user_id")
                key_record = record
        else:
            valid = False

        if not valid:
            response = JSONResponse(
                {"detail": _MCP_401_DETAIL},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        if key_user_id:
            from app.api.deps import current_api_key
            from app.services.mcp_server import (
                current_mcp_key_scopes,
                current_mcp_user_id,
            )

            user_reset = current_mcp_user_id.set(str(key_user_id))
            scopes_reset = current_mcp_key_scopes.set(key_record)
            api_key_reset = current_api_key.set(key_record)
            try:
                await mcp_app(scope, receive, send)
            finally:
                current_mcp_user_id.reset(user_reset)
                current_mcp_key_scopes.reset(scopes_reset)
                current_api_key.reset(api_key_reset)
            return
        await mcp_app(scope, receive, send)

    return mcp_auth


class _McpBarePathMiddleware:
    """Starlette mounts only match /mcp/*, not bare /mcp. Rewrite the bare
    path so MCP clients posting to exactly /mcp reach the server."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == "/mcp":
            scope = {**scope, "path": "/mcp/", "raw_path": b"/mcp/"}
        await self.app(scope, receive, send)


if settings.MCP_ENABLED:
    try:
        from app.services.mcp_server import mcp as agentos_mcp

        app.add_middleware(_McpBarePathMiddleware)
        app.mount(
            "/mcp",
            _mcp_auth_middleware(
                agentos_mcp.streamable_http_app(streamable_http_path="/")
            ),
            name="mcp",
        )
    except Exception as e:
        print(f"⚠️  MCP server mount skipped: {e}")

# ─── GraphQL API (additive surface next to REST) ──────────────────────
# One endpoint, POST /graphql, mounted right after the MCP mount and
# before the REST router include. REST stays untouched. GraphiQL only
# when DEBUG; introspection is open to signed-in and API-key callers
# and blocked for guests (app/graphql/extensions.py).
# No subscriptions in v1: no subscription_protocols, no Subscription
# type, run streaming stays on REST SSE. multipart uploads stay off.
from strawberry.fastapi import GraphQLRouter

from app.graphql.context import get_graphql_context
from app.graphql.schema import schema

graphql_router = GraphQLRouter(
    schema,
    context_getter=get_graphql_context,
    graphql_ide="graphiql" if settings.DEBUG else None,
    allow_queries_via_get=True,
)
app.include_router(graphql_router, prefix="/graphql")

# ─── Firebase auth-helper proxy (same-origin Google sign-in) ──────────────
# Transparently serves /__/auth and /__/firebase from <project>.firebaseapp.com
# ON OUR OWN origin. Browsers that block third-party storage (Safari ITP,
# Chrome 115+, Firefox 109+) break cross-origin Google sign-in; proxying makes
# the auth iframe same-origin so sign-in works everywhere. MUST be registered
# before the SPA /{full_path:path} catch-all below.
# Local mode has no Firebase project and no Google sign-in, so the proxy is
# skipped entirely there (it would otherwise point at a nonexistent
# project); shared mode registers it exactly as before.
if settings.is_local_mode:
    print("ℹ️  Local mode: Firebase auth proxy skipped (no Firebase project)")
else:
    from app.core.auth_proxy import register_auth_proxy

    register_auth_proxy(app)


@app.middleware("http")
async def cache_control_headers(request: Request, call_next):
    """Cache-control hardening.

    Prevents stale content (a pre-deploy 404, or an old SPA shell) from being
    served from a browser or edge CDN cache after a redeploy:

    - /assets/*  (content-hashed filenames)  → cache forever (immutable)
    - /api/*, /health, /docs, /redoc         → never cache (dynamic JSON/UI)
    - everything else (SPA shell, /admin)    → always revalidate
    """
    response = await call_next(request)
    path = request.url.path
    if path.startswith("/assets/"):
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif path.startswith(("/api/", "/docs", "/redoc")) or path in (
        "/health",
        "/health/db",
        "/health/features",
        "/openapi.json",
    ):
        response.headers["Cache-Control"] = "no-store"
    else:
        response.headers["Cache-Control"] = "no-cache"
    return response


# API router
app.include_router(api_router, prefix=settings.API_V1_PREFIX)

# AG-UI event stream (#412): outside the internal REST prefix, API-key
# gated like MCP. See app/api/agui.py for the documented exception.
from app.api.agui import router as agui_router

app.include_router(agui_router)


# ─── Bare demo aliases ───────────────────────────────────────────────────
# The demo API lives at /api/v1/demo/*, but /demo/workspace and /demo/chat
# are the URLs people try first. Without these, the SPA catch-all below
# serves index.html and the React router renders its 404 page for them.
# Redirect to the real endpoints instead (307 keeps the method, so a POSTed
# chat body still arrives). Must sit before the SPA /{full_path:path}
# catch-all below, or the catch-all swallows these paths.
@app.api_route("/demo/workspace", methods=["GET", "HEAD"], include_in_schema=False)
async def demo_workspace_alias():
    return RedirectResponse(url="/api/v1/demo/workspace", status_code=307)


@app.api_route("/demo/chat", methods=["POST"], include_in_schema=False)
async def demo_chat_alias():
    return RedirectResponse(url="/api/v1/demo/chat", status_code=307)


@app.api_route("/demo/chat", methods=["GET", "HEAD"], include_in_schema=False)
async def demo_chat_page_alias():
    """A browser opening /demo/chat wants the chat page, not the API. The
    guest demo chat lives on the dashboard, so send them there."""
    return RedirectResponse(url="/", status_code=302)


@app.api_route("/health", methods=["GET", "HEAD"])
async def health_check():
    """Liveness probe: the process is up. No dependencies checked.

    Orchestrators use this for liveness (restart if it fails) and
    ``/ready`` for readiness (do not send traffic until it passes).
    """
    from app.core.schema_gate import CURRENT_SCHEMA_VERSION

    return {
        "status": "healthy",
        "version": settings.VERSION,
        "service": settings.PROJECT_NAME,
        "schema_version_supported": CURRENT_SCHEMA_VERSION,
    }


def _open_db():
    """Open a db handle honouring the get_db dependency override (tests).

    Returns (db, gen); the caller must gen.close() to run cleanup. The
    override and get_db are both generators, so drive one and close it.
    """
    from app.core.database import get_db

    # Ping the same store the routes serve: honour the FastAPI dependency
    # override when one is installed (tests), else use get_db itself.
    factory = app.dependency_overrides.get(get_db, get_db)
    gen = factory()
    return next(gen), gen


def _db_ready() -> tuple[bool, str]:
    """Ping the configured storage backend. Returns (ok, detail)."""
    try:
        db, gen = _open_db()
        backend = settings.effective_storage_backend
        # A read of a (possibly empty) collection proves the connection,
        # credentials and permissions all work, on every backend.
        try:
            db.count(DEPLOYMENT_SETTINGS)
        finally:
            gen.close()
        return True, f"{backend} ok"
    except Exception as e:
        return False, f"{settings.effective_storage_backend} error: {e}"


@app.api_route("/ready", methods=["GET", "HEAD"])
async def readiness_check():
    """Readiness probe: 200 only when the storage backend answers.

    Returns 503 until the database is reachable, so an orchestrator never
    sends traffic to an instance whose store is down. The storage backend
    is named (never the connection string).
    """
    from fastapi.responses import JSONResponse

    ok, detail = _db_ready()
    # Schema gate verdict rides along: too-new / invalid / pending
    # migration data is not ready to serve, even when the store
    # answers. Unstamped (boot stamp pending) and an unreadable
    # verdict do not flap readiness.
    verdict = _schema_verdict() if ok else None
    schema_blocked = bool(
        verdict and verdict["status"] in ("too_new", "invalid", "needs_migration")
    )
    body = {
        "status": "ready" if ok and not schema_blocked else "not_ready",
        "version": settings.VERSION,
        "storage_backend": settings.effective_storage_backend,
        "detail": detail,
        "schema": verdict,
    }
    return JSONResponse(
        status_code=200 if ok and not schema_blocked else 503, content=body
    )


@app.api_route("/health/db", methods=["GET", "HEAD"])
async def db_health_check():
    """Database health: same ping as /ready, always 200 with the result."""
    ok, detail = _db_ready()
    return {
        "status": "healthy" if ok else "unhealthy",
        "storage_backend": settings.effective_storage_backend,
        "detail": detail,
    }


@app.api_route("/health/features", methods=["GET", "HEAD"])
async def features_health_check():
    """Feature health: provider keys, demo workspace, scheduler. Always 200.

    ``/ready`` stays storage-only on purpose (G27): a provider key that
    stopped decrypting, a demo workspace that no longer resolves, or a
    dead scheduler must never flap readiness for the load balancer. This
    endpoint reports exactly those three, so the dashboard can show them
    and an operator can see them without guessing. Provider keys are
    decrypt-checked only, never called and never returned.
    """
    from app.services.health_features import (
        SCHEDULER_NOT_RECORDED,
        collect_feature_health,
    )

    db, gen = _open_db()
    try:
        return await collect_feature_health(
            db,
            scheduler_task=getattr(
                app.state, "scheduler_task", SCHEDULER_NOT_RECORDED
            ),
            scheduler_error=getattr(app.state, "scheduler_error", None),
        )
    finally:
        gen.close()


@app.api_route("/config.js", methods=["GET", "HEAD"], include_in_schema=False)
async def runtime_config():
    """Serve the Firebase web config at runtime, not at build time.

    The built frontend used to read VITE_FIREBASE_* from build args, so a
    Heroku deploy baked empty values into the bundle and Google sign-in
    never worked. This endpoint reads the same values from the runtime
    environment on every request, and the SPA reads window.__AGENTOS_ENV__
    before falling back to the build-time values. Only public client
    values are served here, never secrets: no SECRET_KEY, no
    ENCRYPTION_KEY, no API keys, no service-account JSON.
    """
    import json

    public_config = {
        "VITE_FIREBASE_API_KEY": settings.VITE_FIREBASE_API_KEY,
        "VITE_FIREBASE_AUTH_DOMAIN": settings.VITE_FIREBASE_AUTH_DOMAIN,
        "VITE_FIREBASE_PROJECT_ID": settings.VITE_FIREBASE_PROJECT_ID,
        "VITE_FIREBASE_STORAGE_BUCKET": settings.VITE_FIREBASE_STORAGE_BUCKET,
        "VITE_FIREBASE_MESSAGING_SENDER_ID": settings.VITE_FIREBASE_MESSAGING_SENDER_ID,
        "VITE_FIREBASE_APP_ID": settings.VITE_FIREBASE_APP_ID,
        "VITE_API_URL": settings.VITE_API_URL,
    }
    body = "window.__AGENTOS_ENV__ = " + json.dumps(public_config) + ";\n"
    return PlainTextResponse(body, media_type="application/javascript")


def _public_origin(request: Request) -> str:
    """Canonical public origin for absolute URLs in responses.

    AGENTOS_PUBLIC_URL wins when set; otherwise derive it from the
    incoming request. Behind a proxy (Heroku, Render) the Host header
    is the public host, so the derived origin is the deployment's own
    URL. Never a hardcoded domain: a self-hoster's sitemap must point
    at their own deployment, not ours.
    """
    if settings.public_url:
        return settings.public_url
    # Escape the reflected origin: Host headers are untrusted and
    # this value lands in XML and plain-text responses.
    from xml.sax.saxutils import escape as _xml_escape

    return _xml_escape(str(request.base_url).rstrip("/"), {'"': "&quot;"})


# Paths the SPA serves, for the generated sitemap (same six pages the
# old static sitemap.xml listed, minus the dead Render domain).
_SITEMAP_PATHS: list[tuple[str, str, str]] = [
    ("/", "weekly", "1.0"),
    ("/login", "monthly", "0.8"),
    ("/gallery", "daily", "0.9"),
    ("/register", "monthly", "0.8"),
    ("/terms", "yearly", "0.3"),
    ("/privacy", "yearly", "0.3"),
]


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
async def sitemap(request: Request):
    """Sitemap generated from the canonical origin at request time.

    Static sitemap.xml files with a committed production domain point
    crawlers at the wrong host on every other deployment, so this is a
    route, not a file. Split-origin deploys (frontend on a static host)
    serve no sitemap from the backend; that is still better than
    advertising a domain the operator does not own.
    """
    origin = _public_origin(request)
    entries = "".join(
        "  <url>\n"
        f"    <loc>{origin}{path}</loc>\n"
        f"    <changefreq>{changefreq}</changefreq>\n"
        f"    <priority>{priority}</priority>\n"
        "  </url>\n"
        for path, changefreq, priority in _SITEMAP_PATHS
    )
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
        f"{entries}</urlset>\n"
    )
    return PlainTextResponse(body, media_type="application/xml")


@app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
async def robots(request: Request):
    """Robots file, with the sitemap URL from the canonical origin."""
    origin = _public_origin(request)
    body = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /api/\n"
        "Disallow: /admin\n"
        "\n"
        f"Sitemap: {origin}/sitemap.xml\n"
    )
    return PlainTextResponse(body, media_type="text/plain")


# ─── Single-service frontend hosting ───────────────────────────────
# When the frontend has been built (frontend/dist), the backend serves the
# SPA at the site root so a single Render service hosts both the UI and the
# API. The API console stays available at /admin (Swagger UI).

frontend_dist = _frontend_dist_dir()

if frontend_dist is not None:
    assets_dir = frontend_dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")


@app.api_route("/admin", methods=["GET", "HEAD"], include_in_schema=False)
async def admin_console():
    """Backend admin console - the interactive API docs (Swagger UI).

    DEBUG only, same gate as /docs itself.
    """
    if not settings.DEBUG:
        raise HTTPException(status_code=404, detail="Not found")
    return RedirectResponse("/docs")


@app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
async def spa_fallback(full_path: str):
    """Serve the SPA for client-side routes (only when the build exists)."""
    if full_path.startswith(("api/", "docs", "redoc", "openapi.json", "__/")):
        raise HTTPException(status_code=404, detail="Not found")
    # Dotfiles and file-like paths are never SPA routes: /.env,
    # /.git/config, /favicon.ico (when missing) and friends answer
    # an honest 404, not the app shell with a 200.
    parts = [part for part in full_path.split("/") if part]
    if any(part.startswith(".") for part in parts):
        raise HTTPException(status_code=404, detail="Not found")
    if frontend_dist is None:
        raise HTTPException(status_code=404, detail="Frontend build not present")

    # Serve real static files (favicon, manifest, etc.) if they exist,
    # contained inside the dist directory.
    dist_root = _os.path.realpath(frontend_dist)
    candidate = _os.path.realpath(_os.path.join(dist_root, full_path))
    if (
        full_path
        and candidate.startswith(dist_root + _os.sep)
        and _os.path.isfile(candidate)
    ):
        return FileResponse(candidate)
    if parts and "." in parts[-1]:
        raise HTTPException(status_code=404, detail="Not found")

    # Otherwise fall back to index.html for client-side routing
    index_html = frontend_dist / "index.html"
    if index_html.is_file():
        return FileResponse(index_html)
    raise HTTPException(status_code=404, detail="Frontend build not present")
