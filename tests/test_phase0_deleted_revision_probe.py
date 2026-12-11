"""Deleted Alembic revision recovery (Task 6 fix for the Task 2 probe).

Pre-0.1.32 databases can carry ``alembic_version = '002_sync_run_execution_id'``
(that revision file was deleted in cfbe6b5, along with 003-008). ``init_db``
must detect the unknown revision, log loudly, restamp to
``001_orm_schema_baseline`` and upgrade to head instead of failing revision
resolution.

Two facts shape the harness:

* ``command.stamp`` itself raises ``ResolutionError`` for an unknown current
  revision (it resolves current heads before stamping), so the restamp is a
  direct ``alembic_version`` row rewrite — covered locally on SQLite by
  ``test_restamp_to_baseline_rewrites_unknown_row``.
* Migration 002 creates a unique constraint and a partial index, which
  SQLite's ALTER implementation cannot do at all. The full boot therefore
  runs against PostgreSQL when ``AMPY3_TEST_DATABASE_URL`` is configured
  (the CI migration job) and skips with that reason otherwise. The schema
  it starts from is *baseline-era* (current tables mutated back: MBIDs
  restored, ``match_score`` and the 002 constraints/indexes dropped), not
  current metadata — stamping current metadata at the deleted revision
  would fail inside the migration SQL and mask an incomplete fix. The head
  revision is derived dynamically via ScriptDirectory.
"""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.ext.asyncio import create_async_engine

import src.app.models  # noqa: F401
from src.app import db as dbmod
from src.app.db import Base

DELETED_REVISION = "002_sync_run_execution_id"
MBID_COLUMNS = ("source_mbid", "source_artist_mbid", "source_album_mbid")


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _alembic_config_for(url: str) -> Config:
    repo_root = _repo_root()
    cfg = Config(str(repo_root / "alembic" / "alembic.ini"))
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


def _create_baseline_era_schema(engine) -> None:
    """Create current tables, then mutate the migrated ones back to baseline."""
    Base.metadata.create_all(engine)
    mbid_ddl = ", ".join(f"ADD COLUMN {col} VARCHAR(36)" for col in MBID_COLUMNS)
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_playlist_tracks_sync_item"))
        conn.execute(text("DROP INDEX IF EXISTS uq_sync_run_active_execution"))
        conn.execute(text("ALTER TABLE playlist_tracks DROP CONSTRAINT uq_playlist_track_position"))
        conn.execute(text("ALTER TABLE playlist_track_targets DROP COLUMN match_score"))
        conn.execute(text(f"ALTER TABLE playlist_tracks {mbid_ddl}"))
        conn.execute(text(f"ALTER TABLE sync_run_tracks {mbid_ddl}"))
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
        "PostgreSQL (migration 002 cannot ALTER constraints on SQLite); "
        "runs in the CI migration job"
    ),
)
async def test_init_db_boots_from_deleted_revision_stamp(monkeypatch):
    sync_url, async_url = _pg_urls()
    head = _head_revision(sync_url)

    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        _create_baseline_era_schema(engine)
    finally:
        engine.dispose()

    async def _seed_rules() -> None:
        return None

    fake_settings = SimpleNamespace(require_auth=True, sync_database_url=sync_url)
    async_engine = create_async_engine(async_url)
    monkeypatch.setattr(dbmod, "_alembic_config", lambda: _alembic_config_for(sync_url))
    monkeypatch.setattr(dbmod, "async_engine", async_engine)
    monkeypatch.setattr(dbmod, "settings", fake_settings)
    monkeypatch.setattr("src.app.settings.settings", fake_settings)
    monkeypatch.setattr("src.app.match_rules.loader.seed_default_rules", _seed_rules)

    try:
        await dbmod.init_db()
    finally:
        await async_engine.dispose()

    engine = create_engine(sync_url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
        assert [row[0] for row in rows] == [head]

        # The 002-005 legs actually ran on the baseline-era schema.
        assert "match_score" in _column_names(engine, "playlist_track_targets")  # 003
        mbids = set(MBID_COLUMNS)
        assert not (mbids & _column_names(engine, "playlist_tracks"))  # 004
        assert not (mbids & _column_names(engine, "sync_run_tracks"))  # 005
    finally:
        engine.dispose()
