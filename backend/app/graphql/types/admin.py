"""Setup, admin settings, storage settings, demo workspace, SSO and
2FA GraphQL types (PR 6).

SetupStatus mirrors ``api/admin.py`` ``setup_status`` (the public
flags plus the setup state). AdminSettings mirrors
``get_settings``: the per-key settings map stays a JSON scalar
because the value shapes vary by key, and the audit list is typed.
StorageSettings mirrors
``object_storage.public_storage_settings``: the secret key is never
returned, only whether one is configured. DemoWorkspace mirrors
``demo_service.demo_workspace_summary``. SsoConfig mirrors
``api/auth.py`` ``sso_config`` and TwoFactorStatus mirrors
``two_factor.get_status`` plus the policy flag.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON

from app.graphql.pagination import CountedConnection
from app.graphql.types.common import parse_datetime


@strawberry.type
class SetupStatus:
    """First-run setup state and deployment posture (public)."""

    mode: str
    auth_mode: str
    storage_backend: str
    local_auth_available: bool
    firebase_configured: bool
    registration_open: bool
    guest_enabled: bool
    demo_enabled: bool
    gallery_public: bool
    default_provider: str | None
    default_model: str | None
    password_min_length: int
    session_timeout_hours: int
    max_sessions_per_user: int
    instance_name: str | None
    instance_tagline: str | None
    sso_enabled: bool
    sso_configured: bool
    require_2fa: bool
    email_enabled: bool
    setup_required: bool
    setup_available: bool
    setup_completed: bool
    setup_token_required: bool

    @staticmethod
    def from_row(row: dict) -> "SetupStatus":
        return SetupStatus(
            mode=str(row.get("mode") or ""),
            auth_mode=str(row.get("auth_mode") or ""),
            storage_backend=str(row.get("storage_backend") or ""),
            local_auth_available=bool(row.get("local_auth_available", False)),
            firebase_configured=bool(row.get("firebase_configured", False)),
            registration_open=bool(row.get("registration_open", False)),
            guest_enabled=bool(row.get("guest_enabled", False)),
            demo_enabled=bool(row.get("demo_enabled", False)),
            gallery_public=bool(row.get("gallery_public", False)),
            default_provider=row.get("default_provider"),
            default_model=row.get("default_model"),
            password_min_length=int(row.get("password_min_length") or 0),
            session_timeout_hours=int(row.get("session_timeout_hours") or 0),
            max_sessions_per_user=int(row.get("max_sessions_per_user") or 0),
            instance_name=row.get("instance_name"),
            instance_tagline=row.get("instance_tagline"),
            sso_enabled=bool(row.get("sso_enabled", False)),
            sso_configured=bool(row.get("sso_configured", False)),
            require_2fa=bool(row.get("require_2fa", False)),
            email_enabled=bool(row.get("email_enabled", False)),
            setup_required=bool(row.get("setup_required", False)),
            setup_available=bool(row.get("setup_available", False)),
            setup_completed=bool(row.get("setup_completed", False)),
            setup_token_required=bool(row.get("setup_token_required", False)),
        )


@strawberry.type
class AdminAuditEntry:
    """One admin settings audit row."""

    action: str | None
    actor: str | None
    at: datetime | None
    detail: JSON | None

    @staticmethod
    def from_row(row: dict) -> "AdminAuditEntry":
        return AdminAuditEntry(
            action=row.get("action"),
            actor=row.get("actor"),
            at=parse_datetime(row.get("at")),
            detail=row.get("detail"),
        )


@strawberry.type
class AdminSettings:
    """Every deployment setting with value, source and locked flag."""

    mode: str
    mode_source: str
    mode_change_note: str
    auth_mode: str
    storage_backend: str
    persistent_config: bool
    setup_completed: bool
    admin_email: str | None
    settings: JSON | None
    audit: list[AdminAuditEntry]

    @staticmethod
    def from_row(row: dict) -> "AdminSettings":
        return AdminSettings(
            mode=str(row.get("mode") or ""),
            mode_source=str(row.get("mode_source") or ""),
            mode_change_note=str(row.get("mode_change_note") or ""),
            auth_mode=str(row.get("auth_mode") or ""),
            storage_backend=str(row.get("storage_backend") or ""),
            persistent_config=bool(row.get("persistent_config", False)),
            setup_completed=bool(row.get("setup_completed", False)),
            admin_email=row.get("admin_email"),
            settings=row.get("settings"),
            audit=[AdminAuditEntry.from_row(a) for a in (row.get("audit") or [])],
        )


@strawberry.type
class StorageSettings:
    """Object storage config. The secret key is never returned."""

    provider: str
    endpoint_url: str | None
    bucket: str | None
    region: str | None
    access_key_id: str | None
    addressing_style: str | None
    key_prefix: str | None
    secret_configured: bool
    secret_source: str
    sources: JSON | None
    locked: JSON | None

    @staticmethod
    def from_row(row: dict) -> "StorageSettings":
        return StorageSettings(
            provider=str(row.get("provider") or ""),
            endpoint_url=row.get("endpoint_url"),
            bucket=row.get("bucket"),
            region=row.get("region"),
            access_key_id=row.get("access_key_id"),
            addressing_style=row.get("addressing_style"),
            key_prefix=row.get("key_prefix"),
            secret_configured=bool(row.get("secret_configured", False)),
            secret_source=str(row.get("secret_source") or "none"),
            sources=row.get("sources"),
            locked=row.get("locked"),
        )


@strawberry.type
class EmailSettings:
    """Email config. The password is write only, never returned."""

    status: str
    configured: bool
    enabled: bool
    source: str
    env_state: str
    read_only: bool
    demo_suppressed: bool
    provider: str
    host: str | None
    port: int
    username: str | None
    from_name: str | None
    from_address: str | None
    tls_mode: str
    public_url: str | None
    password_set: bool
    missing: list[str]
    warnings: list[str]
    last_test_at: str | None
    last_test_ok: bool | None
    last_test_error: str | None
    presets: JSON | None

    @staticmethod
    def from_row(row: dict) -> "EmailSettings":
        return EmailSettings(
            status=str(row.get("status") or "off"),
            configured=bool(row.get("configured", False)),
            enabled=bool(row.get("enabled", False)),
            source=str(row.get("source") or "none"),
            env_state=str(row.get("env_state") or "none"),
            read_only=bool(row.get("read_only", False)),
            demo_suppressed=bool(row.get("demo_suppressed", False)),
            provider=str(row.get("provider") or "custom"),
            host=row.get("host"),
            port=int(row.get("port") or 587),
            username=row.get("username"),
            from_name=row.get("from_name"),
            from_address=row.get("from_address"),
            tls_mode=str(row.get("tls_mode") or "starttls"),
            public_url=row.get("public_url"),
            password_set=bool(row.get("password_set", False)),
            missing=list(row.get("missing") or []),
            warnings=list(row.get("warnings") or []),
            last_test_at=row.get("last_test_at"),
            last_test_ok=row.get("last_test_ok"),
            last_test_error=row.get("last_test_error"),
            presets=row.get("presets"),
        )


@strawberry.type
class DemoWorkspaceCounts:
    """Resource counts for the demo workspace."""

    agents: int
    workflows: int
    prompts: int
    tools: int
    memory_entries: int
    artifacts: int

    @staticmethod
    def from_row(row: dict) -> "DemoWorkspaceCounts":
        return DemoWorkspaceCounts(
            agents=int(row.get("agents") or 0),
            workflows=int(row.get("workflows") or 0),
            prompts=int(row.get("prompts") or 0),
            tools=int(row.get("tools") or 0),
            memory_entries=int(row.get("memory_entries") or 0),
            artifacts=int(row.get("artifacts") or 0),
        )


@strawberry.type
class DemoPublishedAgent:
    """One published demo agent in the summary."""

    id: strawberry.ID
    name: str | None
    description: str | None
    model_provider: str | None
    model_name: str | None

    @staticmethod
    def from_row(row: dict) -> "DemoPublishedAgent":
        return DemoPublishedAgent(
            id=strawberry.ID(str(row.get("id") or "")),
            name=row.get("name"),
            description=row.get("description"),
            model_provider=row.get("model_provider"),
            model_name=row.get("model_name"),
        )


@strawberry.type
class DemoWorkspace:
    """The public demo workspace summary, guest-readable."""

    id: strawberry.ID
    name: str
    slug: str
    description: str | None
    is_demo: bool
    counts: DemoWorkspaceCounts
    published_agents: list[DemoPublishedAgent]

    @staticmethod
    def from_row(row: dict) -> "DemoWorkspace":
        return DemoWorkspace(
            id=strawberry.ID(str(row.get("id") or "")),
            name=str(row.get("name") or ""),
            slug=str(row.get("slug") or ""),
            description=row.get("description"),
            is_demo=bool(row.get("is_demo", True)),
            counts=DemoWorkspaceCounts.from_row(row.get("counts") or {}),
            published_agents=[
                DemoPublishedAgent.from_row(a)
                for a in (row.get("published_agents") or [])
            ],
        )


@strawberry.type
class SsoConfig:
    """SSO posture: is it on, and what should the login button say?"""

    enabled: bool
    configured: bool
    display_name: str
    issuer_url: str

    @staticmethod
    def from_row(row: dict) -> "SsoConfig":
        return SsoConfig(
            enabled=bool(row.get("enabled", False)),
            configured=bool(row.get("configured", False)),
            display_name=str(row.get("display_name") or "SSO"),
            issuer_url=str(row.get("issuer_url") or ""),
        )


@strawberry.type
class TwoFactorStatus:
    """2FA status for the signed-in user (no secrets in it)."""

    enabled: bool
    enrolled: bool
    backup_codes_remaining: int
    required_by_policy: bool

    @staticmethod
    def from_row(row: dict) -> "TwoFactorStatus":
        return TwoFactorStatus(
            enabled=bool(row.get("enabled", False)),
            enrolled=bool(row.get("enrolled", False)),
            backup_codes_remaining=int(row.get("backup_codes_remaining") or 0),
            required_by_policy=bool(row.get("required_by_policy", False)),
        )


def _user_created_at(value) -> datetime:
    return parse_datetime(value) or datetime.now(timezone.utc)


@strawberry.type
class User:
    """The current user, mirroring ``schemas/user.py`` UserResponse.

    No password fields anywhere: the hash, the TOTP secret and the
    backup codes are stripped by ``auth_service.normalize_user``
    before a user dict ever reaches a schema.
    """

    id: str
    email: str
    username: str
    full_name: str | None
    is_active: bool
    is_superuser: bool
    is_verified: bool
    totp_enabled: bool
    avatar_url: str | None
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_dict(user: dict) -> "User":
        return User(
            id=str(user.get("id") or ""),
            email=str(user.get("email") or ""),
            username=str(user.get("username") or ""),
            full_name=user.get("full_name"),
            is_active=bool(user.get("is_active", False)),
            is_superuser=bool(user.get("is_superuser", False)),
            is_verified=bool(user.get("is_verified", False)),
            totp_enabled=bool(user.get("totp_enabled", False)),
            avatar_url=user.get("avatar_url"),
            last_login_at=parse_datetime(user.get("last_login_at")),
            created_at=_user_created_at(user.get("created_at")),
            updated_at=parse_datetime(user.get("updated_at")),
        )


UserConnection = CountedConnection[User]
