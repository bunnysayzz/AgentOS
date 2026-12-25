# Backup, restore and key recovery

One backup file holds the whole instance: users, workspaces,
agents, workflows, runs, secrets, connectors, everything the app
owns, with a SHA-256 checksum per collection and a manifest over
them. A truncated or edited file fails verification before a
restore writes anything.

Sessions, SSO states, scheduler claims, idempotency keys and
account-security one-time codes are never backed up and never
restored. A restore must not hand back access that was already
revoked or spent.

## Make a backup

In the app: Admin page, Backup section, Download backup
(superuser only).

From the shell, with the same env the server runs with:

```bash
cd backend
python scripts/backup.py create --out agentos-backup.json
python scripts/backup.py status
```

Or let the scheduler write them: set
`AGENTOS_BACKUP_INTERVAL_HOURS=24` and `AGENTOS_BACKUP_DIR` to a
durable directory (optionally `AGENTOS_BACKUP_KEEP`, default 7).
The Admin backup section shows the schedule and last scheduled
run. On an ephemeral host those files vanish on deploy, so copy
them off the server either way.
Three copies, two kinds of storage, one offsite is the usual
rule. A backup that only lives on the machine it protects is not
a backup.

On Firestore free tier there is no point-in-time recovery, so
this file is the recovery path. Take one before every upgrade.

## The encryption key is half the backup

Secrets and provider keys stay encrypted inside the backup. The
manifest stores a short fingerprint of the `ENCRYPTION_KEY` that
made it, never the key itself.

- Store `ENCRYPTION_KEY` (and `SECRET_KEY`) in a password manager,
  separate from the backup file. Together they are the whole
  instance. Apart, neither leaks the other.
- Restore checks the fingerprint first. A backup made under a
  different key is refused, because restored secrets would be
  undecryptable. Set the original key and restore again, or force
  it and re-enter every provider key and secret afterwards.
- If the key is lost, nobody can decrypt the stored secrets, us
  included. The rest of the data still restores; the secrets must
  be entered again. There is no recovery backdoor by design.
- Rotating `ENCRYPTION_KEY`: set the new key as `ENCRYPTION_KEY`
  and the old one as `ENCRYPTION_KEY_PREVIOUS`, restart, then run
  Admin > Re-encrypt secrets (dry run first). New writes use the new
  key, old values still decrypt, re-encryption moves everything onto
  the new key. Verify, then remove `ENCRYPTION_KEY_PREVIOUS`.
  JWT rotation works the same way: `SECRET_KEY` + `SECRET_KEY_KID`
  for the new key, `SECRET_KEY_PREVIOUS` + `SECRET_KEY_PREVIOUS_KID`
  for the old, remove the previous pair after access tokens expire.

## Offsite backup

Set `AGENTOS_OFFSITE_BACKUP_ENABLED=true` and a dedicated
S3-compatible bucket (`AGENTOS_OFFSITE_BACKUP_BUCKET`, endpoint,
region, access key, secret; empty values fall back to the object
storage S3 settings). On the scheduled-backup cadence the instance
uploads an encrypted, checksummed backup, reads it back to verify
the bytes that landed, and prunes to `AGENTOS_OFFSITE_BACKUP_KEEP`
(default 14). Admin shows status, runs one now, and verifies the
latest. Use separate backup credentials and bucket object lock on
the storage side; AgentOS cannot set those for you.

## Verify and restore

```bash
python scripts/backup.py verify --in agentos-backup.json
python scripts/backup.py restore --in agentos-backup.json --mode merge
python scripts/backup.py restore --in agentos-backup.json --mode replace
```

The Admin page does the same three things. Restore needs the
typed confirm `RESTORE`.

- `merge` upserts rows by id. Current rows the backup does not
  know about stay.
- `replace` deletes current rows in the backed-up collections
  first, then writes the backup. This is the disaster path: the
  instance becomes the backup.
- Artifact bytes are in this file, base64 with a per-file SHA-256
  and a manifest summary (256 MB total cap; anything past it is
  named as omitted in the manifest). Rows whose bytes could not
  be read are named in `artifact_files_missing`, never silently
  dropped. Backups made before this still verify and restore, but
  their artifact files do not come back, and the verify report
  says so.

Practise a restore into a scratch install once, before you need
it. A backup you have never restored is a hope, not a backup.

## Approval rule that pairs with this

Nobody approves their own parked action when the workspace has
another eligible member: the run starter cannot approve the tool
call, a member confirming their own connector write is not
approval, and workflow executions follow the same rule. A
one-person workspace is the documented exception: the sole member
may approve their own action, and the audit log records it with
`solo_fallback: true` so it never looks like a second-person
approval. Add a second member and the exception stops applying.

Login, API key, member, role, invite, export, delete, approval
and backup events all land in the audit log (Telemetry page),
with secret-looking values redacted.
