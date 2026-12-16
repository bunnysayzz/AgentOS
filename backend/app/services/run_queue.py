"""Durable run queue: background runs survive a deploy or restart.

Before this, a background run was an ``asyncio.create_task`` in the web
process and nothing else. The run row existed, but the work itself
lived only in memory: a deploy killed the task, and the startup
reaper failed the row ten minutes later. Queued work was lost, a
running workflow restarted from nothing or died, and there was no cap
on how many runs could pile onto one process at once.

The pattern here is the plain job-queue one (Postgres SKIP LOCKED
queues, SQS visibility timeouts, Temporal-style checkpoint resume,
shrunk to this codebase's document store):

- Enqueue first. ``execution_engine.schedule`` persists a job row in
  ``run_queue`` (kind, target run/execution id, and a payload with
  everything needed to rebuild the call) before the task starts. The
  payload is plain data, never a closure, so a later process can
  dispatch it.
- Claim with a lease. Claiming stamps ``lease_owner`` and
  ``lease_expires_at`` and bumps ``attempts``; the attempt number is
  the fencing token, claimed atomically through ``set_if_absent`` so
  two workers cannot own the same attempt. A heartbeat renews the
  lease while the run goes.
- Recover, do not lose. The scheduler tick (and startup) requeues
  jobs that are still queued or whose lease expired. Dispatch
  rebuilds the run from its row: an agent run resumes from its
  checkpointed messages, a workflow execution resumes from its
  snapshot (completed nodes are skipped, their outputs are in the
  snapshot context), a team/orchestrator parent resumes its loop.
  Runs with no checkpoint restart from their stored input. That is
  at-least-once: a tool call that was in flight at the kill can run
  again, because no queue can make an external side effect
  exactly-once. Completed steps are not repeated where a checkpoint
  or snapshot recorded them.
- Park, never auto-approve. A run that was waiting on an approval
  decision when the process died is parked back to
  ``awaiting_approval``, not resumed: recovery must never turn a
  missing decision into an approval.
- Dead-letter honestly. After ``RUN_QUEUE_MAX_ATTEMPTS`` claims the
  job is dead and the target row is failed with the reason, with the
  same telemetry/webhook fan-out the old reaper did. Nothing sits in
  ``running`` forever and nothing vanishes silently.
- Cap concurrency. One semaphore bounds simultaneous background runs
  in this process (``RUN_QUEUE_MAX_CONCURRENT``, 0 = unlimited).
  Jobs over the cap stay queued, persisted, until a slot frees or a
  later process picks them up.

Legacy rows (sync/stream runs, and runs started before this queue
existed) have no job row. ``recover_orphans`` finds them with
targeted status queries, enqueues the resumable ones, and fails the
rest honestly once they are clearly orphaned. Child runs are skipped:
their parent drives them, and recovering both would double-run.
"""

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from app.core.collections import RUN_QUEUE, SCHEDULER_CLAIMS, WORKSPACES
from app.core.config import settings
from app.core.db import AnyDB, normalize_iso, now_iso, stamp

logger = logging.getLogger(__name__)

# One boot id per process: a lease owned by another boot id is a lease
# whose owner may be gone, which is exactly what recovery looks for.
BOOT_ID = uuid.uuid4().hex[:12]

JOB_KINDS = (
    "workflow_execution",
    "agent_execution",
    "agent_run",
    "team_run",
    "orchestrator_run",
    "orchestrator_continue",
)

ACTIVE_STATUSES = ("queued", "running")
TERMINAL_RUN_STATUSES = ("completed", "failed", "cancelled")


def _lease_seconds() -> int:
    return max(int(settings.RUN_QUEUE_LEASE_SECONDS or 120), 10)


def _max_attempts() -> int:
    return max(int(settings.RUN_QUEUE_MAX_ATTEMPTS or 3), 1)


def _parse_iso(value) -> datetime | None:
    text = normalize_iso(str(value)) if value else ""
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def descriptor(kind: str, target_id: str, workspace_id=None, payload: dict | None = None) -> dict:
    """A plain-data job descriptor, safe to persist and rebuild from."""
    return {
        "kind": kind,
        "target_id": str(target_id),
        "workspace_id": str(workspace_id) if workspace_id else None,
        "payload": dict(payload or {}),
    }


