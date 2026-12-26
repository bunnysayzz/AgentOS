"""Modal + Vercel sandbox adapters, Settings key paste, fakes only."""

import json
import sys
import types

import pytest

from app.core.config import settings
from app.services import sandbox_service
from app.services.sandbox_service import SandboxError, SandboxRequest


class FakeDB:
    def __init__(self):
        self.rows = {}

    def get(self, collection, doc_id):
        return self.rows.get((collection, doc_id))

    def set(self, collection, doc_id, row):
        self.rows[(collection, doc_id)] = row

    def delete(self, collection, doc_id):
        self.rows.pop((collection, doc_id), None)


def _wrapper_line(result=42):
    return json.dumps({"result": result, "stdout": "", "error": None})


@pytest.fixture(autouse=True)
def no_env_creds(monkeypatch):
    for name in ("MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET", "VERCEL_TOKEN",
                 "VERCEL_TEAM_ID", "VERCEL_PROJECT_ID", "E2B_API_KEY"):
        monkeypatch.setattr(settings, name, "", raising=False)
        monkeypatch.delenv(name, raising=False)


def test_credential_paste_encrypted_and_never_returned():
    db = FakeDB()
    out = sandbox_service.set_credentials(
        db, "modal", {"token_id": "ak-test1234", "token_secret": "as-secretvalue"})
    assert out["configured"] is True and out["source"] == "settings"
    assert "as-secretvalue" not in json.dumps(out)
    stored = list(db.rows.values())[0]
    assert "as-secretvalue" not in json.dumps(stored)
    creds, source = sandbox_service.resolve_credentials(db, "modal")
    assert source == "settings" and creds["token_secret"] == "as-secretvalue"
    status = sandbox_service.provider_status(db)
    assert "as-secretvalue" not in json.dumps(status)


def test_credential_paste_missing_field_and_env_wins(monkeypatch):
    db = FakeDB()
    with pytest.raises(SandboxError):
        sandbox_service.set_credentials(db, "vercel", {"token": "x"})
    monkeypatch.setattr(settings, "MODAL_TOKEN_ID", "ak-env")
    monkeypatch.setattr(settings, "MODAL_TOKEN_SECRET", "as-env")
    with pytest.raises(SandboxError) as exc:
        sandbox_service.set_credentials(
            db, "modal", {"token_id": "ak-a", "token_secret": "as-b"})
    assert exc.value.status_code == 409


def test_modal_kwargs_network_off_and_allowlist():
    provider = sandbox_service.ModalProvider()
    off = provider.build_create_kwargs(SandboxRequest(code="x"))
    assert off["block_network"] is True and off["idle_timeout"] == 60
    allow = provider.build_create_kwargs(SandboxRequest(
        code="x", network="allowlist", allowlist=["api.example.com"]))
    assert allow["outbound_domain_allowlist"] == ["api.example.com"]
    assert "block_network" not in allow


def test_vercel_network_policy():
    provider = sandbox_service.VercelProvider()
    assert provider.network_policy(SandboxRequest(code="x")) == "deny-all"
    assert provider.network_policy(SandboxRequest(
        code="x", network="allowlist", allowlist=["api.example.com"])) == {
        "allow": ["api.example.com"]}


def _fake_modal_module(captured):
    mod = types.ModuleType("modal")

    class Image:
        @staticmethod
        def debian_slim(python_version=None):
            return "image"

    class App:
        @staticmethod
        def lookup(name, create_if_missing=False):
            captured["app"] = name
            return "app"

    class Proc:
        returncode = 0

        class stdin:
            @staticmethod
            def write(data):
                captured["stdin"] = data

            @staticmethod
            def write_eof():
                pass

        class stdout:
            @staticmethod
            def read():
                return _wrapper_line()

        class stderr:
            @staticmethod
            def read():
                return ""

        def wait(self):
            return 0

    class Sandbox:
        @staticmethod
        def create(app=None, image=None, **kwargs):
            captured["kwargs"] = kwargs
            return Sandbox()

        def exec(self, *args, timeout=None):
            captured["exec"] = args
            return Proc()

        def terminate(self):
            captured["terminated"] = True

    mod.Image, mod.App, mod.Sandbox = Image, App, Sandbox
    return mod


