"""A/B test mutations (PR 8).

Same service functions, same checks as the REST twins. The
REST endpoints only check workspace membership
(``get_workspace_or_404``), with no role floor, so these
mutations use the strict membership check, not the member
floor the section 5 table lists: GraphQL matches REST, and
the table is wrong about this one. A test or variant that
lives in another workspace 404s.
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
    AbTestCreateInput,
    AbTestResultInput,
    AbTestVariantUpdateInput,
)
from app.graphql.types.ops import AbTest, AbTestResult, AbTestVariant
from app.api.ab_testing import ABResultCreate, ABTestCreate, VariantUpdate
from app.services import ab_testing
from app.services.workspace_service import WorkspaceError


async def _test_in_workspace(
    ctx: GraphQLContext, workspace: dict, test_id: str
) -> dict:
    """Load an A/B test that belongs to this workspace, or 404."""
    row = ab_testing.get_ab_test(ctx.db, str(test_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Test not found")
    return row


async def resolve_create_ab_test(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: AbTestCreateInput,
) -> AbTest:
    """Create an A/B test. REST twin: POST .../ab-tests."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    body = build_input(ABTestCreate, set_fields(input))
    row = ab_testing.create_ab_test(
        ctx.db,
        str(workspace["id"]),
        name=body.name,
        description=body.description,
        prompt_id=body.prompt_id,
        variants=body.variants,
        traffic_split=body.traffic_split,
    )
    return AbTest.from_row(row)


async def resolve_start_ab_test(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> AbTest:
    """Start an A/B test. REST twin: POST .../ab-tests/{id}/start."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    await _test_in_workspace(ctx, workspace, id)
    try:
        row = ab_testing.start_ab_test(ctx.db, str(id))
    except WorkspaceError as exc:
        raise map_service_error(exc)
    return AbTest.from_row(row)


async def resolve_stop_ab_test(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> AbTest:
    """Stop an A/B test. REST twin: POST .../ab-tests/{id}/stop."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    await _test_in_workspace(ctx, workspace, id)
    try:
        row = ab_testing.stop_ab_test(ctx.db, str(id))
    except WorkspaceError as exc:
        raise map_service_error(exc)
    return AbTest.from_row(row)


async def resolve_record_ab_test_result(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    test_id: str,
    input: AbTestResultInput,
) -> AbTestResult:
    """Record a result for an A/B test variant. REST twin: POST .../ab-tests/{id}/results."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    await _test_in_workspace(ctx, workspace, test_id)
    body = build_input(ABResultCreate, set_fields(input))
    row = ab_testing.record_ab_result(
        ctx.db,
        str(test_id),
        variant_id=body.variant_id,
        input_text=body.input,
        output_text=body.output,
        score=body.score,
        latency_ms=body.latency_ms,
        tokens_used=body.tokens_used,
        user_feedback=body.user_feedback,
    )
    return AbTestResult.from_row(row)


async def resolve_update_ab_test_variant(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    test_id: str,
    variant_id: str,
    input: AbTestVariantUpdateInput,
) -> AbTestVariant:
    """Update a variant. REST twin: PATCH .../ab-tests/{id}/variants/{vid}."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    await _test_in_workspace(ctx, workspace, test_id)
    variant = ab_testing.get_variant(ctx.db, str(variant_id))
    if variant is None or str(variant.get("test_id") or "") != str(test_id):
        raise _not_found("Variant not found")
    body = build_input(VariantUpdate, set_fields(input))
    try:
        row = ab_testing.update_variant(
            ctx.db, str(variant_id), body.model_dump(exclude_unset=True)
        )
    except WorkspaceError as exc:
        raise map_service_error(exc)
    return AbTestVariant.from_row(row)
