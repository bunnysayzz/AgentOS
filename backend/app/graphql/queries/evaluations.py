"""Evaluation queries (PR 6).

Sensitive surface: strict membership check, never the
guest-readable path. Each resolver calls the same service function
its REST twin calls. No business logic lives in resolvers.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection
from app.graphql.types.ops import (
    EvaluationRegression,
    EvaluationRun,
    EvaluationRunConnection,
    EvaluationSuite,
    EvaluationSuiteConnection,
)
from app.services import eval_service


def _not_found(detail: str = "Suite not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_evaluation_suites(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> EvaluationSuiteConnection:
    """Evaluation suites. REST twin: GET .../evaluations/suites."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = eval_service.list_eval_suites(ctx.db, str(workspace["id"]))
    return build_connection(
        EvaluationSuiteConnection,
        [EvaluationSuite.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_evaluation_suite(
    info: Info[GraphQLContext, None], workspace_id: str, suite_id: str
) -> EvaluationSuite:
    """One evaluation suite. REST twin: GET .../evaluations/suites/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = eval_service.get_eval_suite(ctx.db, str(suite_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return EvaluationSuite.from_row(row)


async def resolve_evaluation_runs(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    suite_id: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> EvaluationRunConnection:
    """Evaluation runs. REST twin: GET .../evaluations/runs."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = eval_service.list_eval_runs(
        ctx.db, str(workspace["id"]), suite_id
    )
    if suite_id is not None:
        rows = [
            row
            for row in rows
            if str(row.get("suite_id") or "") == str(suite_id)
            and str(row.get("workspace_id") or "") == str(workspace["id"])
        ]
    return build_connection(
        EvaluationRunConnection,
        [EvaluationRun.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_evaluation_run(
    info: Info[GraphQLContext, None], workspace_id: str, run_id: str
) -> EvaluationRun:
    """One evaluation run. REST twin: GET .../evaluations/runs/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = eval_service.get_eval_run(ctx.db, str(run_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Run not found")
    return EvaluationRun.from_row(row)


async def resolve_evaluation_regression(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    run_id: str,
    threshold: float = 0.1,
) -> EvaluationRegression:
    """Regression check for one run. REST twin: GET .../runs/{id}/regression."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = eval_service.get_eval_run(ctx.db, str(run_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Run not found")
    result = eval_service.detect_regression(
        ctx.db, str(workspace["id"]), row["suite_id"], str(run_id), threshold
    )
    return EvaluationRegression.from_row(result)
