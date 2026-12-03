"""Repair legacy public tool rows in Firestore.

The live database holds at least one public tool written before the
response schema was strict: a non-UUID id and missing source, version and
updated_at. That row 500d GET /api/v1/tools/public for everyone until the
list endpoints learned to skip bad rows. This script fixes the stored
docs themselves.

Usage, from the repo root, with Firebase credentials in the environment
(FIREBASE_SERVICE_ACCOUNT_JSON or the individual FIREBASE_* fields, as in
backend/.env.example):

    python scripts/repair_public_tools.py            # dry run, prints the report
    python scripts/repair_public_tools.py --apply    # actually writes fixes

Rows that cannot be repaired (no usable name) are deactivated, never
deleted, so nothing is lost silently. Prints a JSON report.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.db import FirestoreDB  # noqa: E402
from app.services import tool_service  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Repair legacy public tool rows.")
    parser.add_argument("--apply", action="store_true", help="Write fixes (default is dry run).")
    args = parser.parse_args()

    async def run() -> dict:
        return tool_service.repair_public_tool_rows(FirestoreDB(), dry_run=not args.apply)

    report = asyncio.run(run())
    report["dry_run"] = not args.apply
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
