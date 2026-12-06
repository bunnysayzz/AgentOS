"""GraphQL request context and workspace access checks (PR 2).

The context is built by a FastAPI dependency, so it runs the exact
same verifier as REST. It calls ``get_current_user_or_guest``, never
``get_current_user``: that distinction is load-bearing, ``get_current_user``
raises 401 for guests, which would break the public demo over GraphQL.
The guest user is a real context user with ``is_guest=True`` and no
workspace memberships.

Workspace scoping is enforced by one helper, ``require_workspace``,
used by every resolver that takes a workspace id. It calls the one
REST check in ``backend/app/api/workspaces.py`` directly (T3), and
errors surface as GraphQL errors with ``extensions.code`` ``FORBIDDEN``
/ ``NOT_FOUND`` matching REST 403 / 404.
"""

from dataclasses import dataclass, field

from fastapi import Depends, HTTPException
from graphql import GraphQLError
from strawberry.fastapi import BaseContext

from app.api.deps import get_current_user_or_guest, is_guest_user
from app.core.database import get_db
from app.core.db import AnyDB
from app.graphql.loaders import Loaders
from app.models.workspace import MembershipRole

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


# ─── Workspace access: the one REST helper ────────────────
# GraphQL used to mirror the three REST dependencies line by line
# (its own loader, membership fetch, and role hierarchy). That copy
# drifted once already; it now calls ``require_workspace_access``
# from ``app.api.workspaces`` directly, and only translates the
# HTTPException it raises into a GraphQLError with ``extensions.code``
# ``FORBIDDEN`` / ``NOT_FOUND``, matching REST 403 / 404.


async def require_workspace_strict(
    ctx: GraphQLContext, workspace_id: str
) -> dict:
    """Strict membership check: the one helper, no demo carve-out.

    The workspace must exist and the caller must be a member or a
    superuser. Sensitive surfaces (secrets, budgets, evaluations,
    A/B tests) use this, never the guest-readable ``read`` path.
    Guests never pass it: they hold no membership anywhere.
    """
    return await require_workspace(ctx, workspace_id, "strict")


async def _require_workspace_role(
    ctx: GraphQLContext, workspace_id: str, minimum: MembershipRole
) -> dict:
    """Role check through the one helper, for one minimum role.

    Superusers bypass, exactly as REST does. A guest has no role in
    any workspace, so a guest calling a write or admin path gets
    FORBIDDEN, the same answer REST gives a caller with no membership.
    """
    access = "admin" if minimum == MembershipRole.ADMIN else "write"
    return await require_workspace(ctx, workspace_id, access)


async def require_workspace(
    ctx: GraphQLContext, workspace_id: str, access: str = "read"
) -> dict:
    """Check workspace access for a resolver, then return the row.

    ``access`` is ``read``, ``write``, ``admin``, ``owner``, or ``strict``:

    - ``read`` mirrors the guest-readable path: members read their own
      workspaces, guests read the public demo workspace only, and a
      signed-in non-member gets 404 on it, anything else is 403.
      Every read query uses this.
    - ``write`` mirrors a MEMBER role check.
    - ``admin`` mirrors an ADMIN role check.
    - ``owner`` mirrors an OWNER role check.
    - ``strict`` mirrors membership-only access, no demo carve-out,
      for sensitive surfaces.

    The check happens before any data is loaded: a resolver never
    trusts a client-supplied workspace id on its own. API key scopes
    apply here exactly as on REST (``read`` / ``write`` / ``admin``),
    because the context user came through the same verifier.
    """
    from app.api.workspaces import require_workspace_access

    if access == "read":
        kwargs = {"allow_demo_read": True, "required_scope": "read"}
    elif access == "write":
        kwargs = {"minimum_role": MembershipRole.MEMBER, "required_scope": "write"}
    elif access == "admin":
        kwargs = {"minimum_role": MembershipRole.ADMIN, "required_scope": "admin"}
    elif access == "owner":
        kwargs = {"minimum_role": MembershipRole.OWNER, "required_scope": "admin"}
    elif access == "strict":
        kwargs = {"required_scope": "read"}
    else:
        raise ValueError(f"Unknown workspace access level: {access!r}")

    try:
        return await require_workspace_access(ctx.db, ctx.user, workspace_id, **kwargs)
    except HTTPException as e:
        if e.status_code == 404:
            raise _not_found()
        raise _forbidden(str(e.detail) if e.detail else "Access denied")
