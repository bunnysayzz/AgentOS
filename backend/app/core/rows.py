"""Typed row shapes for the document store (T22, B17).

Rows are plain dicts at runtime (``AttrDict`` from ``app.core.db``);
these ``TypedDict``s are the static shape routers and services promise
about the two rows that flow through FastAPI dependencies, replacing
the dead ORM classes (``app.models.User`` / ``Workspace``) that
annotations used to name. ``total=False`` because stored rows are
loose: legacy docs may miss keys, and services add derived keys
(``member_count``) that are not stored. Every other row is annotated
as plain ``dict`` until it earns its own TypedDict.
"""

from typing import Any, TypedDict


class UserRow(TypedDict, total=False):
    """A user document as returned by ``auth_service`` / ``get_current_user``."""

    id: str
    email: str
    username: str
    full_name: str | None
    avatar_url: str | None
    is_active: bool
    is_superuser: bool
    is_verified: bool
    is_guest: bool
    totp_enabled: bool
    last_login_at: str | None
    failed_login_attempts: int
    firebase_uid: str | None
    deleted_at: str | None
    created_at: str
    updated_at: str | None


class WorkspaceRow(TypedDict, total=False):
    """A workspace document as returned by ``workspace_service`` / ``workspace_access``."""

    id: str
    name: str
    slug: str
    description: str | None
    owner_id: str
    is_demo: bool
    settings: dict[str, Any] | None
    member_count: int
    deleted_at: str | None
    created_at: str
    updated_at: str | None


#: Backwards-friendly alias: the dependency layer hands out dicts, and
#: ``dict`` stays the annotation for rows without their own TypedDict.
Row = dict[str, Any]