def run_payload(body, user_id=None, **extra) -> dict:
    """Payload for an agent/team/orchestrator run body (pydantic or dict).

    Only the fields dispatch needs to rebuild the same call: input,
    webhook, budget overrides, handoff cap, trigger source. Secrets
    never ride in a job payload; provider keys resolve from the
    workspace at dispatch time, same as a fresh run.
    """
    data = body.model_dump() if hasattr(body, "model_dump") else dict(body or {})
    payload = {
        key: data.get(key)
        for key in (
            "input", "webhook_url", "trigger_source", "max_handoffs",
            "max_turns", "max_tokens_total", "max_cost_usd",
        )
        if data.get(key) is not None
    }
    payload["user_id"] = str(user_id) if user_id else data.get("user_id")
    payload.update({k: v for k, v in extra.items() if v is not None})
    return payload


# ─── Enqueue / claim / heartbeat / finish ───────────────────────────


def _active_marker_id(kind: str, target_id: str) -> str:
    return f"queue-active:{kind}:{target_id}"


def active_job(db: AnyDB, kind: str, target_id: str) -> dict | None:
    """The queued/running job for one target, if any (targeted query)."""
    for job in db.query(RUN_QUEUE, "target_id", str(target_id)):
        if job.get("kind") == kind and job.get("status") in ACTIVE_STATUSES:
            return job
    return None


def enqueue(db: AnyDB, desc: dict) -> dict | None:
    """Persist a queued job for a descriptor, deduped per target.

    One active job per (kind, target): enqueueing the same run twice
    returns the existing job instead of creating a second execution.
    The dedupe marker is claimed with ``set_if_absent`` first, so two
    processes enqueueing at once still get one job. Returns None when
    the queue is disabled (the caller then runs in-process only, the
    old behaviour).
    """
    if not settings.RUN_QUEUE_ENABLED:
        return None
    kind = desc["kind"]
    target_id = str(desc["target_id"])
    existing = active_job(db, kind, target_id)
    if existing is not None:
        return existing
    for _ in range(2):
        job_id = str(uuid.uuid4())
        marker_id = _active_marker_id(kind, target_id)
        try:
            claimed = db.set_if_absent(
                SCHEDULER_CLAIMS, marker_id, {"id": marker_id, "job_id": job_id}
            )
        except Exception as exc:  # noqa: BLE001 - queue must not block the run
            logger.warning("run queue enqueue marker failed: %s", exc)
            return None
        if not claimed:
            marker = db.get(SCHEDULER_CLAIMS, marker_id) or {}
            other = db.get(RUN_QUEUE, str(marker.get("job_id") or ""))
            if other is not None and other.get("status") in ACTIVE_STATUSES:
                return other
            # Stale marker: the job finished or never landed (crash
            # between marker and job row). Clear it and retry once.
            try:
                db.delete(SCHEDULER_CLAIMS, marker_id)
            except Exception:
                pass
            continue
        job = stamp({
            "id": job_id,
            "kind": kind,
            "target_id": target_id,
            "workspace_id": desc.get("workspace_id"),
            "payload": desc.get("payload") or {},
            "status": "queued",
            "attempts": 0,
            "max_attempts": _max_attempts(),
            "lease_owner": None,
            "lease_expires_at": None,
            "heartbeat_at": None,
            "available_at": now_iso(),
            "last_error": None,
        })
        db.set(RUN_QUEUE, job_id, job)
        return job
    return active_job(db, kind, target_id)


