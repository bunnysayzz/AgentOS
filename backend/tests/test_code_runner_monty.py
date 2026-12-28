"""Monty code runner + no-external-key sandbox providers.

Real Monty runs (it ships with the server, no key, no network in
these tests except a faked httpx transport for the allowlist path).
Escape attempts must fail inside the guest, limits must kill runaway
code, and the removed hosted providers must stay gone.
"""

import time

import pytest

from app.services import sandbox_service
from app.services.code_runner import (
    LIMIT_PROFILES,
    CodeRunnerService,
    CodeRunRequest,
    get_code_runner,
)


@pytest.fixture(scope="module")
def runner():
    return get_code_runner()


@pytest.mark.asyncio
async def test_basic_inputs_stdout_and_profiles(runner):
    assert LIMIT_PROFILES["tool"]["max_memory"] == 32_000_000
    assert LIMIT_PROFILES["workflow_node"]["max_memory"] == 64_000_000
    assert LIMIT_PROFILES["agent_code_mode"]["max_feed_duration_secs"] == 10.0
    r = await runner.run(CodeRunRequest(
        code="import json, math\nprint('hello')\n"
             "json.dumps({'x': math.sqrt(n)})",
        inputs={"n": 144},
    ))
    assert r.ok and "12.0" in str(r.value)
    assert r.stdout.strip() == "hello"
    bad = await runner.run(CodeRunRequest(code="1", profile="nope"))
    assert not bad.ok and bad.error_type == "UnknownProfile"


@pytest.mark.asyncio
async def test_python_tool_runs_by_default_no_key():
    result = await sandbox_service.test_python_code(
        "def run(params):\n"
        "    totals = {}\n"
        "    for o in params['orders']:\n"
        "        totals[o['city']] = totals.get(o['city'], 0) + o['amount']\n"
        "    return {'totals': totals,\n"
        "            'top_city': max(totals, key=lambda c: totals[c])}\n",
        {"orders": [{"city": "BLR", "amount": 120},
                    {"city": "DEL", "amount": 80},
                    {"city": "BLR", "amount": 30}]},
    )
    assert result["ok"] is True
    assert result["provider"] == "monty"
    assert result["result"] == {"totals": {"BLR": 150, "DEL": 80},
                                 "top_city": "BLR"}
    status = sandbox_service.provider_status()
    assert status["selected"] == "monty"
    assert [p["name"] for p in status["providers"]] == [
        "monty", "microsandbox", "docker_gvisor", "pyodide"]
    assert "credentials" not in str(status)


@pytest.mark.asyncio
async def test_legacy_provider_names_normalize_to_auto():
    for legacy in ("modal", "vercel", "e2b"):
        params = sandbox_service.validate_python_tool_params(
            {"code": "def run(p):\n    return 1\n",
             "sandbox_provider": legacy})
        assert params["sandbox_provider"] == "auto"
        assert sandbox_service.select_provider(legacy).name == "monty"
    result = await sandbox_service.test_python_code(
        "def run(params):\n    return 7\n", {}, sandbox_provider="modal")
    assert result["ok"] is True and result["provider"] == "monty"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [
    "import os\nos.environ",
    "open('/etc/passwd').read()",
    "import subprocess\nsubprocess.run(['id'])",
    "import socket\nsocket.socket()",
    "import urllib.request\nurllib.request.urlopen('https://example.com')",
    "__import__('os')",
    "().__class__.__base__.__subclasses__()",
    "getattr(1, '__class__')",
    "import ctypes",
    "import sys\nsys.modules",
    "eval(\"__import__('os').environ\")",
    "exec(\"import os\")\nos.environ",
])
async def test_escape_attempts_blocked(runner, code):
    r = await runner.run(CodeRunRequest(code=code))
    assert not r.ok, f"escape succeeded: {code!r} -> {r.value!r}"


@pytest.mark.asyncio
async def test_limits_kill_runaway_code(runner):
    started = time.perf_counter()
    r = await runner.run(CodeRunRequest(code="while True:\n    pass"))
    assert not r.ok
    assert time.perf_counter() - started < 12
    r = await runner.run(CodeRunRequest(
        code="x = bytearray(500_000_000)\nlen(x)"))
    assert not r.ok
    r = await runner.run(CodeRunRequest(
        code="def f(n):\n    return f(n + 1)\nf(0)"))
    assert not r.ok


