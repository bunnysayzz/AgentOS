"""One-click connector OAuth tests (#415).

Host app set once (env or Settings, encrypted), member connects in
one click, secret never leaves the server. Upstream token/identity
calls are faked through the sdk transport seam. No network.
"""

import json
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest

from app.core.collections import (
    CONNECTOR_CONNECTIONS,
    CONNECTOR_OAUTH_APPS,
    CONNECTOR_OAUTH_STATES,
    MEMBERS,
    TOOLS,
)
from app.core.config import settings
from app.core.db import stamp
from app.services import secret_service
from app.services.connectors import sdk as connector_sdk

CLIENT_ID = "host-client-id-1234"
CLIENT_SECRET = "host-client-secret-xyz"
ACCESS = "member-access-token-abc"
REFRESH = "member-refresh-token-def"


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, text=None):
        self.status_code = status_code
        self.text = text if text is not None else json.dumps(json_data or {})

    def json(self):
        return json.loads(self.text)


class Upstream:
    def __init__(self):
        self.routes = []
        self.calls = []

    def add(self, method, substring, json_data=None, status=200, text=None):
        self.routes.append((method, substring, FakeResponse(status, json_data, text)))
        return self

    def client_factory(self):
        upstream = self

        class FakeAsyncClient:
            def __init__(self, *a, **kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def request(self, method, url, headers=None, params=None,
                              json=None, data=None):
                upstream.calls.append({"method": method, "url": url,
                                       "headers": headers or {}, "json": json,
                                       "data": data})
                matches = [r for r in upstream.routes
                           if r[0] == method and r[1] in url]
                if not matches:
                    return FakeResponse(404, {"message": "no fake route"})
                return max(matches, key=lambda r: len(r[1]))[2]

        return FakeAsyncClient

    def calls_to(self, substring):
        return [c for c in self.calls if substring in c["url"]]


@pytest.fixture
def upstream(monkeypatch):
    fake = Upstream()
    monkeypatch.setattr(connector_sdk, "_async_client_factory", fake.client_factory())
    return fake


@pytest.fixture
def no_env_apps(monkeypatch):
    for provider in ("GOOGLE", "GITHUB", "SLACK"):
        monkeypatch.setattr(settings, f"AGENTOS_CONNECTOR_{provider}_CLIENT_ID", "")
        monkeypatch.setattr(settings, f"AGENTOS_CONNECTOR_{provider}_CLIENT_SECRET", "")


async def _make_superuser(db_session, user_id):
    from app.core.collections import USERS
    row = db_session.get(USERS, str(user_id))
    row["is_superuser"] = True
    db_session.set(USERS, str(user_id), row)


async def _add_member(db_session, workspace_id, user_id, role="member"):
    db_session.add(MEMBERS, stamp({
        "workspace_id": str(workspace_id), "user_id": str(user_id), "role": role,
    }))


async def _set_app(client, headers, connector_id="github"):
    resp = await client.put(
        f"/api/v1/connectors/oauth/apps/{connector_id}",
        json={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    return resp


async def _start(client, headers, workspace, connector_id="github"):
    return await client.post(
        f"/api/v1/workspaces/{workspace['id']}/connectors/{connector_id}/oauth/start",
        headers=headers,
    )


def _state_of(authorize_url):
    return parse_qs(urlparse(authorize_url).query)["state"][0]


async def _catalog_entry(client, headers, workspace, connector_id):
    resp = await client.get(
        f"/api/v1/workspaces/{workspace['id']}/connectors", headers=headers)
    assert resp.status_code == 200, resp.text
    return next(c for c in resp.json()["connectors"] if c["id"] == connector_id), resp


class TestHostApp:
    async def test_set_app_encrypted_and_never_returned(
        self, client, auth_headers, test_user, test_workspace, db_session, no_env_apps
    ):
        await _make_superuser(db_session, test_user["id"])
        resp = await _set_app(client, auth_headers)
        body = resp.json()
        assert body["configured"] is True and body["source"] == "settings"
        assert CLIENT_SECRET not in resp.text
        assert CLIENT_ID not in resp.text  # only masked hint
        assert body["client_id_hint"] == "…1234"
        assert body["redirect_uri"].endswith("/api/v1/connectors/oauth/callback")

        rows = db_session.query(CONNECTOR_OAUTH_APPS)
        assert len(rows) == 1
        assert CLIENT_SECRET not in json.dumps(rows)
        assert json.loads(secret_service.decrypt_value(rows[0]["encrypted_app"])) == {
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        }

        entry, catalog_resp = await _catalog_entry(
            client, auth_headers, test_workspace, "github")
        assert entry["oauth"]["configured"] is True
        assert CLIENT_SECRET not in catalog_resp.text
        assert CLIENT_ID not in catalog_resp.text

    async def test_set_app_requires_superuser(
        self, client, auth_headers, no_env_apps
    ):
        resp = await client.put(
            "/api/v1/connectors/oauth/apps/github",
            json={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET},
            headers=auth_headers,
        )
        assert resp.status_code == 403

    async def test_env_wins_and_blocks_settings(
        self, client, auth_headers, test_user, test_workspace, db_session, monkeypatch
    ):
        monkeypatch.setattr(settings, "AGENTOS_CONNECTOR_GITHUB_CLIENT_ID", CLIENT_ID)
        monkeypatch.setattr(settings, "AGENTOS_CONNECTOR_GITHUB_CLIENT_SECRET", CLIENT_SECRET)
        await _make_superuser(db_session, test_user["id"])
        resp = await client.put(
            "/api/v1/connectors/oauth/apps/github",
            json={"client_id": "other", "client_secret": "other"},
            headers=auth_headers,
        )
        assert resp.status_code == 409
        entry, catalog_resp = await _catalog_entry(
            client, auth_headers, test_workspace, "github")
        assert entry["oauth"]["configured"] is True
        assert entry["oauth"]["source"] == "env"
        assert CLIENT_SECRET not in catalog_resp.text


class TestOneClickFlow:
    async def test_member_connects_github_in_one_click(
        self, client, auth_headers, test_user, second_user, test_workspace,
        db_session, upstream, no_env_apps,
    ):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers)
        await _add_member(db_session, test_workspace["id"], second_user["id"])

        resp = await _start(client, second_user["auth_headers"], test_workspace)
        assert resp.status_code == 200, resp.text
        url = resp.json()["authorize_url"]
        assert url.startswith("https://github.com/login/oauth/authorize?")
        query = parse_qs(urlparse(url).query)
        assert query["client_id"] == [CLIENT_ID]
        assert query["code_challenge_method"] == ["S256"]
        assert CLIENT_SECRET not in url
        state = _state_of(url)
        # State hashed at rest, bound to member + workspace.
        rows = db_session.query(CONNECTOR_OAUTH_STATES)
        assert len(rows) == 1 and state not in json.dumps(rows)
        assert rows[0]["user_id"] == str(second_user["id"])

        upstream.add("POST", "github.com/login/oauth/access_token",
                     {"access_token": ACCESS, "scope": "repo,read:user",
                      "token_type": "bearer"})
        upstream.add("GET", "api.github.com/user", {"login": "memberdev"})
        callback = await client.get(
            "/api/v1/connectors/oauth/callback",
            params={"code": "auth-code-1", "state": state},
            follow_redirects=False,
        )
        assert callback.status_code == 302
        assert callback.headers["location"].endswith("/connectors?connected=github")
        assert ACCESS not in callback.headers["location"]
        # Code traded server-side with the host secret + PKCE verifier.
        trade = upstream.calls_to("access_token")[0]
        assert trade["data"]["client_secret"] == CLIENT_SECRET
        assert trade["data"]["code"] == "auth-code-1"
        assert trade["data"]["code_verifier"]

        entry, catalog_resp = await _catalog_entry(
            client, second_user["auth_headers"], test_workspace, "github")
        assert entry["connected"] is True
        conn = entry["connections"][0]
        assert conn["auth_method"] == "oauth"
        assert conn["account_label"] == "memberdev"
        assert conn["owner_user_id"] == str(second_user["id"])
        assert ACCESS not in catalog_resp.text
        assert CLIENT_SECRET not in catalog_resp.text
        # Token encrypted at rest; action tools bound.
        rows = db_session.query(CONNECTOR_CONNECTIONS)
        assert ACCESS not in json.dumps(rows)
        assert json.loads(secret_service.decrypt_value(
            rows[0]["encrypted_credentials"])) == {"token": ACCESS}
        assert db_session.query(TOOLS, "workspace_id", str(test_workspace["id"]))

    async def test_state_is_single_use_and_checked(
        self, client, auth_headers, test_user, test_workspace,
        db_session, upstream, no_env_apps,
    ):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers)
        url = (await _start(client, auth_headers, test_workspace)).json()["authorize_url"]
        state = _state_of(url)
        upstream.add("POST", "access_token", {"access_token": ACCESS})
        upstream.add("GET", "api.github.com/user", {"login": "x"})
        first = await client.get("/api/v1/connectors/oauth/callback",
                                 params={"code": "c", "state": state},
                                 follow_redirects=False)
        assert "connected=github" in first.headers["location"]
        replay = await client.get("/api/v1/connectors/oauth/callback",
                                  params={"code": "c", "state": state},
                                  follow_redirects=False)
        assert "oauth_error=" in replay.headers["location"]
        bogus = await client.get("/api/v1/connectors/oauth/callback",
                                 params={"code": "c", "state": "nope"},
                                 follow_redirects=False)
        assert "oauth_error=" in bogus.headers["location"]
        assert len(db_session.query(CONNECTOR_CONNECTIONS)) == 1

    async def test_not_configured_says_so_plainly(
        self, client, auth_headers, test_workspace, no_env_apps
    ):
        resp = await _start(client, auth_headers, test_workspace, "google")
        assert resp.status_code == 409
        assert "AGENTOS_CONNECTOR_GOOGLE_CLIENT_ID" in resp.text
        assert "own key" in resp.text
        entry, _ = await _catalog_entry(client, auth_headers, test_workspace, "google")
        assert entry["oauth"]["supported"] is True
        assert entry["oauth"]["configured"] is False
        assert entry["connected"] is False

    async def test_viewer_cannot_start(
        self, client, auth_headers, test_user, second_user, test_workspace,
        db_session, no_env_apps,
    ):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers)
        await _add_member(db_session, test_workspace["id"], second_user["id"], "viewer")
        resp = await _start(client, second_user["auth_headers"], test_workspace)
        assert resp.status_code == 403

    async def test_google_stores_only_refresh_token(
        self, client, auth_headers, test_user, test_workspace,
        db_session, upstream, no_env_apps,
    ):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers, "google")
        url = (await _start(client, auth_headers, test_workspace, "google")
               ).json()["authorize_url"]
        assert "access_type=offline" in url
        upstream.add("POST", "oauth2.googleapis.com/token",
                     {"access_token": ACCESS, "refresh_token": REFRESH,
                      "expires_in": 3600})
        upstream.add("GET", "userinfo", {"email": "member@example.com"})
        callback = await client.get(
            "/api/v1/connectors/oauth/callback",
            params={"code": "g-code", "state": _state_of(url)},
            follow_redirects=False,
        )
        assert "connected=google" in callback.headers["location"]
        rows = db_session.query(CONNECTOR_CONNECTIONS)
        creds = json.loads(secret_service.decrypt_value(rows[0]["encrypted_credentials"]))
        # Host client id/secret NOT copied onto the member connection.
        assert creds == {"refresh_token": REFRESH}
        assert rows[0]["account_label"] == "member@example.com"

        # Test call injects host creds at runtime to refresh.
        upstream.add("POST", "oauth2.googleapis.com/token",
                     {"access_token": "fresh-access", "expires_in": 3600})
        conn_id = rows[0]["id"]
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{conn_id}/test", json={}, headers=auth_headers)
        assert resp.json()["ok"] is True, resp.text
        assert CLIENT_SECRET not in resp.text
        refresh_call = upstream.calls_to("oauth2.googleapis.com/token")[-1]
        assert refresh_call["data"]["client_id"] == CLIENT_ID
        assert refresh_call["data"]["refresh_token"] == REFRESH

    async def test_slack_one_click(
        self, client, auth_headers, test_user, test_workspace,
        db_session, upstream, no_env_apps,
    ):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers, "slack")
        url = (await _start(client, auth_headers, test_workspace, "slack")
               ).json()["authorize_url"]
        assert url.startswith("https://slack.com/oauth/v2/authorize?")
        assert "channels%3Aread%2Cchat%3Awrite" in url
        upstream.add("POST", "oauth.v2.access",
                     {"ok": True, "access_token": "xoxb-member",
                      "team": {"name": "Team A"}, "scope": "channels:read,chat:write"})
        callback = await client.get(
            "/api/v1/connectors/oauth/callback",
            params={"code": "s-code", "state": _state_of(url)},
            follow_redirects=False,
        )
        assert "connected=slack" in callback.headers["location"]
        rows = db_session.query(CONNECTOR_CONNECTIONS)
        creds = json.loads(secret_service.decrypt_value(rows[0]["encrypted_credentials"]))
        assert creds == {"bot_token": "xoxb-member"}
        assert rows[0]["account_label"] == "Team A"

    async def test_provider_cancel_connects_nothing(
        self, client, auth_headers, test_user, test_workspace,
        db_session, no_env_apps,
    ):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers)
        url = (await _start(client, auth_headers, test_workspace)).json()["authorize_url"]
        callback = await client.get(
            "/api/v1/connectors/oauth/callback",
            params={"error": "access_denied", "state": _state_of(url)},
            follow_redirects=False,
        )
        assert "oauth_error=" in callback.headers["location"]
        assert db_session.query(CONNECTOR_CONNECTIONS) == []


