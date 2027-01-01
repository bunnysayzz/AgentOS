"""Auth API routes.

Firebase Auth is the default: email/password signup and sign-in happen
client-side via Firebase Auth. This router exposes:

- ``POST /auth/firebase`` - exchange a Firebase ID token for the user profile
  (auto-creates the Firestore user on first sign-in).
- ``POST /auth/local/signup`` / ``POST /auth/local/signin`` - email/password
  auth against this server (bcrypt + local JWT). Only when local auth is
  enabled: no Firebase project configured, or first-admin (server) mode.
  This is what makes a Firebase-less deploy work for multi-user installs.
- ``GET /auth/sso/config`` / ``GET /auth/sso/login`` / ``GET
  /auth/sso/callback`` - generic OIDC single sign-on (any IdP that
  publishes a discovery document). First login creates (or links) the
  account by email; the callback redirects to the login page with a
  session token (or a 2FA challenge token).
- ``POST /auth/2fa/setup`` / ``verify-setup`` / ``disable`` /
  ``backup-codes/regenerate`` / ``GET /auth/2fa/status`` - TOTP
  enrolment for the signed-in user. ``POST /auth/2fa/challenge``
  trades a challenge token + code for a session token.
- ``GET /auth/me`` - current user profile.
- ``POST /auth/refresh`` - trade a refresh token for a fresh access
  token (rotates the refresh token). Local JWT sessions only.
- ``POST /auth/logout`` - revoke the current session server-side, so
  its refresh token stops working. ``POST /auth/logout-all`` revokes
  every session for the account (the way out when the session cap
  blocks a new sign-in).

Two-factor enforcement: every login path (local signin, Firebase
exchange, SSO callback) returns a 401 with
``{"code": "two_factor_required", "challenge_token": ...}`` instead of
a session token when the account has TOTP on, or when the instance
requires 2FA and the account has none enrolled yet (then
``setup_required`` is True and the challenge flow enrolls them).
Bearer-token checks refuse Firebase tokens from TOTP-enabled users,
so the challenge cannot be skipped by calling the API directly.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.api.deps import get_current_user, get_optional_user
from app.core.config import settings
from app.core.database import get_db
from app.core.db import AnyDB
from app.core.firebase import verify_firebase_token
from app.core.rate_limit import check_scoped_limit, client_ip
from app.core.rows import UserRow
from app.schemas.user import UserResponse
from app.services import audit_service, auth_service, email_service, session_service, two_factor
from app.services import sso as sso_service

router = APIRouter(prefix="/auth", tags=["Authentication"])


class FirebaseAuthRequest(BaseModel):
    id_token: str
    captcha_token: str | None = None


class LocalAuthRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=256)
    full_name: str | None = Field(default=None, max_length=128)
    captcha_token: str | None = None


class LocalAuthResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    user: UserResponse


class EmailTokenRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=512)


class PasswordResetRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)


class PasswordResetRedeemRequest(BaseModel):
    token: str = Field(..., min_length=1, max_length=512)
    new_password: str = Field(..., min_length=1, max_length=256)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(..., min_length=1)


class TwoFactorSetupRequest(BaseModel):
    # A challenge token from a login that needs 2FA enrolment, when the
    # caller is not signed in yet. Signed-in callers omit it.
    challenge_token: str | None = None


class TwoFactorVerifySetupRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=8)
    challenge_token: str | None = None


class TwoFactorDisableRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=10)


class TwoFactorRegenerateRequest(BaseModel):
    code: str = Field("", max_length=10)


class TwoFactorChallengeRequest(BaseModel):
    challenge_token: str
    code: str = Field(..., min_length=6, max_length=10)


def _audit_auth(db, action, user=None, request=None, method="", details=None):
    """One login-family audit row: who, how, from where. Never the
    password, token or code itself."""
    audit_service.record_security_event(
        db, action,
        user_id=str((user or {}).get("id") or "") or None,
        resource_type="account",
        resource_id=str((user or {}).get("id") or "") or None,
        details={"method": method, **(details or {})},
        ip_address=client_ip(request) if request else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )


def _require_local_auth() -> None:
    """Local auth is only live on Firebase-less or first-admin installs."""
    if not settings.local_auth_enabled:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Local email/password auth is not enabled on this instance: "
                "Firebase Auth is configured, so sign in with Firebase."
            ),
        )


async def _hosted_signup_finish(db, user: dict, was_new: bool) -> None:
    """Seed the Personal workspace after a hosted signup.

    Inert outside hosted mode and for existing users. A seed failure
    never fails signup: the account exists, the operator can reseed,
    and the error is logged server-side only.
    """
    if not was_new:
        return
    from app.core import deployment

    if not deployment.is_hosted_mode(db):
        return
    from app.services import hosted_caps

    if not hosted_caps.hosted_live(db):
        return
    try:
        from app.services import hosted_service

        await hosted_service.seed_hosted_personal(db, user)
    except Exception:  # noqa: BLE001 - signup must not fail on seed
        import logging

        logging.getLogger(__name__).warning(
            "Hosted Personal seed failed for %s", user.get("id"), exc_info=True
        )


def _local_token_response(
    db: AnyDB, user: dict, request: Request | None = None
) -> LocalAuthResponse:
    """Issue a session for a local login: access + refresh token.

    The session is a server-side row (see session_service), so logout
    can revoke it and the session cap / timeout are enforced by the
    backend. Raises 429 when the account already holds the maximum
    number of live sessions.
    """
    try:
        tokens = session_service.issue_session(
            db,
            str(user["id"]),
            user_agent=request.headers.get("user-agent") if request else None,
            ip=client_ip(request) if request else None,
        )
    except session_service.SessionCapError as e:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e)
        )
    return LocalAuthResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        user=user,
    )


def _two_factor_challenge(db: AnyDB, user: dict) -> None:
    """Raise a 401 challenge when this login needs a second factor.

    Returns (does not raise) when login can finish now. The detail is
    structured so the login page can show the code form (or the setup
    flow when the instance requires 2FA and the user has none).
    """
    decision = two_factor.login_2fa_decision(db, user)
    if decision is None:
        return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={
            "code": "two_factor_required",
            "challenge_token": two_factor.create_challenge_token(
                user["id"], setup_required=decision["setup_required"]
            ),
            "setup_required": decision["setup_required"],
        },
    )


def _challenge_user_id(
    body: TwoFactorSetupRequest | TwoFactorVerifySetupRequest, current_user: dict | None
) -> str:
    """Resolve the user for a 2FA setup call: signed-in user, or a challenge token."""
    if current_user is not None:
        return str(current_user["id"])
    token = (body.challenge_token or "").strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sign in first, or pass the challenge token from the login step.",
        )
    payload = two_factor.verify_challenge_token(token)
    if payload is None or not payload.get("setup_required"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That challenge has expired. Sign in again.",
        )
    return str(payload.get("sub") or "")


@router.post("/local/signup", response_model=LocalAuthResponse)
async def local_signup(
    body: LocalAuthRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Create a local account (first account on an empty install is admin)."""
    _require_local_auth()
    from app.core import deployment

    if deployment.is_hosted_mode(db):
        from app.services import hosted_service

        try:
            await hosted_service.verify_turnstile(
                body.captcha_token, client_ip(request)
            )
        except hosted_service.HostedError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    try:
        user = auth_service.create_local_user(
            db, body.email, body.password, full_name=body.full_name,
            signup_ip=client_ip(request),
        )
    except auth_service.UserAlreadyExistsError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except auth_service.RegistrationClosedError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))
    except auth_service.AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    _audit_auth(db, "auth.signup", user, request, "local")
    _audit_auth(db, "auth.login", user, request, "local")
    await _hosted_signup_finish(db, user, was_new=True)
    # A plain local signup starts unverified. When email is set up,
    # send the verification link right away. A mail failure never
    # fails the signup: the verify page can resend, and an admin can
    # copy a link by hand.
    if not user.get("is_verified") and email_service.email_enabled(db):
        try:
            await email_service.request_verify_email(db, user)
        except Exception:  # noqa: BLE001 - signup must not fail on mail
            pass
    return _local_token_response(db, user, request)


