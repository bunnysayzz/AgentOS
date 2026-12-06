"""Budget mutations (PR 8).

Same service function, same workspace check, same role as the
REST twin: admin or owner. The mutation returns the full budget
object (settings plus current usage, alerts and blocks) from
``check_budget_and_notify``, the same shape the ``budget`` query
returns, so the client can confirm the write without a refetch.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    build_input,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import BudgetUpdateInput
from app.graphql.types.ops import Budget
from app.api.budgets import BudgetUpdate
from app.services import budget_service


async def resolve_update_budget(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: BudgetUpdateInput,
) -> Budget:
    """Update budget settings. REST twin: PATCH .../budget (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    body = build_input(BudgetUpdate, set_fields(input))
    budget_service.update_budget_settings(
        ctx.db, str(workspace["id"]), body.model_dump(exclude_unset=True)
    )
    row = await budget_service.check_budget_and_notify(ctx.db, str(workspace["id"]))
    return Budget.from_row(row)
