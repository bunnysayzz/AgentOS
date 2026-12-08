"""Built-in tools v2 tests (PR 2): upgraded web search (Tavily, then
Exa, then DuckDuckGo), web extract, GitHub search, and write-code, each with an
interconnection test that binds the tool to an agent, runs the agent,
and asserts the tool was called and the result came back.

Everything runs against the in-memory FakeFirestore with a stubbed
httpx client; no real LLM or network call is made.
"""

import base64
import json
from typing import ClassVar

import httpx
import pytest

from app.core.db import FirestoreDB, now_iso
from app.core.enums import AgentStatus
from app.schemas.agent import AgentCreate
from app.schemas.secret import SecretCreate
from app.schemas.workspace import WorkspaceCreate
from app.services import (
    agent_runtime,
    agent_service,
    artifact_service,
    builtin_tools,
    demo_service,
    run_store,
    secret_service,
    tool_service,
    workspace_service,
)

# ─── Fake httpx client (per-URL canned responses, optional failures) ──


class _FakeResp:
    def __init__(self, status_code=200, payload=None, text="", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text or ""
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no JSON body")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=None, response=self
            )


class FakeSearchClient:
    """httpx.AsyncClient stand-in for the search executors."""

    calls: ClassVar[list] = []
    fail_hosts: ClassVar[set] = set()
    status_overrides: ClassVar[dict] = {}
    empty_hosts: ClassVar[set] = set()

    def __init__(self, *args, **kwargs):
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def request(self, method, url, **kwargs):
        host = url.split("/")[2]
        self.calls.append({
            "method": method,
            "url": url,
            "headers": dict(kwargs.get("headers") or {}),
            "json": kwargs.get("json"),
            "params": kwargs.get("params"),
        })
        FakeSearchClient.calls.append(self.calls[-1])
        if host in FakeSearchClient.fail_hosts:
            raise httpx.ConnectError(f"cannot reach {host}", request=None)
        status = FakeSearchClient.status_overrides.get(host, 200)
        text = "" if status == 200 else "API rate limit exceeded"
        params = kwargs.get("params") or {}
        headers: dict = {}
        if "api.github.com" in url:
            # GitHub answers search with 30/min authenticated, 10/min
            # without a token; the reset is fixed so tests can assert it.
            authed = "Authorization" in (kwargs.get("headers") or {})
            headers = {
                "x-ratelimit-limit": "30" if authed else "10",
                "x-ratelimit-remaining": "29" if authed else "9",
                "x-ratelimit-reset": "1893456000",
            }
        if "nope.py" in url:
            status = 404
        if host in FakeSearchClient.empty_hosts:
            payload = {"results": []}
        elif "tavily.com/extract" in url:
            payload = {"results": [
                {"url": "https://example.com/page", "title": "Page Title",
                 "raw_content": "tavily page text"},
            ]}
        elif "tavily.com" in url:
            payload = {"results": [
                {"title": "Tavily Hit", "url": "https://example.com/t", "content": "tavily snippet"},
                {"title": "Tavily Two", "url": "https://example.com/t2", "content": "second hit"},
            ]}
        elif "exa.ai/contents" in url:
            payload = {"results": [
                {"url": "https://example.com/page", "title": "Page Title",
                 "text": "exa page text"},
            ]}
        elif "exa.ai" in url:
            payload = {"results": [
                {"title": "Exa Hit", "url": "https://example.com/e", "text": "exa snippet"},
                {"title": "Exa Two", "url": "https://example.com/e2", "text": "second exa hit"},
            ]}
        elif "duckduckgo.com" in url:
            payload = {
                "AbstractText": "ddg abstract",
                "Heading": "DDG",
                "AbstractURL": "https://example.com/d",
                "RelatedTopics": [
                    {"Text": "related one", "FirstURL": "https://example.com/r"},
                ],
            }
        elif "api.github.com/search/repositories" in url:
            payload = {
                "total_count": 2,
                "incomplete_results": params.get("q") == "slow",
                "items": [
                    {"full_name": "octo/repo", "html_url": "https://github.com/octo/repo",
                     "description": "a repo", "stargazers_count": 42},
                ],
            }
        elif "api.github.com/search/issues" in url:
            payload = {"total_count": 1, "items": [
                {"title": "a bug", "html_url": "https://github.com/octo/repo/issues/1",
                 "state": "open", "repository_url": "https://api.github.com/repos/octo/repo"},
            ]}
        elif "api.github.com/search/code" in url:
            payload = {"total_count": 1, "items": [
                {"name": "x.py", "path": "src/x.py",
                 "repository": {"full_name": "octo/repo"},
                 "html_url": "https://github.com/octo/repo/blob/main/src/x.py",
                 "text_matches": [{"fragment": "def run_tool(...)"}]},
            ]}
        elif "api.github.com/repos/octo/repo/contents/src/x.py" in url:
            payload = {
                "type": "file", "name": "x.py", "path": "src/x.py", "size": 11,
                "encoding": "base64",
                "content": base64.b64encode(b"print('hi')\n").decode(),
            }
        elif "api.github.com/repos/octo/repo/contents/src" in url:
            payload = [
                {"type": "file", "name": "x.py", "path": "src/x.py", "size": 11},
                {"type": "dir", "name": "sub", "path": "src/sub", "size": 0},
            ]
        else:
            payload = {}
        return _FakeResp(status, payload, text, headers)

    async def get(self, url, **kwargs):
        return await self.request("GET", url, **kwargs)

    async def post(self, url, **kwargs):
        return await self.request("POST", url, **kwargs)


@pytest.fixture(autouse=True)
def _reset_fake(monkeypatch):
    FakeSearchClient.calls = []
    FakeSearchClient.fail_hosts = set()
    FakeSearchClient.status_overrides = {}
    FakeSearchClient.empty_hosts = set()
    builtin_tools.reset_search_budgets()
    monkeypatch.setattr(httpx, "AsyncClient", FakeSearchClient)
    yield


@pytest.fixture
async def ws(db_session: FirestoreDB, test_user: dict):
    return await workspace_service.create_workspace(
        db_session,
        WorkspaceCreate(name="Builtin Tools WS", description="builtin-tools v2 tests"),
        owner=test_user,
    )


async def _set_secret(db_session, ws_id, slug, value):
    return await secret_service.create_secret(
        db_session, str(ws_id), SecretCreate(name=slug, slug=slug, value=value)
    )


def _ctx(db_session, ws):
    return {"db": db_session, "workspace_id": str(ws["id"])}


# ─── Web search: provider chain ─────────────────────────────────────


class TestWebSearchChain:
    async def test_tavily_first_when_key_present(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        assert out["data"]["provider"] == "tavily"
        assert out["data"]["results"][0]["title"] == "Tavily Hit"
        assert out["data"]["results"][0]["snippet"] == "tavily snippet"
        assert FakeSearchClient.calls[0]["url"] == "https://api.tavily.com/search"
        assert FakeSearchClient.calls[0]["json"]["api_key"] == "tvly-test"

    async def test_tavily_failure_falls_through_to_exa(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        await _set_secret(db_session, ws["id"], "EXA_API_KEY", "exa-test")
        FakeSearchClient.fail_hosts = {"api.tavily.com"}
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        assert out["data"]["provider"] == "exa"
        assert out["data"]["results"][0]["snippet"] == "exa snippet"
        exa_call = next(c for c in FakeSearchClient.calls if "exa.ai" in c["url"])
        assert exa_call["headers"]["x-api-key"] == "exa-test"

    async def test_tavily_empty_results_fall_through_to_exa(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        await _set_secret(db_session, ws["id"], "EXA_API_KEY", "exa-test")
        FakeSearchClient.empty_hosts = {"api.tavily.com"}
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        assert out["data"]["provider"] == "exa"

    async def test_tavily_quota_is_a_quota_error_not_a_fallback(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        FakeSearchClient.status_overrides = {"api.tavily.com": 429}
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is False
        assert out.get("quota_exhausted") is True
        assert out.get("retryable") is not True
        assert "quota" in out["error"].lower()
        assert all("duckduckgo.com" not in c["url"] for c in FakeSearchClient.calls)

    async def test_both_providers_quota_reports_the_last_one(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        await _set_secret(db_session, ws["id"], "EXA_API_KEY", "exa-test")
        FakeSearchClient.status_overrides = {"api.tavily.com": 429, "api.exa.ai": 429}
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is False
        assert out.get("quota_exhausted") is True
        assert "Exa" in out["error"]

    async def test_provider_exa_pinned_uses_exa_only(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        await _set_secret(db_session, ws["id"], "EXA_API_KEY", "exa-test")
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion", "provider": "exa"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["provider"] == "exa"
        assert all("tavily.com" not in c["url"] for c in FakeSearchClient.calls)

    async def test_provider_tavily_without_key_names_the_secret(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion", "provider": "tavily"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "TAVILY_API_KEY" in out["error"]
        assert FakeSearchClient.calls == []

    async def test_search_depth_advanced_reaches_tavily(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion", "search_depth": "advanced"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert FakeSearchClient.calls[0]["json"]["search_depth"] == "advanced"

    async def test_bad_provider_errors(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion", "provider": "brave"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False

    async def test_no_keys_falls_back_to_duckduckgo(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is True
        assert out["data"]["provider"] == "duckduckgo"
        assert out["data"]["results"][0]["snippet"] == "ddg abstract"
        assert all("duckduckgo.com" in c["url"] for c in FakeSearchClient.calls)

    async def test_all_providers_down_is_retryable(self, db_session, ws):
        FakeSearchClient.fail_hosts = {"api.duckduckgo.com"}
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is False
        assert out.get("retryable") is True
        assert "web search failed" in out["error"]

    async def test_empty_query_errors(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "  "}, db=db_session, workspace_id=str(ws["id"])
        )
        assert out["ok"] is False


# ─── Web extract ────────────────────────────────────────────────────


class TestWebExtract:
    async def test_extract_via_tavily(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        out = await builtin_tools.execute_builtin(
            {"slug": "web-extract"}, {"url": "https://example.com/page"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["provider"] == "tavily"
        assert out["data"]["text"] == "tavily page text"
        assert out["data"]["url"] == "https://example.com/page"
        assert FakeSearchClient.calls[0]["url"] == "https://api.tavily.com/extract"

    async def test_extract_falls_through_to_exa(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        await _set_secret(db_session, ws["id"], "EXA_API_KEY", "exa-test")
        FakeSearchClient.fail_hosts = {"api.tavily.com"}
        out = await builtin_tools.execute_builtin(
            {"slug": "web-extract"}, {"url": "https://example.com/page"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["provider"] == "exa"
        assert out["data"]["text"] == "exa page text"

    async def test_extract_without_keys_names_both_secrets(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "web-extract"}, {"url": "https://example.com/page"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "TAVILY_API_KEY" in out["error"]
        assert "EXA_API_KEY" in out["error"]
        assert FakeSearchClient.calls == []

    async def test_extract_quota_is_a_quota_error(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        FakeSearchClient.status_overrides = {"api.tavily.com": 429}
        out = await builtin_tools.execute_builtin(
            {"slug": "web-extract"}, {"url": "https://example.com/page"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert out.get("quota_exhausted") is True

    async def test_extract_rejects_non_http_url(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "web-extract"}, {"url": "ftp://example.com/page"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert FakeSearchClient.calls == []


# ─── Per-run search budget ──────────────────────────────────────────


class TestSearchBudget:
    async def test_five_searches_then_blocked(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        run_id = "run-budget-1"
        for _ in range(5):
            out = await builtin_tools.execute_builtin(
                {"slug": "web-search"}, {"query": "fusion"},
                db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
            )
            assert out["ok"] is True
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"},
            db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
        )
        assert out["ok"] is False
        assert out.get("budget_exceeded") is True
        assert "5 searches" in out["error"]
        assert len(FakeSearchClient.calls) == 5

    async def test_extract_counts_toward_the_same_budget(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        run_id = "run-budget-2"
        for _ in range(4):
            out = await builtin_tools.execute_builtin(
                {"slug": "web-search"}, {"query": "fusion"},
                db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
            )
            assert out["ok"] is True
        out = await builtin_tools.execute_builtin(
            {"slug": "web-extract"}, {"url": "https://example.com/page"},
            db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
        )
        assert out["ok"] is True
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"},
            db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
        )
        assert out["ok"] is False
        assert out.get("budget_exceeded") is True

    async def test_budget_is_per_run(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        for _ in range(5):
            out = await builtin_tools.execute_builtin(
                {"slug": "web-search"}, {"query": "fusion"},
                db=db_session, workspace_id=str(ws["id"]), execution_id="run-a",
            )
            assert out["ok"] is True
        out = await builtin_tools.execute_builtin(
            {"slug": "web-search"}, {"query": "fusion"},
            db=db_session, workspace_id=str(ws["id"]), execution_id="run-b",
        )
        assert out["ok"] is True


# ─── GitHub search ────────────────────────────────────────────────


class TestGithubSearch:
    async def test_repos_search_needs_no_token(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "agent framework", "kind": "repositories"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["kind"] == "repositories"
        assert out["data"]["total_count"] == 2
        assert out["data"]["items"][0]["name"] == "octo/repo"
        assert out["data"]["items"][0]["stars"] == 42
        assert "Authorization" not in FakeSearchClient.calls[0]["headers"]

    async def test_issues_search(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "crash on start", "kind": "issues"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["items"][0]["repository"] == "octo/repo"
        assert out["data"]["items"][0]["state"] == "open"

    async def test_code_search_without_token_names_the_secret(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "def run_tool", "kind": "code"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "GITHUB_TOKEN" in out["error"]
        assert FakeSearchClient.calls == []

    async def test_code_search_with_token_sends_bearer(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-test")
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "def run_tool", "kind": "code"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["items"][0]["path"] == "src/x.py"
        assert FakeSearchClient.calls[0]["headers"]["Authorization"] == "Bearer ghp-test"

    async def test_rate_limit_says_so_plainly(self, db_session, ws):
        FakeSearchClient.status_overrides = {"api.github.com": 403}
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "agent framework"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "rate limit" in out["error"].lower()

    async def test_bad_kind_errors(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "x", "kind": "users"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False

    async def test_query_too_long_errors_without_calling(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "x" * 257},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "256" in out["error"]
        assert FakeSearchClient.calls == []

    async def test_query_too_many_operators_errors(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "a AND b OR c NOT d AND e OR f AND g"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "5" in out["error"]
        assert FakeSearchClient.calls == []

    async def test_code_search_qualifiers_only_errors(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-test")
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "repo:octo/repo language:python", "kind": "code"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "search term" in out["error"]
        assert FakeSearchClient.calls == []

    async def test_sort_param_reaches_github(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "agent framework", "kind": "repositories", "sort": "stars"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert FakeSearchClient.calls[0]["params"]["sort"] == "stars"
        assert FakeSearchClient.calls[0]["params"]["order"] == "desc"

    async def test_bad_sort_errors(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "agent framework", "kind": "repositories", "sort": "indexed"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert FakeSearchClient.calls == []

    async def test_code_search_includes_text_matches(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-test")
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "def run_tool", "kind": "code"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["items"][0]["matches"] == ["def run_tool(...)"]
        assert "text-match" in FakeSearchClient.calls[0]["headers"]["Accept"]

    async def test_incomplete_results_flagged(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "slow", "kind": "repositories"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert "partial" in out["data"]["note"]

    async def test_422_says_no_access(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-test")
        FakeSearchClient.status_overrides = {"api.github.com": 422}
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "def run_tool repo:private/repo", "kind": "code"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "no access" in out["error"]

    async def test_403_names_the_reset_time(self, db_session, ws):
        FakeSearchClient.status_overrides = {"api.github.com": 403}
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "agent framework"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert out.get("rate_limited") is True
        assert "resets at" in out["error"]
        assert out["reset_at"] == "2030-01-01T00:00:00+00:00"

    async def test_code_budget_three_per_run(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-test")
        run_id = "run-gh-code-1"
        for _ in range(3):
            out = await builtin_tools.execute_builtin(
                {"slug": "github-search"},
                {"query": "def run_tool", "kind": "code"},
                db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
            )
            assert out["ok"] is True
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "def run_tool", "kind": "code"},
            db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
        )
        assert out["ok"] is False
        assert out.get("budget_exceeded") is True
        assert "3 code searches" in out["error"]
        assert len(FakeSearchClient.calls) == 3

    async def test_repo_search_does_not_spend_the_code_budget(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-test")
        run_id = "run-gh-code-2"
        for _ in range(3):
            out = await builtin_tools.execute_builtin(
                {"slug": "github-search"},
                {"query": "def run_tool", "kind": "code"},
                db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
            )
            assert out["ok"] is True
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"query": "agent framework", "kind": "repositories"},
            db=db_session, workspace_id=str(ws["id"]), execution_id=run_id,
        )
        assert out["ok"] is True


# ─── GitHub file contents ───────────────────────────────────────


class TestGithubFileContents:
    async def test_reads_a_file_without_a_token(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"kind": "file_contents", "repository": "octo/repo", "path": "src/x.py"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["type"] == "file"
        assert out["data"]["content"] == "print('hi')\n"
        assert out["data"]["truncated"] is False
        assert "Authorization" not in FakeSearchClient.calls[0]["headers"]

    async def test_lists_a_directory(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"kind": "file_contents", "repository": "octo/repo", "path": "src"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["type"] == "directory"
        assert [e["name"] for e in out["data"]["entries"]] == ["x.py", "sub"]

    async def test_missing_path_is_plain(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "github-search"},
            {"kind": "file_contents", "repository": "octo/repo", "path": "src/nope.py"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "No file or folder" in out["error"]

    async def test_bad_repository_and_dotdot_rejected(self, db_session, ws):
        for params in (
            {"kind": "file_contents", "repository": "not-a-repo", "path": "src/x.py"},
            {"kind": "file_contents", "repository": "octo/repo", "path": "../x.py"},
            {"kind": "file_contents", "repository": "octo/repo", "path": ""},
        ):
            out = await builtin_tools.execute_builtin(
                {"slug": "github-search"}, params,
                db=db_session, workspace_id=str(ws["id"]),
            )
            assert out["ok"] is False, params
        assert FakeSearchClient.calls == []


# ─── GitHub connection test ─────────────────────────────────────


class TestGithubConnection:
    async def test_with_token_reports_quota(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-test")
        out = await builtin_tools.test_github_connection(db_session, str(ws["id"]))
        assert out["ok"] is True
        assert out["data"]["authenticated"] is True
        assert out["data"]["search_per_minute"] == 30
        assert out["data"]["remaining"] == 29
        assert out["data"]["reset_at"] == "2030-01-01T00:00:00+00:00"
        assert out["data"]["code_search_per_minute"] == 10
        assert FakeSearchClient.calls[0]["headers"]["Authorization"] == "Bearer ghp-test"

    async def test_without_token_reports_public_quota(self, db_session, ws):
        out = await builtin_tools.test_github_connection(db_session, str(ws["id"]))
        assert out["ok"] is True
        assert out["data"]["authenticated"] is False
        assert out["data"]["search_per_minute"] == 10

    async def test_rejected_token_says_so(self, db_session, ws):
        await _set_secret(db_session, ws["id"], "GITHUB_TOKEN", "ghp-bad")
        FakeSearchClient.status_overrides = {"api.github.com": 401}
        out = await builtin_tools.test_github_connection(db_session, str(ws["id"]))
        assert out["ok"] is False
        assert "rejected" in out["error"]


# ─── GitHub connection test endpoint ───────────────────────────


class TestGithubConnectionEndpoint:
    async def test_endpoint_reports_quota(self, client, auth_headers, test_workspace, db_session):
        await _set_secret(db_session, test_workspace["id"], "GITHUB_TOKEN", "ghp-test")
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools/github-search/test-connection",
            headers=auth_headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["data"]["authenticated"] is True
        assert body["data"]["search_per_minute"] == 30
        assert "GITHUB_TOKEN" not in resp.text
        assert "ghp-test" not in resp.text

    async def test_endpoint_requires_membership(self, client, second_user, test_workspace):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/tools/github-search/test-connection",
            headers=second_user["auth_headers"],
        )
        assert resp.status_code in (401, 403, 404)


# ─── Write code ───────────────────────────────────────────────────


class TestWriteCode:
    async def test_writes_an_artifact_with_the_bytes(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "write-code"},
            {"filename": "hello.py", "content": "print('hi')\n", "language": "python"},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is True
        assert out["data"]["filename"] == "hello.py"
        assert out["data"]["size_bytes"] == len("print('hi')\n")
        rows = db_session.query("artifacts", "workspace_id", str(ws["id"]))
        assert len(rows) == 1
        assert rows[0]["name"] == "hello.py"
        assert str(rows[0]["id"]) == out["data"]["artifact_id"]
        stored = await artifact_service.read_artifact_bytes(db_session, rows[0])
        assert stored == b"print('hi')\n"

    async def test_path_traversal_rejected(self, db_session, ws):
        for bad in ("../evil.py", "sub/evil.py", "..\\evil.py"):
            out = await builtin_tools.execute_builtin(
                {"slug": "write-code"},
                {"filename": bad, "content": "x"},
                db=db_session, workspace_id=str(ws["id"]),
            )
            assert out["ok"] is False, bad
        assert db_session.query("artifacts", "workspace_id", str(ws["id"])) == []

    async def test_over_200kb_rejected(self, db_session, ws):
        out = await builtin_tools.execute_builtin(
            {"slug": "write-code"},
            {"filename": "big.py", "content": "x" * (200 * 1024 + 1)},
            db=db_session, workspace_id=str(ws["id"]),
        )
        assert out["ok"] is False
        assert "200 KB" in out["error"]

    async def test_no_workspace_is_a_clear_error(self, db_session):
        out = await builtin_tools.execute_builtin(
            {"slug": "write-code"},
            {"filename": "hello.py", "content": "print(1)"},
            db=db_session, workspace_id=None,
        )
        assert out["ok"] is False
        assert "workspace" in out["error"]

    async def test_seeded_public_rows_exist(self, db_session):
        created = await demo_service.seed_public_content(db_session)
        assert "github-search" in created["tools_created"]
        assert "write-code" in created["tools_created"]
        assert "web-extract" in created["tools_created"]
        for slug in ("github-search", "write-code", "web-search", "web-extract"):
            row = await tool_service.get_tool_by_slug(db_session, slug)
            assert row is not None, slug

    async def test_seed_refreshes_old_web_search_schema(self, db_session):
        await demo_service.seed_public_content(db_session)
        row = await tool_service.get_tool_by_slug(db_session, "web-search")
        assert row is not None
        # Simulate a store seeded before the provider options existed.
        row["schema_definition"] = {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search phrase"},
                "max_results": {"type": "integer", "description": "Max results"},
            },
            "required": ["query"],
        }
        db_session.set("tools", row["id"], dict(row))
        created = await demo_service.seed_public_content(db_session)
        assert "web-search" in created.get("tools_refreshed", [])
        refreshed = await tool_service.get_tool_by_slug(db_session, "web-search")
        assert "provider" in refreshed["schema_definition"]["properties"]
        assert "search_depth" in refreshed["schema_definition"]["properties"]

    async def test_seed_refreshes_old_github_search_schema(self, db_session):
        await demo_service.seed_public_content(db_session)
        row = await tool_service.get_tool_by_slug(db_session, "github-search")
        assert row is not None
        # Simulate a store seeded before file_contents existed.
        row["schema_definition"] = {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search phrase"},
                "kind": {
                    "type": "string",
                    "description": "repositories, issues, or code",
                    "enum": ["repositories", "issues", "code"],
                },
                "max_results": {"type": "integer", "description": "Max results"},
            },
            "required": ["query"],
        }
        db_session.set("tools", row["id"], dict(row))
        created = await demo_service.seed_public_content(db_session)
        assert "github-search" in created.get("tools_refreshed", [])
        refreshed = await tool_service.get_tool_by_slug(db_session, "github-search")
        props = refreshed["schema_definition"]["properties"]
        assert "file_contents" in props["kind"]["enum"]
        assert "repository" in props and "path" in props and "sort" in props
        assert refreshed["schema_definition"]["required"] == []


# ─── Interconnection: bind to an agent, run, result comes back ─────


def _raw_response(content="", tool_calls=None, prompt=10, completion=10, cost=0.0):
    return {
        "model": "llama-3.3-70b-versatile",
        "message": {"role": "assistant", "content": content, "tool_calls": tool_calls or []},
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion, "total_tokens": prompt + completion},
        "cost_usd": cost,
    }


def _tool_call(name, args, call_id="call-1"):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }


async def _agent_with_tool(db_session, ws, slug):
    await demo_service.seed_public_content(db_session)
    tool = await tool_service.get_tool_by_slug(db_session, slug)
    assert tool is not None, slug
    agent = await agent_service.create_agent(
        db_session,
        ws["id"],
        AgentCreate(
            name=f"{slug} Agent",
            description="",
            system_prompt="You are a test agent. Use the tool.",
            model_provider="groq",
            model_name="llama-3.3-70b-versatile",
            temperature=0.2,
            max_tokens=256,
            tool_ids=[tool["id"]],
        ),
    )
    agent["status"] = AgentStatus.ACTIVE.value
    db_session.set(agent_service.AGENTS, agent["id"], agent)
    return agent


def _fake_llm(monkeypatch, first_call, final_text):
    calls = []

    async def fake_raw(db, request, **kwargs):
        calls.append(request)
        if len(calls) == 1:
            return _raw_response(tool_calls=[first_call])
        return _raw_response(content=final_text)

    monkeypatch.setattr(agent_runtime.mcp_service, "route_chat_completion_raw", fake_raw)


class TestBuiltinToolsInAgentRun:
    async def test_web_search_via_agent(self, db_session, ws, monkeypatch):
        await _set_secret(db_session, ws["id"], "TAVILY_API_KEY", "tvly-test")
        agent = await _agent_with_tool(db_session, ws, "web-search")
        _fake_llm(
            monkeypatch,
            _tool_call("web-search", {"query": "fusion energy"}),
            "Tavily says fusion is progressing.",
        )
        result = await agent_runtime.run_agent(db_session, agent, "Search for fusion energy.")
        assert result["status"] == "completed"
        assert result["tool_calls"][0]["tool"] == "web-search"
        assert result["tool_calls"][0]["ok"] is True
        steps = await run_store.list_steps(db_session, result["run_id"])
        tool_step = next(s for s in steps if s["kind"] == "tool")
        assert tool_step["tool_name"] == "web-search"
        # The trace step only keeps a summary; the full result lives on
        # the tool execution row.
        tool = await tool_service.get_tool_by_slug(db_session, "web-search")
        rows, _ = await tool_service.list_tool_executions(db_session, str(tool["id"]))
        assert rows and rows[0]["status"] == "success"
        assert rows[0]["output_data"]["data"]["provider"] == "tavily"

    async def test_github_search_via_agent(self, db_session, ws, monkeypatch):
        agent = await _agent_with_tool(db_session, ws, "github-search")
        _fake_llm(
            monkeypatch,
            _tool_call("github-search", {"query": "agent framework", "kind": "repositories"}),
            "Found octo/repo with 42 stars.",
        )
        result = await agent_runtime.run_agent(db_session, agent, "Find agent frameworks on GitHub.")
        assert result["status"] == "completed"
        assert result["tool_calls"][0]["tool"] == "github-search"
        assert result["tool_calls"][0]["ok"] is True
        tool = await tool_service.get_tool_by_slug(db_session, "github-search")
        rows, _ = await tool_service.list_tool_executions(db_session, str(tool["id"]))
        assert rows and rows[0]["status"] == "success"
        assert rows[0]["output_data"]["data"]["items"][0]["name"] == "octo/repo"

    async def test_github_file_contents_via_agent(self, db_session, ws, monkeypatch):
        agent = await _agent_with_tool(db_session, ws, "github-search")
        _fake_llm(
            monkeypatch,
            _tool_call("github-search", {"kind": "file_contents", "repository": "octo/repo", "path": "src/x.py"}),
            "The file prints hi.",
        )
        result = await agent_runtime.run_agent(db_session, agent, "Read src/x.py in octo/repo.")
        assert result["status"] == "completed"
        assert result["tool_calls"][0]["tool"] == "github-search"
        assert result["tool_calls"][0]["ok"] is True
        tool = await tool_service.get_tool_by_slug(db_session, "github-search")
        rows, _ = await tool_service.list_tool_executions(db_session, str(tool["id"]))
        assert rows and rows[0]["status"] == "success"
        assert rows[0]["output_data"]["data"]["content"] == "print('hi')\n"

    async def test_write_code_via_agent_pauses_for_approval_then_creates_the_artifact(
        self, db_session, ws, monkeypatch
    ):
        # write-code writes an artifact, so an agent run pauses for
        # approval before it executes, like any other write tool.
        # The artifact only appears after the approval.
        agent = await _agent_with_tool(db_session, ws, "write-code")
        _fake_llm(
            monkeypatch,
            _tool_call("write-code", {"filename": "hello.py", "content": "print('hi')\n"}),
            "Wrote hello.py.",
        )
        result = await agent_runtime.run_agent(db_session, agent, "Write hello.py that prints hi.")
        assert result["status"] == "awaiting_approval"
        assert result["pending_approval"]["tool"] == "write-code"
        assert db_session.query("artifacts", "workspace_id", str(ws["id"])) == []

        run = await run_store.get_run(db_session, result["run_id"])
        resumed = await agent_runtime.continue_run(
            db_session,
            run,
            agent,
            user_id="user-1",
            decision={"decision": "approve", "decided_by": "user-1", "decided_at": now_iso()},
        )
        assert resumed["status"] == "completed"
        assert resumed["tool_calls"][0]["tool"] == "write-code"
        assert resumed["tool_calls"][0]["ok"] is True
        rows = db_session.query("artifacts", "workspace_id", str(ws["id"]))
        assert len(rows) == 1
        assert rows[0]["name"] == "hello.py"
        stored = await artifact_service.read_artifact_bytes(db_session, rows[0])
        assert stored == b"print('hi')\n"

