"""Data access - pluggable storage backend, Firestore or local SQLite.

``get_db`` yields the backend selected by :func:`app.core.db.make_db`:
SQLite (``backend/data/agentos.db``) in local mode, Cloud Firestore in
shared mode. No credentials are needed at import time, so tests and
API-only builds work without Firebase.

``Base`` (a plain SQLAlchemy declarative base) is kept solely so the ORM
model files - which define the enum types that ``app.schemas`` re-export -
remain importable. No tables are ever created or queried at runtime.
"""

from sqlalchemy.orm import DeclarativeBase

from app.core.db import make_db


class Base(DeclarativeBase):
    """Compatibility base class for ORM model definitions (unused at runtime)."""


_db = make_db()


def get_db():
    """FastAPI dependency that yields the configured storage backend."""
    yield _db