def _claim(db: AnyDB, job: dict) -> str | None:
    """Claim one attempt of a job. Returns the lease owner, or None.

    The attempt number is the fencing token: the claim row for
    (job, attempt) is created only when absent, so exactly one worker
    owns an attempt even when two recovery ticks race. A job past its
    attempt cap is dead-lettered here and never claimed again.
    """
    fresh = db.get(RUN_QUEUE, str(job["id"])) or job
    if fresh.get("status") not in ACTIVE_STATUSES:
        return None
    now = datetime.now(timezone.utc)
    if fresh.get("status") == "running":
        # A live lease is owned: only an expired lease is reclaimable.
        # This is what stops the immediate schedule task and a
        # recovery tick from running the same job twice.
        lease_end = _parse_iso(fresh.get("lease_expires_at"))
        if lease_end is not None and lease_end > now:
            return None
    available = _parse_iso(fresh.get("available_at"))
    if fresh.get("status") == "queued" and available is not None and available > now:
        return None
    attempt = int(fresh.get("attempts") or 0) + 1
    if attempt > int(fresh.get("max_attempts") or _max_attempts()):
        _dead_letter(db, fresh, "run queue attempts exhausted")
        return None
    claim_id = f"queue-claim:{fresh['id']}:{attempt}"
    try:
        if not db.set_if_absent(SCHEDULER_CLAIMS, claim_id, {"id": claim_id}):
            return None
    except Exception as exc:  # noqa: BLE001 - a claim error never breaks the run
        logger.warning("run queue claim failed for %s: %s", fresh.get("id"), exc)
        return None
    owner = f"{BOOT_ID}:{uuid.uuid4().hex[:8]}"
    fresh["status"] = "running"
    fresh["attempts"] = attempt
    fresh["lease_owner"] = owner
    fresh["heartbeat_at"] = now.isoformat().replace("+00:00", "Z")
    fresh["lease_expires_at"] = (
        (now + timedelta(seconds=_lease_seconds())).isoformat().replace("+00:00", "Z")
    )
    db.set(RUN_QUEUE, fresh["id"], fresh)
    job.update(fresh)
    return owner


def _heartbeat(db: AnyDB, job_id: str, owner: str) -> bool:
    """Renew a lease, only while this owner still holds it."""
    fresh = db.get(RUN_QUEUE, str(job_id))
    if fresh is None or fresh.get("lease_owner") != owner or fresh.get("status") != "running":
        return False
    now = datetime.now(timezone.utc)
    fresh["heartbeat_at"] = now.isoformat().replace("+00:00", "Z")
    fresh["lease_expires_at"] = (
        (now + timedelta(seconds=_lease_seconds())).isoformat().replace("+00:00", "Z")
    )
    db.set(RUN_QUEUE, fresh["id"], fresh)
    return True


def _finish(db: AnyDB, job: dict, owner: str, status: str, error: str | None = None) -> None:
    """Close a job attempt: done, requeued with backoff, or dead.

    Fenced by lease owner: a worker that lost its lease (a later
    attempt owns the job now) must not overwrite the new owner's row.
    """
    fresh = db.get(RUN_QUEUE, str(job["id"]))
    if fresh is None or fresh.get("lease_owner") != owner:
        return
    fresh["last_error"] = (error or "")[:500] or None
    fresh["lease_owner"] = None
    fresh["lease_expires_at"] = None
    if status == "requeue" and int(fresh.get("attempts") or 0) < int(
        fresh.get("max_attempts") or _max_attempts()
    ):
        backoff = min(60, 5 * int(fresh.get("attempts") or 1))
        fresh["status"] = "queued"
        fresh["available_at"] = (
            (datetime.now(timezone.utc) + timedelta(seconds=backoff))
            .isoformat().replace("+00:00", "Z")
        )
        db.set(RUN_QUEUE, fresh["id"], fresh)
        return
    fresh["status"] = "dead" if status == "requeue" else status
    db.set(RUN_QUEUE, fresh["id"], fresh)
    if fresh["status"] == "dead":
        _fail_target(db, fresh, error or "run queue attempts exhausted")
    marker_id = _active_marker_id(str(fresh.get("kind")), str(fresh.get("target_id")))
    try:
        marker = db.get(SCHEDULER_CLAIMS, marker_id) or {}
        if str(marker.get("job_id") or "") == str(fresh["id"]):
            db.delete(SCHEDULER_CLAIMS, marker_id)
    except Exception:
        pass


def _dead_letter(db: AnyDB, job: dict, error: str) -> None:
    job["status"] = "dead"
    job["last_error"] = error[:500]
    job["lease_owner"] = None
    job["lease_expires_at"] = None
    db.set(RUN_QUEUE, job["id"], job)
    _fail_target(db, job, error)
    marker_id = _active_marker_id(str(job.get("kind")), str(job.get("target_id")))
    try:
        marker = db.get(SCHEDULER_CLAIMS, marker_id) or {}
        if str(marker.get("job_id") or "") == str(job["id"]):
            db.delete(SCHEDULER_CLAIMS, marker_id)
    except Exception:
        pass


