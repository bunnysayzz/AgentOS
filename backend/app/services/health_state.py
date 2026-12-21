"""Shared connection-health derivation.

Connected must mean a real call succeeded recently, never just a
saved credential. Every surface (connectors, providers, MCP) derives
the same state from last_tested_at + last_error.
"""
from datetime import datetime, timezone

STALE_AFTER_HOURS = 24


def health_state(last_tested_at=None, last_error=None, status=None) -> str:
    if last_error or status == "error":
        return "error"
    if not last_tested_at:
        return "unknown"
    try:
        ts = datetime.fromisoformat(str(last_tested_at).replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    except ValueError:
        return "unknown"
    age_h = (datetime.now(timezone.utc) - ts).total_seconds() / 3600
    return "stale" if age_h > STALE_AFTER_HOURS else "healthy"