@router.post("/local/signin", response_model=LocalAuthResponse)
async def local_signin(
    body: LocalAuthRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Sign in with a local email/password, returns a local JWT.

    When the account has TOTP on (or the instance requires 2FA and the
    account has none), this answers 401 with a two-factor challenge
    instead of a token: the login page then asks for the code.
    """
    _require_local_auth()
    try:
        user = auth_service.authenticate_local_user(db, body.email, body.password)
    except auth_service.InvalidCredentialsError as e:
        _audit_auth(
            db, "auth.login_failed", None, request, "local",
            {"email": body.email.strip().lower()},
        )
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=e.message)
    except auth_service.AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    _two_factor_challenge(db, user)
    _audit_auth(db, "auth.login", user, request, "local")
    return _local_token_response(db, user, request)


@router.post("/firebase", response_model=UserResponse)
async def firebase_login(
    body: FirebaseAuthRequest, request: Request, db: AnyDB = Depends(get_db)
):
    """Exchange a Firebase ID token for the user profile (auto-register).

    When the account has TOTP on (or the instance requires 2FA and the
    account has none), this answers 401 with a two-factor challenge
    instead of the profile: the login page then asks for the code, and
    the challenge returns a local JWT to use as the session token.
    """
    try:
        claims = verify_firebase_token(body.id_token)
    except Exception:
        _audit_auth(db, "auth.login_failed", None, request, "firebase")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    was_new = auth_service.get_user_by_email(
        db, (claims.get("email") or "").strip().lower()
    ) is None
    # Captcha guards email signup on the hosted tier. A verified
    # Google account is the stronger proof and is exempt; an
    # unverified Firebase email claim is refused downstream anyway.
    from app.core import deployment as _deployment

    if (
        was_new
        and _deployment.is_hosted_mode(db)
        and not claims.get("email_verified")
    ):
        from app.services import hosted_service

        try:
            await hosted_service.verify_turnstile(
                body.captcha_token, client_ip(request)
            )
        except hosted_service.HostedError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    try:
        user = auth_service.get_or_create_user_from_firebase(
            db, claims, signup_ip=client_ip(request)
        )
    except auth_service.RegistrationClosedError as e:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(e),
        )
    except auth_service.AuthError as e:
        # Unverified email or a provider subject already bound to a
        # different account: the token is real, the claim is refused.
        raise HTTPException(status_code=e.status_code, detail=e.message)
    if user.get("hosted_suspended"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account is suspended by the operator.",
        )
    _two_factor_challenge(db, user)
    _audit_auth(db, "auth.login", user, request, "firebase")
    await _hosted_signup_finish(db, user, was_new=was_new)
    return user


# ─── Generic OIDC single sign-on ─────────────────────────────────────


@router.get("/sso/config")
async def sso_config(db: AnyDB = Depends(get_db)):
    """Public: is SSO on, and what should the login button say?"""
    config = sso_service.get_sso_config(db)
    return {
        "enabled": config["enabled"],
        "configured": config["configured"],
        "display_name": config["display_name"],
        "issuer_url": config["issuer_url"] if config["configured"] else "",
    }


def _callback_url(request: Request) -> str:
    """The IdP redirect URI for this deployment (same origin as the API)."""
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/v1/auth/sso/callback"


def _safe_frontend_origin(request: Request, origin: str | None) -> str:
    """Validate the origin the callback redirects back to.

    Only the API's own origin or a loopback dev origin (localhost /
    127.0.0.1) is allowed, so the callback can never be used to bounce
    a signed-in user to another site. Defaults to the API origin.
    """
    own_origin = str(request.base_url).rstrip("/")
    if not origin:
        return own_origin
    origin = origin.strip().rstrip("/")
    if origin == own_origin:
        return origin
    from urllib.parse import urlparse

    parsed = urlparse(origin)
    if (
        parsed.scheme in ("http", "https")
        and parsed.hostname in ("localhost", "127.0.0.1")
        and not parsed.path
    ):
        return origin
    return own_origin


@router.get("/sso/login")
async def sso_login(
    request: Request,
    next: str | None = None,
    frontend_origin: str | None = None,
    db: AnyDB = Depends(get_db),
):
    """Start an SSO login: redirect the browser to the IdP.

    ``frontend_origin`` is where the callback sends the browser
    afterwards (the SPA origin in dev, the API origin in prod). Only
    the API's own origin or a loopback dev origin is accepted.
    """
    try:
        url = await sso_service.build_login_url(
            db,
            _callback_url(request),
            next_path=next,
            frontend_origin=_safe_frontend_origin(request, frontend_origin),
        )
    except sso_service.SsoError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return RedirectResponse(url=url, status_code=status.HTTP_302_FOUND)


@router.get("/sso/callback")
async def sso_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    db: AnyDB = Depends(get_db),
):
    """Finish an SSO login: trade the code, redirect to the login page.

    Success redirects to ``/login?sso_token=<local JWT>`` (or
    ``?two_factor=<challenge token>`` when the account needs a second
    factor). Failure redirects to ``/login?sso_error=<message>``. The
    token rides in the URL once: the login page stores it and strips
    it from the address bar immediately.
    """
    from urllib.parse import urlencode

    # The frontend origin rides in the state row (validated at login
    # time); fall back to the API origin when the state is gone.
    stored_state = db.get(sso_service.SSO_STATES, state) if state else None
    origin = _safe_frontend_origin(
        request, (stored_state or {}).get("frontend_origin") or None
    )
    login_url = f"{origin}/login"

    def _fail(message: str) -> RedirectResponse:
        return RedirectResponse(
            url=f"{login_url}?{urlencode({'sso_error': message})}",
            status_code=status.HTTP_302_FOUND,
        )

    if error:
        return _fail(error_description or error)
    if not code or not state:
        return _fail("The SSO provider did not return a login code.")
    try:
        result = await sso_service.handle_callback(db, code, state)
    except sso_service.SsoError as e:
        return _fail(e.message)
    except auth_service.RegistrationClosedError as e:
        return _fail(str(e))
    except auth_service.AuthError as e:
        return _fail(e.message)
    user = result["user"]
    decision = two_factor.login_2fa_decision(db, user)
    next_path = result.get("next_path") or "/dashboard"
    if decision is not None:
        # The challenge token also stays out of the URL: it rides
        # in the one-time exchange payload instead.
        code = sso_service.create_exchange_code(db, {
            "user_id": str(user["id"]),
            "next_path": next_path,
            "two_factor_setup_required": bool(decision["setup_required"]),
            "two_factor": True,
        })
        return RedirectResponse(
            url=f"{login_url}?{urlencode({'sso_code': code})}",
            status_code=status.HTTP_302_FOUND,
        )
    _audit_auth(db, "auth.login", user, request, "sso")
    await _hosted_signup_finish(db, user, was_new=True)
    code = sso_service.create_exchange_code(db, {
        "user_id": str(user["id"]),
        "next_path": next_path,
    })
    return RedirectResponse(
        url=f"{login_url}?{urlencode({'sso_code': code})}",
        status_code=status.HTTP_302_FOUND,
    )


class SsoExchangeRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=256)


@router.post("/sso/exchange")
async def sso_exchange(
    body: SsoExchangeRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Trade the one-time SSO redirect code for a session (once).

    Session tokens never ride in a URL: the callback redirect
    carries only this short-lived single-use code.
    """
    payload = sso_service.consume_exchange_code(db, body.code)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That sign-in link has expired. Sign in again.",
        )
    user = auth_service.get_user_by_id(db, str(payload.get("user_id") or ""))
    if user is None or not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That sign-in link has expired. Sign in again.",
        )
    if payload.get("two_factor"):
        return {
            "two_factor": True,
            "setup_required": bool(payload.get("two_factor_setup_required")),
            "challenge_token": two_factor.create_challenge_token(
                user["id"],
                setup_required=bool(payload.get("two_factor_setup_required")),
            ),
            "next": payload.get("next_path") or "/dashboard",
        }
    try:
        tokens = session_service.issue_session(
            db, str(user["id"]),
            user_agent=request.headers.get("user-agent"),
            ip=client_ip(request),
        )
    except session_service.SessionCapError as e:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e))
    return {
        "access_token": tokens["access_token"],
        "refresh_token": tokens["refresh_token"],
        "user": user,
        "next": payload.get("next_path") or "/dashboard",
    }


