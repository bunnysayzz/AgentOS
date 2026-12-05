"""Curated MCP marketplace: best open-source servers, seed refresh.

The seed list is the researched best list (verified 2026-12-06). A stale
catalog must refresh on the next read, and admin-added rows must survive.
"""

import pytest

from app.core.db import FirestoreDB
from app.services import mcp_service

ARCHIVED_PACKAGES = [
    "@modelcontextprotocol/server-github",
    "@modelcontextprotocol/server-postgres",
    "@modelcontextprotocol/server-brave-search",
    "@modelcontextprotocol/server-slack",
    "@modelcontextprotocol/server-sqlite",
]


class TestCuratedMarketplace:
    def test_seed_has_eleven_verified_entries(self):
        assert len(mcp_service.MCP_MARKETPLACE) == 11
        ids = {e["id"] for e in mcp_service.MCP_MARKETPLACE}
        assert ids == {
            "filesystem", "fetch", "git", "memory", "sequential-thinking",
            "time", "github", "slack", "playwright", "firecrawl", "dbhub",
        }

    def test_every_entry_has_a_way_to_add_it(self):
        for entry in mcp_service.MCP_MARKETPLACE:
            if entry.get("url"):
                assert entry["transport"] in ("streamable-http", "sse")
                assert entry["url"].startswith("https://")
            else:
                assert entry["command"], entry["id"]
                assert entry["args"], entry["id"]
            assert entry["homepage"].startswith("https://github.com/")
            assert entry["tools"], entry["id"]

    def test_no_archived_reference_packages(self):
        blob = " ".join(" ".join(e["args"]) for e in mcp_service.MCP_MARKETPLACE)
        for pkg in ARCHIVED_PACKAGES:
            assert pkg not in blob, pkg

    def test_github_uses_the_official_remote_server(self):
        gh = next(e for e in mcp_service.MCP_MARKETPLACE if e["id"] == "github")
        assert gh["url"] == "https://api.githubcopilot.com/mcp/"
        assert gh["transport"] == "streamable-http"
        assert gh["auth_type"] == "bearer"
        assert "search_repositories" in gh["tools"]

    def test_seed_refreshes_stale_curated_rows(self, db_session: FirestoreDB):
        # Simulate the old catalog: a stale github row with the archived
        # package and no url/tools fields.
        db_session.set(
            mcp_service.MCP_MARKETPLACE_COLLECTION,
            "github",
            {
                "id": "github",
                "name": "GitHub",
                "description": "stale",
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-github"],
                "env_vars": ["GITHUB_PERSONAL_ACCESS_TOKEN"],
                "homepage": "https://github.com/modelcontextprotocol/servers/tree/main/src/github",
                "category": "Developer Tools",
            },
        )
        items = mcp_service.list_marketplace(db_session)
        assert len(items) == 11
        gh = next(i for i in items if i["id"] == "github")
        assert gh["url"] == "https://api.githubcopilot.com/mcp/"
        assert gh["tools"], "stale row was not refreshed with the tool list"
        assert "@modelcontextprotocol/server-github" not in " ".join(gh["args"])

    def test_seed_leaves_admin_added_rows_alone(self, db_session: FirestoreDB):
        mcp_service.add_marketplace_entry(
            db_session,
            {"id": "my-server", "name": "Mine", "description": "custom"},
        )
        items = mcp_service.list_marketplace(db_session)
        assert len(items) == 12
        mine = next(i for i in items if i["id"] == "my-server")
        assert mine["description"] == "custom"
        # A second read does not touch it either.
        items = mcp_service.list_marketplace(db_session)
        mine = next(i for i in items if i["id"] == "my-server")
        assert mine["description"] == "custom"

    def test_seed_is_a_noop_when_nothing_changed(self, db_session: FirestoreDB):
        mcp_service.list_marketplace(db_session)
        assert mcp_service.seed_marketplace(db_session) == 0
