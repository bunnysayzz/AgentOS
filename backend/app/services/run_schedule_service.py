"""Scheduled agent, team and orchestrator runs.

A schedule is a user saying "run this agent, team or orchestrator at
this time, or on this cron, without me being here". The pattern is copied from the
workflow scheduler that already lives in ``app/core/scheduler.py``:
the same in-process tick, the same once-per-minute dedupe, the same
mark-before-run rule so a failure cannot double-fire a run, and the
same never-break-the-tick guard.

- ``schedule_type="once"`` runs at ``run_at`` (ISO timestamp) and then
  disables itself.
- ``schedule_type="cron"`` runs on a 5-field cron expression in the
  schedule's own timezone (default UTC). Cron expressions are validated
  at save time, never stored broken: a bad expression would silently
  never fire.

A fired schedule starts a real run through the same runner and the
same run store as a manual run, with ``trigger_source="schedule"``, so
a scheduled run shows up in the trace list exactly like any other run,
with its tokens and cost. The schedule row records the last run id so
the UI can link straight to the trace.
"""

import logging
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.collections import MEMBERS, RUNS, RUN_SCHEDULES, SCHEDULER_CLAIMS, USERS, WORKSPACES
from app.core.db import AnyDB, now_iso, stamp
from app.core.scheduler import cron_matches, parse_cron_field, validate_cron
from app.services import (
    agent_runtime,
    agent_service,
    agent_team_service,
    orchestrator_service,
    run_queue,
    run_store,
    supervisor_service,
)

logger = logging.getLogger(__name__)


TARGET_TYPES = ("agent", "team", "orchestrator")
SCHEDULE_TYPES = ("once", "cron")
OVERLAP_POLICIES = ("parallel", "skip", "queue")
_ACTIVE_RUN_STATUSES = ("queued", "running", "pending", "parked", "waiting_approval")

MAX_INPUT_CHARS = 20000
# A schedule is unattended spend: cap how many a workspace can arm
# and how often one may fire.
MAX_ENABLED_SCHEDULES_PER_WORKSPACE = 50
MIN_CRON_INTERVAL_MINUTES = 5


def _check_min_interval(cron: str, tz_name: str) -> None:
    """Reject cron expressions that fire more often than the floor."""
    now = datetime.now(timezone.utc)
    first = _next_cron_run(cron, tz_name, now)
    if first is None:
        return
    first_dt = datetime.fromisoformat(first.replace("Z", "+00:00"))
    second = _next_cron_run(cron, tz_name, first_dt)
    if second is None:
        return
    second_dt = datetime.fromisoformat(second.replace("Z", "+00:00"))
    if (second_dt - first_dt) < timedelta(minutes=MIN_CRON_INTERVAL_MINUTES):
        raise ScheduleValidationError(
            f"a recurring schedule may fire at most every "
            f"{MIN_CRON_INTERVAL_MINUTES} minutes"
        )


def _creator_still_authorized(db: AnyDB, schedule: dict) -> bool:
    """Creator must still be a member (member+) or superuser.

    A removed member's schedules must stop spending the
    workspace's budget. Schedules with no creator (legacy rows)
    keep firing; there is nobody to revoke.
    """
    creator = str(schedule.get("created_by") or "")
    if not creator:
        return True
    user = db.get(USERS, creator)
    if user is not None and user.get("is_superuser"):
        return True
    if user is None or user.get("deleted_at") or not user.get("is_active", True):
        return False
    for row in db.query(MEMBERS, "workspace_id", str(schedule.get("workspace_id") or "")):
        if str(row.get("user_id") or "") == creator:
            return str(row.get("role") or "") in ("member", "admin", "owner")
    return False
# Worst case scan for the next cron hit: a year of minutes.
_NEXT_RUN_SCAN_LIMIT = 366 * 24 * 60


class ScheduleValidationError(ValueError):
    """A schedule definition is invalid. The API maps this to a 400."""


