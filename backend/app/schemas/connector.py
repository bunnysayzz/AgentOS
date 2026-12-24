"""Connector API schemas.

Credential values only ever travel inbound (ConnectRequest). No
response schema has a credentials field, so a stored secret cannot
be serialized back by accident.
"""

from typing import Any

from pydantic import BaseModel, Field


class ConnectRequest(BaseModel):
    name: str | None = Field(None, max_length=256)
    credentials: dict[str, str] = Field(default_factory=dict)


class ActionRequest(BaseModel):
    params: dict[str, Any] = Field(default_factory=dict)
    # Explicit approval for a write action run directly by a member.
    # The UI sends this only after a confirm dialog.
    approved: bool = False


class ConnectionResponse(BaseModel):
    id: str
    connector_id: str
    workspace_id: str
    name: str
    status: str
    health: str = "unknown"
    auth_method: str = "byok"
    account_label: str | None = None
    owner_user_id: str | None = None
    token_expires_at: str | None = None
    last_tested_at: str | None = None
    last_error: str | None = None
    created_at: str
    updated_at: str | None = None


class TestResponse(BaseModel):
    ok: bool
    detail: str


class ActionResponse(BaseModel):
    ok: bool
    result: Any = None
    # Human-readable failure summary on ok=false (mirrors
    # result.error); None on success.
    detail: str | None = None


class OAuthAppRequest(BaseModel):
    """Host OAuth app from Settings. Secret travels inbound only."""

    client_id: str = Field(..., max_length=512)
    client_secret: str = Field(..., max_length=1024)
