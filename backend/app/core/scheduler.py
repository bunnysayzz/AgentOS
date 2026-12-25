"""Lightweight in-process cron scheduler for scheduled workflow triggers.

Every ``SCHEDULER_INTERVAL_SECONDS`` it reads only schedule-triggered
active workflows (one targeted query, never the whole workflows
collection: on Firestore every document read is quota), fires the
ones whose 5-field cron expression matches the current minute
through the durable run queue, and recovers queued/orphaned runs
whose lease expired. Runs while the service process is alive; the
queue claims keep a second scheduler from double-firing. Guarded so
a slow tick never blocks the API.
"""

import asyncio
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.collections import SCHEDULER_CLAIMS, SYSTEM_STATE, WORKSPACES
from app.core.db import AnyDB
from app.core.enums import WorkflowStatus
from app.services import workflow_service
from app.services.execution_engine import run_workflow_execution
from app.services.execution_engine import schedule as _schedule

logger = logging.getLogger(__name__)

# One claim row per workflow firing. The doc id is workflow + local minute,
# so exactly one scheduler can own a firing: the claim is the atomic
# guard, the workflow row's last_scheduled_run is only the display value.


def validate_timezone(name: str | None) -> str:
    """Validate a schedule timezone at save time; returns the name.

    A bad timezone must never be stored: the schedule would silently
    never fire. Empty means UTC.
    """
    tz_name = (name or "UTC").strip() or "UTC"
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown timezone: '{tz_name}'")
    return tz_name


def parse_cron_field(field: str, lo: int, hi: int, sunday_seven: bool = False) -> set[int]:
    """Parse one cron field (supports *, a-b, */n, a-b/n, a,b).

    ``sunday_seven`` maps 7 to 0: cron lets Sunday be 0 or 7, and the
    day-of-week field is the only one where 7 is legal.
    """
    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        if part == "*":
            values.update(range(lo, hi + 1))
        elif "/" in part:
            base, _, step_s = part.partition("/")
            try:
                step = int(step_s)
            except ValueError:
                continue
            if base in ("*", ""):
                values.update(range(lo, hi + 1, step))
            elif "-" in base:
                a, b = base.split("-")
                values.update(range(int(a), int(b) + 1, step))
            else:
                values.update(range(int(base), hi + 1, step))
        elif "-" in part:
            a, b = part.split("-")
            values.update(range(int(a), int(b) + 1))
        else:
            try:
                values.add(int(part))
            except ValueError:
                continue
    if sunday_seven and 7 in values:
        values.discard(7)
        values.add(0)
    return values


_CRON_FIELD_RANGES = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
_CRON_PART_RE = None


def _cron_part_ok(part: str, lo: int, hi: int) -> bool:
    """Strict check for one comma-separated piece of a cron field."""
    import re

    if part == "*":
        return True
    if part.startswith("*/"):
        try:
            return 1 <= int(part[2:]) <= max(hi - lo, 1)
        except ValueError:
            return False
    if "/" in part:
        base, _, step_s = part.partition("/")
        try:
            step = int(step_s)
        except ValueError:
            return False
        if step < 1:
            return False
        if base == "*":
            return True
        return _cron_part_ok(base, lo, hi)
    if "-" in part:
        a, b = part.split("-", 1)
        try:
            return lo <= int(a) <= int(b) <= hi
        except ValueError:
            return False
    try:
        return lo <= int(part) <= hi
    except ValueError:
        return False


def validate_cron(expr: str) -> str:
    """Validate a 5-field cron expression at save time.

    Returns the normalized expression (single spaces) or raises
    ValueError naming the bad field. A bad expression must never be
    stored: it would silently never fire.
    """
    if not expr or not isinstance(expr, str):
        raise ValueError("cron expression is required")
    parts = expr.strip().split()
    if len(parts) != 5:
        raise ValueError("cron needs exactly 5 fields: minute hour day month weekday")
    names = ("minute", "hour", "day of month", "month", "weekday")
    for name, part, (lo, hi) in zip(names, parts, _CRON_FIELD_RANGES):
        for piece in part.split(","):
            if not _cron_part_ok(piece.strip(), lo, hi):
                raise ValueError(f"cron {name} field has an invalid value: '{piece}'")
    return " ".join(parts)


