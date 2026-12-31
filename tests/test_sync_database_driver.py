"""Regression tests for the synchronous SQLAlchemy driver selection."""

from app import db
from app.settings import Settings, settings


def _settings() -> Settings:
    # Explicit host: CI sets DATABASE_HOST=localhost for its service
    # Postgres, which must not leak into the default-host assertion below.
    return Settings(
        _env_file=None,
        database_username="u",
        database_password="p",
        database_host="postgres",
        database_port=5432,
        database_name="ampy3",
    )


def test_sync_database_url_selects_psycopg_v3_dialect():
    config = _settings()
    assert config.database_url == "postgresql://u:p@postgres:5432/ampy3"
    assert config.sync_database_url == "postgresql+psycopg://u:p@postgres:5432/ampy3"


def test_sync_engine_uses_psycopg_driver():
    assert db.sync_engine.url.get_driver_name() == "psycopg"
    assert db.sync_engine.dialect.dbapi.__name__.startswith("psycopg")


def test_async_engine_still_uses_asyncpg():
    assert db.async_engine.url.get_driver_name() == "asyncpg"


def test_alembic_config_uses_sync_database_url():
    assert db._alembic_config().get_main_option("sqlalchemy.url") == settings.sync_database_url