def _fail_target(db: AnyDB, job: dict, error: str) -> None:
    """Fail the run/execution row a dead job pointed at, honestly.

    Only a still-pending/running target is failed: a parked or
    finished run owns its own state and is left alone.
    """
    message = f"Execution interrupted: {error}"[:500]
    try:
        if job.get("kind") == "workflow_execution":
            from app.services import workflow_service

            execution = db.get(workflow_service.WORKFLOW_EXECUTIONS, str(job["target_id"]))
            if execution is not None and execution.get("status") in ("pending", "running"):
                execution["status"] = "failed"
                execution["error_message"] = message
                execution["completed_at"] = now_iso()
                db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
            return
        from app.services import run_store

        run = db.get(run_store.RUNS, str(job["target_id"]))
        if run is not None and run.get("status") in ("pending", "running"):
            run_store.finish_run(db, run, "failed", error_message=message)
    except Exception as exc:  # noqa: BLE001 - dead-letter never raises
        logger.warning("run queue dead-letter target fail failed: %s", exc)


# ─── Concurrency cap ────────────────────────────────────────────────

_semaphores: dict[int, asyncio.Semaphore] = {}


def _semaphore() -> asyncio.Semaphore | None:
    cap = int(settings.RUN_QUEUE_MAX_CONCURRENT or 0)
    if cap <= 0:
        return None
    loop = asyncio.get_running_loop()
    sem = _semaphores.get(id(loop))
    if sem is None:
        sem = asyncio.Semaphore(cap)
        _semaphores[id(loop)] = sem
    return sem


@asynccontextmanager
async def slot():
    """One concurrency slot for a background run in this process."""
    sem = _semaphore()
    if sem is None:
        yield
        return
    async with sem:
        yield


# ─── Execute one job ────────────────────────────────────────────────


async def execute_job(db: AnyDB, job: dict, coro_factory=None) -> bool:
    """Claim and run one job under the cap, with a lease heartbeat.

    ``coro_factory`` is the immediate in-process call (the closure the
    caller already built); recovery passes none and the job is
    dispatched from its persisted payload instead. Returns False when
    another worker owns the attempt, so the caller never double-runs.
    """
    async with slot():
        owner = _claim(db, job)
        if owner is None:
            return False

        async def _beat():
            interval = max(_lease_seconds() / 3, 5)
            while True:
                await asyncio.sleep(interval)
                try:
                    if not _heartbeat(db, str(job["id"]), owner):
                        return
                except Exception:
                    pass

        beat = asyncio.create_task(_beat())
        try:
            if coro_factory is not None:
                await coro_factory()
            else:
                await dispatch(db, job)
        except Exception as exc:  # noqa: BLE001 - recorded on the job, then requeued/dead
            logger.warning(
                "run queue job %s (%s %s) attempt failed: %s",
                job.get("id"), job.get("kind"), job.get("target_id"), exc,
            )
            _finish(db, job, owner, "requeue", str(exc))
            return True
        finally:
            beat.cancel()
        _finish(db, job, owner, "done")
        return True


# ─── Dispatch: rebuild the call from the persisted payload ─────────


async def dispatch(db: AnyDB, job: dict) -> None:
    """Run one job from its payload. Used by recovery and retries.

    Terminal or parked targets complete the job without running:
    the work already ended, or a human decision is still owed and
    recovery must not invent it.
    """
    kind = job.get("kind")
    target_id = str(job.get("target_id") or "")
    payload = job.get("payload") or {}
    workspace_id = job.get("workspace_id")
    if workspace_id:
        workspace = db.get(WORKSPACES, str(workspace_id))
        if workspace is None or workspace.get("deleted_at"):
            # The workspace is gone: queued work must not spend into
            # a place the user can no longer see. Fail the target
            # honestly instead of running it.
            _fail_target(db, job, "workspace is deleted")
            return
    if kind == "workflow_execution":
        await _dispatch_workflow(db, target_id, payload)
    elif kind == "agent_execution":
        await _dispatch_agent_execution(db, target_id)
    elif kind in ("agent_run", "team_run", "orchestrator_run", "orchestrator_continue"):
        await _dispatch_run(db, kind, target_id, payload)
    else:
        raise ValueError(f"unknown run queue job kind: {kind!r}")