def cron_matches(expr: str, dt: datetime | None = None) -> bool:
    """True when a 5-field cron expression matches the given time (default: now UTC).

    The time given is the time the fields are matched against, so pass
    the schedule's local time for timezone-aware schedules. Weekday
    uses the cron convention (Sunday 0, Saturday 6, 7 also Sunday):
    ``datetime.weekday()`` is Monday 0 to Sunday 6, so it is converted
    here. A Sunday cron firing on Monday was a real bug until this fix.
    """
    if not expr:
        return False
    parts = expr.strip().split()
    if len(parts) != 5:
        return False
    minute, hour, dom, month, dow = parts
    dt = dt or datetime.now(timezone.utc)
    cron_dow = (dt.weekday() + 1) % 7
    return (
        dt.minute in parse_cron_field(minute, 0, 59)
        and dt.hour in parse_cron_field(hour, 0, 23)
        and dt.day in parse_cron_field(dom, 1, 31)
        and dt.month in parse_cron_field(month, 1, 12)
        and cron_dow in parse_cron_field(dow, 0, 7, sunday_seven=True)
    )


async def scheduler_tick(db: AnyDB, now: datetime | None = None) -> int:
    """Fire scheduled workflows whose cron matches this minute.

    Each workflow fires at most once per minute in its own timezone.
    The firing is claimed atomically first (a claim row keyed by
    workflow + local minute, created only when absent), so two ticks
    in the same minute, or two scheduler processes, cannot double-fire
    it. A workflow that fails to start leaves a FAILED execution row
    and a log line instead of vanishing silently. Retention pruning
    runs from the same tick, at most once a day.
    """
    try:
        maybe_prune_retention(db)
    except Exception:
        pass
    try:
        from app.services import account_security_service

        await account_security_service.execute_due_deletions(db)
    except Exception:
        pass
    try:
        from app.services import backup_service

        backup_service.maybe_run_scheduled_backup(db)
        from app.services import offsite_backup_service

        offsite_backup_service.maybe_run_offsite_backup(db)
    except Exception:
        pass
    now = now or datetime.now(timezone.utc)
    fired = 0

    # Targeted due-list: only schedule-triggered workflows are read,
    # not every workflow in every workspace each minute. The status
    # filter rides the same query (composite index declared in
    # firestore.indexes.json; the db layer falls back safely when an
    # index is missing). Workspace lookups are cached per tick, so
    # many schedules in one workspace cost one read.
    workspace_cache: dict[str, dict | None] = {}
    scheduled = db.query_filters(
        workflow_service.WORKFLOWS,
        [("trigger_type", "==", "schedule"), ("status", "==", WorkflowStatus.ACTIVE.value)],
    )
    for wf in scheduled:
        if wf.get("deleted_at"):
            continue
        # Same leak class as run schedules: a workflow in a deleted
        # workspace must never fire, the user cannot see it afterwards.
        ws_id = str(wf.get("workspace_id") or "")
        if ws_id not in workspace_cache:
            workspace_cache[ws_id] = db.get(WORKSPACES, ws_id)
        workspace = workspace_cache[ws_id]
        if workspace is None or workspace.get("deleted_at"):
            continue
        cron = wf.get("schedule_cron") or ""
        if not cron:
            continue
        try:
            tz_name = validate_timezone(wf.get("schedule_timezone"))
        except ValueError as exc:
            logger.warning("workflow %s skipped: %s", wf.get("id"), exc)
            continue
        local_now = now.astimezone(ZoneInfo(tz_name))
        if not cron_matches(cron, local_now):
            continue
        stamp = local_now.strftime("%Y-%m-%dT%H:%M")

        # Atomic claim: first writer owns this firing, losers skip.
        # The claim is the dedupe authority: last_scheduled_run is a
        # UTC timestamp, so it cannot be compared against a local
        # minute stamp. Backends without set_if_absent fall back to
        # the old UTC-minute check on the workflow row.
        claim_id = f"{wf['id']}:{stamp}"
        claim = getattr(db, "set_if_absent", None)
        if claim is None:
            if (wf.get("last_scheduled_run") or "")[:16] >= now.strftime("%Y-%m-%dT%H:%M"):
                continue  # already fired this minute
        else:
            try:
                claimed = claim(
                    SCHEDULER_CLAIMS,
                    claim_id,
                    {"workflow_id": str(wf["id"]), "minute": stamp, "timezone": tz_name},
                )
            except Exception as exc:  # noqa: BLE001 - fail closed on claim errors
                # A claim we cannot verify must not fire: two
                # schedulers racing a broken claim store would
                # double-fire (and double-spend) every workflow.
                logger.warning("schedule claim for workflow %s failed: %s", wf.get("id"), exc)
                claimed = False
            if not claimed:
                continue

        # Mark as fired BEFORE creating the execution so a failure can't cause
        # a duplicate run on the next tick.
        wf["last_scheduled_run"] = now.isoformat()
        db.set(workflow_service.WORKFLOWS, wf["id"], wf)
        try:
            execution = await workflow_service.create_execution(
                db,
                wf,
                input_data={"trigger": "schedule", "cron": cron, "fired_at": now.isoformat()},
                triggered_by="scheduler",
                trigger_source="schedule",
            )
            execution = await workflow_service.start_execution(db, execution)
            from app.services import run_queue

            _schedule(
                db,
                lambda: run_workflow_execution(db, str(execution["id"])),
                job=run_queue.descriptor(
                    "workflow_execution", execution["id"], wf.get("workspace_id")
                ),
            )
            fired += 1
        except Exception as exc:
            # A broken scheduled workflow used to fail silently every
            # minute forever. Now the miss is visible: a FAILED
            # execution row the user can see, plus a log line.
            logger.error("scheduled workflow %s failed to start: %s", wf.get("id"), exc)
            _record_missed_firing(db, wf, cron, now, str(exc))

    # Agent and team run schedules (see run_schedule_service): same
    # once-per-minute dedupe, same mark-before-run rule, same never-
    # break-the-tick guard. A broken schedule is skipped, not fatal.
    try:
        from app.services import run_schedule_service

        fired += await run_schedule_service.fire_due_schedules(db, now)
    except Exception:
        pass
    # Durable queue recovery: requeue jobs whose lease expired (a
    # deploy killed their worker) and orphaned legacy runs. Same
    # tick, targeted status queries only, never breaks the tick.
    try:
        from app.services import run_queue

        await run_queue.recover_once(db, now=now)
    except Exception:
        pass
    # Dead-man heartbeat: if this row goes stale, the scheduler died
    # and scheduled work is silently not running.
    try:
        db.set(SYSTEM_STATE, "scheduler_heartbeat", {
            "id": "scheduler_heartbeat",
            "last_tick_at": now.isoformat(),
            "fired": fired,
        })
    except Exception:
        pass
    return fired


