# Environment

The environment provides deployment/bootstrap configuration only. [`Settings`][app.settings.Settings] is the Pydantic `BaseSettings` singleton holding bootstrap fields plus the code defaults and DB-override loader for UI-owned runtime settings (stored in the PostgreSQL `config` table and edited in the Settings UI). Legacy environment variables for runtime settings moved to the UI (`app_url`, `oidc_*`, retention, `ytmusic_explore_timeout_seconds`, `plex_client_id`) are imported once at startup only when the stored row is absent and are ignored afterwards; the field list below therefore documents defaults and internal loading fields, not live env configuration. The prose walkthrough is in [Getting started → Configuration](../getting-started/configuration.md).

## Settings class

::: app.settings
    options:
      show_source: true
      members:
        - Settings
        - settings

## Where to look next

- [Getting started → Configuration](../getting-started/configuration.md)
- [Auth](../guides/auth.md) — Plex SSO and optional OIDC flow in detail
- [Local setup](../development/local-setup.md) — development overrides