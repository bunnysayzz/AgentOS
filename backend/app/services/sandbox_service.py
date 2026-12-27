"""Python code tools: pluggable sandbox providers.

No provider here needs an external key or account. User Python
never runs unsandboxed on the host:

- ``monty`` (default): sandboxed Python subset via CodeRunnerService
  (app/services/code_runner.py). Runs on this server, Heroku and
  self-host alike, no key. Honest subset: no third-party packages
  (no numpy, pandas or requests), some stdlib modules absent.
  Network is off unless the tool allowlists exact https hosts,
  which the host reaches through ssrf_guard; the guest itself has
  no network, filesystem, environment or subprocess access.
- ``microsandbox``: libkrun microVM, needs /dev/kvm on Linux and the
  optional ``microsandbox`` SDK. Full CPython, self-hosted.
- ``docker_gvisor``: ``docker run --runtime=runsc`` with no socket
  mount, dropped caps, read-only root, network off. Plain Docker
  (runc) is not offered: shared host kernel is not a sandbox.
- ``pyodide``: capability-limited pure-Python tier. AST-restricted,
  no imports beyond a small pure stdlib set, no file/network/process
  access, run in a capped subprocess. This is NOT a security
  boundary for hostile code and only runs when the operator or the
  tool explicitly selects it. Labelled as such everywhere it shows.

``auto`` (the default) picks monty first, then the self-hosted full
CPython providers when the host can do them, and never falls back
to pyodide or the host. Tools saved with a removed hosted provider
name (modal, vercel, e2b) are normalized to auto so they keep
running on monty instead of breaking.

Caps live outside the sandbox: output truncation and the code hash
audit happen here, whichever provider ran. An allowlist is only
honoured by providers that can enforce it (monty); the rest refuse
instead of silently opening the network.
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

from app.core.config import settings

MAX_CODE_CHARS = 50_000
MAX_OUTPUT_CHARS = 20_000
PROVIDERS = ("monty", "microsandbox", "docker_gvisor", "pyodide")
AUTO_ORDER = ("monty", "microsandbox", "docker_gvisor")
# Hosted key-based providers removed Dec 28 2026: saved tools naming
# one normalize to auto (monty) instead of failing.
LEGACY_PROVIDERS = ("modal", "vercel", "e2b")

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
    host_calls: list = field(default_factory=list)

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
            "host_calls": self.host_calls,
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
    if provider in LEGACY_PROVIDERS:
        provider = "auto"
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


def _sdk_installed(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return name in sys.modules


def _monty_harness(code: str) -> str:
    """Append the run(params)/result contract as a final expression.

    Detected host-side with ast so a NameError inside user code is
    never mistaken for a missing run(). Code with neither keeps its
    last expression as the value.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    run_kind = None
    has_result = False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "run":
            run_kind = "async" if isinstance(node, ast.AsyncFunctionDef) else "sync"
        elif isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "result" for t in node.targets
        ):
            has_result = True
    body = code.rstrip() + "\n"
    if run_kind == "async":
        return body + "await run(params)\n"
    if run_kind == "sync":
        return body + "run(params)\n"
    if has_result:
        return body + "result\n"
    return code


class MontyProvider:
    """Default provider: CodeRunnerService (Monty subset, no key).

    Tool profile limits (32 MB, 5s) always apply. Allowlisted https
    egress goes through the host http_request function; credentials
    never enter the guest.
    """

    name = "monty"

    def health(self) -> dict:
        from app.services.code_runner import CodeRunnerService

        available, detail = CodeRunnerService.available()
        return {"available": available, "detail": detail}

    async def run(self, request: SandboxRequest) -> SandboxResult:
        from app.services.code_runner import CodeRunRequest, get_code_runner

        health = self.health()
        if not health["available"]:
            raise SandboxError(health["detail"], status_code=503)
        started = time.monotonic()
        result = await get_code_runner().run(CodeRunRequest(
            code=_monty_harness(request.code),
            inputs={"params": request.params or {}},
            profile="tool",
            http_allowlist=list(request.allowlist)
            if request.network == "allowlist" else [],
        ))
        error = None
        if not result.ok:
            error = f"{result.error_type}: {result.error}" if result.error_type else result.error
            if "ModuleNotFoundError" in error or "No module named" in error:
                error += (
                    " Monty runs a Python subset with no third-party "
                    "packages. For numpy, pandas, requests or full "
                    "CPython, pick the self-hosted microsandbox or "
                    "docker_gvisor provider."
                )
        value = result.value
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            value = str(value)
        stdout = result.stdout or ""
        return SandboxResult(
            ok=result.ok,
            provider=self.name,
            result=value if result.ok else None,
            stdout=stdout[:MAX_OUTPUT_CHARS],
            error=error[:MAX_OUTPUT_CHARS] if error else None,
            exit_code=0 if result.ok else 1,
            duration_ms=int((time.monotonic() - started) * 1000),
            truncated=len(stdout) > MAX_OUTPUT_CHARS,
            code_hash=code_hash(request.code),
            host_calls=result.host_calls,
        )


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
                "network off, or pick monty for allowlisted https egress.",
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
                "Run with network off, or pick monty for allowlisted egress.",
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
    "monty": MontyProvider(),
    "microsandbox": MicrosandboxProvider(),
    "docker_gvisor": DockerGvisorProvider(),
    "pyodide": PyodideTierProvider(),
}


def register_provider(provider: SandboxProvider) -> None:
    """Test seam: contract tests register a fake provider here."""
    _REGISTRY[provider.name] = provider


def _health_of(provider, db=None) -> dict:
    return provider.health()


def provider_status(db=None) -> dict:
    """Health for every provider plus what auto would pick right now."""
    providers = []
    for name in PROVIDERS:
        health = _health_of(_REGISTRY[name], db)
        providers.append({"name": name, **health})
    configured = (settings.AGENTOS_SANDBOX_PROVIDER or "auto").strip().lower()
    if configured in LEGACY_PROVIDERS:
        configured = "auto"
    try:
        selected = select_provider(db=db).name
    except SandboxError:
        selected = None
    return {
        "configured": configured,
        "selected": selected,
        "providers": providers,
        "setup_hint": (
            "Python tools run on monty by default: sandboxed Python "
            "subset on this server, no external key or account. For "
            "full CPython with packages, self-host Microsandbox (KVM "
            "host) or Docker+gVisor (runsc) and pick that provider. "
            "The pyodide tier is capability-limited and explicit only."
        ),
    }


def select_provider(requested: str | None = None, db=None) -> SandboxProvider:
    """Resolve the provider for one run, failing closed.

    A per-tool request wins over the host setting. ``auto`` walks
    monty first, then the self-hosted full CPython providers. An
    explicit provider that is unavailable is an error naming why,
    never a silent downgrade. Removed hosted provider names
    (modal, vercel, e2b) normalize to auto.
    """
    wanted = (requested or settings.AGENTOS_SANDBOX_PROVIDER or "auto").strip().lower()
    if wanted in LEGACY_PROVIDERS:
        wanted = "auto"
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
            "code will not run unsandboxed. Monty ships with the "
            "server and needs no key; if it is unavailable the install "
            "is broken. Self-hosted options: Microsandbox (KVM) or "
            "Docker+gVisor (runsc), or explicitly choose the "
            "capability-limited pyodide tier.",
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
