"""Workspace schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

from app.core.enums import MembershipRole


def _normalize_role(value) -> MembershipRole:
    """Accept role values case-insensitively ("MEMBER", "Member", "member")."""
    if isinstance(value, str):
        return value.strip().lower()
    return value


class WorkspaceBase(BaseModel):
    name: str = Field(..., min_length=1, max_length=256)
    description: str | None = Field(None, max_length=2048)


class WorkspaceCreate(WorkspaceBase):
    slug: str | None = Field(None, max_length=128, pattern=r"^[a-z0-9-]+$")


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(None, max_length=256)
    description: str | None = Field(None, max_length=2048)
    settings: dict | None = None


class WorkspaceResponse(WorkspaceBase):
    id: UUID
    # Plain str, not UUID: in local mode the owner is the synthetic user
    # "local-user" (see app/api/deps.py); UUID strings are unaffected.
    owner_id: str
    created_at: datetime
    updated_at: datetime | None
    member_count: int = 0
    slug: str = Field("", max_length=128)
    # Current user's role in this workspace ("owner"/"admin"/"member"/"viewer")
    role: str | None = None
    # True for the one public demo workspace. The frontend uses it to show
    # the "Read-only demo" chip and treat a signed-in viewer without a
    # membership as a read-only guest, not a member.
    is_demo: bool = False
    # True for the owner's Personal workspace, the signed-in default.
    is_personal: bool = False

    model_config = {"from_attributes": True}


class WorkspaceStatsResponse(BaseModel):
    """Resource counts for one workspace, matching what the list pages show.

    The workspace overview cards used to hardcode "-" for agents/workflows/
    secrets (the page never fetched the numbers), so the demo workspace
    showed dashes next to content it actually had. Tool count uses the
    Tools-page definition (workspace + public tools).
    """

    agent_count: int = 0
    workflow_count: int = 0
    prompt_count: int = 0
    tool_count: int = 0
    artifact_count: int = 0
    secret_count: int = 0
    member_count: int = 0
    # Read-cache provenance (see app.services.read_cache): True when
    # this payload was served from cache (inside the TTL, or as the
    # last good one after a fresh fetch failed), with the ISO
    # timestamp of the fetch that produced it. Only a payload this
    # request just computed carries stale=False.
    stale: bool = False
    cached_at: str | None = None


class WorkspaceMemberResponse(BaseModel):
    id: UUID
    # Plain str, not UUID: local mode memberships carry user_id "local-user".
    user_id: str
    role: MembershipRole
    username: str = ""
    email: str = ""
    created_at: datetime
    # Last sign-in of the member account, so an admin can spot a
    # stale seat before removing it. None when never recorded.
    last_active_at: datetime | None = None

    model_config = {"from_attributes": True}


class WorkspaceMemberAdd(BaseModel):
    model_config = {"extra": "forbid"}

    user_id: UUID
    role: MembershipRole = MembershipRole.MEMBER
    # Required only when granting admin (owner-only, purpose-bound).
    reauth_token: str | None = Field(None, max_length=4096)

    @field_validator("role", mode="before")
    @classmethod
    def _role_case_insensitive(cls, value):
        return _normalize_role(value)


class WorkspaceMemberUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    role: MembershipRole
    reauth_token: str | None = Field(None, max_length=4096)

    @field_validator("role", mode="before")
    @classmethod
    def _role_case_insensitive(cls, value):
        return _normalize_role(value)
