# 0001 - API access tokens on the existing /api/v1 contract

- **Status:** accepted
- **Date:** 2026-12-20
- **Applies to:** Ampy3
- **Related:** hub ADR 0022 (programmatic API access across the ecosystem),
  hub ADR 0012 (Python client distribution), Dispatch API-token reference
  implementation

## Context

Ampy3 already exposes a versioned `/api/v1` API with a committed OpenAPI 3.1
snapshot, RFC 9457 problem responses, a session cookie with signed
double-submit CSRF, a single owner identity (`owner_plex_user_id`) and
Alembic migrations. It had no programmatic credential: browser sessions were
the only way in, and CSRF is checked before session authentication in
`src/main.py`. Several powerful routes sit outside `/api/v1` (`/api/auth/*`) or
handle stored or transient credentials (`/api/v1/settings`,
`/api/v1/integrations`, `/api/v1/sources/test`, `/api/v1/targets/test`).

## Decision

1. **Keep the existing `/api/v1` surface and harden it.** No second API major
   or parallel token-only namespace. UI and session routes are unchanged.
2. **Token format:** `amp_` + 32 random bytes (256 bits), plaintext shown once,
   stored only as SHA-256 hex with a unique index. Never logged, audited,
   returned on reads or included in error details.
3. **Ownership:** each token stores the `owner_plex_user_id` value at mint
   time and is compared against the current owner on every request. An owner
   reset invalidates old tokens without a hook.
4. **Scopes:** `read` and `write` only; write implies read; default read. Safe
   methods need read or write; unsafe methods need write.
5. **Expiry:** required `expires_at`; 90-day default, 365-day maximum, no
   never-expires option. Expired and revoked tokens are rejected on every
   request; revocation is immediate. Rotation is create-new-then-revoke-old,
   exposed atomically by `POST /api/v1/tokens/{id}/rotate`.
6. **Management:** `/api/v1/tokens` is owner-session + CSRF only. API tokens
   can never manage tokens. Management is disabled when
   `require_auth=false`.
7. **Auth precedence:** `Authorization: Bearer` only (never query or cookie).
   A present invalid/expired/revoked bearer is a uniform 401 and never falls
   back to a cookie. CSRF is waived only after database validation of a
   bearer token, and never on login/logout/OIDC/setup/master-key rotation.
8. **Forbidden families for bearer auth:** token management, settings/config/
   secrets, integrations, source/target credential tests, websocket tickets
   and the auth lifecycle. `GET /api/auth/me` is the single allowed auth
   route. Forbidden requests answer 403 `scope_forbidden`.
9. **`require_auth=false`:** token management is disabled; a present bearer
   is validated fail-closed (invalid = 401) instead of granting the local
   stub; a valid bearer keeps its scope limits.
10. **Contract:** the committed OpenAPI snapshot declares `bearerAuth` and
    `cookieAuth`, stable operation IDs, and typed 2xx responses (the
    remaining inline `{}` responses were replaced with models or explicit
    redirect responses).

## Consequences

- `api_tokens` is a new Alembic revision (010) with a unique digests index
  and owner/expiry indexes.
- Session authentication, the owner model, CSRF, CI conventions and the
  `dispatch-client` pin are preserved.
- A token is a single-owner credential with coarse scopes, matching Ampy3's
  personal, single-owner deployment model; no role model is introduced.
- The Python client and MCP server remain separate follow-up work; this record
  only covers the Ampy3 API access foundation.

## Note - MCP write-scope attestation (2026-12-20, EAB-77)

The `ampy3-mcp` stdio server (hub ADR 0022) cannot attest a token's scope at
startup: `GET /api/auth/me` returns identity only and there is no
introspection endpoint, and probing scope would require a mutating call. Write
tools therefore register only on the operator's explicit
`AMPY3_READ_ONLY=false`, the server logs a startup warning that scope is
unattested, and this API's own server-side scope check (`403
insufficient_scope` on unsafe methods without write scope) remains the
authorization boundary. A read-scope token enabled by mistake fails closed at
the API, mapped to the MCP `FORBIDDEN` tool error.