class TestExpiryAndDisconnect:
    async def _connected_github(self, client, auth_headers, test_user,
                                test_workspace, db_session, upstream):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers)
        url = (await _start(client, auth_headers, test_workspace)).json()["authorize_url"]
        upstream.add("POST", "access_token",
                     {"access_token": ACCESS, "refresh_token": REFRESH,
                      "expires_in": 3600})
        upstream.add("GET", "api.github.com/user", {"login": "memberdev"})
        await client.get("/api/v1/connectors/oauth/callback",
                         params={"code": "c", "state": _state_of(url)},
                         follow_redirects=False)
        return db_session.query(CONNECTOR_CONNECTIONS)[0]

    async def test_expired_token_refreshes_before_action(
        self, client, auth_headers, test_user, test_workspace,
        db_session, upstream, no_env_apps,
    ):
        row = await self._connected_github(
            client, auth_headers, test_user, test_workspace, db_session, upstream)
        row["token_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        db_session.set(CONNECTOR_CONNECTIONS, row["id"], row)
        upstream.routes.clear()
        upstream.add("POST", "access_token",
                     {"access_token": "rotated-token", "refresh_token": "r2",
                      "expires_in": 3600})
        upstream.add("GET", "api.github.com/user/repos", [])
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/"
            f"connections/{row['id']}/actions/list_repos",
            json={"params": {}}, headers=auth_headers)
        assert resp.json()["ok"] is True, resp.text
        stored = db_session.get(CONNECTOR_CONNECTIONS, row["id"])
        creds = json.loads(secret_service.decrypt_value(stored["encrypted_credentials"]))
        assert creds == {"token": "rotated-token", "refresh_token": "r2"}

    async def test_expired_without_refresh_is_truthful_error(
        self, client, auth_headers, test_user, test_workspace,
        db_session, upstream, no_env_apps,
    ):
        row = await self._connected_github(
            client, auth_headers, test_user, test_workspace, db_session, upstream)
        creds = {"token": ACCESS}  # drop refresh path
        row["encrypted_credentials"] = secret_service.encrypt_value(json.dumps(creds))
        row["token_expires_at"] = (
            datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        db_session.set(CONNECTOR_CONNECTIONS, row["id"], row)
        entry, _ = await _catalog_entry(client, auth_headers, test_workspace, "github")
        conn = entry["connections"][0]
        assert conn["health"] == "error"
        assert "expired" in conn["last_error"].lower()

    async def test_member_disconnects_own_not_others(
        self, client, auth_headers, test_user, second_user, test_workspace,
        db_session, upstream, no_env_apps,
    ):
        row = await self._connected_github(
            client, auth_headers, test_user, test_workspace, db_session, upstream)
        await _add_member(db_session, test_workspace["id"], second_user["id"])
        # Another member cannot disconnect it.
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/connections/{row['id']}",
            headers=second_user["auth_headers"])
        assert resp.status_code == 403
        # Owner (also workspace owner here) can; revoke is attempted.
        upstream.add("DELETE", "applications/", {}, status=204, text="")
        resp = await client.delete(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/connections/{row['id']}",
            headers=auth_headers)
        assert resp.status_code == 200, resp.text
        assert upstream.calls_to("applications/")
        stored = db_session.get(CONNECTOR_CONNECTIONS, row["id"])
        assert stored["encrypted_credentials"] is None
        assert stored["status"] == "disconnected"

    async def test_byok_fallback_still_works(
        self, client, auth_headers, test_workspace, no_env_apps
    ):
        resp = await client.post(
            f"/api/v1/workspaces/{test_workspace['id']}/connectors/github/connect",
            json={"credentials": {"token": "pat-123"}}, headers=auth_headers)
        assert resp.status_code == 201, resp.text
        assert resp.json()["auth_method"] == "byok"
        assert "pat-123" not in resp.text