# ─── Two-factor authentication (TOTP) ────────────────────────────────


@router.get("/2fa/status")
async def twofa_status(
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """2FA status for the signed-in user (no secrets in the response)."""
    from app.core import deployment

    status_info = two_factor.get_status(db, str(current_user["id"]))
    status_info["required_by_policy"] = bool(
        deployment.effective_values(db).get("require_2fa", False)
    )
    return status_info


@router.post("/2fa/setup")
async def twofa_setup(
    body: TwoFactorSetupRequest,
    current_user: UserRow | None = Depends(get_optional_user),
    db: AnyDB = Depends(get_db),
):
    """Start TOTP setup: returns the secret, otpauth URL and QR code.

    Signed-in users call this with their session token. A login that
    needs 2FA enrolment passes its challenge token instead (the login
    page shows the QR before the session exists).
    """
    user_id = _challenge_user_id(body, current_user)
    try:
        return two_factor.start_setup(db, user_id)
    except two_factor.TwoFactorError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)


@router.post("/2fa/verify-setup")
async def twofa_verify_setup(
    body: TwoFactorVerifySetupRequest,
    request: Request,
    current_user: UserRow | None = Depends(get_optional_user),
    db: AnyDB = Depends(get_db),
):
    """Confirm setup with a code from the authenticator; returns backup codes.

    When called with a login challenge token, the response also carries
    the session token: enrolment finishes the login in one step.
    """
    user_id = _challenge_user_id(body, current_user)
    try:
        codes = two_factor.verify_setup(db, user_id, body.code)
    except two_factor.TwoFactorError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    response: dict = {"backup_codes": codes}
    if body.challenge_token:
        # Login-time enrolment: the challenge token proves step one
        # passed, so the session starts now.
        payload = two_factor.verify_challenge_token(body.challenge_token)
        if payload and str(payload.get("sub") or "") == user_id:
            user = auth_service.get_user_by_id(db, user_id)
            if user is not None:
                try:
                    tokens = session_service.issue_session(
                        db,
                        str(user["id"]),
                        user_agent=request.headers.get("user-agent"),
                        ip=client_ip(request),
                    )
                except session_service.SessionCapError as e:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(e)
                    )
                response["access_token"] = tokens["access_token"]
                response["refresh_token"] = tokens["refresh_token"]
                response["user"] = user
    return response


