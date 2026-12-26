"""Python code tools: pluggable sandbox providers (batch 12, #447).

User Python never runs unsandboxed on the host by default. A tool
saves fine with no provider configured; running it refuses with a
setup message until a real sandbox is available:

- ``microsandbox``: libkrun microVM, needs /dev/kvm on Linux and the
  optional ``microsandbox`` SDK. Default self-hosted pick when the
  host can do it.
- ``e2b``: Firecracker microVM via the optional
  ``e2b-code-interpreter`` SDK and an E2B API key (hosted or Embed).
- ``docker_gvisor``: ``docker run --runtime=runsc`` with no socket
  mount, dropped caps, read-only root, network off. Plain Docker
  (runc) is not offered: shared host kernel is not a sandbox.
- ``pyodide``: capability-limited pure-Python tier. AST-restricted,
  no imports beyond a small pure stdlib set, no file/network/process
  access, run in a capped subprocess. This is NOT a security
  boundary for hostile code and only runs when the operator or the
  tool explicitly selects it. Labelled as such everywhere it shows.

``auto`` (the default) picks the first available real sandbox in
that order and never falls back to pyodide or the host.

Caps live outside the sandbox: wall-clock timeout, output truncation
and the code hash audit happen here, whichever provider ran. Network
is off by default; an allowlist is only honoured by providers that
can enforce it (E2B), the rest refuse instead of silently opening
the network.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Protocol

from app.core.collections import SANDBOX_CREDENTIALS
from app.core.config import settings
from app.core.db import stamp

MAX_CODE_CHARS = 50_000
MAX_OUTPUT_CHARS = 20_000
PROVIDERS = ("microsandbox", "modal", "vercel", "e2b", "docker_gvisor", "pyodide")
AUTO_ORDER = ("microsandbox", "modal", "vercel", "e2b", "docker_gvisor")

# Wrapper every real sandbox runs: reads {code, params} as JSON on
# stdin, executes the code with `params` in scope, and prints one
# JSON line with the result. The code either defines run(params) or
# sets a `result` variable. Stdout from user code is captured, not
# mixed into the protocol line.
_WRAPPER = r'''
import io, json, sys, traceback
payload = json.load(sys.stdin)
code = payload["code"]
params = payload.get("params") or {}
buf = io.StringIO()
real_stdout = sys.stdout
sys.stdout = buf
result = None
error = None
try:
    ns = {"__name__": "__agentos_tool__", "params": params}
    exec(compile(code, "<python-tool>", "exec"), ns)
    if callable(ns.get("run")):
        result = ns["run"](params)
    elif "result" in ns:
        result = ns["result"]
except BaseException:
    error = traceback.format_exc(limit=5)
finally:
    sys.stdout = real_stdout
out = {"result": result, "stdout": buf.getvalue(), "error": error}
try:
    print(json.dumps(out, default=str))
except Exception:
    print(json.dumps({"result": str(result), "stdout": buf.getvalue(),
                      "error": error}))
'''


class SandboxError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


@dataclass
class SandboxRequest:
    code: str
    params: dict = field(default_factory=dict)
    timeout_seconds: int = 30
    network: str = "off"  # off | allowlist
    allowlist: list[str] = field(default_factory=list)
    memory_mb: int = 512
    cpus: float = 1.0
    # Host credentials resolved server-side for this one run. Never
    # serialized into results, logs or exports.
    credentials: dict = field(default_factory=dict, repr=False)


@dataclass
class SandboxResult:
    ok: bool
    provider: str
    result: object = None
    stdout: str = ""
    stderr: str = ""
    error: str | None = None
    exit_code: int | None = None
    duration_ms: int = 0
    truncated: bool = False
    code_hash: str = ""

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "result": self.result,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "error": self.error,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "truncated": self.truncated,
            "code_hash": self.code_hash,
            "capability_limited": self.provider == "pyodide",
        }


def code_hash(code: str) -> str:
    return hashlib.sha256((code or "").encode()).hexdigest()


def validate_python_tool_params(params: dict | None) -> dict:
    """Validate and normalize a python tool's parameters. Raises
    SandboxError with a plain message; called at save time so a bad
    tool is refused then, not mid-run."""
    params = dict(params or {})
    code = params.get("code")
    if not isinstance(code, str) or not code.strip():
        raise SandboxError("A Python tool needs code. Write the code, then save.")
    if len(code) > MAX_CODE_CHARS:
        raise SandboxError(f"Code is too long (max {MAX_CODE_CHARS} characters).")
    try:
        compile(code, "<python-tool>", "exec")
    except SyntaxError as exc:
        raise SandboxError(f"Python syntax error: {exc.msg} (line {exc.lineno}).")
    network = str(params.get("network") or "off").lower()
    if network not in ("off", "allowlist"):
        raise SandboxError("network must be 'off' or 'allowlist'.")
    allowlist = params.get("allowlist") or []
    if not isinstance(allowlist, list):
        raise SandboxError("allowlist must be a list of hostnames.")
    cleaned = []
    for host in allowlist:
        host = str(host).strip().lower()
        if not host:
            continue
        if "://" in host or "/" in host or ":" in host or " " in host:
            raise SandboxError(
                f"Allowlist entry '{host}' must be a plain hostname, no scheme or path."
            )
        if host in ("localhost",) or host.endswith(".local") or host.endswith(".internal"):
            raise SandboxError(f"Allowlist entry '{host}' points inside your network and is refused.")
        # IP literals are refused: allowlists name public hosts, and
        # a literal is how metadata/private ranges sneak in.
        parts = host.split(".")
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            raise SandboxError(f"Allowlist entry '{host}' is an IP address. Use a public hostname.")
        cleaned.append(host)
    if network == "allowlist" and not cleaned:
        raise SandboxError("Network allowlist is on but empty. Add a hostname or turn network off.")
    provider = str(params.get("sandbox_provider") or "").strip().lower()
    if provider and provider not in PROVIDERS + ("auto",):
        raise SandboxError(
            f"Unknown sandbox provider '{provider}'. Use one of: auto, {', '.join(PROVIDERS)}."
        )
    try:
        timeout = int(params.get("timeout_seconds") or settings.AGENTOS_SANDBOX_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        raise SandboxError("timeout_seconds must be a number.")
    timeout = max(1, min(timeout, 120))
    params.update({
        "code": code,
        "network": network,
        "allowlist": cleaned,
        "timeout_seconds": timeout,
    })
    if provider:
        params["sandbox_provider"] = provider
    return params


def is_python_tool(tool: dict) -> bool:
    return str(tool.get("tool_type") or "") == "python"


class SandboxProvider(Protocol):
    name: str

    def health(self) -> dict:
        """{available: bool, detail: str} - honest, checked live."""
        ...

    async def run(self, request: SandboxRequest) -> SandboxResult:
        ...


def _finish(provider: str, request: SandboxRequest, started: float,
            payload: dict | None, stderr: str = "",
            exit_code: int | None = 0) -> SandboxResult:
    payload = payload or {}
    stdout = str(payload.get("stdout") or "")
    truncated = len(stdout) > MAX_OUTPUT_CHARS or len(stderr) > MAX_OUTPUT_CHARS
    error = payload.get("error")
    return SandboxResult(
        ok=error is None and exit_code in (0, None),
        provider=provider,
        result=payload.get("result"),
        stdout=stdout[:MAX_OUTPUT_CHARS],
        stderr=str(stderr or "")[:MAX_OUTPUT_CHARS],
        error=str(error)[:MAX_OUTPUT_CHARS] if error else None,
        exit_code=exit_code,
        duration_ms=int((time.monotonic() - started) * 1000),
        truncated=truncated,
        code_hash=code_hash(request.code),
    )


def _parse_wrapper_output(text: str) -> dict | None:
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict) and "result" in parsed:
                return parsed
    return None


# ─── Host credentials: env wins, else encrypted Settings paste ────
# One-click setup: superuser pastes the key pair in Settings >
# Sandbox, it is Fernet-encrypted at rest (secret_service) and only
# ever read here, server-side, for the run that needs it. Public
# status carries configured/source/hint/env names, never a value.

CREDENTIAL_FIELDS: dict[str, tuple[str, ...]] = {
    "modal": ("token_id", "token_secret"),
    "vercel": ("token", "team_id", "project_id"),
    "e2b": ("api_key",),
}
CREDENTIAL_ENV: dict[str, dict[str, str]] = {
    "modal": {"token_id": "MODAL_TOKEN_ID", "token_secret": "MODAL_TOKEN_SECRET"},
    "vercel": {"token": "VERCEL_TOKEN", "team_id": "VERCEL_TEAM_ID",
               "project_id": "VERCEL_PROJECT_ID"},
    "e2b": {"api_key": "E2B_API_KEY"},
}
SETUP_GUIDE: dict[str, dict] = {
    "modal": {
        "label": "Modal",
        "free": "$30/month recurring compute credit on Starter. "
                "A payment method may be required for the full credit; "
                "set a budget watch, overage can bill.",
        "steps": [
            "Create a Modal account and open Settings, then API tokens.",
            "Create a token pair (token id ak-... and token secret as-...).",
            "Paste both below and save. That is the whole setup.",
        ],
        "url": "https://modal.com/settings/tokens",
    },
    "vercel": {
        "label": "Vercel Sandbox",
        "free": "Hobby allowance is hard-capped monthly (active CPU, "
                "memory, creations). When it runs out, creation pauses "
                "instead of billing overage.",
        "steps": [
            "Create a Vercel account and a project (any empty project works).",
            "Create an access token in Account Settings, then Tokens.",
            "Copy the team id and project id from the project settings.",
            "Paste token, team id and project id below and save.",
        ],
        "url": "https://vercel.com/account/settings/tokens",
    },
    "e2b": {
        "label": "E2B",
        "free": "$100 one-time credit on Hobby, then pay as you go.",
        "steps": [
            "Create an E2B account and open the API keys page.",
            "Create a key and paste it below.",
        ],
        "url": "https://e2b.dev/dashboard",
    },
}


def _env_credentials(provider: str) -> dict:
    out = {}
    for field_name, env_name in CREDENTIAL_ENV.get(provider, {}).items():
        value = str(getattr(settings, env_name, "") or os.environ.get(env_name) or "").strip()
        if value:
            out[field_name] = value
    return out


def _stored_credentials(db, provider: str) -> dict:
    if db is None:
        return {}
    try:
        row = db.get(SANDBOX_CREDENTIALS, provider)
    except Exception:
        return {}
    blob = (row or {}).get("encrypted_credentials")
    if not blob:
        return {}
    try:
        from app.services import secret_service

        parsed = json.loads(secret_service.decrypt_value(blob))
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {k: str(v).strip() for k, v in parsed.items()
            if k in CREDENTIAL_FIELDS.get(provider, ()) and str(v or "").strip()}


def resolve_credentials(db, provider: str) -> tuple[dict, str]:
    """(credentials, source) server-side only. Env wins when complete."""
    fields = CREDENTIAL_FIELDS.get(provider, ())
    if not fields:
        return {}, ""
    env = _env_credentials(provider)
    if all(env.get(f) for f in fields):
        return env, "env"
    stored = _stored_credentials(db, provider)
    if all(stored.get(f) for f in fields):
        return stored, "settings"
    return {}, ""


def credential_status(db, provider: str) -> dict:
    creds, source = resolve_credentials(db, provider)
    first = creds.get(CREDENTIAL_FIELDS[provider][0], "") if provider in CREDENTIAL_FIELDS else ""
    return {
        "provider": provider,
        "configured": bool(source),
        "source": source or None,
        "hint": f"…{first[-4:]}" if len(first) >= 4 else None,
        "fields": list(CREDENTIAL_FIELDS.get(provider, ())),
        "env": [CREDENTIAL_ENV[provider][f] for f in CREDENTIAL_FIELDS.get(provider, ())],
        "guide": SETUP_GUIDE.get(provider),
    }


def set_credentials(db, provider: str, values: dict, user_id: str | None = None) -> dict:
    if provider not in CREDENTIAL_FIELDS:
        raise SandboxError(f"Provider '{provider}' takes no pasted credentials.", status_code=404)
    cleaned = {f: str((values or {}).get(f) or "").strip() for f in CREDENTIAL_FIELDS[provider]}
    missing = [f for f, v in cleaned.items() if not v]
    if missing:
        raise SandboxError(f"Missing: {', '.join(missing)}. Paste every field, then save.", status_code=400)
    if resolve_credentials(db, provider)[1] == "env":
        raise SandboxError("This provider is configured in env; env wins over Settings. Change the env vars instead.", status_code=409)
    from app.services import secret_service

    db.set(SANDBOX_CREDENTIALS, provider, stamp({
        "id": provider,
        "provider": provider,
        "encrypted_credentials": secret_service.encrypt_value(json.dumps(cleaned)),
        "updated_by": str(user_id) if user_id else None,
    }))
    return credential_status(db, provider)


def delete_credentials(db, provider: str) -> dict:
    if provider not in CREDENTIAL_FIELDS:
        raise SandboxError(f"Provider '{provider}' takes no pasted credentials.", status_code=404)
    if resolve_credentials(db, provider)[1] == "env":
        raise SandboxError("This provider is configured in env; remove the env vars instead.", status_code=409)
    db.delete(SANDBOX_CREDENTIALS, provider)
    return credential_status(db, provider)


def _sdk_installed(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return name in sys.modules


class MicrosandboxProvider:
    name = "microsandbox"

    def health(self) -> dict:
        if sys.platform.startswith("linux") and not os.path.exists("/dev/kvm"):
            return {"available": False,
                    "detail": "Needs /dev/kvm (KVM host). This host has none, "
                              "so Microsandbox cannot run here."}
        if not _sdk_installed("microsandbox"):
            return {"available": False,
                    "detail": "microsandbox SDK not installed. Install it on a "
                              "KVM host to enable this provider."}
        return {"available": True, "detail": "KVM present and SDK installed."}

    async def run(self, request: SandboxRequest) -> SandboxResult:
        health = self.health()
        if not health["available"]:
            raise SandboxError(health["detail"], status_code=503)
        if request.network == "allowlist":
            raise SandboxError(
                "Microsandbox allowlist egress is not wired yet. Run with "
                "network off, or pick the E2B provider for allowlisted egress.",
                status_code=400,
            )
        started = time.monotonic()
        payload = json.dumps({"code": request.code, "params": request.params})

        def _run_sync() -> tuple[str, str, int]:
            # Optional SDK, imported here so installs without it boot
            # fine. The SDK is pre-1.0; this adapter is pinned to the
            # documented create/exec shape and contract-tested with a
            # fake in the test suite.
            from microsandbox import Sandbox  # type: ignore

            sandbox = Sandbox.create(
                name=f"agentos-{code_hash(request.code)[:12]}",
                image=settings.AGENTOS_SANDBOX_IMAGE,
                memory_mb=request.memory_mb,
                cpus=request.cpus,
                network="none",
            )
            try:
                out = sandbox.exec(
                    ["python3", "-c", _WRAPPER],
                    stdin=payload,
                    timeout=request.timeout_seconds,
                )
                return (getattr(out, "stdout", "") or "",
                        getattr(out, "stderr", "") or "",
                        int(getattr(out, "exit_code", 0) or 0))
            finally:
                try:
                    sandbox.kill()
                except Exception:
                    pass

        try:
            stdout, stderr, exit_code = await asyncio.wait_for(
                asyncio.to_thread(_run_sync), timeout=request.timeout_seconds + 15
            )
        except asyncio.TimeoutError:
            raise SandboxError(
                f"Python tool timed out after {request.timeout_seconds}s in Microsandbox.",
                status_code=504,
            )
        parsed = _parse_wrapper_output(stdout)
        if parsed is None:
            parsed = {"result": None, "stdout": stdout,
                      "error": stderr or "Sandbox returned no result."}
        return _finish(self.name, request, started, parsed, stderr, exit_code)


class E2BProvider:
    name = "e2b"

    def health(self, credentials: dict | None = None) -> dict:
        creds = credentials if credentials is not None else _env_credentials("e2b")
        if not creds.get("api_key"):
            return {"available": False,
                    "detail": "No E2B API key configured. Paste it in "
                              "Settings > Sandbox or set E2B_API_KEY."}
        if importlib.util.find_spec("e2b_code_interpreter") is None:
            return {"available": False,
                    "detail": "e2b-code-interpreter SDK not installed."}
        return {"available": True, "detail": "E2B API key configured and SDK installed."}

    async def run(self, request: SandboxRequest) -> SandboxResult:
        health = self.health(request.credentials or None)
        if not health["available"]:
            raise SandboxError(health["detail"], status_code=503)
        started = time.monotonic()
        script = (
            "import json, sys\n"
            f"sys.stdin = __import__('io').StringIO({json.dumps(json.dumps({'code': request.code, 'params': request.params}))})\n"
            + _WRAPPER
        )

        def _run_sync() -> tuple[str, str]:
            from e2b_code_interpreter import Sandbox  # type: ignore

            kwargs: dict = {
                "api_key": (request.credentials or _env_credentials("e2b")).get("api_key"),
                "timeout": request.timeout_seconds + 30,
            }
            if settings.AGENTOS_E2B_TEMPLATE:
                kwargs["template"] = settings.AGENTOS_E2B_TEMPLATE
            # Network off by default. Allowlist maps to E2B egress
            # rules when the SDK supports them; if this SDK build
            # rejects the option we fail closed, never open.
            if request.network == "off":
                kwargs["allow_internet_access"] = False
            else:
                kwargs["network"] = {"allow_out": list(request.allowlist),
                                     "deny_out": ["0.0.0.0/0"]}
            try:
                sandbox = Sandbox.create(**kwargs)
            except TypeError as exc:
                raise SandboxError(
                    "This E2B SDK build cannot enforce the requested network "
                    f"policy, refusing to run open: {exc}",
                    status_code=503,
                )
            try:
                execution = sandbox.run_code(script, timeout=request.timeout_seconds)
                stdout = "\n".join(getattr(execution.logs, "stdout", []) or [])
                stderr = "\n".join(getattr(execution.logs, "stderr", []) or [])
                if getattr(execution, "error", None):
                    err = execution.error
                    stderr = (stderr + "\n" + str(getattr(err, "traceback", err))).strip()
                return stdout, stderr
            finally:
                try:
                    sandbox.kill()
                except Exception:
                    pass

        try:
            stdout, stderr = await asyncio.wait_for(
                asyncio.to_thread(_run_sync), timeout=request.timeout_seconds + 45
            )
        except asyncio.TimeoutError:
            raise SandboxError(
                f"Python tool timed out after {request.timeout_seconds}s in E2B.",
                status_code=504,
            )
        parsed = _parse_wrapper_output(stdout)
        if parsed is None:
            parsed = {"result": None, "stdout": stdout,
                      "error": stderr or "E2B returned no result."}
        return _finish(self.name, request, started, parsed, stderr,
                       0 if not parsed.get("error") else 1)


import threading

_ENV_LOCK = threading.Lock()


def _with_env(values: dict, fn):
    """Run fn with provider env vars set (documented SDK auth),
    restoring the process env after. Serialized: env is process-wide."""
    with _ENV_LOCK:
        old = {k: os.environ.get(k) for k in values}
        os.environ.update({k: v for k, v in values.items() if v})
        try:
            return fn()
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class ModalProvider:
    """Modal Sandbox: gVisor/VM runtime, block_network by default,
    outbound domain allowlist when the tool asks for one. Auth is the
    token pair (env or Settings paste); the sandbox itself never
    receives the credentials."""

    name = "modal"

    def health(self, credentials: dict | None = None) -> dict:
        creds = credentials if credentials is not None else _env_credentials("modal")
        if not (creds.get("token_id") and creds.get("token_secret")):
            return {"available": False,
                    "detail": "No Modal token pair configured. Paste it in "
                              "Settings > Sandbox or set MODAL_TOKEN_ID and "
                              "MODAL_TOKEN_SECRET."}
        if not _sdk_installed("modal"):
            return {"available": False, "detail": "modal SDK not installed."}
        return {"available": True, "detail": "Modal token configured and SDK installed."}

    def build_create_kwargs(self, request: SandboxRequest) -> dict:
        kwargs: dict = {
            "timeout": request.timeout_seconds + 60,
            "idle_timeout": 60,
            "cpu": (0.125, max(0.125, min(request.cpus, 4.0))),
            "memory": (128, max(128, min(request.memory_mb, 8192))),
        }
        if request.network == "off":
            kwargs["block_network"] = True
        else:
            kwargs["outbound_domain_allowlist"] = list(request.allowlist)
        return kwargs

    async def run(self, request: SandboxRequest) -> SandboxResult:
        creds = request.credentials or _env_credentials("modal")
        health = self.health(creds)
        if not health["available"]:
            raise SandboxError(health["detail"], status_code=503)
        started = time.monotonic()
        payload = json.dumps({"code": request.code, "params": request.params})

        def _run_sync() -> tuple[str, str, int]:
            import modal  # type: ignore

            def _go() -> tuple[str, str, int]:
                app = modal.App.lookup(settings.AGENTOS_MODAL_APP or "agentos-sandbox",
                                       create_if_missing=True)
                try:
                    sandbox = modal.Sandbox.create(
                        app=app,
                        image=modal.Image.debian_slim(python_version="3.12"),
                        **self.build_create_kwargs(request),
                    )
                except TypeError as exc:
                    raise SandboxError(
                        "This Modal SDK build cannot enforce the requested "
                        f"network policy, refusing to run open: {exc}",
                        status_code=503,
                    )
                try:
                    proc = sandbox.exec("python3", "-c", _WRAPPER,
                                        timeout=request.timeout_seconds)
                    proc.stdin.write(payload.encode())
                    proc.stdin.write_eof()
                    stdout = proc.stdout.read()
                    stderr = proc.stderr.read()
                    proc.wait()
                    return (stdout or "", stderr or "",
                            int(getattr(proc, "returncode", 0) or 0))
                finally:
                    try:
                        sandbox.terminate()
                    except Exception:
                        pass

            return _with_env(
                {"MODAL_TOKEN_ID": creds["token_id"],
                 "MODAL_TOKEN_SECRET": creds["token_secret"]}, _go)

        try:
            stdout, stderr, exit_code = await asyncio.wait_for(
                asyncio.to_thread(_run_sync), timeout=request.timeout_seconds + 90)
        except asyncio.TimeoutError:
            raise SandboxError(
                f"Python tool timed out after {request.timeout_seconds}s in Modal.",
                status_code=504)
        parsed = _parse_wrapper_output(stdout)
        if parsed is None:
            parsed = {"result": None, "stdout": stdout,
                      "error": stderr or "Modal returned no result."}
        return _finish(self.name, request, started, parsed, stderr, exit_code)


class VercelProvider:
    """Vercel Sandbox: Firecracker microVM, network policy deny-all
    by default, domain allowlist when the tool asks for one. Auth is
    token + team id + project id (env or Settings paste); the token
    never enters the sandbox. If the installed SDK cannot express
    the network policy we fail closed, never run open."""

    name = "vercel"

    def health(self, credentials: dict | None = None) -> dict:
        creds = credentials if credentials is not None else _env_credentials("vercel")
        if not all(creds.get(f) for f in ("token", "team_id", "project_id")):
            return {"available": False,
                    "detail": "No Vercel token/team/project configured. Paste "
                              "them in Settings > Sandbox or set VERCEL_TOKEN, "
                              "VERCEL_TEAM_ID and VERCEL_PROJECT_ID."}
        if not _sdk_installed("vercel"):
            return {"available": False, "detail": "vercel-sandbox SDK not installed."}
        return {"available": True, "detail": "Vercel credentials configured and SDK installed."}

    def network_policy(self, request: SandboxRequest):
        if request.network == "off":
            return "deny-all"
        return {"allow": list(request.allowlist)}

    async def run(self, request: SandboxRequest) -> SandboxResult:
        creds = request.credentials or _env_credentials("vercel")
        health = self.health(creds)
        if not health["available"]:
            raise SandboxError(health["detail"], status_code=503)
        started = time.monotonic()
        payload = json.dumps({"code": request.code, "params": request.params}).encode()

        def _run_sync() -> tuple[str, str, int]:
            from vercel import sandbox as vercel_sandbox  # type: ignore
            from vercel.api import session  # type: ignore
            from vercel.sandbox import sync as sync_sandbox  # type: ignore

            def _go() -> tuple[str, str, int]:
                with session():
                    kwargs: dict = {
                        "resources": vercel_sandbox.SandboxResources(
                            vcpus=1 if request.cpus <= 1 else 2,
                            memory=max(512, min(request.memory_mb, 8192))),
                        "network_policy": self.network_policy(request),
                        "timeout": (request.timeout_seconds + 60) * 1000,
                    }
                    try:
                        instance_cm = sync_sandbox.create_sandbox(**kwargs)
                    except TypeError as exc:
                        raise SandboxError(
                            "This Vercel SDK build cannot enforce the "
                            f"requested network policy, refusing to run open: {exc}",
                            status_code=503,
                        )
                    with instance_cm as instance:
                        result = instance.run_command(
                            "python3", ["-c", _WRAPPER],
                            input=payload, capture_output=True)
                        stdout = result.stdout or b""
                        stderr = result.stderr or b""
                        return (stdout.decode(errors="replace") if isinstance(stdout, bytes) else str(stdout),
                                stderr.decode(errors="replace") if isinstance(stderr, bytes) else str(stderr),
                                int(getattr(result, "returncode", 0) or 0))

            return _with_env(
                {"VERCEL_TOKEN": creds["token"],
                 "VERCEL_TEAM_ID": creds["team_id"],
                 "VERCEL_PROJECT_ID": creds["project_id"]}, _go)

        try:
            stdout, stderr, exit_code = await asyncio.wait_for(
                asyncio.to_thread(_run_sync), timeout=request.timeout_seconds + 90)
        except asyncio.TimeoutError:
            raise SandboxError(
                f"Python tool timed out after {request.timeout_seconds}s in Vercel Sandbox.",
                status_code=504)
        parsed = _parse_wrapper_output(stdout)
        if parsed is None:
            parsed = {"result": None, "stdout": stdout,
                      "error": stderr or "Vercel Sandbox returned no result."}
        return _finish(self.name, request, started, parsed, stderr, exit_code)


class DockerGvisorProvider:
    name = "docker_gvisor"

    def _runtimes(self) -> dict | None:
        docker = shutil.which("docker")
        if not docker:
            return None
        try:
            out = subprocess.run(
                [docker, "info", "--format", "{{json .Runtimes}}"],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        if out.returncode != 0:
            return None
        try:
            return json.loads(out.stdout or "{}")
        except ValueError:
            return None

    def health(self) -> dict:
        if not shutil.which("docker"):
            return {"available": False, "detail": "Docker is not installed on this host."}
        runtimes = self._runtimes()
        if runtimes is None:
            return {"available": False,
                    "detail": "Docker daemon not reachable from this process."}
        if "runsc" not in runtimes:
            return {"available": False,
                    "detail": "gVisor runtime (runsc) is not registered with Docker. "
                              "Plain Docker is not a sandbox, so this stays off "
                              "until runsc is installed."}
        return {"available": True, "detail": "Docker with gVisor (runsc) runtime."}

    def build_command(self, request: SandboxRequest) -> list[str]:
        return [
            shutil.which("docker") or "docker", "run", "--rm", "-i",
            "--runtime=runsc",
            "--network", "none",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--read-only",
            "--tmpfs", "/tmp:size=64m",
            "--memory", f"{request.memory_mb}m",
            "--cpus", str(request.cpus),
            "--pids-limit", "128",
            "--user", "65534:65534",
            "-e", "PYTHONDONTWRITEBYTECODE=1",
            settings.AGENTOS_SANDBOX_IMAGE,
            "python3", "-c", _WRAPPER,
        ]

    async def run(self, request: SandboxRequest) -> SandboxResult:
        health = self.health()
        if not health["available"]:
            raise SandboxError(health["detail"], status_code=503)
        if request.network == "allowlist":
            raise SandboxError(
                "Docker+gVisor cannot enforce a hostname allowlist here. "
                "Run with network off, or pick E2B for allowlisted egress.",
                status_code=400,
            )
        started = time.monotonic()
        payload = json.dumps({"code": request.code, "params": request.params})
        proc = await asyncio.create_subprocess_exec(
            *self.build_command(request),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(payload.encode()),
                timeout=request.timeout_seconds + 10,
            )
        except asyncio.TimeoutError:
            proc.kill()
            raise SandboxError(
                f"Python tool timed out after {request.timeout_seconds}s in Docker+gVisor.",
                status_code=504,
            )
        stdout = stdout_b.decode(errors="replace")
        stderr = stderr_b.decode(errors="replace")
        parsed = _parse_wrapper_output(stdout)
        if parsed is None:
            parsed = {"result": None, "stdout": stdout,
                      "error": stderr or "Sandbox returned no result."}
        return _finish(self.name, request, started, parsed, stderr,
                       proc.returncode)


# ─── Pyodide tier: restricted pure Python ──────────────────────────
# In a real Pyodide deployment this code runs in WASM. Here the same
# capability contract is enforced with an AST allowlist plus a capped
# subprocess with an empty environment: no imports beyond pure stdlib
# helpers, no dunder access, no open/eval/exec/getattr tricks. It is
# labelled capability-limited and never selected by auto.

_PYODIDE_ALLOWED_IMPORTS = {
    "math", "json", "datetime", "statistics", "re", "decimal",
    "fractions", "itertools", "collections", "string", "textwrap",
    "unicodedata", "calendar", "random", "hashlib", "base64",
}
_PYODIDE_BANNED_NAMES = {
    "open", "eval", "exec", "compile", "input", "__import__",
    "getattr", "setattr", "delattr", "globals", "locals", "vars",
    "dir", "help", "breakpoint", "exit", "quit", "memoryview",
    "object", "type", "super",
}


def check_pyodide_tier(code: str) -> list[str]:
    """Capability problems for the restricted tier, empty when clean."""
    problems: list[str] = []
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return [f"syntax error: {exc.msg} (line {exc.lineno})"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root not in _PYODIDE_ALLOWED_IMPORTS:
                    problems.append(
                        f"import {alias.name} is not available in the "
                        "capability-limited tier"
                    )
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".")[0]
            if root not in _PYODIDE_ALLOWED_IMPORTS:
                problems.append(
                    f"import from {node.module} is not available in the "
                    "capability-limited tier"
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                problems.append(f"attribute {node.attr} is not allowed in the restricted tier")
        elif isinstance(node, ast.Name):
            if node.id in _PYODIDE_BANNED_NAMES or node.id.startswith("__"):
                problems.append(f"{node.id} is not allowed in the restricted tier")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            problems.append("global/nonlocal is not allowed in the restricted tier")
    return sorted(set(problems))


_PYODIDE_RUNNER = r'''
import io, json, resource, sys, traceback
try:
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_AS, (512 * 1024 * 1024, 512 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    resource.setrlimit(resource.RLIMIT_NOFILE, (16, 16))
except Exception:
    pass
payload = json.load(sys.stdin)
''' + _WRAPPER.split("payload = json.load(sys.stdin)", 1)[1]


class PyodideTierProvider:
    name = "pyodide"

    def health(self) -> dict:
        return {
            "available": True,
            "detail": "Capability-limited pure-Python tier (restricted AST, "
                      "no files, network, subprocess or native packages). "
                      "Explicit opt-in only, never picked by auto.",
            "capability_limited": True,
        }

    async def run(self, request: SandboxRequest) -> SandboxResult:
        if request.network != "off":
            raise SandboxError(
                "The capability-limited tier has no network. Turn network off.",
                status_code=400,
            )
        problems = check_pyodide_tier(request.code)
        if problems:
            raise SandboxError(
                "This code needs a real sandbox: " + "; ".join(problems),
                status_code=400,
            )
        started = time.monotonic()
        payload = json.dumps({"code": request.code, "params": request.params})
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-c", _PYODIDE_RUNNER,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
            cwd="/tmp",
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(payload.encode()),
                timeout=request.timeout_seconds,
            )
        except asyncio.TimeoutError:
            proc.kill()
            raise SandboxError(
                f"Python tool timed out after {request.timeout_seconds}s.",
                status_code=504,
            )
        stdout = stdout_b.decode(errors="replace")
        stderr = stderr_b.decode(errors="replace")
        parsed = _parse_wrapper_output(stdout)
        if parsed is None:
            parsed = {"result": None, "stdout": stdout,
                      "error": stderr or "Restricted tier returned no result."}
        return _finish(self.name, request, started, parsed, stderr,
                       proc.returncode)


_REGISTRY: dict[str, SandboxProvider] = {
    "microsandbox": MicrosandboxProvider(),
    "modal": ModalProvider(),
    "vercel": VercelProvider(),
    "e2b": E2BProvider(),
    "docker_gvisor": DockerGvisorProvider(),
    "pyodide": PyodideTierProvider(),
}


def register_provider(provider: SandboxProvider) -> None:
    """Test seam: contract tests register a fake provider here."""
    _REGISTRY[provider.name] = provider


def _health_of(provider, db=None) -> dict:
    creds, _source = resolve_credentials(db, getattr(provider, "name", ""))
    try:
        return provider.health(creds or None)
    except TypeError:
        return provider.health()


def provider_status(db=None) -> dict:
    """Health for every provider plus what auto would pick right now."""
    providers = []
    for name in PROVIDERS:
        health = _health_of(_REGISTRY[name], db)
        entry = {"name": name, **health}
        if name in CREDENTIAL_FIELDS:
            entry["credentials"] = credential_status(db, name)
        providers.append(entry)
    configured = (settings.AGENTOS_SANDBOX_PROVIDER or "auto").strip().lower()
    try:
        selected = select_provider(db=db).name
    except SandboxError:
        selected = None
    return {
        "configured": configured,
        "selected": selected,
        "providers": providers,
        "setup_hint": (
            "Paste a Modal or Vercel key in Settings > Sandbox (free "
            "tiers), or set AGENTOS_SANDBOX_PROVIDER to microsandbox "
            "(KVM host), modal, vercel, e2b, docker_gvisor, or pyodide "
            "for the capability-limited pure-Python tier. With none "
            "available, Python tools save but refuse to run."
        ),
    }


def select_provider(requested: str | None = None, db=None) -> SandboxProvider:
    """Resolve the provider for one run, failing closed.

    A per-tool request wins over the host setting. ``auto`` walks the
    real sandboxes only (self-hosted first, then the free hosted
    tiers). An explicit provider that is unavailable is an error
    naming why, never a silent downgrade.
    """
    wanted = (requested or settings.AGENTOS_SANDBOX_PROVIDER or "auto").strip().lower()
    if wanted == "none":
        raise SandboxError(
            "Python code tools are disabled on this host "
            "(AGENTOS_SANDBOX_PROVIDER=none).",
            status_code=503,
        )
    if wanted == "auto":
        for name in AUTO_ORDER:
            provider = _REGISTRY[name]
            if _health_of(provider, db)["available"]:
                return provider
        raise SandboxError(
            "No sandbox provider is available on this host, so Python "
            "code will not run unsandboxed. Paste a Modal or Vercel key "
            "in Settings > Sandbox, or set up Microsandbox (KVM), E2B, "
            "or Docker+gVisor (runsc), or explicitly choose the "
            "capability-limited pyodide tier. The tool is saved and "
            "will run once a provider is ready.",
            status_code=503,
        )
    provider = _REGISTRY.get(wanted)
    if provider is None:
        raise SandboxError(f"Unknown sandbox provider '{wanted}'.", status_code=400)
    health = _health_of(provider, db)
    if not health["available"]:
        raise SandboxError(
            f"Sandbox provider '{wanted}' is not available: {health['detail']}",
            status_code=503,
        )
    return provider


async def execute_python_tool(tool: dict, params: dict | None, db=None) -> dict:
    """Run one python tool through its sandbox. Result dict is the
    tool result: ok, result, stdout, provider, duration, code hash."""
    tool_params = validate_python_tool_params(tool.get("parameters") or {})
    request = SandboxRequest(
        code=tool_params["code"],
        params=params or {},
        timeout_seconds=tool_params["timeout_seconds"],
        network=tool_params["network"],
        allowlist=tool_params["allowlist"],
        memory_mb=max(64, min(int(settings.AGENTOS_SANDBOX_MEMORY_MB or 512), 4096)),
        cpus=max(0.1, min(float(settings.AGENTOS_SANDBOX_CPUS or 1.0), 8.0)),
    )
    provider = select_provider(tool_params.get("sandbox_provider"), db=db)
    request.credentials, _source = resolve_credentials(db, provider.name)
    result = await provider.run(request)
    if not result.code_hash:
        result.code_hash = code_hash(request.code)
    out = result.to_dict()
    if not result.ok and not out.get("error"):
        out["error"] = "Python tool failed in the sandbox."
    return out


async def test_python_code(code: str, params: dict | None,
                           sandbox_provider: str | None = None,
                           network: str = "off",
                           allowlist: list[str] | None = None,
                           db=None) -> dict:
    """Run unsaved code from the editor Test button (member+ only at
    the API layer; the click is the approval for this one run)."""
    tool = {"tool_type": "python", "parameters": {
        "code": code, "network": network, "allowlist": allowlist or [],
        **({"sandbox_provider": sandbox_provider} if sandbox_provider else {}),
    }}
    return await execute_python_tool(tool, params, db=db)
