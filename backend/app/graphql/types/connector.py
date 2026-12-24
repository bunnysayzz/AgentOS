"""Connector GraphQL types.

Mirrors the REST catalog shape minus anything credential-shaped:
auth field definitions (labels and help text) are fine, credential
values never exist in these types at all.
"""

import strawberry
from strawberry.scalars import JSON


@strawberry.type
class ConnectorAction:
    name: str
    description: str
    write: bool
    params_schema: JSON | None

    @staticmethod
    def from_row(row: dict) -> "ConnectorAction":
        return ConnectorAction(
            name=str(row.get("name") or ""),
            description=str(row.get("description") or ""),
            write=bool(row.get("write")),
            params_schema=row.get("params_schema"),
        )


@strawberry.type
class ConnectorConnection:
    id: strawberry.ID
    name: str
    status: str
    health: str | None
    last_tested_at: str | None
    last_error: str | None
    tool_count: int
    auth_method: str
    account_label: str | None

    @staticmethod
    def from_row(row: dict) -> "ConnectorConnection":
        return ConnectorConnection(
            id=strawberry.ID(str(row.get("id"))),
            name=str(row.get("name") or ""),
            status=str(row.get("status") or "connected"),
            health=row.get("health"),
            last_tested_at=row.get("last_tested_at"),
            last_error=row.get("last_error"),
            tool_count=int(row.get("tool_count") or 0),
            auth_method=str(row.get("auth_method") or "byok"),
            account_label=row.get("account_label"),
        )


@strawberry.type
class Connector:
    id: str
    name: str
    description: str
    category: str
    auth_type: str
    connected: bool
    oauth_supported: bool
    oauth_configured: bool
    actions: list[ConnectorAction]
    connections: list[ConnectorConnection]

    @staticmethod
    def from_row(row: dict) -> "Connector":
        return Connector(
            id=str(row.get("id") or ""),
            name=str(row.get("name") or ""),
            description=str(row.get("description") or ""),
            category=str(row.get("category") or ""),
            auth_type=str(row.get("auth_type") or ""),
            connected=bool(row.get("connected")),
            oauth_supported=bool((row.get("oauth") or {}).get("supported")),
            oauth_configured=bool((row.get("oauth") or {}).get("configured")),
            actions=[
                ConnectorAction.from_row(a) for a in row.get("actions") or []
            ],
            connections=[
                ConnectorConnection.from_row(c)
                for c in row.get("connections") or []
            ],
        )


@strawberry.type
class ConnectorApproval:
    id: strawberry.ID
    connection_id: str | None
    connector_id: str | None
    action_name: str
    params: JSON | None
    status: str
    requested_by: str | None
    decided_by: str | None
    created_at: str | None
    expires_at: str | None
    decided_at: str | None
    result: JSON | None

    @staticmethod
    def from_row(row: dict) -> "ConnectorApproval":
        return ConnectorApproval(
            id=strawberry.ID(str(row.get("id"))),
            connection_id=row.get("connection_id"),
            connector_id=row.get("connector_id"),
            action_name=str(row.get("action_name") or ""),
            params=row.get("params"),
            status=str(row.get("status") or ""),
            requested_by=row.get("requested_by"),
            decided_by=row.get("decided_by"),
            created_at=row.get("created_at"),
            expires_at=row.get("expires_at"),
            decided_at=row.get("decided_at"),
            result=row.get("result"),
        )


@strawberry.type
class ConnectorActionResult:
    """Outcome of invokeConnectorAction.

    Read actions run at once: status ``completed`` or ``failed``
    with the sanitized result. Write actions never run from the
    API key that asked: status ``approval_required`` and an
    approval id to poll with connectorApproval.
    """

    ok: bool
    status: str
    result: JSON | None
    approval_id: strawberry.ID | None
    detail: str | None
