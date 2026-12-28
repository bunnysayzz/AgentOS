"""Structured code runner: one service, many callers.

Python code tools run here by default. Later callers (workflow code
nodes, agent code-mode, evals, prompt transforms) submit the same
CodeRunRequest instead of growing their own sandbox glue.

The default engine is Monty (pydantic-monty): a sandboxed Python
subset that runs in-process, needs no external key, no account and
no special host, so it works on Heroku and any self-host. Guest code
has no filesystem, environment, subprocess or network primitives.
Egress exists only through host functions granted per run:
http_request with an exact-host https allowlist, or typed host
functions the caller passes in. Credentials never enter the guest;
host functions run server-side and only their return value crosses.

Limits are always set (Monty defaults are off): memory, feed and
turn duration, total sleep and suspensions, per profile. Host-side
caps on result size and stdout sit on top.

Honest subset: Monty is not full CPython. No third-party packages
(no numpy, pandas or requests), and some stdlib modules are absent
(for example enum). Code that needs full CPython belongs on the
self-hosted Microsandbox or Docker+gVisor providers, which sit
behind the same sandbox interface in sandbox_service. A future
engine (for example Eryx) can sit behind CodeRunnerService the
same way; no Monty types leak to callers.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

LIMIT_PROFILES: dict[str, dict] = {
    "tool": {
        "max_memory": 32_000_000,
        "max_feed_duration_secs": 5.0,
        "max_turn_duration_secs": 5.0,
        "max_total_sleep_secs": 2.0,
        "max_suspensions": 200,
    },
    "workflow_node": {
        "max_memory": 64_000_000,
        "max_feed_duration_secs": 15.0,
        "max_turn_duration_secs": 15.0,
        "max_total_sleep_secs": 5.0,
        "max_suspensions": 500,
    },
    "agent_code_mode": {
        "max_memory": 32_000_000,
        "max_feed_duration_secs": 10.0,
        "max_turn_duration_secs": 10.0,
        "max_total_sleep_secs": 2.0,
        "max_suspensions": 500,
    },
}
MAX_RESULT_CHARS = 200_000
MAX_STDOUT_CHARS = 50_000
MAX_HTTP_RESPONSE_CHARS = 50_000


@dataclass
class CodeRunRequest:
    code: str
    inputs: dict = field(default_factory=dict)
    profile: str = "tool"
    # Exact hostnames the guest may reach through http_request.
    # Empty means the name does not exist in the guest at all.
    http_allowlist: list[str] = field(default_factory=list)
    # Extra typed capabilities, name to sync or async callable.
    host_functions: dict = field(default_factory=dict)


@dataclass
class CodeRunResult:
    ok: bool
    value: object = None
    stdout: str = ""
    error_type: str = ""
    error: str = ""
    duration_ms: float = 0.0
    # Audit of host calls made during the run. Names and, for
    # http_request, method/url/status only. Never arguments that
    # could carry a secret, never credential values.
    host_calls: list = field(default_factory=list)


class CodeRunnerService:
    """Owns one Monty worker pool for the process lifetime.

    Started and stopped from the FastAPI lifespan. run() also starts
    the pool lazily, so tests and one-off scripts work without the
    lifespan; stop() is idempotent.
    """

    def __init__(self, max_processes: int = 4):
        self._max_processes = max_processes
        self._pool = None
        self._start_lock = asyncio.Lock()

    @staticmethod
    def available() -> tuple[bool, str]:
        try:
            import pydantic_monty  # noqa: F401
        except Exception as exc:  # pragma: no cover - install problem
            return False, f"pydantic-monty is not installed: {exc}"
        return True, (
            "Monty sandboxed Python subset, runs on this server, "
            "no external key. No third-party packages (no numpy, "
            "pandas or requests) and some stdlib modules are absent."
        )

    async def start(self) -> None:
        if self._pool is not None:
            return
        async with self._start_lock:
            if self._pool is not None:
                return
            from pydantic_monty import AsyncMonty

            pool = AsyncMonty(
                min_processes=1,
                max_processes=self._max_processes,
                request_timeout=20.0,
                pre_warm=1,
            )
            await pool.__aenter__()
            self._pool = pool

    async def stop(self) -> None:
        pool, self._pool = self._pool, None
        if pool is not None:
            await pool.__aexit__(None, None, None)

    def _make_http_request(self, allowlist: list[str], audit: list):
        allowed = {h.strip().lower() for h in allowlist if h and h.strip()}

        async def http_request(url: str, method: str = "GET") -> dict:
            """Host-side egress. Exact-host allowlist, https only.

            The ssrf_guard explicit network list decides what is
            private (its is_private-free list avoids false positives
            on proxy DNS ranges), and pinned_target pins the
            connection to the checked IP so DNS cannot rebind
            between check and connect. Redirects are not followed.
            """
            from app.services import ssrf_guard

            method = str(method or "GET").upper()
            entry = {"fn": "http_request", "url": str(url), "method": method}
            audit.append(entry)
            parsed = urlparse(str(url))
            if parsed.scheme != "https":
                entry["blocked"] = "only https allowed"
                raise ValueError("only https allowed")
            host = (parsed.hostname or "").lower()
            if host not in allowed:
                entry["blocked"] = "host not in allowlist"
                raise ValueError(f"host not in allowlist: {host}")
            if method not in ("GET", "POST"):
                entry["blocked"] = "method not allowed"
                raise ValueError("method not allowed")
            try:
                target = await asyncio.to_thread(
                    ssrf_guard.pinned_target, str(url), False
                )
            except ssrf_guard.SSRFBlockedError as exc:
                entry["blocked"] = str(exc)
                raise ValueError(str(exc)) from exc
            # trust_env=False: the connection is pinned to the checked
            # IP, so an env proxy must not re-resolve the hostname
            # itself (that would undo the pin, and a proxied host
            # fails with a bare "Invalid port" from the proxy URL).
            async with httpx.AsyncClient(
                timeout=10.0, follow_redirects=False, trust_env=False
            ) as client:
                resp = await client.request(
                    method,
                    target.url,
                    headers=target.headers or None,
                    extensions=target.extensions or None,
                )
            entry["status"] = resp.status_code
            return {
                "status": resp.status_code,
                "text": resp.text[:MAX_HTTP_RESPONSE_CHARS],
            }

        return http_request

    @staticmethod
    def _audited(name: str, fn, audit: list):
        async def wrapper(*args, **kwargs):
            entry = {"fn": name}
            audit.append(entry)
            try:
                value = fn(*args, **kwargs)
                if inspect.isawaitable(value):
                    value = await value
            except Exception as exc:
                entry["error"] = type(exc).__name__
                raise
            entry["ok"] = True
            return value

        return wrapper

    async def run(self, req: CodeRunRequest) -> CodeRunResult:
        limits = LIMIT_PROFILES.get(req.profile)
        if limits is None:
            return CodeRunResult(
                ok=False,
                error_type="UnknownProfile",
                error=f"Unknown code runner profile '{req.profile}'. "
                      f"Use one of: {', '.join(sorted(LIMIT_PROFILES))}.",
            )
        audit: list = []
        external = {
            name: self._audited(name, fn, audit)
            for name, fn in (req.host_functions or {}).items()
        }
        if req.http_allowlist:
            external["http_request"] = self._make_http_request(
                req.http_allowlist, audit
            )
        from pydantic_monty import CollectString

        collector = CollectString()
        started = time.perf_counter()
        try:
            await self.start()
            async with self._pool.checkout(limits=dict(limits)) as session:
                value = await session.feed_run(
                    req.code,
                    inputs=req.inputs or None,
                    external_lookup=external or None,
                    print_callback=collector,
                )
        except Exception as exc:
            return CodeRunResult(
                ok=False,
                error_type=type(exc).__name__,
                error=str(exc)[:2000],
                stdout=collector.output[:MAX_STDOUT_CHARS],
                duration_ms=(time.perf_counter() - started) * 1000,
                host_calls=audit,
            )
        duration_ms = (time.perf_counter() - started) * 1000
        if len(repr(value)) > MAX_RESULT_CHARS:
            return CodeRunResult(
                ok=False,
                error_type="ResultTooLarge",
                error=f"result over {MAX_RESULT_CHARS} character cap",
                stdout=collector.output[:MAX_STDOUT_CHARS],
                duration_ms=duration_ms,
                host_calls=audit,
            )
        return CodeRunResult(
            ok=True,
            value=value,
            stdout=collector.output[:MAX_STDOUT_CHARS],
            duration_ms=duration_ms,
            host_calls=audit,
        )


_service: CodeRunnerService | None = None


def get_code_runner() -> CodeRunnerService:
    """Process-wide runner; the FastAPI lifespan starts/stops it."""
    global _service
    if _service is None:
        _service = CodeRunnerService()
    return _service
