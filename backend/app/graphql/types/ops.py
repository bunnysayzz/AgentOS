"""Budgets, evaluations, A/B tests, secrets, API keys, invites,
schedules and webhooks GraphQL types (PR 6).

Each mirrors its REST response shape: budgets mirror
``budget_service.check_budget`` / ``get_period_costs`` /
``get_cost_breakdown``; evaluations mirror the eval service rows;
A/B tests mirror the ab_testing service rows and its aggregated
results; secrets mirror ``SecretResponse`` (metadata only, never
values); API keys mirror ``ApiKeyResponse`` (metadata only, never
the secret); invites mirror ``team_service`` public invite rows;
schedules mirror ``run_schedule_service.public_schedule``; webhook
subscriptions and deliveries mirror
``outbound_webhooks._public_subscription`` and its delivery log,
and webhook logs mirror the debugger service rows. Webhook
subscription secrets are never returned, only the last-four hint.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON

from app.graphql.pagination import CountedConnection
from app.graphql.types.common import parse_datetime


# ─── Budgets ──────────────────────────────────────────


@strawberry.type
class BudgetSettings:
    """Stored budget settings for a workspace."""

    monthly_limit_usd: float | None
    daily_limit_usd: float | None
    alert_threshold_pct: int
    hard_limit: bool
    alert_webhook: str | None
    per_agent_limits: JSON | None
    per_user_limits: JSON | None

    @staticmethod
    def from_row(row: dict) -> "BudgetSettings":
        return BudgetSettings(
            monthly_limit_usd=row.get("monthly_limit_usd"),
            daily_limit_usd=row.get("daily_limit_usd"),
            alert_threshold_pct=int(row.get("alert_threshold_pct") or 80),
            hard_limit=bool(row.get("hard_limit", False)),
            alert_webhook=row.get("alert_webhook"),
            per_agent_limits=row.get("per_agent_limits"),
            per_user_limits=row.get("per_user_limits"),
        )


@strawberry.type
class BudgetAlert:
    """One budget alert from a check."""

    type: str
    limit: float | None
    current: float | None
    pct: float | None
    agent_id: str | None
    user_id: str | None

    @staticmethod
    def from_row(row: dict) -> "BudgetAlert":
        return BudgetAlert(
            type=str(row.get("type") or ""),
            limit=row.get("limit"),
            current=row.get("current"),
            pct=row.get("pct"),
            agent_id=row.get("agent_id"),
            user_id=row.get("user_id"),
        )


@strawberry.type
class PerAgentLimit:
    """One agent's monthly cap and spend."""

    agent_id: str
    name: str
    limit: float
    spent: float
    blocked: bool

    @staticmethod
    def from_row(row: dict) -> "PerAgentLimit":
        return PerAgentLimit(
            agent_id=str(row.get("agent_id") or ""),
            name=str(row.get("name") or ""),
            limit=float(row.get("limit") or 0.0),
            spent=float(row.get("spent") or 0.0),
            blocked=bool(row.get("blocked", False)),
        )


@strawberry.type
class PerUserLimit:
    """One user's monthly cap and spend."""

    user_id: str
    name: str
    limit: float
    spent: float
    blocked: bool

    @staticmethod
    def from_row(row: dict) -> "PerUserLimit":
        return PerUserLimit(
            user_id=str(row.get("user_id") or ""),
            name=str(row.get("name") or ""),
            limit=float(row.get("limit") or 0.0),
            spent=float(row.get("spent") or 0.0),
            blocked=bool(row.get("blocked", False)),
        )


