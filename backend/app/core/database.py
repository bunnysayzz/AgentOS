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
The SQLAlchemy engine and the MongoClient underneath are process-wide
pools shared by handles for the same URL (see ``app.core.db``), so
per-request construction does not rebuild the pool.

One exception: a background task started by
``app.services.execution_engine.schedule`` keeps using the handle of
the request that started it, after the response is sent. Such a
handle is *borrowed* (see :func:`borrow_db`): the request-end close
skips it, and the background task closes it when it finishes. Without
this, every scheduled run (agent, team, orchestrator, workflow) would
hit a closed connection and stall in RUNNING forever.
"""

import logging

from app.core.db import AnyDB, make_db

logger = logging.getLogger(__name__)

# Borrow count, kept on the handle itself so any handle type works
# (FirestoreDB, SQLiteDB, SQLDB, MongoDB all allow attributes).
_BORROW_ATTR = "_background_borrowers"


def _borrow_count(db: AnyDB) -> int:
    return int(getattr(db, _BORROW_ATTR, 0) or 0)


def _close_handle(db: AnyDB) -> None:
    close = getattr(db, "close", None)
    if callable(close):
        try:
            close()
        except Exception:
            # A failed close must not fail the request that just
            # finished; the handle is being discarded either way.
            logger.debug("per-request db close failed", exc_info=True)


def borrow_db(db: AnyDB) -> AnyDB:
    """Mark a handle as in use by a background task; returns it unchanged.

    Call this before handing a request-scoped handle to
    ``execution_engine.schedule``. The request-end close in
    :func:`get_db` then skips the handle, and the background task
    closes it via :func:`release_db` when it finishes.
    """
    setattr(db, _BORROW_ATTR, _borrow_count(db) + 1)
    return db


def release_db(db: AnyDB) -> None:
    """Drop one background borrow; closes the handle at zero borrowers."""
    remaining = max(0, _borrow_count(db) - 1)
    setattr(db, _BORROW_ATTR, remaining)
    if remaining == 0:
        _close_handle(db)


def get_db():
    """FastAPI dependency yielding a fresh storage backend per request."""
    db = make_db()
    try:
        yield db
    finally:
        # A handle borrowed by a background task outlives the request:
        # the task closes it when it finishes (see release_db).
        if _borrow_count(db) == 0:
            _close_handle(db)
