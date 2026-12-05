#!/usr/bin/env python3
"""Move AgentOS data between storage backends.

Changing STORAGE_BACKEND never moves data (the Dify/Langflow rule):
this explicit command does, with a per-collection row-count check, so a
switch is a deliberate, verified operation instead of silent data loss.

Usage:
  # Dry run: show what would move, move nothing.
  python scripts/migrate_storage.py --source firestore --target sql \\
      --target-url postgresql://user:pass@host:5432/agentos --dry-run

  # Copy everything, then verify counts match.
  python scripts/migrate_storage.py --source firestore --target sql \\
      --target-url postgresql://user:pass@host:5432/agentos

  # Only some collections, or list what the source holds.
  python scripts/migrate_storage.py --source sqlite --target mongo \\
      --target-uri mongodb://localhost:27017/agentos --collections users workspaces
  python scripts/migrate_storage.py --source firestore --list-collections

Backends: firestore | sqlite | sql | postgres | mysql | mongo.
--source-url / --target-url are DATABASE_URL values for the SQL backends
(and a mongodb:// URL for mongo); --source-uri / --target-uri are the
MongoDB connection strings. SQLite uses --source-path / --target-path
(default backend/data/agentos.db).

Keep the same SECRET_KEY and ENCRYPTION_KEY on the target install, or
stored provider keys and secrets become undecryptable (same rule as
Langflow's LANGFLOW_SECRET_KEY). The copy is idempotent: re-running it
overwrites the same document ids, so a failed run can simply be retried.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Collections known to exist in AgentOS. This list is only a fallback
# for source backends that cannot enumerate their own collections: the
# copy set now defaults to what the source actually holds (see
# resolve_collections). --collections overrides it, --list-collections
# shows what the source holds (for backends that can enumerate).
COLLECTIONS = [
    "users",
    "workspaces",
    "workspace_members",
    "agents",
    "workflows",
    "tools",
    "prompts",
    "secrets",
    "artifacts",
    "memory_entries",
    "memory",
    "executions",
    "execution_graphs",
    "evaluations",
    "ab_tests",
    "api_keys",
    "provider_configs",
    "deployment_settings",
    "telemetry_events",
    "audit_logs",
    "budgets",
    "notifications",
]


def build_backend(kind: str, url: str | None, uri: str | None, path: str | None, database: str):
    """Construct a storage backend directly (no global settings)."""
    from app.core.db import FirestoreDB, MongoDB, SQLiteDB, SQLAlchemyDB

    kind = (kind or "").strip().lower()
    if kind == "firestore":
        return FirestoreDB()
    if kind == "sqlite":
        return SQLiteDB(path=path) if path else SQLiteDB()
    if kind in ("sql", "postgres", "postgresql", "mysql"):
        if not url:
            raise SystemExit(f"--target-url/--source-url (DATABASE_URL) is required for {kind}")
        return SQLAlchemyDB(url=url)
    if kind in ("mongo", "mongodb"):
        mongo_uri = uri or url
        if not mongo_uri:
            raise SystemExit("--target-uri/--source-uri (MONGODB_URI) is required for mongo")
        return MongoDB(uri=mongo_uri, database=database)
    raise SystemExit(f"Unknown backend {kind!r}: use firestore, sqlite, sql, postgres, mysql or mongo")


def list_collections(db) -> list[str]:
    """Best-effort enumeration of collections in a backend."""
    # Firestore: the client is lazy, so touch the property to build it.
    try:
        client = getattr(db, "client", None)
        if client is not None:
            return sorted(c.id for c in client.collections())
    except Exception:
        pass
    if hasattr(db, "_db"):
        try:
            return sorted(db._db.list_collection_names())
        except Exception:
            pass
    if hasattr(db, "_engine"):
        try:
            from sqlalchemy import inspect

            return sorted(inspect(db._engine).get_table_names())
        except Exception:
            pass
    if hasattr(db, "_conn"):
        try:
            rows = db._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
            # sqlite_sequence is SQLite bookkeeping, not a collection.
            return sorted(r[0] for r in rows if not str(r[0]).startswith("sqlite_"))
        except Exception:
            pass
    return []


def resolve_collections(source, override: list[str] | None) -> list[str]:
    """Collections to copy, in priority order.

    An explicit --collections override wins. Otherwise copy everything
    the source backend actually holds, so collections added since the
    hardcoded list was written (agent_runs, llm_calls, run_schedules
    and the rest) are never silently left behind. The hardcoded list
    is only a fallback for a source that cannot enumerate at all.
    """
    if override:
        return list(override)
    found = list_collections(source)
    if found:
        return found
    return list(COLLECTIONS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Copy AgentOS data between storage backends.")
    parser.add_argument("--source", required=True, help="Source backend")
    parser.add_argument("--target", required=True, help="Target backend")
    parser.add_argument("--source-url", default=None, help="Source DATABASE_URL (SQL/mongo)")
    parser.add_argument("--target-url", default=None, help="Target DATABASE_URL (SQL/mongo)")
    parser.add_argument("--source-uri", default=None, help="Source MONGODB_URI")
    parser.add_argument("--target-uri", default=None, help="Target MONGODB_URI")
    parser.add_argument("--source-path", default=None, help="Source SQLite file")
    parser.add_argument("--target-path", default=None, help="Target SQLite file")
    parser.add_argument("--database", default="agentos", help="MongoDB database name")
    parser.add_argument("--collections", nargs="+", default=None, help="Collections to copy (default: everything the source holds)")
    parser.add_argument("--list-collections", action="store_true", help="List source collections and exit")
    parser.add_argument("--dry-run", action="store_true", help="Show counts, copy nothing")
    parser.add_argument("--yes", action="store_true", help="Skip the confirmation prompt")
    args = parser.parse_args(argv)

    source = build_backend(args.source, args.source_url, args.source_uri, args.source_path, args.database)
    if args.list_collections:
        found = list_collections(source)
        print(f"Source ({args.source}) collections ({len(found)}):")
        for name in found:
            print(f"  {name} ({source.count(name)} docs)")
        return 0

    collections = resolve_collections(source, args.collections)
    counts = {name: source.count(name) for name in collections}
    total = sum(counts.values())
    print(f"Source ({args.source}) -> target ({args.target}), {total} docs in {len(collections)} collections:")
    for name, count in counts.items():
        print(f"  {name}: {count}")
    if args.dry_run:
        print("Dry run: nothing copied.")
        return 0
    if total == 0:
        print("Source is empty: nothing to copy.")
        return 0
    if not args.yes:
        answer = input("Copy these docs to the target? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Aborted.")
            return 1

    target = build_backend(args.target, args.target_url, args.target_uri, args.target_path, args.database)
    failures: dict[str, str] = {}
    for name in collections:
        try:
            rows = source.query(name)
            for row in rows:
                target.set(name, row["id"], dict(row))
        except Exception as e:  # noqa: BLE001 - report per collection, keep going
            failures[name] = str(e)

    # Verification: per-collection row counts must match (Langflow pattern).
    print("Verifying row counts:")
    ok = True
    for name in collections:
        if name in failures:
            print(f"  {name}: FAILED ({failures[name]})")
            ok = False
            continue
        have = target.count(name)
        want = counts[name]
        mark = "ok" if have == want else "MISMATCH"
        if have != want:
            ok = False
        print(f"  {name}: source {want}, target {have} [{mark}]")
    if not ok:
        print("Verification FAILED: counts differ or collections errored. Fix the cause and re-run (copy is idempotent).")
        return 1
    print("Done: all counts match.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
