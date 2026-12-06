"""GraphQL request context and workspace access checks (PR 2).

The context is built by a FastAPI dependency, so it runs the exact
same verifier as REST. It calls ``get_current_user_or_guest``, never
``get_current_user``: that distinction is load-bearing, ``get_current_user``
raises 401 for guests, which would break the public demo over GraphQL.
The guest user is a real context user with ``is_guest=True`` and no
workspace memberships.

Workspace scoping is enforced by one helper, ``require_workspace``,
used by every resolver that takes a workspace id. It mirrors the
three REST dependencies in ``backend/app/api/workspaces.py`` exactly,
and errors surface as GraphQL errors with ``extensions.code``
``FORBIDDEN`` / ``NOT_FOUND`` matching REST 403 / 404.
"""

from dataclasses import dataclass, field

from fastapi import Depends
from graphql import GraphQLError
from strawberry.fastapi import BaseContext

from app.api.deps import get_current_user_or_guest, is_guest_user
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.config import settings
from app.graphql.loaders import Loaders
from app.models.workspace import MembershipRole
from app.services import workspace_service

ROLE_HIERARCHY = {
    MembershipRole.VIEWER: 0,
    MembershipRole.MEMBER: 1,
    MembershipRole.ADMIN: 2,
    MembershipRole.OWNER: 3,
}


@dataclass
class GraphQLContext(BaseContext):
    """Per-request GraphQL context.

    ``user`` comes from ``get_current_user_or_guest`` and is never
    None: unauthenticated callers get the synthetic guest user.
    ``loaders`` is built fresh for every request.
    """

    user: dict
    is_guest: bool
    db: AnyDB
    loaders: Loaders = field(default_factory=Loaders)

    def __post_init__(self) -> None:
        super().__init__()


async def get_graphql_context(
    user: dict = Depends(get_current_user_or_guest),
    db: AnyDB = Depends(get_db),
) -> GraphQLContext:
    """Build the GraphQL context for one request.

    Passed as ``context_getter`` to the router in ``main.py``. When
    guest mode is off this raises the same 401 REST raises, from the
    same verifier, before any resolver runs.
    """
    return GraphQLContext(
        user=user,
        is_guest=is_guest_user(user),
        db=db,
        loaders=Loaders(db=db, user=user),
    )


def _forbidden(detail: str = "Access denied") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "FORBIDDEN"})


def _not_found(detail: str = "Workspace not found") -> GraphQLError:
    return GraphQLError(detail, extensions={"code": "NOT_FOUND"})


def _role_level(role) -> int:
    """Numeric level for a stored membership role, -1 when unknown."""
    if isinstance(role, MembershipRole):
        return ROLE_HIERARCHY[role]
    try:
        return ROLE_HIERARCHY[MembershipRole(str(role))]
    except ValueError:
        return -1


def _membership_role(membership) -> object:
    if membership is None:
        return None
    if isinstance(membership, dict):
        return membership.get("role")
    return getattr(membership, "role", None)


async def _load_workspace(ctx: GraphQLContext, workspace_id: str) -> dict:
    """Fetch the workspace row, or raise NOT_FOUND.

    Mirrors the lookup at the top of the REST workspace dependencies:
    a missing workspace 404s, except in local mode where any lookup
    resolves to the default workspace.
    """
    workspace = await workspace_service.get_workspace_by_id(ctx.db, str(workspace_id))
    if workspace is None:
        if settings.is_local_mode:
            return await workspace_service.get_or_create_default_workspace(
                ctx.db, ctx.user
            )
        raise _not_found()
    return workspace


async def require_workspace_strict(
    ctx: GraphQLContext, workspace_id: str
) -> dict:
    """Strict membership check, mirroring ``get_workspace_or_404``.

    The workspace must exist and the caller must be a member or a
    superuser. Sensitive surfaces (secrets, budgets, evaluations,
    A/B tests) use this, never the guest-readable ``read`` path.
    Guests never pass it: they hold no membership anywhere.
    """
    workspace = await _load_workspace(ctx, workspace_id)
    membership = await workspace_service.get_workspace_membership(
        ctx.db, str(ctx.user.get("id") or ""), str(workspace_id)
    )
    if membership is None and not ctx.user.get("is_superuser"):
        raise _forbidden()
    return workspace


async def _require_workspace_role(
    ctx: GraphQLContext, workspace_id: str, minimum: MembershipRole
) -> dict:
    """Mirror ``require_workspace_role`` for one minimum role.

    Superusers bypass, exactly as REST does. A guest has no role in
    any workspace, so a guest calling a write or admin path gets
    FORBIDDEN, the same answer REST gives a caller with no membership.
    """
    workspace = await require_workspace_strict(ctx, workspace_id)
    if ctx.user.get("is_superuser"):
        return workspace
    membership = await workspace_service.get_workspace_membership(
        ctx.db, str(ctx.user.get("id") or ""), str(workspace_id)
    )
    if membership is None:
        raise _forbidden()
    if _role_level(_membership_role(membership)) < ROLE_HIERARCHY[minimum]:
        raise _forbidden(f"Requires at least {minimum.value} role")
    return workspace


async def require_workspace(
    ctx: GraphQLContext, workspace_id: str, access: str = "read"
) -> dict:
    """Check workspace access for a resolver, then return the row.

    ``access`` is ``read``, ``write``, ``admin``, or ``strict``:

    - ``read`` mirrors ``get_workspace_for_guest_read``: members read
      their own workspaces, guests and signed-in non-members read the
      public demo workspace only, anything else is 403. Every read
      query uses this.
    - ``write`` mirrors ``require_workspace_role(MEMBER)``.
    - ``admin`` mirrors ``require_workspace_role(ADMIN)``.
    - ``owner`` mirrors ``require_workspace_role(OWNER)``.
    - ``strict`` mirrors ``get_workspace_or_404``: membership only,
      no demo carve-out, for sensitive surfaces.

    The check happens before any data is loaded: a resolver never
    trusts a client-supplied workspace id on its own.
    """
    if access == "read":
        workspace = await _load_workspace(ctx, workspace_id)
        if workspace.get("is_demo"):
            return workspace
        if ctx.is_guest:
            raise _forbidden(
                "This workspace is not public. Sign in to access your workspaces."
            )
        membership = await workspace_service.get_workspace_membership(
            ctx.db, str(ctx.user.get("id") or ""), str(workspace_id)
        )
        if membership is None and not ctx.user.get("is_superuser"):
            raise _forbidden()
        return workspace
    if access == "write":
        return await _require_workspace_role(ctx, workspace_id, MembershipRole.MEMBER)
    if access == "admin":
        return await _require_workspace_role(ctx, workspace_id, MembershipRole.ADMIN)
    if access == "owner":
        return await _require_workspace_role(ctx, workspace_id, MembershipRole.OWNER)
    if access == "strict":
        return await require_workspace_strict(ctx, workspace_id)
    raise ValueError(f"Unknown workspace access level: {access!r}")
