#!/usr/bin/env python3
"""Copy local artifact files into the configured S3 bucket.

Switching STORAGE_PROVIDER never moves existing files (Dify, Langflow
and Open WebUI all work this way). This helper is the explicit move,
modelled on Langflow's `relocate-files`: it checks the bucket and
credentials first, copies every local key, verifies each copy by size
and MD5, skips keys already present with the same checksum (idempotent),
and supports --dry-run and --json. It never deletes local files.

Usage (from the repo root, backend venv active):

    python scripts/migrate_storage.py --dry-run
    python scripts/migrate_storage.py
    python scripts/migrate_storage.py --json --prefix workspaces/

Config comes from the same precedence as the app: env vars
(STORAGE_PROVIDER, S3_ENDPOINT_URL, S3_BUCKET_NAME, ...) win, then
agentos.config.yaml, then the Admin UI saved values (read from the
database only when a database is reachable; without one, env/file only).
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.services import object_storage


def _md5(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description="Copy local artifact files into the S3 bucket.")
    parser.add_argument("--dry-run", action="store_true", help="List what would be copied, copy nothing.")
    parser.add_argument("--json", action="store_true", help="Print the report as JSON.")
    parser.add_argument("--prefix", default="", help="Only migrate keys under this prefix.")
    parser.add_argument("--force", action="store_true", help="Re-copy even when the bucket copy matches.")
    args = parser.parse_args()

    resolved = object_storage.resolve_storage_settings(None)
    if resolved["storage_provider"] != "s3":
        print("STORAGE_PROVIDER is not 's3'. Set it (env, config file or Admin UI) first.", file=sys.stderr)
        return 2
    try:
        _, s3 = object_storage.get_storage_provider(None)
    except Exception as e:
        print(f"Cannot build the S3 backend: {e}", file=sys.stderr)
        return 2

    local = object_storage.LocalObjectStorage()
    keys = local.list_keys(args.prefix)
    report = {"total": len(keys), "copied": 0, "skipped": 0, "failed": 0, "files": []}
    for key in keys:
        entry = {"key": key}
        try:
            data = local.get_file(key)
            if data is None:
                entry["status"] = "missing"
                report["failed"] += 1
                report["files"].append(entry)
                continue
            if not args.force and s3.exists(key):
                existing = s3.get_file(key)
                if existing is not None and len(existing) == len(data) and _md5(existing) == _md5(data):
                    entry["status"] = "skipped (already in bucket, checksum matches)"
                    report["skipped"] += 1
                    report["files"].append(entry)
                    continue
            entry["bytes"] = len(data)
            entry["md5"] = _md5(data)
            if args.dry_run:
                entry["status"] = "would copy"
                report["copied"] += 1
            else:
                s3.upload_file(key, data)
                check = s3.get_file(key)
                if check is None or _md5(check) != _md5(data):
                    entry["status"] = "failed verification"
                    report["failed"] += 1
                else:
                    entry["status"] = "copied"
                    report["copied"] += 1
            report["files"].append(entry)
        except Exception as e:
            entry["status"] = f"failed: {e}"
            report["failed"] += 1
            report["files"].append(entry)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        for entry in report["files"]:
            print(f"{entry['status']:45} {entry['key']}")
        print(f"{report['copied']} copied, {report['skipped']} skipped, {report['failed']} failed, {report['total']} total.")
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
