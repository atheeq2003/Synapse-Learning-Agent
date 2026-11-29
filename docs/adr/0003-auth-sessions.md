# ADR 0003: Own auth in the API with server-side sessions

- **Status:** Accepted
- **Date:** 2026-11-29

## Context

Users sign in with email and password, GitHub or Google. Revoking a session must take effect on the
next API call. Self-hosted instances must work without any outside service.

## Decision

- The FastAPI backend owns users and sessions.
- A random 256-bit token is set in an `HttpOnly`, `Secure`, `SameSite=Lax` cookie. Only its
  SHA-256 hash is stored in Postgres, and every request checks it.
- OAuth uses Authlib. Passwords are hashed with argon2id. Confirmation and reset tokens are stored
  hashed, with an expiry.
- State-changing requests need a CSRF header (double-submit).
- Magic links are deferred, because a self-hosted instance without email could not send them.
- The read-only demo uses short-lived visitor sessions in Redis that are never listed or audited.

## Consequences

- Revocation is instant and testable, and there is no token refresh logic.
- The project owns its auth code, so that code gets a security review before v1.0.
- Each request does one indexed database lookup, which is cheap at this scale.

## Alternatives considered

- **Clerk:** fast to start, but self-hosters would depend on a hosted service.
- **fastapi-users:** now in maintenance mode (security fixes only).
- **Better Auth in Next.js, with JWTs checked by the API:** two languages would own the user
  table, and stateless tokens are harder to revoke.
