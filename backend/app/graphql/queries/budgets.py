"""Budget queries (PR 6).

Sensitive surface: strict membership check, never the
guest-readable path. Each resolver calls the same service function
its REST twin calls. No business logic lives in resolvers.
"""

import asyncio

from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.types.ops import Budget, CostBreakdown, PeriodCosts
from app.services import budget_service


async def resolve_budget(
    info: Info[GraphQLContext, None], workspace_id: str
) -> Budget:
    """Budget settings and current usage. REST twin: GET .../budget."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = await budget_service.check_budget_and_notify(ctx.db, str(workspace["id"]))
    return Budget.from_row(row)


async def resolve_cost_summary(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    period: str = "monthly",
) -> PeriodCosts:
    """Cost totals for a period. REST twin: GET .../budget/costs."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = await asyncio.to_thread(
        budget_service.get_period_costs, ctx.db, str(workspace["id"]), period
    )
    return PeriodCosts.from_row(row)


async def resolve_cost_breakdown(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    period: str = "monthly",
) -> CostBreakdown:
    """Cost split by agent and user. REST twin: GET .../budget/costs/breakdown."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = await asyncio.to_thread(
        budget_service.get_cost_breakdown, ctx.db, str(workspace["id"]), period
    )
    return CostBreakdown.from_row(row)
