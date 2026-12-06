"""GraphQL schema snapshot and endpoint smoke tests (PR 1).

The snapshot test is the drift alarm: any schema change fails until
the snapshot is regenerated and reviewed.
"""

from pathlib import Path

import pytest
from httpx import AsyncClient

from app.core.config import settings
from app.graphql.schema import schema

SNAPSHOT = Path(__file__).parent / "snapshots" / "schema.graphql"


def test_schema_snapshot_matches_committed_file():
    assert str(schema).strip() == SNAPSHOT.read_text().strip()


async def test_graphql_ping_answers(client: AsyncClient):
    resp = await client.post("/graphql", json={"query": "{ ping }"})
    assert resp.status_code == 200
    assert resp.json() == {"data": {"ping": "pong"}}


async def test_graphql_query_via_get(client: AsyncClient):
    resp = await client.get("/graphql", params={"query": "{ ping }"})
    assert resp.status_code == 200
    assert resp.json() == {"data": {"ping": "pong"}}


@pytest.mark.skipif(settings.DEBUG, reason="introspection is allowed when DEBUG is on")
async def test_introspection_blocked_in_production(client: AsyncClient):
    resp = await client.post(
        "/graphql", json={"query": "{ __schema { types { name } } }"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body.get("data") is None
    assert body.get("errors"), "introspection must error, not answer"
