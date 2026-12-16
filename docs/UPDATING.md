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

```bash
docker compose pull
docker compose up -d
```

Your volumes and env file stay as they are. If you build the image
yourself instead of pulling, rebuild it from the new code and restart
the same way.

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
   version (previous image tag, previous commit, or Heroku rollback)
   and restoring the backup you took before upgrading. Do not change
   `ENCRYPTION_KEY` during a rollback.

## What this does not do

- No silent or scheduled auto-update, ever.
- No schema-version gate or automatic migration runner yet: read the
  release notes before upgrading across versions, and keep the
  backup until you have confirmed the new version runs your data.
