"""GraphQL query resolvers, one module per domain (PR 5)."""

from app.graphql.queries.agents import resolve_agent, resolve_agents
from app.graphql.queries.dashboard import (
    resolve_dashboard_stats,
    resolve_workspace_stats,
)
from app.graphql.queries.runs import (
    resolve_agent_run,
    resolve_agent_runs,
    resolve_execution_trace,
    resolve_orchestrator_run,
    resolve_orchestrator_runs,
    resolve_team_run,
    resolve_team_runs,
)
from app.graphql.queries.telemetry import (
    resolve_audit_logs,
    resolve_telemetry_events,
    resolve_telemetry_stats,
)
from app.graphql.queries.workspaces import resolve_workspace, resolve_workspaces

__all__ = [
    "resolve_agent",
    "resolve_agent_run",
    "resolve_agent_runs",
    "resolve_agents",
    "resolve_audit_logs",
    "resolve_dashboard_stats",
    "resolve_execution_trace",
    "resolve_orchestrator_run",
    "resolve_orchestrator_runs",
    "resolve_team_run",
    "resolve_team_runs",
    "resolve_telemetry_events",
    "resolve_telemetry_stats",
    "resolve_workspace",
    "resolve_workspace_stats",
    "resolve_workspaces",
]
