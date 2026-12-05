"""Auth API routes.

Firebase Auth is the default: email/password signup and sign-in happen
client-side via Firebase Auth. This router exposes:

- ``POST /auth/firebase`` - exchange a Firebase ID token for the user profile
  (auto-creates the Firestore user on first sign-in).
- ``POST /auth/local/signup`` / ``POST /auth/local/signin`` - email/password
  auth against this server (bcrypt + local JWT). Only when local auth is
  enabled: no Firebase project configured, or first-admin (server) mode.
  This is what makes a Firebase-less deploy work for multi-user installs.
- ``GET /auth/me`` - current user profile.
- ``POST /auth/logout`` - no-op (client clears its own session).
"""

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field

from app.core.config import settings
from app.core.db import AnyDB
from app.core.database import get_db
from app.core.firebase import verify_firebase_token
from app.core.security import create_access_token
from app.api.deps import get_current_user
from app.schemas.user import UserResponse
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["Authentication"])


class FirebaseAuthRequest(BaseModel):
    id_token: str


class LocalAuthRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=256)
    full_name: str | None = Field(default=None, max_length=128)


class LocalAuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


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


def _local_token_response(user: dict) -> LocalAuthResponse:
    return LocalAuthResponse(
        access_token=create_access_token(subject=user["id"]),
        user=user,
    )


@router.post("/local/signup", response_model=LocalAuthResponse)
async def local_signup(body: LocalAuthRequest, db: AnyDB = Depends(get_db)):
    """Create a local account (first account on an empty install is admin)."""
    _require_local_auth()
    try:
        user = auth_service.create_local_user(
            db, body.email, body.password, full_name=body.full_name
        )
    except auth_service.UserAlreadyExistsError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    except auth_service.RegistrationClosedError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(e))
    except auth_service.AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return _local_token_response(user)


@router.post("/local/signin", response_model=LocalAuthResponse)
async def local_signin(body: LocalAuthRequest, db: AnyDB = Depends(get_db)):
    """Sign in with a local email/password, returns a local JWT."""
    _require_local_auth()
    try:
        user = auth_service.authenticate_local_user(db, body.email, body.password)
    except auth_service.InvalidCredentialsError as e:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=e.message)
    except auth_service.AuthError as e:
        raise HTTPException(status_code=e.status_code, detail=e.message)
    return _local_token_response(user)


@router.post("/firebase", response_model=UserResponse)
async def firebase_login(body: FirebaseAuthRequest, db: AnyDB = Depends(get_db)):
    """Exchange a Firebase ID token for the user profile (auto-register)."""
    try:
        claims = verify_firebase_token(body.id_token)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )
    try:
        return auth_service.get_or_create_user_from_firebase(db, claims)
    except auth_service.RegistrationClosedError as e:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(e),
        )


@router.get("/me", response_model=UserResponse)
async def get_me(current_user: dict = Depends(get_current_user)):
    """Get the currently authenticated user's profile."""
    return current_user


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(current_user: dict = Depends(get_current_user)):
    """Logout (client-side token invalidation)."""
    return None