def _record_missed_firing(db: AnyDB, wf: dict, cron: str, now: datetime, error: str) -> None:
    """Write a FAILED execution row for a schedule that never started.

    Best-effort: the row is the user's only evidence that a firing was
    missed, so a failure to write it must not break the tick either.
    """
    try:
        from app.core.db import now_iso, stamp
        from app.core.enums import WorkflowExecutionStatus

        db.add(workflow_service.WORKFLOW_EXECUTIONS, stamp({
            "workflow_id": str(wf["id"]),
            "status": WorkflowExecutionStatus.FAILED.value,
            "input_data": {"trigger": "schedule", "cron": cron, "fired_at": now.isoformat()},
            "triggered_by": "scheduler",
            "trigger_source": "schedule",
            "is_test": False,
            "trigger_event": None,
            "output_data": None,
            "error_message": f"scheduled run failed to start: {error}"[:500],
            "started_at": now_iso(),
            "completed_at": now_iso(),
            "duration_ms": 0,
            "checkpoint_path": None,
            "snapshot": None,
        }))
    except Exception:
        pass


async def run_scheduler(db: AnyDB, interval_seconds: int = 60) -> None:
    """Long-running scheduler loop; cancels cleanly with the parent task."""
    while True:
        try:
            await scheduler_tick(db)
        except Exception:
            pass
        await asyncio.sleep(interval_seconds)


RETENTION_PRUNER_DOC = "retention_pruner"


def maybe_prune_retention(db: AnyDB, now: datetime | None = None) -> dict:
    """Prune telemetry/audit rows past retention, at most once a day.

    The last run date is stored in a ``system_state`` doc so a restart
    does not re-prune immediately. Returns the prune counts, or
    ``{"skipped": True}`` when today already ran. Never raises.
    """
    from app.services import telemetry_service

    now = now or datetime.now(timezone.utc)
    try:
        last = db.get(SYSTEM_STATE, RETENTION_PRUNER_DOC) or {}
        if (last.get("last_run_at") or "")[:10] == now.strftime("%Y-%m-%d"):
            return {"skipped": True}
        counts = telemetry_service.prune_retention(db, now=now)
        db.set(SYSTEM_STATE, RETENTION_PRUNER_DOC, {"last_run_at": now.isoformat(), **counts})
        return counts
    except Exception:
        return {"skipped": True}