async def _dispatch_workflow(db: AnyDB, execution_id: str, payload: dict) -> None:
    from app.services import run_store, workflow_service
    from app.services.execution_engine import run_workflow_execution

    execution = await workflow_service.get_execution(db, execution_id)
    if execution is None or execution.get("status") in (
        "completed", "failed", "cancelled", "paused", "awaiting_approval",
    ):
        return
    snapshot = execution.get("snapshot") or {}
    if snapshot.get("pending_node"):
        # A parked gate/agent/tool node with no recorded decision is
        # waiting on a human, whatever the status flip order was when
        # the process died. Park it visibly; never auto-approve.
        pending_run_id = snapshot.get("pending_agent_run_id")
        decided = bool(snapshot.get("pending_tool_decision"))
        if pending_run_id:
            parked = await run_store.get_run(db, str(pending_run_id))
            decided = bool(parked and parked.get("approval_decision"))
            if parked is not None and parked.get("status") in TERMINAL_RUN_STATUSES:
                decided = True
        if not decided:
            execution["status"] = "awaiting_approval"
            db.set(workflow_service.WORKFLOW_EXECUTIONS, execution["id"], execution)
            return
    if execution.get("status") == "pending":
        execution = await workflow_service.start_execution(db, execution)
    await run_workflow_execution(
        db,
        execution_id,
        from_node=payload.get("from_node"),
        input_override=payload.get("input_override"),
    )


async def _dispatch_agent_execution(db: AnyDB, execution_id: str) -> None:
    from app.services import agent_service, run_store
    from app.services.execution_engine import run_agent_execution

    run = await run_store.get_run(db, execution_id)
    if run is None or run.get("status") in TERMINAL_RUN_STATUSES + ("paused", "awaiting_approval"):
        if run is not None and run.get("pending_approval") and not run.get("approval_decision"):
            run["status"] = "awaiting_approval"
            run_store.save_run(db, run)
        return
    if run.get("pending_approval") and not run.get("approval_decision"):
        run["status"] = "awaiting_approval"
        run_store.save_run(db, run)
        return
    if run.get("status") == "pending":
        await agent_service.start_execution(db, run)
    await run_agent_execution(db, execution_id)


