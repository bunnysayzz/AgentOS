"""Secret and API key queries (PR 6).

Sensitive surfaces: strict membership check for secrets, never
the guest-readable path, and the caller's own keys only for API
keys. Metadata only, never values: the Secret type has no value
field and the ApiKey type has no secret field, matching REST.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.ops import (
    ApiKey,
    ApiKeyConnection,
    Secret,
    SecretConnection,
)
from app.services import api_key_service, secret_service


def _not_found(detail: str = "Secret not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


async def resolve_secrets(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> SecretConnection:
    """Secrets in a workspace, metadata only. REST twin: GET .../secrets."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    rows, total = await fetch_all(
        lambda page, page_size: secret_service.list_workspace_secrets(
            ctx.db, str(workspace["id"]), page=page, page_size=page_size
        )
    )
    return build_connection(
        SecretConnection,
        [Secret.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_secret(
    info: Info[GraphQLContext, None], workspace_id: str, secret_id: str
) -> Secret:
    """One secret, metadata only. REST twin: GET .../secrets/{id}."""
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "strict")
    row = await secret_service.get_secret_by_id(ctx.db, str(secret_id))
    if row is None or str(row.get("workspace_id") or "") != str(workspace["id"]):
        raise _not_found()
    return Secret.from_row(row)


async def resolve_api_keys(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> ApiKeyConnection:
    """The caller's API keys, metadata only. REST twin: GET /api-keys.

    Signed-in users only: a guest gets UNAUTHENTICATED.
    """
    ctx = info.context
    if ctx.is_guest:
        raise GraphQLError(
            "Authentication required", extensions={"code": "UNAUTHENTICATED"}
        )
    rows = await api_key_service.list_user_api_keys(
        ctx.db, str(ctx.user.get("id") or "")
    )
    return build_connection(
        ApiKeyConnection,
        [ApiKey.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )
