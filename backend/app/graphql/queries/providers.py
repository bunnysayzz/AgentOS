"""Provider queries (PR 6).

Each resolver calls the same service function its REST twin calls.
No business logic lives in resolvers. Provider reads need a
signed-in user, exactly as REST's ``get_current_active_user``: a
guest gets UNAUTHENTICATED. No secret values ever come back, only
the masked key hint. Workspace overrides need a workspace member,
exactly as the REST list does.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.graphql.context import GraphQLContext, require_workspace
from app.graphql.pagination import build_connection
from app.graphql.types.catalog import (
    DetectedProvider,
    ProviderConfig,
    ProviderConfigConnection,
    WorkspaceProviderOverride,
    WorkspaceProviderOverrideConnection,
)
from app.services import provider_service


def _not_found(detail: str = "Provider not configured") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


def _require_signed_in(ctx: GraphQLContext) -> None:
    """Guests cannot read provider configs, exactly as REST 401s them."""
    if ctx.is_guest:
        raise GraphQLError(
            "Authentication required", extensions={"code": "UNAUTHENTICATED"}
        )


async def resolve_providers(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> ProviderConfigConnection:
    """Configured LLM providers. REST twin: GET /mcp/providers."""
    ctx = info.context
    _require_signed_in(ctx)
    rows = await provider_service.list_provider_configs(ctx.db)
    return build_connection(
        ProviderConfigConnection,
        [ProviderConfig.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_provider(
    info: Info[GraphQLContext, None], name: str
) -> ProviderConfig:
    """One provider config. REST twin: GET /mcp/providers/{provider}."""
    ctx = info.context
    _require_signed_in(ctx)
    row = await provider_service.get_provider_config(ctx.db, name)
    if row is None:
        raise _not_found(f"Provider '{name}' not configured")
    return ProviderConfig.from_row(row)


async def resolve_detect_provider(
    info: Info[GraphQLContext, None], key_prefix: str
) -> DetectedProvider:
    """Detect the provider from a key prefix.

    REST twin: GET /mcp/providers/detect. Pure compute over the
    prefix, nothing stored, nothing returned but the guess.
    """
    ctx = info.context
    _require_signed_in(ctx)
    row = provider_service.detect_provider_from_key(key_prefix)
    return DetectedProvider(
        detected=bool(row.get("detected", False)),
        provider=row.get("provider"),
        label=str(row.get("label") or "Unknown provider"),
        base_url=row.get("base_url"),
        default_model=row.get("default_model"),
    )


async def resolve_workspace_provider_overrides(
    info: Info[GraphQLContext, None],
    workspace_id: str,
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> WorkspaceProviderOverrideConnection:
    """Provider overrides for a workspace. REST twin: GET .../providers.

    Member or above, exactly as the REST list requires.
    """
    ctx = info.context
    workspace = await require_workspace(ctx, str(workspace_id), "write")
    rows = await provider_service.list_workspace_provider_configs(
        ctx.db, str(workspace["id"])
    )
    return build_connection(
        WorkspaceProviderOverrideConnection,
        [WorkspaceProviderOverride.from_row(row) for row in rows],
        len(rows),
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )
