# Auth reference

Auto-generated reference for the Plex SSO and optional OIDC sign-in packages. OIDC is configured through UI-owned runtime settings in the PostgreSQL `config` table (Settings → Security, client secret write-only) rather than environment variables; legacy `OIDC_*` env vars are imported once when no stored value exists and ignored afterwards.

::: app.auth
    options:
      show_source: true

::: app.auth.oidc
    options:
      show_source: true

::: app.auth.tokens
    options:
      show_source: true

::: app.auth.api_tokens
    options:
      show_source: true

::: app.auth.dependencies
    options:
      show_source: true

## Where to look next

- [Auth](../guides/auth.md) — conceptual walkthrough
- [Reference → API](api.md)