"""User schemas."""

from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field, EmailStr, field_validator


# ─── User ─────────────────────────────────────────────────


class UserBase(BaseModel):
    email: EmailStr
    username: str = Field(..., max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    full_name: str | None = Field(None, max_length=128)


class UserCreate(UserBase):
    password: str = Field(..., min_length=8, max_length=128)


class UserUpdate(BaseModel):
    email: EmailStr | None = None
    full_name: str | None = Field(None, max_length=128)
    avatar_url: str | None = Field(None, max_length=512)


class UserResponse(UserBase):
    # Plain str (not UUID): local mode's synthetic user id is "local-user",
    # and UUID strings still validate as strings, so shared mode is
    # unaffected (ids serialize to strings in JSON either way).
    id: str
    # Plain str (not EmailStr): local mode's user email is
    # "local@agentos.local", whose .local TLD email-validator rejects.
    # Input schemas (UserCreate/UserUpdate) keep the strict EmailStr.
    email: str
    is_active: bool
    is_superuser: bool
    is_verified: bool
    # Two-factor auth is on for this account (TOTP enrolled and
    # verified). Defaults False so legacy docs without the field
    # validate. The secret itself never leaves the server.
    totp_enabled: bool = False
    avatar_url: str | None = None
    last_login_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None

    model_config = {"from_attributes": True}

    # Defense-in-depth: legacy Firestore docs may hold None where a bool is
    # expected. Coerce instead of failing validation (the service layer also
    # normalizes, this catches anything that slips through).
    @field_validator("is_active", "is_superuser", "is_verified", mode="before")
    @classmethod
    def _coerce_bool(cls, v):
        if v is None:
            return False
        if isinstance(v, str):
            return v.strip().lower() in ("1", "true", "yes", "on")
        return bool(v)

    @field_validator("avatar_url", "full_name", mode="before")
    @classmethod
    def _clean_optional_str(cls, v):
        if v is None:
            return None
        if isinstance(v, str) and v.strip().lower() in (
            "",
            "none",
            "null",
            "nan",
            "undefined",
        ):
            return None
        return v


class UserListResponse(BaseModel):
    items: list[UserResponse]
    total: int
    page: int
    page_size: int


class UserLookupResponse(BaseModel):
    """Slim public profile for the Add-Member lookup.

    Deliberately omits account metadata (is_superuser, is_verified,
    last_login_at, created_at) - the lookup is callable by any signed-in
    user, and only needs enough to identify + display the person.
    """

    id: str
    # Plain str, not EmailStr (response-only schema): local mode's user
    # email is "local@agentos.local", whose .local TLD email-validator
    # rejects. Input schemas keep the strict EmailStr.
    email: str
    username: str = Field("", max_length=64)
    full_name: str | None = None
    avatar_url: str | None = None


# ─── API Key ──────────────────────────────────────────────


class ApiKeyCreate(BaseModel):
    name: str = Field(..., max_length=128)
    scopes: list[str] | None = None
    expires_at: datetime | None = None

    @field_validator("scopes")
    @classmethod
    def _validate_scopes(cls, v):
        if v is None:
            return v
        allowed = {"read", "write", "admin"}
        bad = sorted(set(v) - allowed)
        if bad:
            raise ValueError(
                f"Unknown API key scope(s): {', '.join(bad)}. "
                "Use read, write, admin."
            )
        return list(dict.fromkeys(v))


class ApiKeyResponse(BaseModel):
    id: UUID
    name: str
    key_prefix: str
    is_active: bool
    scopes: str | None
    last_used_at: datetime | None
    expires_at: datetime | None
    created_at: datetime
    grace_expires_at: datetime | None = None
    rotated_from: str | None = None
    rotated_to: str | None = None

    model_config = {"from_attributes": True}


class ApiKeyCreatedResponse(ApiKeyResponse):
    """Includes the full key value (only returned on creation)."""

    full_key: str


# ─── Password Change ────────────────────────────────────────


class PasswordChange(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=8, max_length=128)
