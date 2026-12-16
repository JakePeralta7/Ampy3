# Environment

The environment provides deployment/bootstrap configuration only: DB connection fields (`DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_NAME`, `DATABASE_USERNAME`, `DATABASE_PASSWORD`), `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, `VALKEY_HOST`/`VALKEY_PORT` (compose wiring), `APP_ENV`, `DEBUG`, and `AMPY3_SECRET_WRAP_KEY` (plus the backup CLI variables). [`Settings`][app.settings.Settings] is the Pydantic `BaseSettings` singleton holding those bootstrap fields plus the code defaults and DB-override loader for UI-owned runtime settings (stored in the PostgreSQL `config` table and edited in the Settings UI). **Every** UI-owned key — static keys, target config keys, `secret_key` (setup-owned), and startup-bound logging/worker-concurrency/DB pool-timeout keys — is filtered out of the env/dotenv sources. Legacy environment variables for any UI-owned key are imported once at startup only when the stored row is absent (validated, sensitive values encrypted) and are ignored afterwards; `SECRET_KEY` is never auto-imported (it would bypass the setup wizard) and is ignored with a names-only warning. The field list below therefore documents defaults and internal loading fields, not live env configuration. The prose walkthrough is in [Getting started → Configuration](../getting-started/configuration.md).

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