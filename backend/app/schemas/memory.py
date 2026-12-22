"""Memory schemas."""

from datetime import datetime
from uuid import UUID
from pydantic import BaseModel, Field


class MemoryEntryCreate(BaseModel):
    role: str = Field("user", max_length=32)
    content: str = Field(..., min_length=1)
    metadata: dict | None = None
    memory_type: str = Field("conversation", max_length=32)
    session_id: str | None = Field(None, max_length=128)
    # Pinned entries are constraints/facts the user marked keep-forever:
    # consolidation and session clear never delete them.
    pinned: bool = False


class MemoryEntryUpdate(BaseModel):
    content: str | None = Field(None, min_length=1)
    pinned: bool | None = None
    importance_score: float | None = Field(None, ge=0, le=1)
    # Memory inbox decision: approve a proposed entry so agents can
    # recall it, or reject it so search never returns it.
    review_status: str | None = Field(None, pattern="^(approved|rejected|pending)$")


class MemorySearchQuery(BaseModel):
    query: str = Field(..., min_length=1)
    memory_type: str | None = None
    session_id: str | None = None
    agent_id: str | None = None
    limit: int = Field(10, ge=1, le=100)


class MemorySessionSummary(BaseModel):
    session_id: str
    entry_count: int
    first_created_at: datetime | None = None
    last_created_at: datetime | None = None
    agent_ids: list[str] = []
    preview: str | None = None


class MemoryEntryResponse(BaseModel):
    id: UUID
    workspace_id: UUID | None
    agent_id: UUID | None
    session_id: str | None
    role: str
    content: str
    memory_type: str
    importance_score: float | None
    pinned: bool = False
    review_status: str = "approved"
    # Temporal memory: when this fact held true. valid_to set means
    # a newer fact superseded it; history stays, search defaults to
    # currently valid facts only.
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    superseded_by: UUID | None = None
    supersedes: UUID | None = None
    edited_at: datetime | None = None
    metadata: dict | None = Field(None, validation_alias="entry_metadata")
    created_at: datetime

    model_config = {"from_attributes": True}
