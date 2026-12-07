"""Data access - pluggable storage backend, picked by STORAGE_BACKEND.

``get_db`` builds a fresh backend handle per request via
:func:`app.core.db.make_db` (T22, B16): Firestore in shared mode,
SQLite in local mode, any SQL database behind a ``DATABASE_URL``
(``sql`` / ``postgres`` / ``mysql``), or MongoDB (``mongo``). No
credentials are needed at import time, so tests and API-only builds
work without Firebase.

Per-request, not a process singleton: the old module-level ``_db``
was created once at import and yielded to every request, so one
request's handle (and its connection) was shared by all of them.
Backends that hold a connection (SQLite, SQL, Mongo) are closed when
the request ends; backends without a ``close`` (Firestore, whose
client is itself cached in ``app.core.firebase``) are left alone.
The SQLAlchemy engine underneath is a process-wide pool shared by
handles for the same URL (see ``app.core.db``), so per-request
construction does not rebuild the pool.
"""

import logging

from app.core.db import make_db

logger = logging.getLogger(__name__)


def get_db():
    """FastAPI dependency yielding a fresh storage backend per request."""
    db = make_db()
    try:
        yield db
    finally:
        close = getattr(db, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                # A failed close must not fail the request that just
                # finished; the handle is being discarded either way.
                logger.debug("per-request db close failed", exc_info=True)
