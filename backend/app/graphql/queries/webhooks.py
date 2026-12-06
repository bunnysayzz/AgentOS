"""Webhook subscription, delivery and log queries (PR 6).

Strict membership check, never the guest-readable path. Each
resolver calls the same service function its REST twin calls. No
business logic lives in resolvers. Subscription secrets are never
returned: the list and get paths already strip them in the service.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection
from app.graphql.types.ops import (
    WebhookDelivery,
    WebhookDeliveryConnection,
    WebhookLog,
    WebhookLogConnection,
    WebhookSubscription,
    WebhookSubscriptionConnection,
)
from app.services import outbound_webhooks, webhook_debugger


def _not_found(detail: str = "Subscription not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_webhook_subscriptions(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> WebhookSubscriptionConnection:
    """Webhook subscriptions. REST twin: GET .../webhook-subscriptions."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = outbound_webhooks.list_subscriptions(ctx.db, str(workspace["id"]))
    return build_connection(
        WebhookSubscriptionConnection,
        [WebhookSubscription.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_webhook_subscription(
    info: Info[GraphQLContext, None], workspace_id: str, subscription_id: str
) -> WebhookSubscription:
    """One subscription. REST twin: GET .../webhook-subscriptions/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = outbound_webhooks.get_subscription(ctx.db, str(subscription_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return WebhookSubscription.from_row(row)


async def resolve_webhook_deliveries(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    subscription_id: str | None = None,
    status: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> WebhookDeliveryConnection:
    """Delivery log for a workspace. REST twin: GET .../webhook-subscriptions/deliveries/list."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = outbound_webhooks.list_deliveries(
        ctx.db, str(workspace["id"]), subscription_id, status, 200
    )
    return build_connection(
        WebhookDeliveryConnection,
        [WebhookDelivery.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_webhook_logs(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    webhook_id: str | None = None,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> WebhookLogConnection:
    """Webhook debugger logs. REST twin: GET .../webhook-debugger/logs."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows = webhook_debugger.list_webhook_logs(
        ctx.db, str(workspace["id"]), webhook_id, 200
    )
    return build_connection(
        WebhookLogConnection,
        [WebhookLog.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_webhook_log(
    info: Info[GraphQLContext, None], workspace_id: str, log_id: str
) -> WebhookLog:
    """One webhook log entry. REST twin: GET .../webhook-debugger/logs/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = webhook_debugger.get_webhook_log(ctx.db, str(log_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Log not found")
    return WebhookLog.from_row(row)
