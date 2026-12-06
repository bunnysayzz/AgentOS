"""A/B test queries (PR 6).

Sensitive surface: strict membership check, never the
guest-readable path. Each resolver calls the same service function
its REST twin calls. No business logic lives in resolvers.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection
from app.graphql.types.ops import (
    AbTest,
    AbTestConnection,
    AbTestResults,
    AbTestVariant,
    AbTestVariantConnection,
)
from app.services import ab_testing


def _not_found(detail: str = "Test not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def _test_or_404(
    ctx: GraphQLContext, workspace: dict, test_id: str
) -> dict:
    row = ab_testing.get_ab_test(ctx.db, str(test_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return row


async def resolve_ab_tests(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> AbTestConnection:
    """A/B tests. REST twin: GET .../ab-tests."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = ab_testing.list_ab_tests(ctx.db, str(workspace["id"]))
    return build_connection(
        AbTestConnection,
        [AbTest.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_ab_test(
    info: Info[GraphQLContext, None], workspace_id: str, test_id: str
) -> AbTest:
    """One A/B test. REST twin: GET .../ab-tests/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = await _test_or_404(ctx, workspace, test_id)
    return AbTest.from_row(row)


async def resolve_ab_test_results(
    info: Info[GraphQLContext, None], workspace_id: str, test_id: str
) -> AbTestResults:
    """Aggregated results for a test. REST twin: GET .../ab-tests/{id}/results."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    await _test_or_404(ctx, workspace, test_id)
    row = ab_testing.get_test_results(ctx.db, str(test_id))
    return AbTestResults.from_row(row)


async def resolve_ab_test_variants(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    test_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> AbTestVariantConnection:
    """Variants of a test. REST twin: GET .../ab-tests/{id}/variants."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    await _test_or_404(ctx, workspace, test_id)
    rows = ab_testing.list_variants(ctx.db, str(test_id))
    return build_connection(
        AbTestVariantConnection,
        [AbTestVariant.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )
