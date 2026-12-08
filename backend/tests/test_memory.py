"""Memory Engine integration tests: CRUD, session scoping, search, consolidation."""


class TestMemoryCRUD:
    async def test_store_and_list_memory(self, client, auth_headers, test_workspace):
        created = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/memory",
            json={"role": "user", "content": "Remember this fact", "session_id": "s1"},
            headers=auth_headers,
        )
        assert created.status_code == 201
        assert created.json()["content"] == "Remember this fact"

        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory", headers=auth_headers
        )
        assert listing.status_code == 200
        assert len(listing.json()) == 1

    async def test_session_scoped_memory(self, client, auth_headers, test_workspace):
        for sid, content in [("s1", "first"), ("s1", "second"), ("s2", "other")]:
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/memory",
                json={"role": "user", "content": content, "session_id": sid},
                headers=auth_headers,
            )
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions/s1",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        contents = [e["content"] for e in resp.json()]
        assert "first" in contents and "second" in contents and "other" not in contents


class TestMemorySearch:
    async def test_keyword_search(self, client, auth_headers, test_workspace):
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/memory",
            json={"role": "user", "content": "deployment config for kubernetes", "session_id": "s1"},
            headers=auth_headers,
        )
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/memory",
            json={"role": "user", "content": "shopping list: milk and eggs", "session_id": "s1"},
            headers=auth_headers,
        )
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/search",
            params={"q": "kubernetes"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        results = resp.json()
        assert len(results) == 1
        assert "kubernetes" in results[0]["content"]

    async def test_search_respects_workspace_scope(self, client, auth_headers, second_user, test_workspace):
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/memory",
            json={"role": "user", "content": "secret keyword alpha", "session_id": "s1"},
            headers=auth_headers,
        )
        other_ws = (
            await client.post("/api/v1/workspaces/", json={"name": "Other"}, headers=second_user["auth_headers"])
        ).json()
        resp = await client.get(
            f"/api/v1/workspaces/{other_ws['id']}/memory/search",
            params={"q": "alpha"},
            headers=second_user["auth_headers"],
        )
        assert resp.status_code == 200
        assert resp.json() == []


class TestMemoryLifecycle:
    async def test_clear_session(self, client, auth_headers, test_workspace):
        for content in ["a", "b", "c"]:
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/memory",
                json={"role": "user", "content": content, "session_id": "clear-me"},
                headers=auth_headers,
            )
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions/clear-me",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 3
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions/clear-me",
            headers=auth_headers,
        )
        assert listing.json() == []

    async def test_delete_single_entry(self, client, auth_headers, test_workspace):
        entry = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/memory",
                json={"role": "user", "content": "delete me", "session_id": "s1"},
                headers=auth_headers,
            )
        ).json()
        resp = await client.delete(f"/api/v1/memory/{entry['id']}", headers=auth_headers)
        assert resp.status_code == 204
        resp = await client.get(f"/api/v1/memory/{entry['id']}", headers=auth_headers)
        assert resp.status_code == 404

    async def test_consolidation_trims_oldest(self, client, auth_headers, test_workspace):
        for i in range(12):
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/memory",
                json={"role": "user", "content": f"entry-{i}", "session_id": "consol"},
                headers=auth_headers,
            )
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/consolidate",
            params={"session_id": "consol", "max_entries": 10},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["consolidated"] == 2
        listing = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions/consol",
            headers=auth_headers,
        )
        remaining = [e["content"] for e in listing.json()]
        assert len(remaining) == 10
        assert "entry-0" not in remaining  # oldest trimmed
        assert "entry-11" in remaining  # newest kept


class TestMemorySessionList:
    async def test_lists_sessions_with_counts_and_preview(self, client, auth_headers, test_workspace):
        for sid, content in [("s1", "first question"), ("s1", "second question"), ("s2", "other chat")]:
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/memory",
                json={"role": "user", "content": content, "session_id": sid},
                headers=auth_headers,
            )
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        sessions = resp.json()
        assert len(sessions) == 2
        by_id = {s["session_id"]: s for s in sessions}
        assert by_id["s1"]["entry_count"] == 2
        assert by_id["s1"]["preview"] == "first question"
        assert by_id["s2"]["entry_count"] == 1
        assert by_id["s2"]["preview"] == "other chat"
        # Most recently active session first.
        assert sessions[0]["session_id"] == "s2"

    async def test_session_list_empty_workspace(self, client, auth_headers, test_workspace):
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json() == []


class TestMemoryAccessControl:
    async def test_other_user_cannot_read_or_delete_entry_by_id(
        self, client, auth_headers, second_user, test_workspace
    ):
        entry = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/memory",
                json={"role": "user", "content": "private fact", "session_id": "s1"},
                headers=auth_headers,
            )
        ).json()
        other_headers = second_user["auth_headers"]
        resp = await client.get(f"/api/v1/memory/{entry['id']}", headers=other_headers)
        assert resp.status_code == 404
        resp = await client.delete(f"/api/v1/memory/{entry['id']}", headers=other_headers)
        assert resp.status_code == 404
        # Still there for the owner: the refused delete changed nothing.
        resp = await client.get(f"/api/v1/memory/{entry['id']}", headers=auth_headers)
        assert resp.status_code == 200
        assert resp.json()["content"] == "private fact"

    async def test_session_endpoints_are_workspace_scoped(
        self, client, auth_headers, second_user, test_workspace
    ):
        # Same session id in two workspaces: neither side sees the other.
        await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/memory",
            json={"role": "user", "content": "ws1 entry", "session_id": "shared"},
            headers=auth_headers,
        )
        other_ws = (
            await client.post(
                "/api/v1/workspaces/", json={"name": "Other"},
                headers=second_user["auth_headers"],
            )
        ).json()
        await client.post(
            f"/api/v1/workspaces/{other_ws['id']}/memory",
            json={"role": "user", "content": "ws2 entry", "session_id": "shared"},
            headers=second_user["auth_headers"],
        )
        resp = await client.get(
            f"/api/v1/workspaces/{other_ws['id']}/memory/sessions/shared",
            headers=second_user["auth_headers"],
        )
        assert [e["content"] for e in resp.json()] == ["ws2 entry"]
        # Clearing in ws1 leaves ws2 alone.
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions/shared",
            headers=auth_headers,
        )
        assert resp.json()["deleted"] == 1
        resp = await client.get(
            f"/api/v1/workspaces/{other_ws['id']}/memory/sessions/shared",
            headers=second_user["auth_headers"],
        )
        assert [e["content"] for e in resp.json()] == ["ws2 entry"]

    async def test_search_ranks_unrated_entries_last(
        self, client, auth_headers, test_workspace, db_session
    ):
        from app.services import memory_service

        ids = []
        for content in ["alpha one", "alpha two", "alpha three"]:
            entry = (
                await client.post(
                    f"/api/v1/workspaces/{test_workspace['id']}/memory",
                    json={"role": "user", "content": content, "session_id": "s1"},
                    headers=auth_headers,
                )
            ).json()
            ids.append(entry["id"])
        # Middle importance on the first, low on the second, unrated third.
        await memory_service.update_importance(db_session, ids[0], 0.5)
        await memory_service.update_importance(db_session, ids[1], 0.1)
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/search",
            params={"q": "alpha"},
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert [e["content"] for e in resp.json()] == [
            "alpha one",
            "alpha two",
            "alpha three",
        ]



class TestAgentDeleteKeepsWorkspaceMemory:
    async def test_delete_agent_keeps_session_memory(self, client, auth_headers, test_workspace):
        # Deleting an agent used to hard-delete every memory row it
        # wrote, so the session vanished with it. Memory is workspace
        # data: the session and its entries must survive the agent.
        agent = (
            await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/agents/",
                json={"name": "Memory Agent", "model_name": "gpt-4o"},
                headers=auth_headers,
            )
        ).json()
        for content in ["first fact", "second fact"]:
            resp = await client.post(
                f"/api/v1/workspaces/{test_workspace['id']}/memory",
                params={"agent_id": agent["id"]},
                json={"role": "user", "content": content, "session_id": "keep-me"},
                headers=auth_headers,
            )
            assert resp.status_code == 201
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/agents/{agent['id']}",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["deleted"] is True
        assert resp.json()["affected_workflows"] == []
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        sessions = resp.json()
        assert len(sessions) == 1
        assert sessions[0]["session_id"] == "keep-me"
        assert sessions[0]["entry_count"] == 2
        resp = await client.get(
            f"/api/v1/workspaces/{test_workspace['id']}/memory/sessions/keep-me",
            headers=auth_headers,
        )
        assert [e["content"] for e in resp.json()] == ["first fact", "second fact"]
