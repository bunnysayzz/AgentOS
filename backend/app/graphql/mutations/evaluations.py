"""Evaluation mutations (PR 8).

Same service functions, same checks as the REST twins. The
REST endpoints only check workspace membership
(``get_workspace_or_404``), with no role floor, so these
mutations use the strict membership check, not the member
floor the section 5 table lists: GraphQL matches REST, and
the table is wrong about this one. A suite or run that lives
in another workspace 404s, exactly as the REST get endpoints
answer when the workspace ids do not match.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _not_found,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import (
    EvaluationResultInput,
    EvaluationRunCreateInput,
    EvaluationSuiteCreateInput,
    EvaluationTestCaseInput,
)
from app.graphql.types.ops import (
    EvaluationResult,
    EvaluationRun,
    EvaluationSuite,
    EvaluationTestCase,
)
from app.api.evaluations import (
    EvalResultCreate,
    EvalRunCreate,
    EvalSuiteCreate,
    TestCaseCreate,
)
from app.services import eval_service
from app.services.workspace_service import WorkspaceError


async def _suite_in_workspace(
    ctx: GraphQLContext, workspace: dict, suite_id: str
) -> dict:
    """Load a suite that belongs to this workspace, or 404."""
    row = eval_service.get_eval_suite(ctx.db, str(suite_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Suite not found")
    return row


async def _run_in_workspace(
    ctx: GraphQLContext, workspace: dict, run_id: str
) -> dict:
    """Load an eval run that belongs to this workspace, or 404."""
    row = eval_service.get_eval_run(ctx.db, str(run_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Run not found")
    return row


async def resolve_create_evaluation_suite(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: EvaluationSuiteCreateInput,
) -> EvaluationSuite:
    """Create an evaluation suite. REST twin: POST .../evaluations/suites."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    body = build_input(EvalSuiteCreate, set_fields(input))
    row = eval_service.create_eval_suite(
        ctx.db,
        str(workspace["id"]),
        name=body.name,
        description=body.description,
        test_cases=body.test_cases,
        agent_id=body.agent_id,
    )
    return EvaluationSuite.from_row(row)


async def resolve_add_evaluation_test_case(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    suite_id: str,
    input: EvaluationTestCaseInput,
) -> EvaluationTestCase:
    """Add a test case to a suite. REST twin: POST .../suites/{id}/test-cases."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    await _suite_in_workspace(ctx, workspace, suite_id)
    body = build_input(TestCaseCreate, set_fields(input))
    try:
        row = eval_service.add_test_case(
            ctx.db,
            str(suite_id),
            input_text=body.input,
            expected_output=body.expected_output,
            criteria=body.criteria,
            tags=body.tags,
        )
    except WorkspaceError as exc:
        raise map_service_error(exc)
    return EvaluationTestCase.from_row(row)


async def resolve_create_evaluation_run(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: EvaluationRunCreateInput,
) -> EvaluationRun:
    """Create an evaluation run. REST twin: POST .../evaluations/runs."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    body = build_input(EvalRunCreate, set_fields(input))
    await _suite_in_workspace(ctx, workspace, body.suite_id)
    row = eval_service.create_eval_run(
        ctx.db,
        str(workspace["id"]),
        suite_id=body.suite_id,
        agent_id=body.agent_id,
        model_name=body.model_name,
    )
    return EvaluationRun.from_row(row)


async def resolve_add_evaluation_result(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    run_id: str,
    input: EvaluationResultInput,
) -> EvaluationResult:
    """Record an eval result for a run. REST twin: POST .../runs/{id}/results."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    await _run_in_workspace(ctx, workspace, run_id)
    body = build_input(EvalResultCreate, set_fields(input))
    try:
        row = eval_service.record_eval_result(
            ctx.db,
            str(run_id),
            test_case_id=body.test_case_id,
            input_text=body.input,
            actual_output=body.actual_output,
            score=body.score,
            judge_reasoning=body.judge_reasoning,
            passed=body.passed,
        )
    except WorkspaceError as exc:
        raise map_service_error(exc)
    return EvaluationResult.from_row(row)


async def resolve_complete_evaluation_run(
    info: Info[GraphQLContext, None], workspace_id: str, run_id: str
) -> EvaluationRun:
    """Mark an eval run completed and compute its summary. REST twin: POST .../runs/{id}/complete."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    await _run_in_workspace(ctx, workspace, run_id)
    try:
        row = eval_service.complete_eval_run(ctx.db, str(run_id))
    except WorkspaceError as exc:
        raise map_service_error(exc)
    return EvaluationRun.from_row(row)


async def resolve_execute_evaluation_run(
    info: Info[GraphQLContext, None], workspace_id: str, run_id: str
) -> EvaluationRun:
    """Auto-execute every test case in a run and judge the outputs. REST twin: POST .../runs/{id}/execute.

    A mutation because it runs agents and judges outputs. A case
    whose agent or judge fails is scored 0 with the failure in
    ``judge_reasoning``, exactly as the service does, so the run
    still ends completed.
    """
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    await _run_in_workspace(ctx, workspace, run_id)
    try:
        row = await eval_service.execute_eval_run(ctx.db, str(run_id))
    except WorkspaceError as exc:
        raise map_service_error(exc)
    return EvaluationRun.from_row(row)


async def resolve_delete_evaluation_suite(
    info: Info[GraphQLContext, None], workspace_id: str, suite_id: str
) -> EvaluationSuite:
    """Delete a suite and its runs. REST twin: DELETE .../suites/{id} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    await _suite_in_workspace(ctx, workspace, suite_id)
    row = eval_service.delete_eval_suite(ctx.db, str(workspace["id"]), str(suite_id))
    if row is None:
        raise _not_found("Suite not found")
    return EvaluationSuite.from_row(row)
