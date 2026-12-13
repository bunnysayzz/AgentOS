"""Connector registry: every connector this build ships.

Add a connector by defining its manifest + handlers (see sdk.py) and
appending it to one of the CONNECTORS lists below. Storage, routes
and agent tool binding pick it up from the registry; nothing else
needs to change.
"""

from app.services.connectors import builtin, google_pg
from app.services.connectors.sdk import (
    AuthField,
    Connector,
    ConnectorAction,
    ConnectorContext,
    ConnectorError,
    ConnectorRegistry,
)

REGISTRY = ConnectorRegistry(builtin.CONNECTORS + google_pg.CONNECTORS)

__all__ = [
    "REGISTRY",
    "AuthField",
    "Connector",
    "ConnectorAction",
    "ConnectorContext",
    "ConnectorError",
    "ConnectorRegistry",
]
