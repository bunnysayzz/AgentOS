"""Security utilities: password hashing, JWT creation and verification."""

from datetime import datetime, timedelta, timezone

from jose import JWTError, jwt
from passlib.context import CryptContext

from app.core.config import settings

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plain text password against a hashed password."""
    return pwd_context.verify(plain_password, hashed_password)


def hash_password(password: str) -> str:
    """Hash a plain text password."""
    return pwd_context.hash(password)


def create_access_token(
    subject: str,
    expires_delta: timedelta | None = None,
    session_id: str | None = None,
) -> str:
    """Create a JWT access token.

    ``session_id`` (when given) is stored as the ``sid`` claim, so the
    request path can check the server-side session is still live.
    """
    if expires_delta is None:
        expires_delta = timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)

    expire = datetime.now(timezone.utc) + expires_delta
    payload = {
        "sub": subject,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
        "type": "access",
    }
    if session_id:
        payload["sid"] = str(session_id)
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM, headers={"kid": settings.SECRET_KEY_KID or "current"})


def create_refresh_token(
    subject: str,
    expires_delta: timedelta | None = None,
    session_id: str | None = None,
) -> str:
    """Create a JWT refresh token.

    ``session_id`` (when given) is stored as the ``jti`` claim: the
    refresh token is bound to one server-side session row, so logout
    can revoke it by id.
    """
    if expires_delta is None:
        expires_delta = timedelta(days=settings.JWT_REFRESH_TOKEN_EXPIRE_DAYS)

    expire = datetime.now(timezone.utc) + expires_delta
    payload = {
        "sub": subject,
        "exp": expire,
        "iat": datetime.now(timezone.utc),
        "type": "refresh",
    }
    if session_id:
        payload["jti"] = str(session_id)
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.JWT_ALGORITHM, headers={"kid": settings.SECRET_KEY_KID or "current"})


def _jwt_keys_by_kid() -> dict[str, str]:
    keys = {(settings.SECRET_KEY_KID or "current"): settings.SECRET_KEY}
    previous = (settings.SECRET_KEY_PREVIOUS or "").strip()
    if previous:
        keys[settings.SECRET_KEY_PREVIOUS_KID or "previous"] = previous
    return keys


def decode_token(token: str) -> dict:
    """Decode and validate a JWT token.

    Rotation overlap (batch 12): new tokens carry the current kid,
    tokens signed with the previous key keep verifying while
    SECRET_KEY_PREVIOUS is set. A token with an unknown kid is
    refused; a legacy token with no kid tries current, then previous.
    """
    try:
        header = jwt.get_unverified_header(token)
    except JWTError:
        return {}
    keys = _jwt_keys_by_kid()
    kid = header.get("kid")
    if kid:
        key = keys.get(str(kid))
        if key is None:
            return {}
        candidates = [key]
    else:
        candidates = list(keys.values())
    for key in candidates:
        try:
            return jwt.decode(token, key, algorithms=[settings.JWT_ALGORITHM])
        except JWTError:
            continue
    return {}