class TestSecretNeverLeaves:
    async def test_backup_export_has_no_oauth_app_or_state(
        self, client, auth_headers, test_user, test_workspace,
        db_session, no_env_apps,
    ):
        from app.services import backup_service
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers)
        await _start(client, auth_headers, test_workspace)
        backup = backup_service.create_backup(db_session, created_by="u1")
        dumped = json.dumps(backup)
        assert CLIENT_SECRET not in dumped
        assert CLIENT_ID not in dumped
        assert "connector_oauth_apps" not in backup["collections"]
        assert "connector_oauth_states" not in backup["collections"]

    async def test_graphql_catalog_has_flags_not_secret(
        self, client, auth_headers, test_user, test_workspace,
        db_session, no_env_apps,
    ):
        await _make_superuser(db_session, test_user["id"])
        await _set_app(client, auth_headers)
        resp = await client.post(
            "/graphql",
            json={"query": (
                '{ connectors(workspaceId: "%s") '
                '{ id oauthSupported oauthConfigured '
                'connections { authMethod accountLabel } } }'
                % test_workspace["id"]
            )},
            headers=auth_headers,
        )
        assert resp.status_code == 200, resp.text
        assert CLIENT_SECRET not in resp.text
        assert CLIENT_ID not in resp.text
        rows = resp.json()["data"]["connectors"]
        github = next(r for r in rows if r["id"] == "github")
        assert github["oauthSupported"] is True
        assert github["oauthConfigured"] is True
        google = next(r for r in rows if r["id"] == "google")
        assert google["oauthConfigured"] is False
