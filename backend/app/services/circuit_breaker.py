"""Per-tool circuit breaker (in-memory, per process).

A tool that keeps failing is stopped before it burns the run budget:
after 3 consecutive failed calls the breaker opens, calls fail fast
without going out, and after a 60s cooldown one probe call is allowed
through. A successful probe closes the breaker; a failed probe re-opens
it. This is the LangChain/CircuitBreaker shape, small and local.

Honest limit: the state lives in this process only. On a multi-worker
deploy each worker tracks its own breaker. The live app runs one
Heroku Eco dyno (one process) today, so that is the real behavior.
"""

import time

OPEN_AFTER_FAILURES = 3
COOLDOWN_SECONDS = 60

# tool_id -> {"failures": int, "opened_at": float | None, "state": str}
_breakers: dict[str, dict] = {}


def _state(tool_id: str) -> dict:
    entry = _breakers.get(str(tool_id))
    if entry is None:
        entry = {"failures": 0, "opened_at": None, "state": "closed"}
        _breakers[str(tool_id)] = entry
    return entry


def breaker_state(tool_id: str) -> dict:
    """Public breaker state for a tool: closed/open/half-open + counters."""
    entry = _state(tool_id)
    state = entry["state"]
    if state == "open" and entry["opened_at"] is not None:
        if time.monotonic() - entry["opened_at"] >= COOLDOWN_SECONDS:
            state = "half-open"
    return {
        "state": state,
        "failures": entry["failures"],
        "opened_at": entry["opened_at"],
    }


def check_breaker(tool_id: str) -> str | None:
    """Error message when the breaker blocks a call, else None.

    A half-open breaker lets one probe call through: this call returns
    None and the caller must record the outcome, so a failed probe
    re-opens it instead of staying half-open forever.
    """
    entry = _state(tool_id)
    if entry["state"] == "closed":
        return None
    if entry["state"] == "open":
        if entry["opened_at"] is not None and time.monotonic() - entry["opened_at"] >= COOLDOWN_SECONDS:
            entry["state"] = "half-open"
            return None
        return (
            f"circuit open for tool '{tool_id}' after {entry['failures']} "
            f"failures, retry after {COOLDOWN_SECONDS}s"
        )
    return None


def record_success(tool_id: str) -> None:
    """A good call closes the breaker and clears the failure count."""
    entry = _state(tool_id)
    entry["failures"] = 0
    entry["opened_at"] = None
    entry["state"] = "closed"


def record_failure(tool_id: str) -> None:
    """A failed call counts toward opening the breaker."""
    entry = _state(tool_id)
    entry["failures"] = entry["failures"] + 1
    if entry["state"] == "half-open" or entry["failures"] >= OPEN_AFTER_FAILURES:
        entry["state"] = "open"
        entry["opened_at"] = time.monotonic()


def reset_breaker(tool_id: str) -> None:
    """Drop the breaker state (tests, and operator resets)."""
    _breakers.pop(str(tool_id), None)