@pytest.mark.asyncio
async def test_subset_limits_are_honest(runner):
    for mod in ("numpy", "pandas", "requests", "enum"):
        r = await runner.run(CodeRunRequest(code=f"import {mod}"))
        assert not r.ok, mod
    result = await sandbox_service.test_python_code(
        "import numpy\ndef run(params):\n    return 1\n", {})
    assert result["ok"] is False
    assert "no third-party" in result["error"]
    assert "microsandbox" in result["error"]


@pytest.mark.asyncio
async def test_host_function_capability_and_audit(runner):
    async def get_weather(city):
        return {"city": city, "temp_c": 31}

    r = await runner.run(CodeRunRequest(
        code="w = await get_weather('Bangalore')\n"
             "f\"{w['city']} {w['temp_c']}C\"",
        host_functions={"get_weather": get_weather},
    ))
    assert r.ok and r.value == "Bangalore 31C"
    assert r.host_calls == [{"fn": "get_weather", "ok": True}]


@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "https://example.com/",
    "http://api.frankfurter.dev/v1/latest",
    "https://169.254.169.254/latest/meta-data/",
    "https://localhost/",
    "https://metadata.google.internal/",
])
async def test_http_blocked_without_allowlist_match(runner, url):
    r = await runner.run(CodeRunRequest(
        code=f"await http_request({url!r})",
        http_allowlist=["api.frankfurter.dev"],
    ))
    assert not r.ok, url
    assert r.host_calls and r.host_calls[0]["fn"] == "http_request"
    assert "blocked" in r.host_calls[0]


@pytest.mark.asyncio
async def test_http_no_grant_no_name(runner):
    r = await runner.run(CodeRunRequest(
        code="await http_request('https://api.frankfurter.dev/')"))
    assert not r.ok


@pytest.mark.asyncio
async def test_http_allowlisted_through_ssrf_guard(runner, monkeypatch):
    from app.services import code_runner, ssrf_guard

    seen = {}

    def fake_pinned(url, allow_private=False):
        seen["url"] = url
        seen["allow_private"] = allow_private
        return ssrf_guard.PinnedTarget(
            url="https://203.0.113.10/v1/latest",
            headers={"Host": "api.frankfurter.dev"},
            extensions={"sni_hostname": "api.frankfurter.dev"},
        )

    class FakeResponse:
        status_code = 200
        text = '{"rates": {"INR": 88.5}}'

    class FakeClient:
        def __init__(self, **kwargs):
            seen["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, headers=None, extensions=None):
            seen["request"] = (method, url, headers, extensions)
            return FakeResponse()

    monkeypatch.setattr(ssrf_guard, "pinned_target", fake_pinned)
    monkeypatch.setattr(code_runner.httpx, "AsyncClient", FakeClient)
    r = await runner.run(CodeRunRequest(
        code="resp = await http_request("
             "'https://api.frankfurter.dev/v1/latest?base=USD&symbols=INR')\n"
             "resp",
        http_allowlist=["api.frankfurter.dev"],
    ))
    assert r.ok, r.error
    assert r.value["status"] == 200
    assert "INR" in r.value["text"]
    # Guard ran with private targets refused, connection pinned,
    # redirects off, audit carries status and no secrets.
    assert seen["allow_private"] is False
    assert seen["client_kwargs"]["follow_redirects"] is False
    # Pinned egress must not go through an env proxy: the proxy would
    # re-resolve the hostname and undo the pin.
    assert seen["client_kwargs"]["trust_env"] is False
    assert seen["request"][1] == "https://203.0.113.10/v1/latest"
    assert r.host_calls[0]["status"] == 200


def test_no_credential_machinery_left():
    for name in ("CREDENTIAL_FIELDS", "SETUP_GUIDE", "set_credentials",
                 "delete_credentials", "credential_status",
                 "resolve_credentials", "ModalProvider", "VercelProvider",
                 "E2BProvider"):
        assert not hasattr(sandbox_service, name), name
    available, detail = CodeRunnerService.available()
    assert available and "no external key" in detail
