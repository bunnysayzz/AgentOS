"""Seed the public tools and prompts guests see, without a user account.

Creates the entries in backend/app/services/demo_service.py (PUBLIC_TOOLS
and PUBLIC_PROMPTS) with workspace_id None, so GET /api/v1/tools/public
and GET /api/v1/prompts/public return real content instead of empty lists.
Idempotent: slugs already present are skipped, never duplicated.

Usage, from the repo root, with Firebase credentials in the environment
(FIREBASE_SERVICE_ACCOUNT_JSON or the individual FIREBASE_* fields, as in
backend/.env.example):

    python scripts/seed_public_content.py
    python scripts/seed_public_content.py --demo-workspace   # also seed the guest demo workspace

The same content is also seeded by POST /api/v1/demo/seed for a signed-in
user; this script is for operators seeding a fresh deploy before anyone
signs in. Prints what was created and what was skipped.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.core.db import FirestoreDB  # noqa: E402
from app.services import demo_service  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--demo-workspace",
        action="store_true",
        help="Also seed the canonical guest demo workspace (is_demo, owner demo-owner).",
    )
    args = parser.parse_args()

    async def run() -> dict:
        db = FirestoreDB()
        result = await demo_service.seed_public_content(db)
        if args.demo_workspace:
            result["demo_workspace"] = await demo_service.seed_public_demo_workspace(db)
        return result

    print(json.dumps(asyncio.run(run()), indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
