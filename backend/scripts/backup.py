#!/usr/bin/env python3
"""Back up, verify and restore an AgentOS instance from the shell.

Usage, from backend/ with the same env the server runs with:
  python scripts/backup.py create --out agentos-backup.json
  python scripts/backup.py verify --in agentos-backup.json
  python scripts/backup.py restore --in agentos-backup.json --mode merge
  python scripts/backup.py restore --in agentos-backup.json --mode replace

The backup keeps secrets encrypted. Restore needs the same
ENCRYPTION_KEY the backup was made with: the manifest fingerprint
is checked first and a mismatch is refused unless
--force-key-mismatch is passed, in which case every stored secret
must be entered again afterwards. Keep the key in a password
manager, separate from the backup file. See docs/BACKUP.md.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("create", "verify", "restore", "status"))
    parser.add_argument("--out", help="backup file to write (create)")
    parser.add_argument("--in", dest="infile", help="backup file to read")
    parser.add_argument("--mode", choices=("merge", "replace"), default="merge")
    parser.add_argument("--force-key-mismatch", action="store_true")
    args = parser.parse_args()

    from app.core.db import make_db
    from app.services import backup_service

    if args.command == "status":
        # Status is counts + key fingerprint only, never secret values.
        # Print an explicit allowlist of safe fields, not the raw dict.
        status = backup_service.backup_status(make_db())
        summary = {
            "app_version": str(status["app_version"]),
            "encryption_key_fingerprint": str(status["encryption_key_fingerprint"]),
            "collections": [str(name) for name in status["collections"]],
            "excluded_collections": [str(name) for name in status["excluded_collections"]],
            "last_backup_at": status["last_backup_at"],
            "last_backup_rows": status["last_backup_rows"],
        }
        print(json.dumps(summary, indent=2))
        return 0
    if args.command == "create":
        if not args.out:
            parser.error("create needs --out")
        backup = backup_service.create_backup(make_db(), created_by="cli")
        # Backup rows carry Fernet ciphertext only; host OAuth app
        # secrets and flow states are excluded from backup entirely
        # (backup_service.EXCLUDED_COLLECTIONS, tested in
        # test_connector_oauth.py::TestSecretNeverLeaves).
        # codeql[py/clear-text-storage-sensitive-data] false positive: rows hold Fernet ciphertext only, host OAuth secrets excluded entirely
        Path(args.out).write_text(json.dumps(backup))
        manifest = backup["manifest"]
        print(
            f"wrote {args.out}: {manifest['total_rows']} rows, "
            f"key fingerprint {manifest['encryption_key_fingerprint']}"
        )
        return 0
    if not args.infile:
        parser.error(f"{args.command} needs --in")
    backup = json.loads(Path(args.infile).read_text())
    if args.command == "verify":
        report = backup_service.verify_backup(backup)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] and report["key_matches_this_install"] else 1
    try:
        result = backup_service.restore_backup(
            make_db(), backup, mode=args.mode,
            force_key_mismatch=args.force_key_mismatch,
        )
    except backup_service.BackupError as exc:
        print(f"restore refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