async def _dispatch_run(db: AnyDB, kind: str, run_id: str, payload: dict) -> None:
    from app.services import agent_service, run_store

    run = await run_store.get_run(db, run_id)
    if run is None or run.get("status") in TERMINAL_RUN_STATUSES:
        return
    if run.get("pending_approval") and not run.get("approval_decision") and kind != "orchestrator_continue":
        # Waiting on a human decision: park, never auto-approve.
        if run.get("status") == "running":
            run["status"] = "awaiting_approval"
            run_store.save_run(db, run)
        return
    user_id = payload.get("user_id") or run.get("user_id")
    input_text = payload.get("input") or run.get("input") or "Run the agent."

    if kind == "orchestrator_continue":
        from app.api.orchestrators import _continue_orchestrator_background, _get_run_agent
        from app.services import orchestrator_service

        orchestrator = await orchestrator_service.get_orchestrator_by_id(
            db, str(run.get("orchestrator_id") or "")
        )
        if orchestrator is None:
            run_store.finish_run(db, run, "failed", error_message="Orchestrator not found")
            return
        run_agent = await _get_run_agent(db, orchestrator)
        await _continue_orchestrator_background(
            db, orchestrator, run, run_agent, user_id, payload.get("decision")
        )
        return

    if run.get("status") in ("paused", "awaiting_approval"):
        # A parked run only resumes through dispatch when a decision
        # was recorded (the continue call died with the process) or
        # the payload says this job IS the continue.
        if not (run.get("approval_decision") or payload.get("continue")):
            return
        if kind == "agent_run":
            from app.services import agent_runtime

            agent = await agent_service.get_agent_by_id(db, str(run.get("agent_id") or ""))
            if agent is None:
                run_store.finish_run(db, run, "failed", error_message="Agent not found")
                return
            await agent_runtime.continue_run(
                db, run, agent, user_id=user_id, decision=run.get("approval_decision")
            )
            return
        # Team/orchestrator parents fall through: their runners resume
        # from the parent checkpoint with existing_run.

    if kind == "agent_run":
        from app.api.agent_runs import RunCreate, _run_background

        agent = await agent_service.get_agent_by_id(db, str(run.get("agent_id") or ""))
        if agent is None:
            run_store.finish_run(db, run, "failed", error_message="Agent not found")
            return
        body = RunCreate(
            input=input_text,
            mode="background",
            webhook_url=payload.get("webhook_url") or run.get("webhook_url"),
            trigger_source=payload.get("trigger_source") or run.get("trigger_source"),
            max_turns=payload.get("max_turns"),
            max_tokens_total=payload.get("max_tokens_total"),
            max_cost_usd=payload.get("max_cost_usd"),
        )
        await _run_background(db, agent, run, body, user_id)
        return

    if kind == "team_run":
        from app.api.teams import TeamRunCreate, _run_team_background
        from app.services import agent_team_service

        team = await agent_team_service.get_team_by_id(db, str(run.get("team_id") or ""))
        if team is None:
            run_store.finish_run(db, run, "failed", error_message="Team not found")
            return
        body = TeamRunCreate(
            input=input_text,
            mode="background",
            webhook_url=payload.get("webhook_url"),
            trigger_source=payload.get("trigger_source") or run.get("trigger_source"),
            max_handoffs=payload.get("max_handoffs"),
            max_turns=payload.get("max_turns"),
            max_tokens_total=payload.get("max_tokens_total"),
            max_cost_usd=payload.get("max_cost_usd"),
        )
        await _run_team_background(db, team, run, body, user_id)
        return

    # orchestrator_run
    from app.api.orchestrators import OrchestratorRunCreate, _run_orchestrator_background
    from app.services import orchestrator_service

    orchestrator = await orchestrator_service.get_orchestrator_by_id(
        db, str(run.get("orchestrator_id") or "")
    )
    if orchestrator is None:
        run_store.finish_run(db, run, "failed", error_message="Orchestrator not found")
        return
    body = OrchestratorRunCreate(
        input=input_text,
        mode="background",
        webhook_url=payload.get("webhook_url"),
        trigger_source=payload.get("trigger_source") or run.get("trigger_source"),
        max_handoffs=payload.get("max_handoffs"),
        max_turns=payload.get("max_turns"),
        max_tokens_total=payload.get("max_tokens_total"),
        max_cost_usd=payload.get("max_cost_usd"),
    )
    await _run_orchestrator_background(db, orchestrator, run, body, user_id)


# ─── Recovery ───────────────────────────────────────────────────────


def _due_jobs(db: AnyDB, now: datetime) -> list[dict]:
    """Queued jobs plus running jobs whose lease expired.

    Two targeted status queries: only in-flight jobs are read, never
    the whole queue history.
    """
    jobs: list[dict] = []
    for job in db.query(RUN_QUEUE, "status", "queued"):
        available = _parse_iso(job.get("available_at"))
        if available is None or available <= now:
            jobs.append(job)
    for job in db.query(RUN_QUEUE, "status", "running"):
        lease_end = _parse_iso(job.get("lease_expires_at"))
        if lease_end is None or lease_end <= now:
            jobs.append(job)
    jobs.sort(key=lambda j: normalize_iso(str(j.get("created_at") or "")))
    return jobs


async def recover_once(db: AnyDB, now: datetime | None = None, limit: int = 20) -> int:
    """Requeue due jobs and orphaned legacy runs. Returns jobs started.

    Called from the scheduler tick and at startup. Each recovered job
    runs through ``execution_engine.schedule`` so the concurrency cap
    and db-handle borrowing apply exactly as for a fresh run.
    """
    if not settings.RUN_QUEUE_ENABLED:
        return 0
    now = now or datetime.now(timezone.utc)
    started = 0
    try:
        jobs = _due_jobs(db, now)[:limit]
    except Exception as exc:  # noqa: BLE001 - recovery never breaks the tick
        logger.warning("run queue recovery query failed: %s", exc)
        jobs = []
    if jobs:
        from app.services.execution_engine import schedule

        for job in jobs:
            desc = descriptor(
                str(job.get("kind")), str(job.get("target_id")),
                job.get("workspace_id"), job.get("payload") or {},
            )
            schedule(db, lambda job=job: dispatch(db, job), job=desc)
            started += 1
    try:
        started += await recover_orphans(db, now=now, limit=limit)
    except Exception as exc:  # noqa: BLE001 - recovery never breaks the tick
        logger.warning("run queue orphan recovery failed: %s", exc)
    return started