@router.post("/2fa/disable")
async def twofa_disable(
    body: TwoFactorDisableRequest,
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Turn TOTP off (needs a current code or an unused backup code)."""
    try:
        two_factor.disable(db, str(current_user["id"]), body.code)
    except two_factor.TwoFactorError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return {"message": "Two-factor authentication is off for this account."}


@router.post("/2fa/backup-codes/regenerate")
async def twofa_regenerate_backup_codes(
    body: TwoFactorRegenerateRequest | None = None,
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Replace all backup codes (needs a current code, session only)."""
    try:
        codes = two_factor.regenerate_backup_codes(
            db, str(current_user["id"]), (body.code if body else "")
        )
    except two_factor.TwoFactorError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return {"backup_codes": codes}


@router.post("/2fa/challenge", response_model=LocalAuthResponse)
async def twofa_challenge(
    body: TwoFactorChallengeRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Second step of login: trade a challenge token + code for a session."""
    payload = two_factor.verify_challenge_token(body.challenge_token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That challenge has expired. Sign in again.",
        )
    if payload.get("setup_required"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account needs two-factor setup first, not a code.",
        )
    user_id = str(payload.get("sub") or "")
    user = auth_service.get_user_by_id(db, user_id)
    if user is None or not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That challenge has expired. Sign in again.",
        )
    if not two_factor.verify_challenge_code(db, user_id, body.code):
        _audit_auth(db, "auth.login_failed", user, request, "two_factor")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That code is not right. Check the authenticator and try again.",
        )
    _audit_auth(db, "auth.login", user, request, "two_factor")
    return _local_token_response(db, user, request)


# ─── Email verification and password reset (local accounts) ──────────
# Firebase and OIDC accounts trust the provider email_verified claim
# and reset through the provider, so these flows are local only.
# Redemption is POST only: a mail scanner prefetching the link with a
# GET can never burn the token.


def _email_rate_limit(request: Request, scope: str, limit: int) -> None:
    if not check_scoped_limit(
        f"email:{scope}:{client_ip(request)}", limit, window=3600.0
    ):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Wait a while and try again.",
        )


@router.post("/email/verify/request")
async def request_verify_email(
    request: Request,
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Resend the verification email for the signed in local account."""
    _email_rate_limit(request, "verify-request", 10)
    result = await email_service.request_verify_email(db, dict(current_user))
    if result.get("rate_limited"):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=result["error"]
        )
    if not result["ok"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=result["error"]
        )
    return {
        "message": result.get("message") or "Verification email sent.",
        "already_verified": bool(result.get("already_verified")),
    }


@router.post("/email/verify/redeem")
async def redeem_verify_email(
    body: EmailTokenRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Trade a verification token for a verified account. POST only."""
    _email_rate_limit(request, "verify-redeem", 20)
    try:
        user = email_service.redeem_verify_token(db, body.token)
    except email_service.EmailError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    _audit_auth(db, "auth.email_verified", user, request, "email_link")
    return {"message": "Email verified. You can sign in now.", "email": user.get("email")}


@router.post("/password-reset/request")
async def request_password_reset(
    body: PasswordResetRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Ask for a reset link.

    When email is on, the answer is the same whether the account
    exists or not, so this never reveals which emails are registered.
    When email is off, it says so plainly instead of faking a send:
    the admin can copy a reset link from Settings, Email.
    """
    _email_rate_limit(request, "reset-request", 10)
    if not settings.local_auth_enabled:
        return {
            "email_enabled": False,
            "message": (
                "Password reset is handled by your sign-in provider on "
                "this instance."
            ),
        }
    result = await email_service.request_password_reset(db, body.email)
    if not result["email_enabled"]:
        return {
            "email_enabled": False,
            "message": (
                "Password reset by email is not set up on this server. "
                "Ask your admin to copy a reset link for you."
            ),
        }
    return {
        "email_enabled": True,
        "message": (
            "If an account exists for that email, a reset link is on "
            "its way. It expires in 45 minutes."
        ),
    }


@router.post("/password-reset/redeem")
async def redeem_password_reset(
    body: PasswordResetRedeemRequest,
    request: Request,
    db: AnyDB = Depends(get_db),
):
    """Set a new password with a reset token. POST only, single use,
    every session revoked, and no auto login afterwards."""
    _email_rate_limit(request, "reset-redeem", 20)
    try:
        user = await email_service.redeem_reset_token(
            db, body.token, body.new_password
        )
    except email_service.EmailError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    _audit_auth(db, "auth.password_reset", user, request, "email_link")
    return {"message": "Password changed. Sign in with the new password."}


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: UserRow = Depends(get_current_user)):
    """Get the currently authenticated user's profile."""
    return current_user


@router.post("/refresh", response_model=LocalAuthResponse)
async def refresh(body: RefreshRequest, db: AnyDB = Depends(get_db)):
    """Trade a refresh token for a fresh access token.

    Rotates the refresh token: the one presented here is revoked as
    part of the trade, so replaying it afterwards fails. A revoked
    refresh token, or one past the session timeout, answers 401 and
    the user has to sign in again. Local JWT sessions only: Firebase
    ID tokens refresh through the Firebase SDK, not here.
    """
    try:
        tokens = session_service.refresh_session(db, body.refresh_token)
    except session_service.SessionError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e)
        )
    user = auth_service.get_user_by_id(db, str(tokens["user_id"] or ""))
    if user is None or not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="That session has ended. Sign in again.",
        )
    return LocalAuthResponse(
        access_token=tokens["access_token"],
        refresh_token=tokens["refresh_token"],
        user=user,
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    request: Request,
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Log out: revoke the current session server-side.

    The access token's session is revoked, so its refresh token stops
    working immediately, and the access token itself stops
    authenticating too (the request path checks the session row).
    Firebase ID tokens have no server-side session here, so for
    Firebase sign-ins this only clears the client session, as before.
    """
    auth_header = request.headers.get("authorization") or ""
    token = auth_header[7:] if auth_header.lower().startswith("bearer ") else ""
    if token:
        session_service.revoke_session_for_access_token(db, token)
    _audit_auth(db, "auth.logout", dict(current_user), request, "session")
    return None


@router.post("/logout-all")
async def logout_all(
    current_user: UserRow = Depends(get_current_user),
    db: AnyDB = Depends(get_db),
):
    """Log out everywhere: revoke every session for this account.

    The way back in when the session cap blocks a new sign-in.
    """
    revoked = session_service.revoke_all_sessions(db, str(current_user["id"]))
    _audit_auth(
        db, "auth.logout_all", dict(current_user), None, "session",
        {"revoked": revoked},
    )
    return {"revoked": revoked}
