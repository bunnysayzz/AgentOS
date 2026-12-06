"""Admin mutations (PR 8).

Superuser only, exactly as the REST twins. Same service
functions, same audit entries, same 400s for empty updates
and locked fields. Secrets are write-only and never returned:
the storage mutation returns the public settings shape, with
only a flag saying whether a secret is configured.
"""

import strawberry
from strawberry.types import Info

from app.core import deployment
from app.graphql.context import GraphQLContext
from app.graphql.mutations.common import (
    _bad_input,
    _forbidden,
    build_input,
    map_service_error,
    require_signed_in,
    set_fields,
)
from app.graphql.mutations.inputs import (
    AdminSettingsInput,
    StorageSettingsInput,
)
from app.graphql.queries.admin import resolve_admin_settings
from app.graphql.types.admin import AdminSettings, StorageSettings
from app.api.admin import DeploymentPatch, StoragePatch, _audit, _STORAGE_FIELD_MAP
from app.services import object_storage, two_factor


@strawberry.type
class ResetUserTwoFactorPayload:
    """2FA reset result: the user id, plus a success flag."""

    success: bool
    user_id: str


@strawberry.type
class StorageTestResult:
    """Storage test result: whether the probe write/read/delete worked."""

    ok: bool
    backend: str
    detail: str | None


def _require_superuser(ctx: GraphQLContext) -> None:
    if not ctx.user.get("is_superuser"):
        raise _forbidden("Superuser required")


def _actor(ctx: GraphQLContext) -> str:
    return str(ctx.user.get("email") or ctx.user.get("id") or "")


async def resolve_update_admin_settings(
    info: Info[GraphQLContext, None], input: AdminSettingsInput
) -> AdminSettings:
    """Save deployment settings. REST twin: PATCH /admin/settings (superuser)."""
    ctx = info.context
    require_signed_in(ctx)
    _require_superuser(ctx)
    body = build_input(DeploymentPatch, set_fields(input))
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if not updates:
        raise _bad_input("No settings provided.")
    try:
        deployment.save_stored_settings(ctx.db, updates)
    except ValueError as exc:
        raise _bad_input(str(exc))
    _audit(ctx.db, "settings.updated", _actor(ctx), {"keys": sorted(updates)})
    return await resolve_admin_settings(info)


async def resolve_reset_user_two_factor(
    info: Info[GraphQLContext, None], user_id: str
) -> ResetUserTwoFactorPayload:
    """Clear a user's TOTP so they can sign in with just a password. REST twin: POST /admin/users/{id}/2fa/reset (superuser)."""
    ctx = info.context
    require_signed_in(ctx)
    _require_superuser(ctx)
    try:
        two_factor.reset_for_user(ctx.db, str(user_id))
    except two_factor.TwoFactorError as exc:
        raise map_service_error(exc)
    _audit(ctx.db, "settings.2fa_reset", _actor(ctx), {"user_id": str(user_id)})
    return ResetUserTwoFactorPayload(success=True, user_id=str(user_id))


async def resolve_update_storage_settings(
    info: Info[GraphQLContext, None], input: StorageSettingsInput
) -> StorageSettings:
    """Save object storage settings. REST twin: PATCH /admin/settings/storage (superuser)."""
    ctx = info.context
    require_signed_in(ctx)
    _require_superuser(ctx)
    body = build_input(StoragePatch, set_fields(input))
    updates: dict = {}
    for field, value in body.model_dump().items():
        if value is None:
            continue
        if field == "secret":
            updates["secret"] = value
        else:
            updates[_STORAGE_FIELD_MAP[field]] = value
    if not updates:
        raise _bad_input("No storage settings provided.")
    try:
        object_storage.save_storage_settings(ctx.db, updates)
    except ValueError as exc:
        raise _bad_input(str(exc))
    _audit(
        ctx.db,
        "settings.storage_updated",
        _actor(ctx),
        {"keys": sorted(updates)},
    )
    row = object_storage.public_storage_settings(ctx.db)
    return StorageSettings.from_row(row)


async def resolve_test_storage_settings(
    info: Info[GraphQLContext, None],
) -> StorageTestResult:
    """Probe the configured object backend end to end. REST twin: POST /admin/settings/storage/test (superuser)."""
    ctx = info.context
    require_signed_in(ctx)
    _require_superuser(ctx)
    result = object_storage.test_storage_connection(ctx.db)
    _audit(
        ctx.db,
        "settings.storage_tested",
        _actor(ctx),
        {"ok": result["ok"], "backend": result["backend"]},
    )
    return StorageTestResult(
        ok=bool(result.get("ok", False)),
        backend=str(result.get("backend") or ""),
        detail=result.get("detail"),
    )
