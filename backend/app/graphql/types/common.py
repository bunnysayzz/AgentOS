"""Shared helpers for the GraphQL types."""

from datetime import datetime


def parse_datetime(value) -> datetime | None:
    """Parse the ISO strings the service rows store into datetimes."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None
