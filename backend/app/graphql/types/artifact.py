"""Artifact GraphQL type (PR 6).

Mirrors ``schemas/artifact.py`` ``ArtifactResponse`` field for
field, metadata only: content download stays on REST. The
``hasStoredBytes`` flag is filled in exactly as the REST
``_to_response`` helper does it: True only when real bytes were
stored in an object backend.
"""

from datetime import datetime, timezone

import strawberry
from strawberry.scalars import JSON

from app.graphql.pagination import CountedConnection
from app.graphql.types.common import parse_datetime


@strawberry.type
class Artifact:
    """One registered artifact, metadata only."""

    id: strawberry.ID
    workspace_id: strawberry.ID | None
    name: str
    content_type: str
    size_bytes: int
    checksum: str | None
    metadata: JSON | None
    version: int
    storage_backend: str | None
    run_id: str | None
    has_stored_bytes: bool
    created_at: datetime
    updated_at: datetime | None

    @staticmethod
    def from_row(row: dict) -> "Artifact":
        storage_backend = row.get("storage_backend")
        return Artifact(
            id=strawberry.ID(str(row.get("id") or "")),
            workspace_id=strawberry.ID(str(row.get("workspace_id")))
            if row.get("workspace_id")
            else None,
            name=str(row.get("name") or ""),
            content_type=str(row.get("content_type") or ""),
            size_bytes=int(row.get("size_bytes") or 0),
            checksum=row.get("checksum"),
            metadata=row.get("artifact_metadata")
            if row.get("artifact_metadata") is not None
            else row.get("metadata"),
            version=int(row.get("version") or 1),
            storage_backend=storage_backend,
            run_id=str(row["run_id"]) if row.get("run_id") else None,
            has_stored_bytes=bool(storage_backend)
            and (row.get("size_bytes") or 0) > 0,
            created_at=parse_datetime(row.get("created_at"))
            or datetime.now(timezone.utc),
            updated_at=parse_datetime(row.get("updated_at")),
        )


ArtifactConnection = CountedConnection[Artifact]
