# Changelog

All notable changes to AgentOS Studio are documented here.

## Unreleased

- PRism config is now live on main (.prism.yml, merged in PR #44).

## v0.1.0 - 2026-12-01

- Local mode: full use with no account and no Firebase. `LOCAL_MODE=1`
  (or `AGENTOS_MODE=local`) signs in automatically as the local user
  (`local@agentos.local`) with a default `local` workspace.
- SQLite storage backend: `STORAGE_BACKEND=sqlite` is the default in local
  mode; shared mode keeps Cloud Firestore. No PostgreSQL.
- Dynamic key generation: signing and encryption keys are generated
  automatically in local mode, so no secrets need to be configured to run
  locally.
- Docs: new `docs/README.md` entry point; the README now documents local
  mode and the Firestore/SQLite storage choice; new `CODEOWNERS` file.
