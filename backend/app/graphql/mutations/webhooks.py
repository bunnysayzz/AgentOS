"""Webhook subscription and debugger mutations (PR 8).

Same service functions, same checks, same roles as the REST
twins. Subscriptions need admin or owner: create, delete,
rotate and retry. The debugger test and retry need only a
workspace member, exactly as REST has them (the endpoints use
``get_workspace_or_404`` only). Secrets are returned once, on
create and on rotate, and never again.
"""

import strawberry
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.mutations.common import (
    _bad_input,
    _not_found,
    build_input,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import (
    WebhookSubscriptionCreateInput,
    WebhookTestInput,
)
from app.graphql.types.ops import (
    WebhookDelivery,
    WebhookLog,
    WebhookSubscription,
)
from app.api.outbound_webhooks import SubscriptionCreate
from app.api.webhook_debugger import WebhookTestRequest
from app.services import outbound_webhooks, webhook_debugger


@strawberry.type
class CreateWebhookSubscriptionPayload:
    """Create result: the subscription plus its signing secret, once."""

    success: bool
    subscription: WebhookSubscription
    secret: str


@strawberry.type
class DeleteWebhookSubscriptionPayload:
    """Delete result: the subscription as it was, plus a success flag."""

    success: bool
    subscription: WebhookSubscription


@strawberry.type
class RotateWebhookSecretPayload:
    """Rotate result: the subscription plus its new secret, once."""

    success: bool
    subscription: WebhookSubscription
    secret: str


async def _subscription_in_workspace(
    ctx: GraphQLContext, workspace: dict, subscription_id: str
) -> dict:
    """Load a subscription that belongs to this workspace, or 404."""
    row = outbound_webhooks.get_subscription(ctx.db, str(subscription_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Subscription not found")
    return row


async def resolve_create_webhook_subscription(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: WebhookSubscriptionCreateInput,
) -> CreateWebhookSubscriptionPayload:
    """Subscribe a URL to run events. REST twin: POST .../webhook-subscriptions (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    body = build_input(SubscriptionCreate, set_fields(input))
    try:
        row = outbound_webhooks.create_subscription(
            ctx.db,
            str(workspace["id"]),
            body.url,
            body.events,
            created_by=str(ctx.user.get("id") or ""),
        )
    except ValueError as exc:
        raise _bad_input(str(exc))
    return CreateWebhookSubscriptionPayload(
        success=True,
        subscription=WebhookSubscription.from_row(row),
        secret=str(row.get("secret") or ""),
    )


async def resolve_delete_webhook_subscription(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> DeleteWebhookSubscriptionPayload:
    """Delete a subscription. REST twin: DELETE .../webhook-subscriptions/{id} (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    row = await _subscription_in_workspace(ctx, workspace, id)
    outbound_webhooks.delete_subscription(ctx.db, str(id))
    return DeleteWebhookSubscriptionPayload(
        success=True, subscription=WebhookSubscription.from_row(row)
    )


async def resolve_rotate_webhook_secret(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> RotateWebhookSecretPayload:
    """Issue a new signing secret. REST twin: POST .../{id}/rotate (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    await _subscription_in_workspace(ctx, workspace, id)
    row = outbound_webhooks.rotate_secret(ctx.db, str(id))
    if row is None:
        raise _not_found("Subscription not found")
    return RotateWebhookSecretPayload(
        success=True,
        subscription=WebhookSubscription.from_row(row),
        secret=str(row.get("secret") or ""),
    )


async def resolve_retry_webhook_delivery(
    info: Info[GraphQLContext, None], workspace_id: str, delivery_id: str
) -> WebhookDelivery:
    """Retry one failed delivery now. REST twin: POST .../deliveries/{id}/retry (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    delivery = ctx.db.get(outbound_webhooks.DELIVERIES, str(delivery_id))
    if delivery is None or str(delivery.get("workspace_id") or "") != str(
        workspace["id"]
    ):
        raise _not_found("Delivery not found")
    row = await outbound_webhooks.retry_delivery(ctx.db, str(delivery_id))
    if row is None:
        raise _not_found("Delivery not found")
    return WebhookDelivery.from_row(row)


async def resolve_retry_failed_webhook_deliveries(
    info: Info[GraphQLContext, None], workspace_id: str
) -> list[WebhookDelivery]:
    """Retry every failed delivery whose backoff elapsed. REST twin: POST .../deliveries/retry-failed (Admin+)."""
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "admin")
    rows = await outbound_webhooks.retry_failed_deliveries(
        ctx.db, str(workspace["id"])
    )
    return [WebhookDelivery.from_row(row) for row in rows]


async def resolve_test_webhook_debugger(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    input: WebhookTestInput,
) -> WebhookLog:
    """Send a test webhook and log the result. REST twin: POST .../webhook-debugger/test.

    Any workspace member, exactly as REST: the endpoint only
    checks membership. A mutation because it sends a live HTTP
    request to the target URL.
    """
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    body = build_input(WebhookTestRequest, set_fields(input))
    row = webhook_debugger.test_webhook(
        ctx.db,
        str(workspace["id"]),
        url=body.url,
        method=body.method,
        headers=body.headers,
        body=body.body,
    )
    return WebhookLog.from_row(row)


async def resolve_retry_webhook_log(
    info: Info[GraphQLContext, None], workspace_id: str, id: str
) -> WebhookLog:
    """Retry a webhook from a previous log entry. REST twin: POST .../webhook-debugger/retry/{id}.

    Any workspace member, exactly as REST.
    """
    ctx = info.context
    require_signed_in(ctx)
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = webhook_debugger.get_webhook_log(ctx.db, str(id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found("Log not found")
    result = webhook_debugger.retry_webhook(ctx.db, str(id))
    return WebhookLog.from_row(result)
