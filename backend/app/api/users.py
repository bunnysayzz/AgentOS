"""User management API routes (Firestore-backed, Firebase auth).

Account deletion and data export are gated by
``account_security_service``: reauthentication for the specific
purpose, typed confirmation for deletion, a 7-day grace period with
session/API-key lock, and a single-use short-lived export token.
There is deliberately no one-call delete or export endpoint left, and
API keys can never use these routes.
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.deps import (
    current_api_key,
    get_current_active_user,
    get_current_user,
    require_superuser,
)
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.rate_limit import check_scoped_limit
from app.core.rows import UserRow
from app.core.security import decode_token
from app.schemas.user import (
    PasswordChange,
    UserListResponse,
    UserLookupResponse,
    UserResponse,
    UserUpdate,
)
from app.services import account_security_service, account_service, audit_service, auth_service

router = APIRouter(prefix="/users", tags=["Users"])


class ReauthCodeRequest(BaseModel):
    purpose: str = Field(..., max_length=16)


class ReauthVerifyRequest(BaseModel):
    purpose: str = Field(..., max_length=16)
    method: str = Field(..., max_length=32)
    password: str = Field("", max_length=512)
    code: str = Field("", max_length=64)
    firebase_id_token: str = Field("", max_length=8192)


class DeleteScheduleRequest(BaseModel):
    reauth_token: str = Field(..., max_length=4096)
    confirm_text: str = Field(..., max_length=64)
    confirm_email: str = Field(..., max_length=320)
    reason: str = Field("", max_length=500)


class CancelTokenRequest(BaseModel):
    user_id: str = Field(..., max_length=128)
    token: str = Field(..., max_length=256)


class ExportRequest(BaseModel):
    reauth_token: str = Field(..., max_length=4096)


def _require_signed_in_session() -> None:
    """API keys never delete or export an account, whatever the scope."""
    if current_api_key.get() is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="API keys cannot manage account deletion or export. Sign in instead.",
        )


def _rate_limit(user: UserRow, scope: str, limit: int) -> None:
    if not check_scoped_limit(f"acctsec:{scope}:{user['id']}", limit):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts. Wait a minute and try again.",
            headers={"Retry-After": "60"},
        )


def _security_error(exc: account_security_service.AccountSecurityError):
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("/me", response_model=UserResponse)
async def get_current_user_profile(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Get the current user's profile."""
    return current_user


