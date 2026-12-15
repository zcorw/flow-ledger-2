# Pocket ID / OIDC SSO Integration Guide

Flow-Ledger2 supports OpenID Connect (OIDC) Authorization Code Flow + PKCE (`S256`) with a confidential backend client (such as Pocket ID with Passkeys), while preserving all local user IDs (`users.id`), sessions (`auth_sessions`), ledger data, and Rokid device tokens.

## Security & Architecture Guardrails

- **Local Session Preservation**: After verifying the OIDC callback, the backend rotates the local session and issues the existing `HttpOnly`, `SameSite=Lax` (`Secure` in production) cookie `flow_ledger_session`.
- **Strict Explicit Identity Binding**: Login resolves users **strictly** by `(oidc_issuer, oidc_subject)`. Email matching and automatic user/admin creation are never performed.
- **No Shared Parent-Domain Cookies**: Flow-Ledger2 keeps its own host-only session cookie. Cross-app SSO with sibling apps (e.g. `PasswdMan2`) happens through the shared OIDC provider's login session.
- **Device & Background Jobs Unaffected**: Rokid device APIs (`/api/v1/receipt-devices/*`) and the scheduler remain independent of browser OIDC flows.

## Environment Variables (Backend Only)

Never commit real secrets to Git or expose `OIDC_CLIENT_SECRET` to the frontend.

| Variable | Default | Description |
| --- | --- | --- |
| `AUTH_MODE` | `local` | `local` (password only), `hybrid` (password + OIDC), or `oidc` (OIDC only; disables local password login & password changes). |
| `OIDC_ISSUER` | `""` | Canonical OIDC issuer URL (must be `https://` in production, e.g. `https://id.example.com`). |
| `OIDC_CLIENT_ID` | `""` | Confidential OIDC client ID registered in Pocket ID for Flow-Ledger2. |
| `OIDC_CLIENT_SECRET` | `""` | Confidential OIDC client secret stored only in server `.env`. |
| `OIDC_REDIRECT_URI` | `{APP_BASE_URL}/api/v1/auth/oidc/callback` | Exact callback URL registered in Pocket ID (no query/fragment). |
| `OIDC_SCOPES` | `openid profile email` | Must include `openid`. |
| `OIDC_PROVIDER_NAME` | `Pocket ID` | Display name shown on the Login and Settings pages. |
| `OIDC_TIMEOUT_SECONDS` | `10` | HTTP timeout for OIDC discovery, JWKS, and token exchange (1–30s). |

## Pocket ID Client Configuration

Create a **confidential** OIDC client dedicated to Flow-Ledger2:
- **Callback URL**: `https://<ledger-domain>/api/v1/auth/oidc/callback`
- **Grant Type**: Authorization Code
- **PKCE**: Required (`S256`)
- **Client Authentication**: Client Secret (`client_secret_post`)

## Staged Cutover Runbook (`local` -> `hybrid` -> `oidc`)

1. **Back up before switching**:
   - Run a full PostgreSQL backup (e.g., `deploy/backup.sh`) and verify the backup archive before editing `.env.production`.
2. **Stage 1 — `hybrid` mode**:
   - Set `AUTH_MODE=hybrid`, `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, and `OIDC_REDIRECT_URI` in `.env.production`, then restart `backend`.
   - Sign in with your existing local email/password.
   - Go to **Settings → Account Profile → Pocket ID SSO** and click **Bind Pocket ID Identity**. Complete the Passkey authentication to bind `(oidc_issuer, oidc_subject)` to your existing local `User.id`.
   - Sign out and sign back in via **Sign in with Pocket ID (Passkey)**. Verify all assets, expenses, snapshots, receipts, and Rokid device integrations remain intact.
   - Verify cross-app SSO with sibling apps (such as `PasswdMan2`).
3. **Stage 2 — `oidc` mode (manual confirmation required)**:
   - Once joint acceptance passes, set `AUTH_MODE=oidc` in `.env.production` and restart `backend`.
   - Password login (`POST /api/v1/auth/login`), password change (`POST /api/v1/auth/change-password`), and password-only bootstrap are now rejected with `403 PASSWORD_AUTH_DISABLED`.

## Logout & Emergency Session Revocation

- Clicking **Log out** in Flow-Ledger2 revokes the current local session cookie (`auth_sessions`). It does **not** automatically log you out of Pocket ID or other apps.
- To immediately invalidate all Flow-Ledger2 sessions across every browser/device, use **Sign out all devices** in Settings (`POST /api/v1/auth/sessions/revoke-all`).

## Rollback Procedure

If Pocket ID is unavailable or you need to restore password login:
1. Set `AUTH_MODE=hybrid` (or `AUTH_MODE=local`) in `.env.production`.
2. Restart the `backend` container (`docker compose ... up -d backend`).
3. Existing local `password_hash`, `users.id`, and ledger data remain intact, so password login works immediately without any destructive database downgrade.
