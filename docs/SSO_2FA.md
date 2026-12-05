# Single sign-on and two-factor auth

AgentOS supports generic OpenID Connect single sign-on (any provider that
speaks OIDC: Keycloak, Authentik, Okta, Google, Entra ID, and others) and
per-user TOTP two-factor auth with backup codes.

## Single sign-on (OIDC)

### How it works

- Authorization-code flow with PKCE (S256). State, nonce and the PKCE
  verifier live in the database (`sso_states`, 15 minute TTL, single use),
  so the flow works with more than one backend worker.
- The ID token is verified against the provider's JWKS (RS256/ES256, issuer,
  audience and expiry checked, nonce checked). The userinfo endpoint is only
  a fallback when the provider returns no ID token; it is never trusted as
  identity on its own.
- First SSO login creates a user linked by email. If a local or Firebase
  account already exists with that email, it is reused, not duplicated. The
  same registration rule applies as every other login: registration must be
  open, or the email must be the nominated admin.
- SSO is an extra login path, not an auth mode. Setting
  `AGENTOS_AUTH_MODE=sso` is rejected at boot.

### Configuration

Precedence: environment > Admin UI (Admin Settings, "Single sign-on"
section) > `agentos.yaml` > built-in default.

| Key | Env var | Default |
| --- | --- | --- |
| `sso_enabled` | `AGENTOS_SSO_ENABLED` | false |
| `sso_issuer_url` | `AGENTOS_SSO_ISSUER_URL` | empty |
| `sso_client_id` | `AGENTOS_SSO_CLIENT_ID` | empty |
| `sso_scopes` | `AGENTOS_SSO_SCOPES` | `openid email profile` |
| `sso_display_name` | `AGENTOS_SSO_DISPLAY_NAME` | `SSO` |

The client secret is env-only: `AGENTOS_SSO_CLIENT_SECRET`. It is never
stored in the database, never returned by any API, and never shown in Admin
Settings. SSO shows as configured in the UI only when enabled, an issuer URL
and a client id are set, and the client secret is present in the
environment. The login page shows a "Sign in with {display name}" button
when configured.

Register the redirect URI with your provider first:
`https://your-host/api/v1/auth/sso/callback`. Discovery must work at
`{issuer}/.well-known/openid-configuration`; the discovery document is
cached for 10 minutes.

### What is not done

Live end-to-end against a real provider was not tested in this repo: there
is no IdP in the test environment, so the flow is covered by mocked-IdP
backend tests (`backend/tests/test_sso_2fa.py`) only. Before turning SSO on
for real users, do one login against your provider and check the user is
created with the right email.

## Two-factor auth (TOTP)

### Enabling it

Profile page, "Two-factor authentication" section: scan the QR code with
any authenticator app (or paste the secret), enter a 6-digit code, and save
the 10 backup codes shown. Backup codes are single-use and stored as
SHA-256 hashes. The TOTP secret is encrypted at rest. Starting setup never
drops an existing live secret: the new secret is pending until the code is
verified, so a half-finished re-enrolment cannot lock you out.

### Login flow

When a user with 2FA on signs in (local, Firebase, or SSO), the login
returns a 2FA challenge instead of a session token. The code (or a backup
code) is exchanged at `POST /auth/2fa/challenge` for a session token.
Firebase tokens from TOTP-enabled users are refused by the API on their
own, so the challenge cannot be skipped by calling the API directly with
the Firebase token.

If an instance-wide policy requires 2FA and a user has not enrolled yet,
sign-in asks them to enrol first and finishes the login once setup is
verified.

### Instance-wide requirement

Admin Settings, "Auth & access" section: `require_2fa`. When on, every
sign-in by a user without 2FA enrolled goes through enrolment. The setting
applies at next sign-in, not to current sessions.

### Recovery

- Lost phone, backup codes left: use any backup code at the login prompt.
- No codes at all: a superuser can reset 2FA for the user at
  `POST /admin/users/{user_id}/2fa/reset`. An admin cannot reset their own
  2FA; they must use a backup code.
