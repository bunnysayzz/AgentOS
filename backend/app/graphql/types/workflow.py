"""Workflow and WorkflowExecution GraphQL types (PR 6).

Mirror ``schemas/workflow.py`` ``WorkflowResponse`` and
``WorkflowExecutionResponse`` field for field, including the
``totalTokens`` / ``totalCostUsd`` the execution response carries.
The nested ``executions`` connection on Workflow runs under the
workflow the parent resolver already checked, through the same
``list_executions`` service the top-level query calls. Statuses use
the same ``WorkflowStatus`` / ``WorkflowExecutionStatus`` enums
REST uses, with the same fallback to a safe value on an unknown
stored status that the Run type uses.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON
from strawberry.types import Info

from app.core.enums import WorkflowExecutionStatus as WorkflowExecutionStatusModel
from app.core.enums import WorkflowStatus as WorkflowStatusModel
from app.graphql.context import GraphQLContext
from app.graphql.pagination import CountedConnection, build_connection, fetch_all
from app.graphql.types.common import parse_datetime
from app.services import workflow_service

WorkflowStatus = strawberry.enum(WorkflowStatusModel)
WorkflowExecutionStatus = strawberry.enum(WorkflowExecutionStatusModel)


@strawberry.type
class WorkflowExecutionNode:
    """One node of one workflow execution run.

    Backed by an ``execution_graph_nodes`` row, loaded through a
    DataLoader keyed by execution id (canvas C6, plan 8.2). The
    ``node_id`` matches the DAG node id the canvas renders, so the
    live view can light up the node this row belongs to. Token and
    cost fields mirror the REST graph endpoint row for row.
    """

    id: strawberry.ID
    node_id: str
    node_type: str
    node_name: str | None
    status: str
    input_data: JSON | None
    output_data: JSON | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    model_provider: str | None
    model_name: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None

    @staticmethod
    def from_row(row: dict, redact_content: bool = False) -> "WorkflowExecutionNode":
        # Pre-C6 rows carry no node_id: their node_name was the DAG
        # node name or id, so it is the closest key for those rows.
        return WorkflowExecutionNode(
            id=strawberry.ID(str(row.get("id") or "")),
            node_id=str(row.get("node_id") or row.get("node_name") or ""),
            node_type=str(row.get("node_type") or ""),
            node_name=row.get("node_name"),
            status=str(row.get("status") or "pending"),
            input_data=None if redact_content else row.get("input_data"),
            output_data=None if redact_content else row.get("output_data"),
            error_message=None if redact_content else row.get("error_message"),
            started_at=parse_datetime(row.get("started_at")),
            completed_at=parse_datetime(row.get("completed_at")),
            duration_ms=row.get("duration_ms"),
            model_provider=row.get("model_provider"),
            model_name=row.get("model_name"),
            prompt_tokens=row.get("prompt_tokens"),
            completion_tokens=row.get("completion_tokens"),
            cost_usd=row.get("cost_usd"),
        )


@strawberry.type
class WorkflowExecution:
    """One run of a workflow DAG."""

    id: strawberry.ID
    workflow_id: strawberry.ID
    status: WorkflowExecutionStatus
    triggered_by: str | None
    trigger_event: JSON | None
    input_data: JSON | None
    output_data: JSON | None
    error_message: str | None
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    total_tokens: int | None
    total_cost_usd: float | None
    workflow_version: int | None
    created_at: datetime
    is_test: bool
    rerun_of: strawberry.ID | None
    from_node: str | None

    @strawberry.field
    async def nodes(
        self, info: Info[GraphQLContext, None]
    ) -> list[WorkflowExecutionNode]:
        """Graph nodes of this run, in creation order.

        One batched load per poll, not one query per node: the
        DataLoader in ``loaders.py`` batches by execution id.
        """
        rows = await info.context.loaders.nodes_by_execution_id.load(
            str(self.id)
        )
        return [
            WorkflowExecutionNode.from_row(row, redact_content=info.context.is_guest)
            for row in rows
        ]

    @staticmethod
    def from_row(row: dict, redact_content: bool = False) -> "WorkflowExecution":
        try:
            status = WorkflowExecutionStatusModel(str(row.get("status") or "pending"))
        except ValueError:
            status = WorkflowExecutionStatusModel.PENDING
        return WorkflowExecution(
            id=strawberry.ID(str(row.get("id") or "")),
            workflow_id=strawberry.ID(str(row.get("workflow_id") or "")),
            status=status,
            triggered_by=row.get("triggered_by"),
            trigger_event=None if redact_content else row.get("trigger_event"),
            input_data=None if redact_content else row.get("input_data"),
            output_data=None if redact_content else row.get("output_data"),
            error_message=None if redact_content else row.get("error_message"),
            started_at=parse_datetime(row.get("started_at")),
            completed_at=parse_datetime(row.get("completed_at")),
            duration_ms=row.get("duration_ms"),
            total_tokens=row.get("total_tokens"),
            total_cost_usd=row.get("total_cost_usd"),
            workflow_version=row.get("workflow_version"),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            is_test=bool(row.get("is_test")),
            rerun_of=(
                strawberry.ID(str(row.get("rerun_of")))
                if row.get("rerun_of")
                else None
            ),
            from_node=row.get("from_node"),
        )


WorkflowExecutionConnection = CountedConnection[WorkflowExecution]


@strawberry.type
class Workflow:
    """One workflow DAG."""

    id: strawberry.ID
    workspace_id: strawberry.ID
    name: str
    description: str | None
    dag_definition: JSON | None
    trigger_type: str | None
    trigger_config: JSON | None
    schedule_cron: str | None
    schedule_timezone: str | None
    timeout_seconds: int | None
    status: WorkflowStatus
    version: int
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "Workflow":
        raw_status = row.get("status")
        if isinstance(raw_status, WorkflowStatusModel):
            status = raw_status
        else:
            try:
                status = WorkflowStatusModel(str(raw_status or "draft"))
            except ValueError:
                status = WorkflowStatusModel.DRAFT
        return Workflow(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id") or "")),
            name=str(row.get("name") or ""),
            description=row.get("description"),
            dag_definition=row.get("dag_definition"),
            trigger_type=row.get("trigger_type"),
            trigger_config=row.get("trigger_config"),
            schedule_cron=row.get("schedule_cron"),
            schedule_timezone=row.get("schedule_timezone"),
            timeout_seconds=row.get("timeout_seconds"),
            status=status,
            version=int(row.get("version") or 1),
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )

    @strawberry.field
    async def executions(
        self,
        info: Info[GraphQLContext, None],
        first: int | None = None,
        after: str | None = None,
        last: int | None = None,
        before: str | None = None,
    ) -> WorkflowExecutionConnection:
        """Executions of this workflow, newest first.

        The parent resolver already checked this workflow's
        workspace, so no second check here. Rows come from the
        same service the top-level ``workflowExecutions`` query
        calls.
        """
        ctx = info.context
        rows, total = await fetch_all(
            lambda page, page_size: workflow_service.list_executions(
                ctx.db, str(self.id), page=page, page_size=page_size
            )
        )
        return build_connection(
            WorkflowExecutionConnection,
            [WorkflowExecution.from_row(row, redact_content=ctx.is_guest) for row in rows],
            total,
            info,
            before=before,
            after=after,
            first=first,
            last=last,
        )


WorkflowConnection = CountedConnection[Workflow]