@router.get("/me/security-status")
async def my_security_status(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Reauth methods this account has, plus any scheduled deletion."""
    _require_signed_in_session()
    return account_security_service.security_status(db, current_user)


@router.post("/me/reauth/code")
async def send_reauth_code(
    body: ReauthCodeRequest,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Email a 6-digit confirmation code (SMTP deployments only)."""
    _require_signed_in_session()
    _rate_limit(current_user, "code", 3)
    try:
        return await account_security_service.send_email_code(
            db, current_user, body.purpose
        )
    except account_security_service.AccountSecurityError as e:
        raise _security_error(e)


@router.post("/me/reauth/verify")
async def verify_reauth(
    body: ReauthVerifyRequest,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Confirm it is really the account holder, for one purpose.

    Methods: local password, TOTP/backup code, emailed code, or a
    Firebase ID token minted by a fresh reauthentication.
    """
    _require_signed_in_session()
    _rate_limit(current_user, "verify", 5)
    try:
        return await account_security_service.verify_reauth(
            db,
            current_user,
            body.purpose,
            body.method,
            password=body.password,
            code=body.code,
            firebase_id_token=body.firebase_id_token,
        )
    except account_security_service.AccountSecurityError as e:
        raise _security_error(e)


@router.post("/me/delete/schedule")
async def schedule_my_deletion(
    body: DeleteScheduleRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Schedule deletion after the grace period. Never immediate."""
    _require_signed_in_session()
    _rate_limit(current_user, "delete", 5)
    session_id = ""
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        try:
            session_id = str(decode_token(auth[7:]).get("sid") or "")
        except Exception:
            session_id = ""
    try:
        return await account_security_service.schedule_deletion(
            db,
            current_user,
            reauth_token=body.reauth_token,
            confirm_text=body.confirm_text,
            confirm_email=body.confirm_email,
            reason=body.reason,
            current_session_id=session_id,
        )
    except account_security_service.AccountSecurityError as e:
        raise _security_error(e)


@router.post("/me/delete/cancel")
async def cancel_my_deletion(
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Cancel a scheduled deletion during the grace period."""
    _require_signed_in_session()
    try:
        return await account_security_service.cancel_deletion(db, current_user)
    except account_security_service.AccountSecurityError as e:
        raise _security_error(e)


@router.post("/me/delete/cancel-token")
async def cancel_deletion_with_token(
    body: CancelTokenRequest,
    db: AnyDB = Depends(get_db),
):
    """Cancel via the emailed token, no session needed."""
    if not check_scoped_limit(f"acctsec:cancel-token:{body.user_id}", 5):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many attempts. Wait a minute and try again.",
        )
    try:
        return await account_security_service.cancel_deletion_with_token(
            db, body.user_id, body.token
        )
    except account_security_service.AccountSecurityError as e:
        raise _security_error(e)


@router.post("/me/export/request")
async def request_my_export(
    body: ExportRequest,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Trade a fresh export reauth for a single-use download token."""
    _require_signed_in_session()
    _rate_limit(current_user, "export", 5)
    try:
        return await account_security_service.issue_export_token(
            db, current_user, body.reauth_token
        )
    except account_security_service.AccountSecurityError as e:
        raise _security_error(e)


@router.get("/me/export/download")
async def download_my_export(
    token: str = Query(..., max_length=256),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Download the export once, with the single-use token. Secrets
    are redacted in the snapshot, never exported raw."""
    _require_signed_in_session()
    try:
        await account_security_service.consume_export_token(db, current_user, token)
    except account_security_service.AccountSecurityError as e:
        raise _security_error(e)
    data = await account_service.export_user_data(db, current_user)
    return JSONResponse(
        content=data,
        headers={
            "Content-Disposition": (
                f'attachment; filename="agentos-export-{current_user["id"]}.json"'
            )
        },
    )


@router.get("/me/export")
async def export_my_data_removed():
    """Removed: exports need reauth plus a single-use token now."""
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=(
            "Direct export is disabled. Confirm it is you in Settings, "
            "Profile, Danger Zone, then download with the one-time link."
        ),
    )


@router.delete("/me", status_code=status.HTTP_403_FORBIDDEN)
async def delete_my_account_removed():
    """Removed: one-call deletion was the vulnerability. Deletion now
    needs reauth, typed confirmation, and runs after a grace period
    via POST /users/me/delete/schedule."""
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail=(
            "One-call account deletion is disabled. Use Settings, "
            "Profile, Danger Zone: confirm it is you, type DELETE and "
            "your email, and deletion is scheduled with a grace period "
            "you can cancel in."
        ),
    )


@router.get("/lookup", response_model=UserLookupResponse)
async def lookup_user_by_email(
    email: str = Query(..., min_length=3),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Look up a user by email (used by the Add Member flow).

    Registered BEFORE /{user_id} so "lookup" is never captured as an id.
    Returns only a slim public profile (never is_superuser/login metadata)
    so the caller can add the person without copy-pasting raw UUIDs.
    """
    user = auth_service.get_user_by_email(db, email.strip().lower())
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No account found with that email")
    return UserLookupResponse(
        id=user["id"],
        email=user["email"],
        username=user.get("username") or "",
        full_name=user.get("full_name"),
        avatar_url=user.get("avatar_url"),
    )


@router.get("", response_model=UserListResponse)
@router.get("/", response_model=UserListResponse)
async def list_users(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """List all users (superuser only)."""
    users, total = auth_service.list_users(db, page=page, page_size=page_size)
    return UserListResponse(
        items=[UserResponse.model_validate(u) for u in users],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{user_id}", response_model=UserResponse)
async def get_user(
    user_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user),
):
    """Get a user by ID."""
    if current_user["id"] != str(user_id) and not current_user["is_superuser"]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    user = auth_service.get_user_by_id(db, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


@router.patch("/{user_id}", response_model=UserResponse)
async def update_user(
    user_id: str,
    user_in: UserUpdate,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_user),
):
    """Update a user profile."""
    if current_user["id"] != str(user_id) and not current_user["is_superuser"]:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")

    user = auth_service.get_user_by_id(db, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    updates = user_in.model_dump(exclude_unset=True)
    if updates.get("email"):
        existing = auth_service.get_user_by_email(db, updates["email"])
        if existing and existing["id"] != str(user_id):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A user with this email already exists",
            )

    updated = auth_service.update_user(db, user_id, updates)
    return updated


@router.post("/password", status_code=status.HTTP_400_BAD_REQUEST)
async def change_password(
    body: PasswordChange,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(get_current_active_user),
):
    """Password changes go through Firebase Auth (client-side), not the backend."""
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Passwords are managed by Firebase Auth - change it from the app's security settings.",
    )


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: str,
    db: AnyDB = Depends(get_db),
    current_user: UserRow = Depends(require_superuser),
):
    """Soft-delete a user (superuser only)."""
    user = auth_service.get_user_by_id(db, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    if user["id"] == current_user["id"]:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cannot delete yourself")

    auth_service.soft_delete_user(db, user_id)
    audit_service.record_security_event(
        db, "account.deleted_by_admin",
        user_id=str(current_user["id"]),
        resource_type="account", resource_id=str(user_id),
    )
    return None