def orphan_descriptor_for_run(run: dict) -> dict | None:
    """Job descriptor for a legacy run row, or None when not resumable."""
    if run.get("parent_run_id") or run.get("eval_run_id") or run.get("deleted_at"):
        return None
    if not run.get("agent_id") or not (run.get("input") or "").strip():
        return None
    if run.get("orchestrator_id"):
        kind = "orchestrator_run"
    elif run.get("team_id"):
        kind = "team_run"
    elif str(run.get("execution_id") or "") == str(run.get("id")):
        kind = "agent_execution"
    else:
        kind = "agent_run"
    return descriptor(
        kind,
        str(run["id"]),
        run.get("workspace_id"),
        {
            "input": run.get("input"),
            "user_id": run.get("user_id"),
            "webhook_url": run.get("webhook_url"),
            "trigger_source": run.get("trigger_source"),
        },
    )


async def recover_orphans(
    db: AnyDB,
    now: datetime | None = None,
    limit: int = 20,
    grace_seconds: int | None = None,
    fail_after_seconds: int = 3600,
) -> int:
    """Enqueue resumable pending/running rows that have no job.

    Covers sync/stream runs and rows from before the queue existed.
    A row is only touched once it has been quiet for the lease grace
    (no checkpoint/save), so a live run in this process is never
    stolen; a non-resumable row (gateway call with no agent, missing
    input) is failed honestly after ``fail_after_seconds`` instead
    of sitting in ``running`` forever. Targeted status queries only.
    """
    from app.services import run_store, workflow_service

    now = now or datetime.now(timezone.utc)
    grace = _lease_seconds() if grace_seconds is None else grace_seconds
    quiet_before = now - timedelta(seconds=grace)
    fail_before = now - timedelta(seconds=fail_after_seconds)
    started = 0

    def _quiet(row: dict) -> bool:
        seen = _parse_iso(row.get("updated_at")) or _parse_iso(
            row.get("started_at") or row.get("created_at")
        )
        return seen is not None and seen <= quiet_before

    def _stale(row: dict) -> bool:
        seen = _parse_iso(row.get("updated_at")) or _parse_iso(
            row.get("started_at") or row.get("created_at")
        )
        return seen is not None and seen <= fail_before

    for status in ("pending", "running"):
        for run in db.query(run_store.RUNS, "status", status):
            if started >= limit:
                return started
            if not _quiet(run):
                continue
            desc = orphan_descriptor_for_run(run)
            if desc is None:
                if _stale(run) and not run.get("parent_run_id"):
                    run_store.finish_run(
                        db, run, "failed",
                        error_message="Execution interrupted by service restart",
                    )
                continue
            if active_job(db, desc["kind"], desc["target_id"]) is not None:
                continue
            if run.get("pending_approval") and not run.get("approval_decision"):
                run["status"] = "awaiting_approval"
                run_store.save_run(db, run)
                continue
            job = enqueue(db, desc)
            if job is None:
                continue
            from app.services.execution_engine import schedule

            schedule(db, lambda job=job: dispatch(db, job), job=desc)
            started += 1

    for status in ("pending", "running"):
        for execution in db.query(workflow_service.WORKFLOW_EXECUTIONS, "status", status):
            if started >= limit:
                return started
            if execution.get("deleted_at") or not _quiet(execution):
                continue
            desc = descriptor(
                "workflow_execution", str(execution["id"]),
                (execution.get("run_definition") or {}).get("workspace_id"),
                {
                    "from_node": execution.get("from_node"),
                },
            )
            if active_job(db, desc["kind"], desc["target_id"]) is not None:
                continue
            job = enqueue(db, desc)
            if job is None:
                continue
            from app.services.execution_engine import schedule

            schedule(db, lambda job=job: dispatch(db, job), job=desc)
            started += 1
    return started
