"""Gallery queries (PR 6).

Public, no workspace needed, exactly as REST: guests may browse
only while the operator keeps the gallery public. The service
functions are the same ones REST calls.
"""

from graphql import GraphQLError
from strawberry.types import Info

from app.core import deployment
from app.graphql.context import GraphQLContext
from app.graphql.pagination import build_connection, fetch_all
from app.graphql.types.catalog import (
    GalleryAgent,
    GalleryAgentConnection,
)
from app.services import agent_service


def _not_found(detail: str = "Agent not found or not published") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


def _unauthenticated(detail: str) -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "UNAUTHENTICATED"})


def _check_gallery_public(ctx: GraphQLContext) -> None:
    """Guests get a 401 here when the operator made the gallery private.

    Mirrors the gallery endpoints: signed-in users are unaffected.
    """
    if ctx.is_guest and not deployment.is_gallery_public(ctx.db):
        raise _unauthenticated(
            "The gallery is private on this deployment. Sign in to browse it."
        )


async def resolve_gallery_agents(
    info: Info[GraphQLContext, None],
    first: int | None = None,
    after: str | None = None,
    last: int | None = None,
    before: str | None = None,
) -> GalleryAgentConnection:
    """Published agents, newest first. REST twin: GET /gallery."""
    ctx = info.context
    _check_gallery_public(ctx)
    if ctx.is_guest and deployment.is_demo_enabled(ctx.db):
        # Same lazy-seed race as REST GET /gallery: the guest gallery
        # is the demo seed's published agents, so ensure the demo
        # workspace exists before listing or a first-hit guest gets
        # an empty gallery.
        from app.services import demo_service

        await demo_service.ensure_demo_workspace(ctx.db)
    rows, total = await fetch_all(
        lambda page, page_size: agent_service.list_published_agents(
            ctx.db, page=page, page_size=page_size,
            # Signed-in callers never see the demo workspace, on any
            # page. Guests still get the demo gallery.
            include_demo=ctx.is_guest,
        )
    )
    return build_connection(
        GalleryAgentConnection,
        [GalleryAgent.from_row(row) for row in rows],
        total,
        info,
        before=before,
        after=after,
        first=first,
        last=last,
    )


async def resolve_gallery_agent(
    info: Info[GraphQLContext, None], agent_id: str
) -> GalleryAgent:
    """One published agent. REST twin: GET /gallery/{id}."""
    ctx = info.context
    _check_gallery_public(ctx)
    row = await agent_service.get_published_agent_by_id(
        ctx.db, str(agent_id), include_demo=ctx.is_guest
    )
    if row is None:
        raise _not_found()
    return GalleryAgent.from_row(row)
