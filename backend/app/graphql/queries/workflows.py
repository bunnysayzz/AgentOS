"""Workflow queries (PR 6).

Each resolver calls the same service function its REST twin calls,
with the same workspace check through ``require_workspace`` from
``context.py``. No business logic lives in resolvers.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.workflow import (
    Workflow,
    WorkflowConnection,
    WorkflowExecution,
    WorkflowExecutionConnection,
)
from app.services import workflow_service


def _not_found(detail: str = "Workflow not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_workflows(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> WorkflowConnection:
    """Workflows in a workspace. REST twin: GET .../workflows."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    rows, total = await fetch_all(
        lambda page, page_size: workflow_service.list_workspace_workflows(
            ctx.db, str(workspace["id"]), page=page, page_size=page_size
        )
    )
    return build_connection(
        WorkflowConnection,
        [Workflow.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_workflow(
    info: Info[GraphQLContext, None], workspace_id: str, workflow_id: str
) -> Workflow:
    """One workflow. REST twin: GET .../workflows/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    row = await workflow_service.get_workflow_by_id(ctx.db, str(workflow_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return Workflow.from_row(row)


async def resolve_workflow_executions(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    workflow_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
    is_test: bool | None = None,
) -> WorkflowExecutionConnection:
    """Executions of a workflow. REST twin: GET .../workflows/{id}/executions.

    ``is_test`` (canvas C6) narrows the list to test runs or live
    runs; without it the list is unfiltered, as before.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    workflow = await workflow_service.get_workflow_by_id(ctx.db, str(workflow_id))
    if workflow is None or str(workflow.get("workspace_id") or "") != str(
        workspace["id"]
    ):
        raise _not_found()
    rows, total = await fetch_all(
        lambda page, page_size: workflow_service.list_executions(
            ctx.db, str(workflow["id"]), page=page, page_size=page_size,
            is_test=is_test,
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


async def resolve_workflow_execution(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    workflow_id: str,
    execution_id: str,
) -> WorkflowExecution:
    """One workflow execution. REST twin: GET .../executions/{eid}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "read")
    workflow = await workflow_service.get_workflow_by_id(ctx.db, str(workflow_id))
    if workflow is None or str(workflow.get("workspace_id") or "") != str(
        workspace["id"]
    ):
        raise _not_found()
    row = await workflow_service.get_execution(ctx.db, str(execution_id))
    if row is None or str(row.get("workflow_id") or "") != str(workflow["id"]):
        raise _not_found("Workflow execution not found")
    return WorkflowExecution.from_row(row, redact_content=ctx.is_guest)