def _parse_run_at(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise ScheduleValidationError("run_at must be an ISO timestamp, e.g. 2026-12-06T09:00:00Z")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _timezone_or_error(name: str | None) -> str:
    tz_name = (name or "UTC").strip() or "UTC"
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ScheduleValidationError(f"unknown timezone: '{tz_name}'")
    return tz_name


def _next_cron_run(cron: str, tz_name: str, after: datetime) -> str | None:
    """Next cron hit after ``after``, as a UTC ISO string (or None)."""
    tz = ZoneInfo(tz_name)
    minute, hour, dom, month, dow = cron.strip().split()
    minutes = parse_cron_field(minute, 0, 59)
    hours = parse_cron_field(hour, 0, 23)
    days = parse_cron_field(dom, 1, 31)
    months = parse_cron_field(month, 1, 12)
    weekdays = parse_cron_field(dow, 0, 7, sunday_seven=True)
    cursor = after.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(_NEXT_RUN_SCAN_LIMIT):
        cron_dow = (cursor.weekday() + 1) % 7
        if (
            cursor.minute in minutes
            and cursor.hour in hours
            and cursor.day in days
            and cursor.month in months
            and cron_dow in weekdays
        ):
            return cursor.astimezone(timezone.utc).isoformat()
        cursor += timedelta(minutes=1)
    return None


def _compute_next_run(schedule: dict, after: datetime | None = None) -> str | None:
    after = after or datetime.now(timezone.utc)
    if schedule.get("schedule_type") == "once":
        run_at = schedule.get("run_at")
        if not run_at:
            return None
        parsed = _parse_run_at(run_at)
        return parsed.isoformat() if parsed > after else None
    cron = schedule.get("cron") or ""
    if not cron:
        return None
    return _next_cron_run(cron, schedule.get("timezone") or "UTC", after)


def next_runs(schedule: dict, count: int = 5, after: datetime | None = None) -> list[str]:
    """The next ``count`` fire times, UTC ISO, in the schedule timezone.

    Shown in the UI so DST and timezone surprises are visible before
    they happen, not after a 3am run. Once schedules list their one
    time if it is still ahead.
    """
    after = after or datetime.now(timezone.utc)
    out: list[str] = []
    cursor = after
    for _ in range(max(1, min(count, 10))):
        nxt = _compute_next_run(schedule, cursor)
        if not nxt:
            break
        out.append(nxt)
        cursor = datetime.fromisoformat(nxt.replace("Z", "+00:00"))
        if schedule.get("schedule_type") == "once":
            break
    return out


def _active_run(db: AnyDB, schedule: dict) -> dict | None:
    """The schedule's last run if it is still active, else None."""
    run_id = schedule.get("last_run_id")
    if not run_id:
        return None
    run = db.get(RUNS, str(run_id))
    if run and str(run.get("status") or "") in _ACTIVE_RUN_STATUSES:
        return run
    return None


def _workspace_is_deleted(db: AnyDB, workspace_id: str) -> bool:
    """True when the workspace is gone or soft-deleted.

    A missing row is treated as deleted: nothing may fire into a
    workspace that does not exist.
    """
    workspace = db.get(WORKSPACES, str(workspace_id))
    return workspace is None or bool(workspace.get("deleted_at"))


async def _load_target(db: AnyDB, workspace_id: str, target_type: str, target_id: str) -> dict:
    """Load the agent, team or orchestrator a schedule points at. Fail fast when gone."""
    if _workspace_is_deleted(db, workspace_id):
        raise ScheduleValidationError("scheduled workspace is deleted")
    if target_type == "agent":
        target = await agent_service.get_agent_by_id(db, str(target_id))
        if target is None or str(target.get("workspace_id") or "") != str(workspace_id):
            raise ScheduleValidationError("scheduled agent not found in this workspace")
        if target.get("deleted_at"):
            raise ScheduleValidationError(f"scheduled agent '{target.get('name')}' is deleted")
        return target
    if target_type == "orchestrator":
        orchestrator = await orchestrator_service.get_orchestrator_by_id(db, str(target_id))
        if orchestrator is None or str(orchestrator.get("workspace_id") or "") != str(workspace_id):
            raise ScheduleValidationError("scheduled orchestrator not found in this workspace")
        return orchestrator
    team = await agent_team_service.get_team_by_id(db, str(target_id))
    if team is None or str(team.get("workspace_id") or "") != str(workspace_id):
        raise ScheduleValidationError("scheduled team not found in this workspace")
    return team


def public_schedule(schedule: dict) -> dict:
    """The schedule shape the API returns."""
    return {
        "id": str(schedule["id"]),
        "workspace_id": str(schedule.get("workspace_id") or ""),
        "target_type": schedule.get("target_type"),
        "target_id": str(schedule.get("target_id") or ""),
        "target_name": schedule.get("target_name"),
        "input": schedule.get("input"),
        "schedule_type": schedule.get("schedule_type"),
        "run_at": schedule.get("run_at"),
        "cron": schedule.get("cron"),
        "timezone": schedule.get("timezone") or "UTC",
        "next_run_at": schedule.get("next_run_at"),
        "next_runs": next_runs(schedule) if schedule.get("enabled", True) else [],
        "overlap_policy": schedule.get("overlap_policy") or "parallel",
        "queued_overlap": bool(schedule.get("queued_overlap")),
        "enabled": bool(schedule.get("enabled", True)),
        "last_run_at": schedule.get("last_run_at"),
        "last_run_id": schedule.get("last_run_id"),
        "run_count": schedule.get("run_count") or 0,
        "last_error": schedule.get("last_error"),
        "created_by": schedule.get("created_by"),
        "created_at": schedule.get("created_at"),
        "updated_at": schedule.get("updated_at"),
    }


async def create_schedule(
    db: AnyDB,
    workspace_id: str,
    target_type: str,
    target_id: str,
    input_text: str,
    schedule_type: str,
    run_at: str | None = None,
    cron: str | None = None,
    timezone_name: str | None = None,
    created_by: str | None = None,
    overlap_policy: str | None = None,
) -> dict:
    """Create a schedule after validating the target and the timing."""
    if target_type not in TARGET_TYPES:
        raise ScheduleValidationError("target_type must be 'agent', 'team', or 'orchestrator'")
    if schedule_type not in SCHEDULE_TYPES:
        raise ScheduleValidationError("schedule_type must be 'once' or 'cron'")
    if not (input_text or "").strip():
        raise ScheduleValidationError("a schedule needs the input the run should start with")
    if len(input_text) > MAX_INPUT_CHARS:
        raise ScheduleValidationError(f"input is too long (max {MAX_INPUT_CHARS} chars)")
    enabled = [
        r for r in db.query(RUN_SCHEDULES, "workspace_id", str(workspace_id))
        if r.get("enabled") and not r.get("deleted_at")
    ]
    if len(enabled) >= MAX_ENABLED_SCHEDULES_PER_WORKSPACE:
        raise ScheduleValidationError(
            f"this workspace already has {MAX_ENABLED_SCHEDULES_PER_WORKSPACE} "
            "enabled schedules. Disable one first."
        )
    if overlap_policy is not None and overlap_policy not in OVERLAP_POLICIES:
        raise ScheduleValidationError("overlap_policy must be parallel, skip or queue")
    target = await _load_target(db, str(workspace_id), target_type, target_id)
    tz_name = _timezone_or_error(timezone_name)
    now = datetime.now(timezone.utc)
    row: dict = {
        "workspace_id": str(workspace_id),
        "target_type": target_type,
        "target_id": str(target_id),
        "target_name": target.get("name"),
        "input": input_text.strip(),
        "schedule_type": schedule_type,
        "run_at": None,
        "cron": None,
        "timezone": tz_name,
        "next_run_at": None,
        "enabled": True,
        "last_run_at": None,
        "last_run_id": None,
        "run_count": 0,
        "last_error": None,
        "created_by": str(created_by) if created_by else None,
        "overlap_policy": overlap_policy or "parallel",
        "queued_overlap": False,
    }
    if schedule_type == "once":
        if not run_at:
            raise ScheduleValidationError("a one-time schedule needs run_at")
        parsed = _parse_run_at(run_at)
        if parsed <= now:
            raise ScheduleValidationError("run_at must be in the future")
        row["run_at"] = parsed.isoformat()
        row["next_run_at"] = parsed.isoformat()
    else:
        if not cron:
            raise ScheduleValidationError("a recurring schedule needs a cron expression")
        try:
            row["cron"] = validate_cron(cron)
        except ValueError as exc:
            raise ScheduleValidationError(str(exc))
        _check_min_interval(row["cron"], tz_name)
        row["next_run_at"] = _compute_next_run(row, now)
        if row["next_run_at"] is None:
            raise ScheduleValidationError("cron expression never matches in the next year")
    schedule = stamp(row)
    db.add(RUN_SCHEDULES, schedule)
    return schedule


async def get_schedule_by_id(db: AnyDB, schedule_id: str) -> dict | None:
    schedule = db.get(RUN_SCHEDULES, str(schedule_id))
    if schedule is None or schedule.get("deleted_at"):
        return None
    return schedule


async def list_workspace_schedules(
    db: AnyDB,
    workspace_id: str,
    target_type: str | None = None,
    target_id: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[dict], int]:
    rows = [
        r for r in db.query(RUN_SCHEDULES, "workspace_id", str(workspace_id))
        if not r.get("deleted_at")
    ]
    if target_type:
        rows = [r for r in rows if r.get("target_type") == target_type]
    if target_id:
        rows = [r for r in rows if str(r.get("target_id") or "") == str(target_id)]
    rows.sort(key=lambda r: (r.get("next_run_at") or "9999", r.get("created_at") or ""))
    total = len(rows)
    start = (page - 1) * page_size
    return rows[start : start + page_size], total


async def update_schedule(db: AnyDB, schedule: dict, patch: dict) -> dict:
    """Update a schedule. Timing fields are re-validated when given."""
    now = datetime.now(timezone.utc)
    if "input" in patch:
        if not (patch.get("input") or "").strip():
            raise ScheduleValidationError("a schedule needs the input the run should start with")
        if len(patch["input"]) > MAX_INPUT_CHARS:
            raise ScheduleValidationError(f"input is too long (max {MAX_INPUT_CHARS} chars)")
        schedule["input"] = patch["input"].strip()
    if "timezone" in patch:
        schedule["timezone"] = _timezone_or_error(patch.get("timezone"))
    if "schedule_type" in patch:
        if patch["schedule_type"] not in SCHEDULE_TYPES:
            raise ScheduleValidationError("schedule_type must be 'once' or 'cron'")
        schedule["schedule_type"] = patch["schedule_type"]
    if schedule.get("schedule_type") == "once":
        if "run_at" in patch:
            parsed = _parse_run_at(patch["run_at"])
            if parsed <= now:
                raise ScheduleValidationError("run_at must be in the future")
            schedule["run_at"] = parsed.isoformat()
        schedule["cron"] = None
    else:
        if "cron" in patch:
            try:
                schedule["cron"] = validate_cron(patch["cron"])
            except ValueError as exc:
                raise ScheduleValidationError(str(exc))
        schedule["run_at"] = None
    if schedule.get("schedule_type") == "cron" and schedule.get("cron"):
        _check_min_interval(schedule["cron"], schedule.get("timezone") or "UTC")
    if "overlap_policy" in patch:
        if patch["overlap_policy"] not in OVERLAP_POLICIES:
            raise ScheduleValidationError("overlap_policy must be parallel, skip or queue")
        schedule["overlap_policy"] = patch["overlap_policy"]
    if "enabled" in patch:
        schedule["enabled"] = bool(patch["enabled"])
    schedule["next_run_at"] = _compute_next_run(schedule, now)
    schedule["last_error"] = None
    schedule["updated_at"] = now_iso()
    db.set(RUN_SCHEDULES, schedule["id"], schedule)
    return schedule


async def delete_schedule(db: AnyDB, schedule: dict) -> None:
    schedule["deleted_at"] = now_iso()
    # Disabled too, so the per-minute due-list query (enabled only)
    # stops reading this row at all.
    schedule["enabled"] = False
    db.set(RUN_SCHEDULES, schedule["id"], schedule)


async def _get_orchestrator_run_agent(db: AnyDB, orchestrator: dict) -> dict:
    """Agent the parent run row belongs to: supervisor, else first member.

    Same pick as the runs endpoint; a missing one means the
    orchestrator is broken, so it is a validation error (the schedule
    disables with the reason) rather than an HTTP error.
    """
    supervisor_id = orchestrator.get("supervisor_agent_id")
    if supervisor_id:
        agent = await agent_service.get_agent_by_id(db, str(supervisor_id))
        if agent is not None and not agent.get("deleted_at"):
            return agent
    for member in orchestrator.get("members") or []:
        agent = await agent_service.get_agent_by_id(db, str(member.get("agent_id")))
        if agent is not None and not agent.get("deleted_at"):
            return agent
    raise ScheduleValidationError("orchestrator has no usable agent for the run")


async def _start_run(db: AnyDB, schedule: dict, trigger_source: str) -> dict:
    """Create the run row for a firing schedule and start it in the background.

    The run row is created first so the schedule can record last_run_id
    before the loop starts, and so a run that fails fast still leaves a
    trace. Returns the run row.
    """
    from app.services.execution_engine import schedule as _schedule

    workspace_id = str(schedule["workspace_id"])
    target_type = schedule.get("target_type")
    user_id = schedule.get("created_by")
    input_text = schedule.get("input") or ""
    if target_type == "agent":
        agent = await _load_target(db, workspace_id, target_type, str(schedule["target_id"]))
        run = await run_store.create_run(
            db, agent, input_text, user_id=user_id, trigger_source=trigger_source,
        )
        _schedule(
            db,
            lambda: agent_runtime.run_agent(
                db, agent, input_text,
                user_id=user_id, existing_run=run, trigger_source=trigger_source,
            ),
            job=run_queue.descriptor(
                "agent_run", run["id"], workspace_id,
                {"input": input_text, "user_id": user_id, "trigger_source": trigger_source},
            ),
        )
        return run
    if target_type == "orchestrator":
        # Same start as the orchestrator runs endpoint in background
        # mode: the parent run row first, then the endpoint's own
        # background worker, with trigger_source carried through.
        from app.api.orchestrators import (
            OrchestratorRunCreate,
            _run_orchestrator_background,
        )

        orchestrator = await _load_target(db, workspace_id, target_type, str(schedule["target_id"]))
        run_agent = await _get_orchestrator_run_agent(db, orchestrator)
        run = await run_store.create_run(
            db, run_agent, input_text,
            user_id=user_id, orchestrator_id=str(orchestrator["id"]), trigger_source=trigger_source,
        )
        body = OrchestratorRunCreate(
            input=input_text, mode="background", trigger_source=trigger_source,
        )
        _schedule(db, lambda: _run_orchestrator_background(db, orchestrator, run, body, user_id), job=run_queue.descriptor("orchestrator_run", run["id"], workspace_id, run_queue.run_payload(body, user_id)))
        return run
    team = await _load_target(db, workspace_id, target_type, str(schedule["target_id"]))
    supervisor = await agent_service.get_agent_by_id(db, str(team["supervisor_agent_id"]))
    if supervisor is None or supervisor.get("deleted_at"):
        raise ScheduleValidationError("supervisor agent not found or deleted")
    run = await run_store.create_run(
        db, supervisor, input_text,
        user_id=user_id, team_id=str(team["id"]), trigger_source=trigger_source,
    )
    _schedule(
        db,
        lambda: supervisor_service.run_team(
            db, team, input_text,
            user_id=user_id, existing_run=run, trigger_source=trigger_source,
        ),
        job=run_queue.descriptor(
            "team_run", run["id"], workspace_id,
            {"input": input_text, "user_id": user_id, "trigger_source": trigger_source},
        ),
    )
    return run


async def fire_schedule_now(db: AnyDB, schedule: dict, user_id: str | None) -> dict:
    """Run a schedule once right now, from the Run now button.

    The schedule's timing is untouched; only the last-run bookkeeping
    moves. The run is a manual one: the user asked for it, the clock
    did not.
    """
    run = await _start_run(db, schedule, "manual")
    schedule["last_run_at"] = now_iso()
    schedule["last_run_id"] = str(run["id"])
    schedule["run_count"] = (schedule.get("run_count") or 0) + 1
    schedule["updated_at"] = now_iso()
    db.set(RUN_SCHEDULES, schedule["id"], schedule)
    return run


async def fire_due_schedules(db: AnyDB, now: datetime | None = None) -> int:
    """Fire every due run schedule. Returns how many runs started.

    Due means: enabled, and (once and run_at reached and not fired yet)
    or (cron and this minute matches in the schedule's timezone and it
    has not fired in this minute yet). Each schedule is marked fired
    BEFORE its run starts, so a failure cannot double-fire it on the
    next tick. A missing target disables the schedule with last_error
    recorded; anything else is skipped and retried next tick.
    """
    now = now or datetime.now(timezone.utc)
    fired = 0
    # Targeted due-list: only enabled schedules are read each minute,
    # never every schedule ever created (disabled, fired one-timers,
    # deleted). Due-ness itself is still checked per row below,
    # because next_run_at alone cannot express the missed-fire and
    # once-schedule rules. Workspace checks are cached per tick.
    workspace_deleted_cache: dict[str, bool] = {}
    for schedule in db.query(RUN_SCHEDULES, "enabled", True):
        if schedule.get("deleted_at"):
            continue
        # A deleted workspace must never fire again: the user cannot see
        # or disable the schedule afterwards (workspace access 404s),
        # so the tick retires it here instead of letting it spend.
        ws_key = str(schedule.get("workspace_id") or "")
        if ws_key not in workspace_deleted_cache:
            workspace_deleted_cache[ws_key] = _workspace_is_deleted(db, ws_key)
        if workspace_deleted_cache[ws_key]:
            schedule["enabled"] = False
            schedule["deleted_at"] = now_iso()
            schedule["last_error"] = "workspace is deleted"
            schedule["updated_at"] = now_iso()
            db.set(RUN_SCHEDULES, schedule["id"], schedule)
            logger.warning(
                "schedule %s retired: workspace %s is deleted",
                schedule.get("id"), schedule.get("workspace_id"),
            )
            continue
        # A queued overlap fire starts as soon as the active run is
        # done, even between cron minutes.
        if schedule.get("queued_overlap") and _active_run(db, schedule) is None:
            schedule["queued_overlap"] = False
            schedule["last_run_at"] = now.isoformat()
            schedule["run_count"] = (schedule.get("run_count") or 0) + 1
            schedule["last_error"] = None
            db.set(RUN_SCHEDULES, schedule["id"], schedule)
            try:
                run = await _start_run(db, schedule, "schedule")
                schedule["last_run_id"] = str(run["id"])
                schedule["updated_at"] = now_iso()
                db.set(RUN_SCHEDULES, schedule["id"], schedule)
                fired += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning("queued schedule %s failed: %s", schedule.get("id"), exc)
            continue
        # Missed-fire dead-man: next_run_at long past and no run since
        # means a tick was skipped. Alert once, do not catch-up spend.
        try:
            nxt = schedule.get("next_run_at")
            if nxt and schedule.get("schedule_type") == "cron":
                nxt_dt = datetime.fromisoformat(str(nxt).replace("Z", "+00:00"))
                if nxt_dt.tzinfo is None:
                    nxt_dt = nxt_dt.replace(tzinfo=timezone.utc)
                last = schedule.get("last_run_at") or ""
                if nxt_dt < now - timedelta(minutes=2) and str(last) < str(nxt):
                    alert_id = f"schedule-missed:{schedule['id']}:{nxt}"
                    if db.set_if_absent(SCHEDULER_CLAIMS, alert_id, {"id": alert_id}):
                        schedule["last_error"] = f"missed scheduled run at {nxt}"
                        schedule["next_run_at"] = _compute_next_run(schedule, now)
                        schedule["updated_at"] = now_iso()
                        db.set(RUN_SCHEDULES, schedule["id"], schedule)
                        try:
                            from app.services import outbound_webhooks
                            await outbound_webhooks.dispatch_event(
                                db, str(schedule.get("workspace_id") or ""),
                                "schedule.missed",
                                {"schedule_id": str(schedule["id"]), "missed_at": str(nxt)},
                            )
                        except Exception:
                            pass
                        continue
        except Exception:
            pass
        try:
            due = False
            if schedule.get("schedule_type") == "once":
                if schedule.get("fired_at"):
                    continue
                run_at = schedule.get("run_at")
                if not run_at:
                    continue
                due = _parse_run_at(run_at) <= now
            else:
                cron = schedule.get("cron") or ""
                if not cron:
                    continue
                tz = ZoneInfo(schedule.get("timezone") or "UTC")
                local_now = now.astimezone(tz)
                if not cron_matches(cron, local_now):
                    continue
                stamp_minute = local_now.strftime("%Y-%m-%dT%H:%M")
                if (schedule.get("last_run_minute") or "") == stamp_minute:
                    continue
                schedule["last_run_minute"] = stamp_minute
                due = True
            if not due:
                continue
        except Exception as exc:  # noqa: BLE001 - a bad row never breaks the tick
            logger.warning("schedule %s skipped: %s", schedule.get("id"), exc)
            continue

        # Overlap policy: a 10 minute schedule whose run takes 15
        # minutes must not pile up silently. skip drops this fire,
        # queue remembers one pending fire and starts it on a later
        # tick once the active run finishes. parallel is the old
        # behaviour and stays the default.
        policy = schedule.get("overlap_policy") or "parallel"
        if policy in ("skip", "queue") and _active_run(db, schedule) is not None:
            schedule["last_error"] = (
                "skipped: previous run still active (overlap policy skip)"
                if policy == "skip"
                else "queued: previous run still active (overlap policy queue)"
            )
            if policy == "queue":
                schedule["queued_overlap"] = True
            if schedule.get("schedule_type") == "cron":
                schedule["next_run_at"] = _compute_next_run(schedule, now)
            schedule["updated_at"] = now_iso()
            db.set(RUN_SCHEDULES, schedule["id"], schedule)
            continue
        if not _creator_still_authorized(db, schedule):
            schedule["enabled"] = False
            schedule["last_error"] = "schedule creator is no longer a workspace member"
            schedule["updated_at"] = now_iso()
            db.set(RUN_SCHEDULES, schedule["id"], schedule)
            logger.warning(
                "schedule %s disabled: creator no longer authorized",
                schedule.get("id"),
            )
            continue
        claim_id = f"schedule:{schedule['id']}:{now.strftime('%Y-%m-%dT%H:%M')}"
        try:
            claimed = db.set_if_absent(SCHEDULER_CLAIMS, claim_id, {"id": claim_id})
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.warning("schedule claim for %s failed: %s", schedule.get("id"), exc)
            continue
        if not claimed:
            continue
        # Mark fired first: one-time schedules disable themselves, cron
        # schedules get their next run recomputed from now.
        schedule["last_run_at"] = now.isoformat()
        schedule["run_count"] = (schedule.get("run_count") or 0) + 1
        if schedule.get("schedule_type") == "once":
            schedule["fired_at"] = now.isoformat()
            schedule["enabled"] = False
            schedule["next_run_at"] = None
        else:
            schedule["next_run_at"] = _compute_next_run(schedule, now)
        schedule["last_error"] = None
        db.set(RUN_SCHEDULES, schedule["id"], schedule)
        try:
            run = await _start_run(db, schedule, "schedule")
            schedule["last_run_id"] = str(run["id"])
            schedule["updated_at"] = now_iso()
            db.set(RUN_SCHEDULES, schedule["id"], schedule)
            fired += 1
        except ScheduleValidationError as exc:
            # Target is gone: disable with the reason on the row so the
            # user sees why it stopped, instead of failing every minute.
            schedule["enabled"] = False
            schedule["last_error"] = str(exc)
            schedule["updated_at"] = now_iso()
            db.set(RUN_SCHEDULES, schedule["id"], schedule)
            logger.warning("schedule %s disabled: %s", schedule.get("id"), exc)
        except Exception as exc:  # noqa: BLE001 - a failed start never breaks the tick
            logger.warning("schedule %s failed to start: %s", schedule.get("id"), exc)
    return fired