@strawberry.type
class PeriodCosts:
    """Cost totals for one period, with the per-model split."""

    period: str
    period_label: str
    start_date: str
    total_cost_usd: float
    total_calls: int
    total_tokens: int
    by_model: JSON | None

    @staticmethod
    def from_row(row: dict) -> "PeriodCosts":
        return PeriodCosts(
            period=str(row.get("period") or ""),
            period_label=str(row.get("period_label") or ""),
            start_date=str(row.get("start_date") or ""),
            total_cost_usd=float(row.get("total_cost_usd") or 0.0),
            total_calls=int(row.get("total_calls") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            by_model=row.get("by_model"),
        )


@strawberry.type
class ActiveReservations:
    """Money held by running calls, reserved but not spent yet."""

    count: int
    amount_usd: float

    @staticmethod
    def from_row(row: dict) -> "ActiveReservations":
        return ActiveReservations(
            count=int(row.get("count") or 0),
            amount_usd=float(row.get("amount_usd") or 0.0),
        )


@strawberry.type
class Budget:
    """Budget settings plus current usage, alerts and blocks."""

    budget: BudgetSettings
    monthly: PeriodCosts
    daily: PeriodCosts
    alerts: list[BudgetAlert]
    blocked: bool
    per_agent: list[PerAgentLimit]
    per_user: list[PerUserLimit]
    active_reservations: ActiveReservations

    @staticmethod
    def from_row(row: dict) -> "Budget":
        return Budget(
            budget=BudgetSettings.from_row(row.get("budget") or {}),
            monthly=PeriodCosts.from_row(row.get("monthly") or {}),
            daily=PeriodCosts.from_row(row.get("daily") or {}),
            alerts=[BudgetAlert.from_row(a) for a in (row.get("alerts") or [])],
            blocked=bool(row.get("blocked", False)),
            per_agent=[
                PerAgentLimit.from_row(a) for a in (row.get("per_agent") or [])
            ],
            per_user=[
                PerUserLimit.from_row(u) for u in (row.get("per_user") or [])
            ],
            active_reservations=ActiveReservations.from_row(
                row.get("active_reservations") or {}
            ),
        )


@strawberry.type
class AgentCostEntry:
    """Cost for one agent in a breakdown."""

    agent_id: str
    name: str
    calls: int
    tokens: int
    cost_usd: float
    accepted_runs: int
    cost_per_accepted_outcome_usd: float | None

    @staticmethod
    def from_row(row: dict) -> "AgentCostEntry":
        return AgentCostEntry(
            agent_id=str(row.get("agent_id") or ""),
            name=str(row.get("name") or ""),
            calls=int(row.get("calls") or 0),
            tokens=int(row.get("tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
            accepted_runs=int(row.get("accepted_runs") or 0),
            cost_per_accepted_outcome_usd=row.get("cost_per_accepted_outcome_usd"),
        )


@strawberry.type
class UserCostEntry:
    """Cost for one user in a breakdown."""

    user_id: str
    name: str
    calls: int
    tokens: int
    cost_usd: float

    @staticmethod
    def from_row(row: dict) -> "UserCostEntry":
        return UserCostEntry(
            user_id=str(row.get("user_id") or ""),
            name=str(row.get("name") or ""),
            calls=int(row.get("calls") or 0),
            tokens=int(row.get("tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
        )


@strawberry.type
class LabelledCostEntry:
    """Cost for one label: a tool, an outcome, or a trigger source.

    Calls is a float because a model call that invoked two tools
    splits its cost, and its call count, evenly across both.
    """

    label: str
    name: str
    calls: float
    tokens: int
    cost_usd: float

    @staticmethod
    def from_row(row: dict, label_key: str) -> "LabelledCostEntry":
        return LabelledCostEntry(
            label=str(row.get(label_key) or row.get("name") or ""),
            name=str(row.get("name") or ""),
            calls=float(row.get("calls") or 0.0),
            tokens=int(row.get("tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
        )


@strawberry.type
class CostBreakdown:
    """Cost split by agent, user, tool, outcome and trigger."""

    period: str
    period_label: str
    start_date: str
    total_cost_usd: float
    total_calls: int
    completed_runs: int
    cost_per_completed_run_usd: float | None
    accepted_runs: int
    rejected_runs: int
    unmarked_completed_runs: int
    cost_per_accepted_outcome_usd: float | None
    by_agent: list[AgentCostEntry]
    by_user: list[UserCostEntry]
    by_tool: list[LabelledCostEntry]
    by_outcome: list[LabelledCostEntry]
    by_trigger: list[LabelledCostEntry]

    @staticmethod
    def from_row(row: dict) -> "CostBreakdown":
        return CostBreakdown(
            period=str(row.get("period") or ""),
            period_label=str(row.get("period_label") or ""),
            start_date=str(row.get("start_date") or ""),
            total_cost_usd=float(row.get("total_cost_usd") or 0.0),
            total_calls=int(row.get("total_calls") or 0),
            by_agent=[
                AgentCostEntry.from_row(a) for a in (row.get("by_agent") or [])
            ],
            by_user=[
                UserCostEntry.from_row(u) for u in (row.get("by_user") or [])
            ],
            completed_runs=int(row.get("completed_runs") or 0),
            cost_per_completed_run_usd=row.get("cost_per_completed_run_usd"),
            accepted_runs=int(row.get("accepted_runs") or 0),
            rejected_runs=int(row.get("rejected_runs") or 0),
            unmarked_completed_runs=int(row.get("unmarked_completed_runs") or 0),
            cost_per_accepted_outcome_usd=row.get("cost_per_accepted_outcome_usd"),
            by_tool=[
                LabelledCostEntry.from_row(t, "tool")
                for t in (row.get("by_tool") or [])
            ],
            by_outcome=[
                LabelledCostEntry.from_row(o, "outcome")
                for o in (row.get("by_outcome") or [])
            ],
            by_trigger=[
                LabelledCostEntry.from_row(t, "trigger")
                for t in (row.get("by_trigger") or [])
            ],
        )


# ─── Evaluations ──────────────────────────────────────


@strawberry.type
class EvaluationSuite:
    """One evaluation suite with its test cases."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    name: str
    description: str | None
    agent_id: strawberry.ID | None
    test_cases: JSON | None
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "EvaluationSuite":
        return EvaluationSuite(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            name=str(row.get("name") or ""),
            agent_id=(
                strawberry.ID(str(row["agent_id"])) if row.get("agent_id") else None
            ),
            description=row.get("description"),
            test_cases=row.get("test_cases"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )


EvaluationSuiteConnection = CountedConnection[EvaluationSuite]


@strawberry.type
class EvaluationRun:
    """One evaluation run over a suite."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    suite_id: strawberry.ID
    agent_id: str | None
    model_name: str | None
    repeat_k: int
    status: str
    results: JSON | None
    summary: JSON | None
    created_at: datetime
    completed_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "EvaluationRun":
        return EvaluationRun(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            suite_id=strawberry.ID(str(row.get("suite_id") or "")),
            agent_id=row.get("agent_id"),
            model_name=row.get("model_name"),
            repeat_k=int(row.get("repeat_k") or 1),
            status=str(row.get("status") or "pending"),
            results=row.get("results"),
            summary=row.get("summary"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            completed_at=parse_datetime(row.get("completed_at")),
        )


EvaluationRunConnection = CountedConnection[EvaluationRun]


@strawberry.type
class EvaluationTestCase:
    """One test case inside an evaluation suite (PR 8)."""

    id: strawberry.ID
    input: str
    expected_output: str | None
    criteria: str | None
    tags: list[str]
    created_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "EvaluationTestCase":
        return EvaluationTestCase(
            id=strawberry.ID(str(row.get("id") or "")),
            input=str(row.get("input") or ""),
            expected_output=row.get("expected_output"),
            criteria=row.get("criteria"),
            tags=list(row.get("tags") or []),
            created_at=parse_datetime(row.get("created_at")),
        )


@strawberry.type
class EvaluationResult:
    """One recorded result for an evaluation run (PR 8)."""

    id: strawberry.ID
    run_id: strawberry.ID
    test_case_id: str | None
    input: str
    actual_output: str
    score: float
    judge_reasoning: str | None
    passed: bool
    created_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "EvaluationResult":
        return EvaluationResult(
            id=strawberry.ID(str(row.get("id") or "")),
            run_id=strawberry.ID(str(row.get("run_id") or "")),
            test_case_id=row.get("test_case_id"),
            input=str(row.get("input") or ""),
            actual_output=str(row.get("actual_output") or ""),
            score=float(row.get("score") or 0.0),
            judge_reasoning=row.get("judge_reasoning"),
            passed=bool(row.get("passed", False)),
            created_at=parse_datetime(row.get("created_at")),
        )


@strawberry.type
class EvaluationRegression:
    """Regression check for one eval run against its predecessors."""

    regression_detected: bool
    current_pass_rate: float | None
    previous_pass_rate: float | None
    threshold: float | None
    message: str

    @staticmethod
    def from_row(row: dict) -> "EvaluationRegression":
        return EvaluationRegression(
            regression_detected=bool(row.get("regression_detected", False)),
            current_pass_rate=row.get("current_pass_rate"),
            previous_pass_rate=row.get("previous_pass_rate"),
            threshold=row.get("threshold"),
            message=str(row.get("message") or ""),
        )


# ─── A/B tests ────────────────────────────────────────


@strawberry.type
class AbTest:
    """One A/B test over prompt variants."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    name: str
    description: str | None
    prompt_id: str | None
    status: str
    traffic_split: int
    created_at: datetime
    updated_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "AbTest":
        return AbTest(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            name=str(row.get("name") or ""),
            description=row.get("description"),
            prompt_id=row.get("prompt_id"),
            status=str(row.get("status") or "draft"),
            traffic_split=int(row.get("traffic_split") or 50),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
            started_at=parse_datetime(row.get("started_at")),
            completed_at=parse_datetime(row.get("completed_at")),
        )


AbTestConnection = CountedConnection[AbTest]


@strawberry.type
class AbTestVariant:
    """One variant of an A/B test."""

    id: strawberry.ID
    test_id: strawberry.ID
    name: str
    content: str | None
    is_control: bool
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "AbTestVariant":
        return AbTestVariant(
            id=strawberry.ID(str(row.get("id") or "")),
            test_id=strawberry.ID(str(row.get("test_id") or "")),
            name=str(row.get("name") or ""),
            content=row.get("content"),
            is_control=bool(row.get("is_control", False)),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


AbTestVariantConnection = CountedConnection[AbTestVariant]


@strawberry.type
class AbTestVariantResult:
    """Aggregated results for one variant."""

    variant: AbTestVariant
    total_runs: int
    avg_score: float | None
    min_score: float | None
    max_score: float | None
    avg_latency_ms: int | None
    avg_tokens: int | None
    positive_feedback: int
    negative_feedback: int

    @staticmethod
    def from_row(row: dict) -> "AbTestVariantResult":
        return AbTestVariantResult(
            variant=AbTestVariant.from_row(row.get("variant") or {}),
            total_runs=int(row.get("total_runs") or 0),
            avg_score=row.get("avg_score"),
            min_score=row.get("min_score"),
            max_score=row.get("max_score"),
            avg_latency_ms=row.get("avg_latency_ms"),
            avg_tokens=row.get("avg_tokens"),
            positive_feedback=int(row.get("positive_feedback") or 0),
            negative_feedback=int(row.get("negative_feedback") or 0),
        )


@strawberry.type
class AbTestResults:
    """Aggregated results for a test, plus the winner if there is one."""

    test_id: strawberry.ID
    variants: list[AbTestVariantResult]
    winner: strawberry.ID | None

    @staticmethod
    def from_row(row: dict) -> "AbTestResults":
        variants = row.get("variants") or {}
        results = [
            AbTestVariantResult.from_row(value)
            for key, value in variants.items()
            if key != "winner" and isinstance(value, dict)
        ]
        winner = row.get("winner")
        return AbTestResults(
            test_id=strawberry.ID(str(row.get("test_id") or "")),
            variants=results,
            winner=strawberry.ID(str(winner)) if winner else None,
        )


@strawberry.type
class AbTestResult:
    """One recorded result for an A/B test variant (PR 8)."""

    id: strawberry.ID
    test_id: strawberry.ID
    variant_id: str
    input: str
    output: str
    score: float | None
    latency_ms: int | None
    tokens_used: int | None
    user_feedback: str | None
    created_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "AbTestResult":
        return AbTestResult(
            id=strawberry.ID(str(row.get("id") or "")),
            test_id=strawberry.ID(str(row.get("test_id") or "")),
            variant_id=str(row.get("variant_id") or ""),
            input=str(row.get("input") or ""),
            output=str(row.get("output") or ""),
            score=row.get("score"),
            latency_ms=row.get("latency_ms"),
            tokens_used=row.get("tokens_used"),
            user_feedback=row.get("user_feedback"),
            created_at=parse_datetime(row.get("created_at")),
        )


# ─── Secrets and API keys (metadata only) ─────────────


@strawberry.type
class Secret:
    """One secret, metadata only. The value never enters the schema."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    name: str
    slug: str
    description: str | None
    provider: str
    environment: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "Secret":
        provider = row.get("provider")
        provider = getattr(provider, "value", provider)
        return Secret(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            name=str(row.get("name") or ""),
            slug=str(row.get("slug") or ""),
            description=row.get("description"),
            provider=str(provider or "builtin"),
            environment=row.get("environment"),
            is_active=bool(row.get("is_active", True)),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )


SecretConnection = CountedConnection[Secret]


@strawberry.type
class ApiKey:
    """One API key, metadata only. The secret never enters the schema."""

    id: strawberry.ID
    name: str
    key_prefix: str
    is_active: bool
    scopes: list[str]
    last_used_at: datetime | None
    expires_at: datetime | None
    created_at: datetime
    # Rotation state (#457): a rotated-away key carries its grace
    # expiry and the replacement id; the replacement names its source.
    grace_expires_at: datetime | None = None
    rotated_from: str | None = None
    rotated_to: str | None = None

    @staticmethod
    def from_row(row: dict) -> "ApiKey":
        scopes = row.get("scopes")
        if isinstance(scopes, str):
            # Stored as one comma-joined string, not a list.
            scopes = [s for s in scopes.split(",") if s]
        elif scopes is None:
            scopes = []
        else:
            scopes = list(scopes)
        return ApiKey(
            id=strawberry.ID(str(row.get("id") or "")),
            name=str(row.get("name") or ""),
            key_prefix=str(row.get("key_prefix") or ""),
            is_active=bool(row.get("is_active", True)),
            scopes=scopes,
            last_used_at=parse_datetime(row.get("last_used_at")),
            expires_at=parse_datetime(row.get("expires_at")),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            grace_expires_at=parse_datetime(row.get("grace_expires_at")),
            rotated_from=(
                str(row["rotated_from"]) if row.get("rotated_from") else None
            ),
            rotated_to=(
                str(row["rotated_to"]) if row.get("rotated_to") else None
            ),
        )


ApiKeyConnection = CountedConnection[ApiKey]


# ─── Invites and members ──────────────────────────────


@strawberry.type
class Invite:
    """One pending workspace invitation. No token hash leaves the server."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    email: str
    role: str
    status: str
    invited_by: str | None
    invited_by_email: str | None
    workspace_name: str | None
    inviter_name: str | None
    expires_at: datetime | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "Invite":
        return Invite(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            email=str(row.get("email") or ""),
            role=str(row.get("role") or "member"),
            status=str(row.get("status") or "pending"),
            invited_by=row.get("invited_by"),
            invited_by_email=row.get("invited_by_email"),
            workspace_name=row.get("workspace_name"),
            inviter_name=row.get("inviter_name"),
            expires_at=parse_datetime(row.get("expires_at")),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


InviteConnection = CountedConnection[Invite]


@strawberry.type
class MemberPermissions:
    """What one membership role may do, as REST reports it."""

    manage_workspace: bool
    manage_members: bool
    manage_billing: bool
    create_agents: bool
    delete_agents: bool
    run_workflows: bool
    manage_providers: bool
    view_telemetry: bool
    manage_api_keys: bool

    @staticmethod
    def from_row(row: dict) -> "MemberPermissions":
        return MemberPermissions(
            manage_workspace=bool(row.get("manage_workspace", False)),
            manage_members=bool(row.get("manage_members", False)),
            manage_billing=bool(row.get("manage_billing", False)),
            create_agents=bool(row.get("create_agents", False)),
            delete_agents=bool(row.get("delete_agents", False)),
            run_workflows=bool(row.get("run_workflows", False)),
            manage_providers=bool(row.get("manage_providers", False)),
            view_telemetry=bool(row.get("view_telemetry", False)),
            manage_api_keys=bool(row.get("manage_api_keys", False)),
        )


@strawberry.type
class MemberRole:
    """One member's role plus the permissions that role carries."""

    user_id: str
    role: str
    permissions: MemberPermissions


@strawberry.type
class TeamActivityEntry:
    """One activity feed entry for a workspace."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    action: str
    user_id: str | None
    details: str | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "TeamActivityEntry":
        return TeamActivityEntry(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            action=str(row.get("action") or ""),
            user_id=row.get("user_id"),
            details=row.get("details"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


TeamActivityEntryConnection = CountedConnection[TeamActivityEntry]


@strawberry.type
class TeamActivityStats:
    """Activity counts for a workspace."""

    total_events: int
    by_action: JSON | None

    @staticmethod
    def from_row(row: dict) -> "TeamActivityStats":
        return TeamActivityStats(
            total_events=int(row.get("total_events") or 0),
            by_action=row.get("by_action"),
        )


# ─── Run schedules ────────────────────────────────────


@strawberry.type
class RunSchedule:
    """One scheduled agent or team run."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    target_type: str
    target_id: str
    target_name: str | None
    input: str
    schedule_type: str
    run_at: str | None
    cron: str | None
    timezone: str
    next_run_at: str | None
    enabled: bool
    last_run_at: str | None
    last_run_id: str | None
    run_count: int
    last_error: str | None
    created_by: str | None
    created_at: datetime | None
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "RunSchedule":
        return RunSchedule(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            target_type=str(row.get("target_type") or ""),
            target_id=str(row.get("target_id") or ""),
            target_name=row.get("target_name"),
            input=str(row.get("input") or ""),
            schedule_type=str(row.get("schedule_type") or ""),
            run_at=row.get("run_at"),
            cron=row.get("cron"),
            timezone=str(row.get("timezone") or "UTC"),
            next_run_at=row.get("next_run_at"),
            enabled=bool(row.get("enabled", True)),
            last_run_at=row.get("last_run_at"),
            last_run_id=row.get("last_run_id"),
            run_count=int(row.get("run_count") or 0),
            last_error=row.get("last_error"),
            created_by=row.get("created_by"),
            created_at=parse_datetime(row.get("created_at")),
            updated_at=parse_datetime(row.get("updated_at")),
        )


RunScheduleConnection = CountedConnection[RunSchedule]


# ─── Webhooks ─────────────────────────────────────────


@strawberry.type
class WebhookSubscription:
    """One outbound webhook subscription. The secret never comes back."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    url: str
    events: list[str]
    active: bool
    secret_hint: str | None
    created_by: str | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "WebhookSubscription":
        return WebhookSubscription(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            url=str(row.get("url") or ""),
            events=list(row.get("events") or []),
            active=bool(row.get("active", True)),
            secret_hint=row.get("secret_hint"),
            created_by=row.get("created_by"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


WebhookSubscriptionConnection = CountedConnection[WebhookSubscription]


@strawberry.type
class WebhookDelivery:
    """One delivery attempt for a webhook subscription."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    subscription_id: str | None
    event: str
    url: str
    status: str
    status_code: int | None
    attempts: int
    next_retry_at: datetime | None
    response_body: str | None
    error: str | None
    created_at: datetime
    delivered_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "WebhookDelivery":
        return WebhookDelivery(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            subscription_id=row.get("subscription_id"),
            event=str(row.get("event") or ""),
            url=str(row.get("url") or ""),
            status=str(row.get("status") or ""),
            status_code=row.get("status_code"),
            attempts=int(row.get("attempts") or 0),
            next_retry_at=parse_datetime(row.get("next_retry_at")),
            response_body=row.get("response_body"),
            error=row.get("error"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            delivered_at=parse_datetime(row.get("delivered_at")),
        )


WebhookDeliveryConnection = CountedConnection[WebhookDelivery]


@strawberry.type
class WebhookLog:
    """One webhook debugger log entry."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    webhook_id: str
    direction: str
    method: str
    url: str
    headers: JSON | None
    body: str | None
    status_code: int | None
    response_body: str | None
    duration_ms: int | None
    error: str | None
    created_at: datetime

    @staticmethod
    def from_row(row: dict) -> "WebhookLog":
        return WebhookLog(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            webhook_id=str(row.get("webhook_id") or ""),
            direction=str(row.get("direction") or ""),
            method=str(row.get("method") or ""),
            url=str(row.get("url") or ""),
            headers=row.get("headers"),
            body=row.get("body"),
            status_code=row.get("status_code"),
            response_body=row.get("response_body"),
            duration_ms=row.get("duration_ms"),
            error=row.get("error"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
        )


WebhookLogConnection = CountedConnection[WebhookLog]