@pytest.mark.asyncio
async def test_modal_run_with_fake_sdk(monkeypatch):
    captured = {}
    monkeypatch.setitem(sys.modules, "modal", _fake_modal_module(captured))
    provider = sandbox_service.ModalProvider()
    request = SandboxRequest(
        code="def run(p): return 42",
        credentials={"token_id": "ak-x", "token_secret": "as-y"})
    result = await provider.run(request)
    assert result.ok and result.result == 42 and result.provider == "modal"
    assert captured["kwargs"]["block_network"] is True
    assert captured["terminated"] is True
    assert "as-y" not in json.dumps(result.to_dict())


@pytest.mark.asyncio
async def test_modal_health_without_credentials():
    health = sandbox_service.ModalProvider().health({})
    assert health["available"] is False
    assert "Settings > Sandbox" in health["detail"]


def _fake_vercel_modules(captured):
    vercel = types.ModuleType("vercel")
    sandbox_mod = types.ModuleType("vercel.sandbox")
    sync_mod = types.ModuleType("vercel.sandbox.sync")
    api_mod = types.ModuleType("vercel.api")

    class SandboxResources:
        def __init__(self, vcpus=None, memory=None):
            self.vcpus, self.memory = vcpus, memory

    class Completed:
        stdout = _wrapper_line(7).encode()
        stderr = b""
        returncode = 0

    class Instance:
        def run_command(self, cmd, args, input=None, capture_output=False):
            captured["cmd"] = (cmd, args)
            captured["input"] = input
            return Completed()

    class CM:
        def __enter__(self):
            return Instance()

        def __exit__(self, *exc):
            captured["stopped"] = True
            return False

    def create_sandbox(**kwargs):
        captured["kwargs"] = kwargs
        return CM()

    sandbox_mod.SandboxResources = SandboxResources
    sandbox_mod.sync = sync_mod
    sync_mod.create_sandbox = create_sandbox

    class SessionCM:
        def __enter__(self):
            return None

        def __exit__(self, *exc):
            return False

    api_mod.session = lambda: SessionCM()
    vercel.sandbox = sandbox_mod
    vercel.api = api_mod
    return {"vercel": vercel, "vercel.sandbox": sandbox_mod,
            "vercel.sandbox.sync": sync_mod, "vercel.api": api_mod}


@pytest.mark.asyncio
async def test_vercel_run_with_fake_sdk(monkeypatch):
    captured = {}
    for name, mod in _fake_vercel_modules(captured).items():
        monkeypatch.setitem(sys.modules, name, mod)
    provider = sandbox_service.VercelProvider()
    request = SandboxRequest(
        code="def run(p): return 7",
        credentials={"token": "tok", "team_id": "team_1", "project_id": "prj_1"})
    result = await provider.run(request)
    assert result.ok and result.result == 7 and result.provider == "vercel"
    assert captured["kwargs"]["network_policy"] == "deny-all"
    assert captured["stopped"] is True
    assert "tok" not in json.dumps(result.to_dict())


@pytest.mark.asyncio
async def test_auto_picks_modal_when_configured(monkeypatch):
    db = FakeDB()
    sandbox_service.set_credentials(
        db, "modal", {"token_id": "ak-x", "token_secret": "as-y"})
    monkeypatch.setitem(sys.modules, "modal", _fake_modal_module({}))
    for name in ("microsandbox",):
        monkeypatch.setitem(
            sandbox_service._REGISTRY, name,
            types.SimpleNamespace(name=name, health=lambda creds=None: {"available": False, "detail": "no"}))
    assert sandbox_service.select_provider("auto", db=db).name == "modal"
    status = sandbox_service.provider_status(db)
    names = [p["name"] for p in status["providers"]]
    assert names == ["microsandbox", "modal", "vercel", "e2b", "docker_gvisor", "pyodide"]
    modal_entry = [p for p in status["providers"] if p["name"] == "modal"][0]
    assert modal_entry["credentials"]["guide"]["url"].startswith("https://modal.com")
