"""Deleted Alembic revision recovery (Task 6 fix for the Task 2 probe).

Databases created before the 0.1.0 baseline collapse can carry an
``alembic_version`` row naming a revision that no longer exists in
``alembic/versions/`` — for example ``002_sync_run_execution_id`` (that
revision file was deleted in cfbe6b5, along with 003-008) or any of the
historical 002-010 revisions removed when 0.1.0 collapsed history into the
single no-op ``001_orm_schema_baseline``. ``init_db`` must detect the unknown
revision, log loudly, restamp to ``001_orm_schema_baseline`` and upgrade to
head instead of failing revision resolution, preserving existing data.

Two facts shape the harness:

* ``command.stamp`` itself raises ``ResolutionError`` for an unknown current
  revision (it resolves current heads before stamping), so the restamp is a
  direct ``alembic_version`` row rewrite — covered locally on SQLite by
  ``test_restamp_to_baseline_rewrites_unknown_row``.
* The full boot runs under ``init_db``'s PostgreSQL advisory lock, so the
  end-to-end test runs against PostgreSQL when ``AMPY3_TEST_DATABASE_URL`` is
  configured (the CI migration job) and skips with that reason otherwise. The
  schema it starts from is the 001 baseline schema (current ORM metadata minus
  tables added by later forward migrations), and the head revision is derived
  dynamically via ScriptDirectory.
"""

import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401
from app import db as dbmod
from app.db import Base

DELETED_REVISION = "002_sync_run_execution_id"
# Tables added by migrations after the 001 baseline (simulates a baseline DB).
_POST_BASELINE_TABLES = frozenset(
    {"lidarr_artist_add", "lidarr_add_run", "lidarr_add_attempt", "trusted_cas"}
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _alembic_config_for(url: str) -> Config:
    repo_root = _repo_root()
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _head_revision(url: str) -> str:
    heads = ScriptDirectory.from_config(_alembic_config_for(url)).get_heads()
    assert len(heads) == 1
    return heads[0]


def _pg_urls() -> tuple[str, str] | None:
    """Return ``(sync_url, async_url)`` for the configured test database."""
    raw = os.environ.get("AMPY3_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not raw:
        return None
    sync_url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    sync_url = sync_url.replace("postgres://", "postgresql+psycopg://", 1)
    async_url = sync_url.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)
    return sync_url, async_url


def _column_names(engine, table: str) -> set[str]:
    with engine.connect() as conn:
        return {col["name"] for col in inspect(conn).get_columns(table)}


def _reset_engine(engine) -> None:
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version CASCADE"))


def _seed_baseline_schema_with_deleted_stamp(engine) -> None:
    """Baseline schema stamped at the deleted revision, with a data row."""
    tables = [
        table for name, table in Base.metadata.tables.items() if name not in _POST_BASELINE_TABLES
    ]
    Base.metadata.create_all(engine, tables=tables)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                INSERT INTO user_sessions
                    (id, plex_user_id, username, plex_token, expires_at)
                VALUES ('sess1', 'user1', 'User One', 'token', :exp)
                """
            ),
            {"exp": datetime(2099, 1, 1, tzinfo=UTC)},
        )
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        conn.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
            {"rev": DELETED_REVISION},
        )


async def test_restamp_to_baseline_rewrites_unknown_row(tmp_path, monkeypatch):
    """The direct row rewrite replaces a deleted-revision stamp (SQLite)."""
    url = f"sqlite:///{(tmp_path / 'synthetic.db').as_posix()}"
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
                {"rev": DELETED_REVISION},
            )
    finally:
        engine.dispose()

    async_engine = create_async_engine(url.replace("sqlite://", "sqlite+aiosqlite://", 1))
    monkeypatch.setattr(dbmod, "async_engine", async_engine)
    try:
        await dbmod._restamp_to_baseline()
    finally:
        await async_engine.dispose()

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    finally:
        engine.dispose()
    assert [row[0] for row in rows] == [dbmod.BASELINE_REVISION]


@pytest.mark.skipif(
    _pg_urls() is None,
    reason=(
        "AMPY3_TEST_DATABASE_URL not set: full deleted-revision boot needs "
        "PostgreSQL for init_db's migration advisory lock; runs in the CI "
        "migration job"
    ),
)
async def test_init_db_boots_from_deleted_revision_stamp(monkeypatch):
    sync_url, async_url = _pg_urls()
    head = _head_revision(sync_url)

    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        _seed_baseline_schema_with_deleted_stamp(engine)
    finally:
        engine.dispose()

    async def _seed_rules() -> None:
        return None

    fake_settings = SimpleNamespace(require_auth=True, sync_database_url=sync_url)
    async_engine = create_async_engine(async_url)
    monkeypatch.setattr(dbmod, "_alembic_config", lambda: _alembic_config_for(sync_url))
    monkeypatch.setattr(dbmod, "async_engine", async_engine)
    monkeypatch.setattr("app.settings.settings", fake_settings)
    monkeypatch.setattr("app.match_rules.loader.seed_default_rules", _seed_rules)

    try:
        await dbmod.init_db()
    finally:
        await async_engine.dispose()

    engine = create_engine(sync_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
            username = conn.execute(
                text("SELECT username FROM user_sessions WHERE id = 'sess1'")
            ).scalar_one()
        assert [row[0] for row in rows] == [head]

        # Migration upgraded the baseline to current ORM columns and data survived.
        for table_name, table in Base.metadata.tables.items():
            assert _column_names(engine, table_name) == {column.name for column in table.columns}, (
                table_name
            )
        assert username == "User One"
    finally:
        engine.dispose()
