"""GraphQL query limits (PR 10).

Proves the hardening from ARCHITECTURE.md sections 11 and 12:

- a query nested past the depth cap is rejected with a clear error,
  and the heaviest real frontend document still passes;
- a query over the complexity budget is rejected with a clear error,
  and the per-operation cost estimate is logged with every request;
- ``/graphql`` has its own rate-limit scope, enforced by the
  middleware, returning 429 past the cap.

The depth cap is 10 and the complexity budget is 5000
(``app/graphql/limits.py``). Both were set from the real frontend:
the 29 documents in ``frontend/src/services/graphql.ts`` measure at
most depth 4 and complexity 1801 with the same estimator.
"""

import logging

import pytest
from graphql import parse
from httpx import AsyncClient

from app.core import rate_limit as rate_limit_module
from app.core.rate_limit import _limit_for, _scope, reset_rate_limits
from app.graphql.limits import (
    MAX_QUERY_COMPLEXITY,
    MAX_QUERY_DEPTH,
    estimate_operation_complexity,
)

# Four levels of childRuns nesting: depth 13, past the cap of 10.
TOO_DEEP_QUERY = """
query TooDeep {
  agentRun(workspaceId: "w", agentId: "a", runId: "r") {
    childRuns(first: 1) {
      edges {
        node {
          childRuns(first: 1) {
            edges {
              node {
                childRuns(first: 1) {
                  edges {
                    node {
                      childRuns(first: 1) {
                        edges { node { id } }
                      }
                    }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""

# Two nested first:100 connections: estimated cost is over 30000,
# far past the budget of 5000.
TOO_COMPLEX_QUERY = """
query TooComplex {
  agents(workspaceId: "w", first: 100) {
    edges {
      node {
        runs(first: 100) {
          edges { node { id } }
        }
      }
    }
  }
}
"""

# The real Agents list query the frontend ships (frontend/src/services/
# graphql.ts), with variables inlined. Depth 3, complexity 1501: it
# must keep passing under the caps.
REAL_AGENTS_QUERY = """
query Agents {
  agents(workspaceId: "%s", first: 100) {
    edges {
      node {
        id
        name
        description
        systemPrompt
        promptId
        promptVersion
        modelProvider
        modelName
        status
        toolIds
        config
        createdAt
        published
      }
    }
  }
}
"""


async def _gql(client: AsyncClient, query: str, headers: dict | None = None):
    resp = await client.post("/graphql", json={"query": query}, headers=headers or {})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _error_messages(body: dict) -> list[str]:
    return [e.get("message", "") for e in body.get("errors") or []]


class TestComplexityEstimator:
    def test_leaf_field_costs_one(self):
        assert estimate_operation_complexity(parse("{ ping }")) == {"anonymous": 1}

    def test_connection_multiplies_by_first(self):
        # agents: 1 + 2 * (edges: 1 + (node: 1 + id + name)) = 9.
        costs = estimate_operation_complexity(
            parse("query { agents(first: 2) { edges { node { id name } } } }")
        )
        assert costs == {"anonymous": 9}

    def test_connection_without_literal_uses_max_page(self):
        # No literal first: the estimator assumes the max page (100),
        # because the client can ask for that many rows at runtime.
        costs = estimate_operation_complexity(
            parse("query { agents { edges { node { id } } } }")
        )
        assert costs == {"anonymous": 1 + 100 * (1 + (1 + 1))}


class TestDepthCap:
    async def test_too_deep_query_rejected(self, client: AsyncClient):
        body = await _gql(client, TOO_DEEP_QUERY)
        messages = _error_messages(body)
        assert messages, body
        assert any(
            f"exceeds maximum operation depth of {MAX_QUERY_DEPTH}" in m
            for m in messages
        ), messages
        assert body.get("data") is None

    async def test_real_agents_query_passes(
        self, client: AsyncClient, test_workspace: dict, auth_headers: dict
    ):
        body = await _gql(
            client, REAL_AGENTS_QUERY % test_workspace["id"], auth_headers
        )
        assert "errors" not in body, body
        assert body["data"]["agents"]["edges"] == []


class TestComplexityBudget:
    async def test_too_complex_query_rejected(self, client: AsyncClient):
        body = await _gql(client, TOO_COMPLEX_QUERY)
        messages = _error_messages(body)
        assert messages, body
        assert any(
            f"exceeds maximum query complexity of {MAX_QUERY_COMPLEXITY}" in m
            for m in messages
        ), messages
        assert body.get("data") is None

    async def test_cost_estimate_logged(
        self, client: AsyncClient, caplog: pytest.LogCaptureFixture
    ):
        with caplog.at_level(logging.INFO, logger="app.graphql.limits"):
            body = await _gql(client, "{ ping }")
        assert "errors" not in body, body
        assert "graphql query cost operation=anonymous complexity=1" in caplog.text
        assert "graphql query depth operation=anonymous depth=0" in caplog.text


class TestGraphqlRateLimit:
    def test_scope(self):
        assert _scope("/graphql") == "graphql"
        assert _scope("/graphql/") == "graphql"
        assert _scope("/api/v1/auth/login") == "auth"
        assert _scope("/api/v1/agents") == "default"

    def test_limit_for_graphql(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(
            rate_limit_module.settings, "RATE_LIMIT_GRAPHQL_PER_MIN", 42
        )
        assert _limit_for("graphql") == 42
        assert _limit_for("default") == 300

    async def test_graphql_429_past_cap(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(rate_limit_module.settings, "RATE_LIMIT_GRAPHQL_PER_MIN", 2)
        reset_rate_limits()
        try:
            first = await client.post("/graphql", json={"query": "{ ping }"})
            second = await client.post("/graphql", json={"query": "{ ping }"})
            third = await client.post("/graphql", json={"query": "{ ping }"})
        finally:
            reset_rate_limits()
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        assert third.status_code == 429, third.text
        assert third.headers.get("Retry-After") == "60"
