"""Dashboard stats GraphQL types (PR 4).

Mirrors ``services/dashboard_service.py`` ``get_dashboard_stats`` and
``get_workspace_resource_counts`` field for field, so a REST response
and a GraphQL response for the same workspace agree. No business
logic lives here: the types only reshape the service dicts.
"""

from datetime import datetime

import strawberry

from app.graphql.types.common import parse_datetime


@strawberry.type
class DashboardWorkspaceSummary:
    """One row of the ``workspaces`` list in the dashboard payload."""

    id: strawberry.ID
    name: str
    role: str | None
    created_at: datetime | None

    @staticmethod
    def from_dict(row: dict) -> "DashboardWorkspaceSummary":
        return DashboardWorkspaceSummary(
            id=strawberry.ID(str(row.get("id") or "")),
            name=str(row.get("name") or ""),
            role=row.get("role"),
            created_at=parse_datetime(row.get("created_at")),
        )


@strawberry.type
class DashboardDemoWorkspace:
    """The public demo workspace ref, when one exists."""

    id: strawberry.ID
    name: str

    @staticmethod
    def from_dict(row: dict) -> "DashboardDemoWorkspace":
        return DashboardDemoWorkspace(
            id=strawberry.ID(str(row.get("id") or "")),
            name=str(row.get("name") or ""),
        )


@strawberry.type
class RecentRun:
    """One row of the workspace block's recent runs list."""

    run_id: strawberry.ID
    agent_id: strawberry.ID
    agent_name: str | None
    status: str | None
    model: str
    total_tokens: int
    cost_usd: float
    # Failed provider attempts for this run: the tokens and cost above
    # exclude them (their rows carry estimated tokens for a call that
    # never happened), but a failed run must not read as a run that
    # never called anything, so the count rides along for the label.
    failed_calls: int
    created_at: datetime | None

    @staticmethod
    def from_dict(row: dict) -> "RecentRun":
        return RecentRun(
            run_id=strawberry.ID(str(row.get("run_id") or "")),
            agent_id=strawberry.ID(str(row.get("agent_id") or "")),
            agent_name=row.get("agent_name"),
            status=row.get("status"),
            model=str(row.get("model") or ""),
            total_tokens=int(row.get("total_tokens") or 0),
            cost_usd=float(row.get("cost_usd") or 0.0),
            failed_calls=int(row.get("failed_calls") or 0),
            created_at=parse_datetime(row.get("created_at")),
        )


@strawberry.type
class WorkspaceDashboardStats:
    """The per-workspace block of the dashboard payload.

    Counts come from ``get_workspace_resource_counts`` plus the usage
    and telemetry numbers ``_workspace_stats`` adds on top.
    """

    agent_count: int
    workflow_count: int
    prompt_count: int
    tool_count: int
    team_count: int
    secret_count: int
    artifact_count: int
    telemetry_events: int
    telemetry_errors: int
    call_count: int
    failed_call_count: int
    total_tokens: int
    total_cost_usd: float
    run_count: int
    recent_runs: list[RecentRun]

    @staticmethod
    def from_dict(row: dict) -> "WorkspaceDashboardStats":
        return WorkspaceDashboardStats(
            agent_count=int(row.get("agent_count") or 0),
            workflow_count=int(row.get("workflow_count") or 0),
            prompt_count=int(row.get("prompt_count") or 0),
            tool_count=int(row.get("tool_count") or 0),
            team_count=int(row.get("team_count") or 0),
            secret_count=int(row.get("secret_count") or 0),
            artifact_count=int(row.get("artifact_count") or 0),
            telemetry_events=int(row.get("telemetry_events") or 0),
            telemetry_errors=int(row.get("telemetry_errors") or 0),
            call_count=int(row.get("call_count") or 0),
            failed_call_count=int(row.get("failed_call_count") or 0),
            total_tokens=int(row.get("total_tokens") or 0),
            total_cost_usd=float(row.get("total_cost_usd") or 0.0),
            run_count=int(row.get("run_count") or 0),
            recent_runs=[
                RecentRun.from_dict(r) for r in (row.get("recent_runs") or [])
            ],
        )


@strawberry.type
class DashboardStats:
    """The aggregate dashboard payload, mirroring ``get_dashboard_stats``."""

    workspaces: list[DashboardWorkspaceSummary]
    workspace_count: int
    demo_workspace: DashboardDemoWorkspace | None
    model_count: int
    call_count: int
    failed_call_count: int
    total_tokens: int
    total_cost_usd: float
    key_count: int
    configured_providers: int
    first_ws: strawberry.ID | None
    workspace: WorkspaceDashboardStats | None
    is_guest: bool
    is_demo: bool
    demo_available: bool

    @staticmethod
    def from_dict(payload: dict) -> "DashboardStats":
        demo = payload.get("demo_workspace")
        ws = payload.get("workspace")
        return DashboardStats(
            workspaces=[
                DashboardWorkspaceSummary.from_dict(w)
                for w in (payload.get("workspaces") or [])
            ],
            workspace_count=int(payload.get("workspace_count") or 0),
            demo_workspace=(
                DashboardDemoWorkspace.from_dict(demo) if demo else None
            ),
            model_count=int(payload.get("model_count") or 0),
            call_count=int(payload.get("call_count") or 0),
            failed_call_count=int(payload.get("failed_call_count") or 0),
            total_tokens=int(payload.get("total_tokens") or 0),
            total_cost_usd=float(payload.get("total_cost_usd") or 0.0),
            key_count=int(payload.get("key_count") or 0),
            configured_providers=int(payload.get("configured_providers") or 0),
            first_ws=(
                strawberry.ID(str(payload["first_ws"]))
                if payload.get("first_ws")
                else None
            ),
            workspace=WorkspaceDashboardStats.from_dict(ws) if ws else None,
            is_guest=bool(payload.get("is_guest", False)),
            is_demo=bool(payload.get("is_demo", False)),
            demo_available=bool(payload.get("demo_available", False)),
        )


@strawberry.type
class WorkspaceStats:
    """Resource counts for one workspace.

    Mirrors ``schemas/workspace.py`` ``WorkspaceStatsResponse``, the
    shape ``GET /api/v1/workspaces/{id}/stats`` returns: the resource
    counts from ``get_workspace_resource_counts`` plus the member
    count. No ``team_count`` here: that lives on the dashboard
    workspace block, matching REST.
    """

    agent_count: int
    workflow_count: int
    prompt_count: int
    tool_count: int
    artifact_count: int
    secret_count: int
    member_count: int

    @staticmethod
    def from_dict(row: dict) -> "WorkspaceStats":
        return WorkspaceStats(
            agent_count=int(row.get("agent_count") or 0),
            workflow_count=int(row.get("workflow_count") or 0),
            prompt_count=int(row.get("prompt_count") or 0),
            tool_count=int(row.get("tool_count") or 0),
            artifact_count=int(row.get("artifact_count") or 0),
            secret_count=int(row.get("secret_count") or 0),
            member_count=int(row.get("member_count") or 0),
        )
