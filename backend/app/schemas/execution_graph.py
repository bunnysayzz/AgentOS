"""Execution graph schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field

from app.core.enums import NodeStatus, NodeType


class ExecutionGraphNodeResponse(BaseModel):
    id: UUID
    execution_id: UUID
    parent_node_id: UUID | None
    node_type: NodeType
    node_name: str | None
    node_id: str | None = None
    status: NodeStatus
    input_data: dict | None
    output_data: dict | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    model_provider: str | None
    model_name: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None
    created_at: datetime

    model_config = {"from_attributes": True}


class ExecutionGraphResponse(BaseModel):
    """Full execution graph with nodes."""
    nodes: list[ExecutionGraphNodeResponse]
    total_duration_ms: int = 0
    total_cost_usd: float = 0
    total_tokens: int = 0


class RecentExecutionResponse(BaseModel):
    """One row in the Execution Graphs recent picker: a workflow
    execution or a top-level agent, team or orchestrator run.

    Both kinds share one id space in the picker because the trace
    endpoint accepts either id, so the row id is the id to load.
    ``name`` is the workflow name for executions and the agent, team
    or orchestrator name for runs.
    """

    id: UUID
    kind: str  # workflow | agent | team | orchestrator
    status: str
    name: str | None = None
    workflow_id: UUID | None = None
    workflow_name: str | None = None
    agent_id: UUID | None = None
    agent_name: str | None = None
    team_id: UUID | None = None
    orchestrator_id: UUID | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = None
    total_tokens: int | None = None
    total_cost_usd: float | None = None
    created_at: datetime
