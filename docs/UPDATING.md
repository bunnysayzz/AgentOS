# Updating AgentOS

AgentOS tells an admin when a newer release exists. It never updates
itself. Upgrading is an operator action: you pick the moment, back up
first, and keep a way back. That is the same pattern n8n, Dify, Open
WebUI, Home Assistant, and GitLab use for self-hosted installs.

## Where you see it

- Settings > About shows the current version, the latest release, and
  whether you are up to date. A "Check again" button forces a fresh
  check.
- When an update is available, admins also get a small banner on the
  dashboard and in Settings > About. Dismissing it hides that version
  only; the next release shows again.
- A release whose notes flag a security fix (the word "security" or a
  CVE id) gets an urgent red banner and a "Security release" badge.
  Upgrade those soon.

Only the instance admin (superuser) sees update notices. On a shared
hosted instance, workspace owners are not the operator, so they do
not get upgrade nags for a server they do not run.

## How the check works

- One unauthenticated GET of the public latest-release record at
  `https://api.github.com/repos/bunnysayzz/AgentOS/releases/latest`.
- No telemetry, no install id, no user data, and no version is sent.
- The result is cached in memory for 6 hours (15 minutes after a
  failed check), so opening Settings does not hammer GitHub.
- If the instance is offline or GitHub is unreachable, the check
  fails quietly: About shows the current version and "could not
  check", and nothing else breaks.

## Turning it off (offline and air-gapped installs)

Either env var stops the outbound call completely:

```bash
AGENTOS_UPDATE_CHECK_ENABLED=false
# or, for a fully offline install:
AGENTOS_OFFLINE_MODE=true
```

With checks off, Settings > About still shows the current version
and the upgrade steps below. Check the
[releases page](https://github.com/bunnysayzz/AgentOS/releases)
manually when you want to upgrade.

## Before you upgrade: back up

1. Back up your database, or export your data from the app.
2. Keep a copy of `ENCRYPTION_KEY` and your other env secrets
   somewhere safe. Stored secrets are encrypted with that key;
   restoring with a different key makes them unreadable.
3. Read the release notes for the version you are moving to,
   especially anything marked as a breaking change or a migration.

## Upgrade steps

### Docker Compose

Released images are published to GHCR on each release tag
(`ghcr.io/bunnysayzz/agentos:<version>`, plus the digest artifact on
the workflow run). If your compose file uses that image:

```bash
docker compose pull
docker compose up -d
```

Pin the digest (`ghcr.io/bunnysayzz/agentos@sha256:...`) instead of
a tag when you want the exact bytes a release shipped; tags can be
moved, digests cannot. Your volumes and env file stay as they are:
the `agentos_data` volume in `docker-compose.prod.yml` holds the
SQLite file and local artifacts across upgrades. If you build the
image yourself instead of pulling, rebuild it from the new code and
restart the same way.

### Heroku

Push the new code the way you deployed the first time:

```bash
git push heroku main
```

Or trigger a deploy from the Heroku dashboard. Config vars,
including `ENCRYPTION_KEY`, are untouched by a deploy.

### From source

```bash
git pull
```

Then rebuild the frontend and restart the backend the same way you
built it the first time (see the README deploy section).

## After upgrading

1. Open Settings > About and confirm the current version matches the
   release you upgraded to.
2. Sign in, open a workspace, and check your agents, workflows, and
   runs are intact.
3. If something is wrong, roll back by redeploying the previous
   version (previous image digest, previous commit, or Heroku
   rollback) and restoring the backup you took before upgrading. Do
   not change `ENCRYPTION_KEY` during a rollback. If the new version
   stamped a newer schema (next section), the old code refuses to
   serve the upgraded data until you restore that backup; that
   refusal is the guard working, not a bug.

## Schema version gate

Stored data carries a schema version, stamped in the
`system_state/schema_version` document on whichever storage backend
you run (Firestore, SQLite, Postgres, MySQL, Mongo). The code knows
the newest schema it can read. On boot:

- No stamp yet (fresh install, or one from before the gate existed):
  the current version is stamped. The two cases look the same, which
  is why the backup step above matters on the first upgrade that
  ships the gate.
- Stamp older than the code: migration steps run in order, then the
  new version is stamped with the previous one recorded. A missing
  step refuses instead of stamping over data it did not migrate.
- Stamp newer than the code: the API refuses to serve (503 with the
  stored and supported versions, `/ready` reports not ready,
  `/health` stays up so you can see the instance). This is the
  rollback guard: data written by a newer release is never handed
  to older code that could misread and overwrite it. Upgrade the
  code back, or restore the pre-upgrade backup.
- Stamp is not a sane version number: same refusal, with a message
  naming the document to fix.

`AGENTOS_ALLOW_NEWER_SCHEMA=true` is the escape hatch: it warns in
the boot log and serves anyway, without lowering the stamp. Use it
only after verifying the older code really can read the newer
schema, for example when a schema bump turned out to be additive.
Never use it to force a rollback past a schema change you have not
checked.

Release notes call out any release that bumps the schema version.
Keep the pre-upgrade backup until you have confirmed the new
version runs your data.

## What this does not do

- No silent or scheduled auto-update, ever.
- No automatic downgrade: migrations run forward only, and going
  back across a schema bump means restoring the backup.
