"""Migration harness tests (single 0.1.0 ORM baseline).

PostgreSQL-gated tests (skipped with a reason when
``AMPY3_TEST_DATABASE_URL`` is unset; run by the CI migration job):

* fresh-database boot (``create_all`` + stamp head) schema equivalence;
* unmanaged-tables boot (current-schema tables, no version stamp) stamps the
  baseline and upgrades to head instead of being silently stamped there;
* legacy pre-0.1.0 stamp recovery: a current-schema database stamped at a
  removed revision (for example ``010_api_tokens``) is detected as unknown,
  restamped to the single baseline and upgraded to head with data preserved;
* concurrent ``init_db`` callers serialise on the migration advisory lock, and
  the lock is released after a failed upgrade.

SQLite-local tests (no server needed): the APScheduler autogenerate exclusion
in ``alembic/env.py``. A pure ``alembic upgrade head`` from an empty database
is unsupported by design (001 is a no-op baseline, fresh databases are
``create_all`` + stamp), so the "from empty" leg is the fresh-boot test.
"""

import ast
import asyncio
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401
from app import db as dbmod
from app.db import Base

BASELINE = "001_orm_schema_baseline"
LEGACY_REVISION = "010_api_tokens"
# Tables added by migrations after the 001 baseline (used to simulate a
# baseline-schema database when exercising migration/recovery paths).
_POST_BASELINE_TABLES = frozenset(
    {"lidarr_artist_add", "lidarr_add_run", "lidarr_add_attempt", "trusted_cas"}
)
SKIP_REASON = (
    "AMPY3_TEST_DATABASE_URL not set: PostgreSQL migration tests run in the CI migration job"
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


def _pg_sync_url() -> str:
    raw = os.environ.get("AMPY3_TEST_DATABASE_URL") or os.environ.get("TEST_DATABASE_URL")
    if not raw:
        pytest.skip(SKIP_REASON)
    url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    return url.replace("postgres://", "postgresql+psycopg://", 1)


def _pg_async_url(sync_url: str) -> str:
    return sync_url.replace("postgresql+psycopg://", "postgresql+asyncpg://", 1)


def _reset_engine(engine) -> None:
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version CASCADE"))


def _create_baseline_schema(engine) -> None:
    """Create the 001 baseline schema (current metadata minus later tables)."""
    tables = [
        table for name, table in Base.metadata.tables.items() if name not in _POST_BASELINE_TABLES
    ]
    Base.metadata.create_all(engine, tables=tables)


def _stamp_revision(engine, revision: str) -> None:
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        conn.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
            {"rev": revision},
        )


def _seed_session(engine) -> None:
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


def _assert_session_preserved(engine) -> None:
    with engine.connect() as conn:
        username = conn.execute(
            text("SELECT username FROM user_sessions WHERE id = 'sess1'")
        ).scalar_one()
    assert username == "User One"


def _forbid_create_all(monkeypatch) -> None:
    def _boom(*args, **kwargs):  # noqa: ANN002, ANN003
        raise AssertionError("create_all must not run for an existing database")

    monkeypatch.setattr(Base.metadata, "create_all", _boom)


def _assert_schema_matches_metadata(engine) -> None:
    with engine.connect() as conn:
        inspector = inspect(conn)
        for table_name, table in Base.metadata.tables.items():
            reflected = {col["name"] for col in inspector.get_columns(table_name)}
            assert reflected == {col.name for col in table.columns}, table_name


def _patch_init_db_for_pg(monkeypatch, sync_url: str, async_engine) -> None:
    async def _seed_rules() -> None:
        return None

    fake_settings = SimpleNamespace(require_auth=True, sync_database_url=sync_url)
    monkeypatch.setattr(dbmod, "_alembic_config", lambda: _alembic_config_for(sync_url))
    monkeypatch.setattr(dbmod, "async_engine", async_engine)
    monkeypatch.setattr("app.settings.settings", fake_settings)
    monkeypatch.setattr("app.match_rules.loader.seed_default_rules", _seed_rules)


async def _init_db_against_pg(monkeypatch, sync_url: str) -> None:
    async_engine = create_async_engine(_pg_async_url(sync_url))
    _patch_init_db_for_pg(monkeypatch, sync_url, async_engine)
    try:
        await dbmod.init_db()
    finally:
        await async_engine.dispose()


async def test_fresh_database_boot_matches_metadata_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    head = _head_revision(sync_url)
    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        await _init_db_against_pg(monkeypatch, sync_url)
        with engine.connect() as conn:
            versions = [
                row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            ]
        assert versions == [head]
        _assert_schema_matches_metadata(engine)
    finally:
        engine.dispose()


def test_trusted_ca_migration_unique_index_and_downgrade_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        _create_baseline_schema(engine)
        monkeypatch.setattr("app.settings.settings", SimpleNamespace(sync_database_url=sync_url))
        from alembic import command

        cfg = _alembic_config_for(sync_url)
        command.upgrade(cfg, "head")
        inspector = inspect(engine)
        assert "trusted_cas" in inspector.get_table_names()
        columns = {column["name"] for column in inspector.get_columns("trusted_cas")}
        assert columns == {"id", "name", "content", "fingerprint", "created_at"}
        indexes = {index["name"]: index for index in inspector.get_indexes("trusted_cas")}
        assert indexes["ix_trusted_cas_fingerprint"]["unique"] is True
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO trusted_cas (name, content, fingerprint) "
                    "VALUES ('CA one', 'pem', 'a')"
                )
            )
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO trusted_cas (name, content, fingerprint) "
                    "VALUES ('CA two', 'pem', 'a')"
                )
            )
        command.downgrade(cfg, "002_lidarr_integration")
        assert "trusted_cas" not in inspect(engine).get_table_names()
        command.upgrade(cfg, "head")
        assert "trusted_cas" in inspect(engine).get_table_names()
    finally:
        engine.dispose()


async def test_unmanaged_tables_boot_upgrades_instead_of_stamping_head_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    head = _head_revision(sync_url)
    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        _create_baseline_schema(engine)
        _seed_session(engine)
        _forbid_create_all(monkeypatch)
        await _init_db_against_pg(monkeypatch, sync_url)
        with engine.connect() as conn:
            versions = [
                row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            ]
        assert versions == [head]
        _assert_schema_matches_metadata(engine)
        _assert_session_preserved(engine)
    finally:
        engine.dispose()


async def test_legacy_pre_0_1_0_stamp_recovers_to_baseline_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    head = _head_revision(sync_url)
    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        _create_baseline_schema(engine)
        _seed_session(engine)
        _stamp_revision(engine, LEGACY_REVISION)
        _forbid_create_all(monkeypatch)
        await _init_db_against_pg(monkeypatch, sync_url)
        with engine.connect() as conn:
            versions = [
                row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            ]
        assert versions == [head]
        _assert_schema_matches_metadata(engine)
        _assert_session_preserved(engine)
    finally:
        engine.dispose()


def _wait_for_advisory_waiter(sync_url: str, timeout: float = 15.0) -> None:
    """Block until PostgreSQL reports an ungranted advisory lock waiter."""
    probe = create_engine(sync_url)
    try:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with probe.connect() as conn:
                waiting = conn.execute(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
                    )
                ).scalar_one()
            if waiting:
                return
            time.sleep(0.05)
    finally:
        probe.dispose()
    raise AssertionError("timed out waiting for init_db to block on the migration lock")


async def test_concurrent_init_db_serializes_on_migration_lock_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    head = _head_revision(sync_url)
    engine = create_engine(sync_url)
    async_engine = create_async_engine(_pg_async_url(sync_url))
    try:
        _reset_engine(engine)
        _create_baseline_schema(engine)
        _seed_session(engine)
        _stamp_revision(engine, LEGACY_REVISION)

        _patch_init_db_for_pg(monkeypatch, sync_url, async_engine)
        original_state = dbmod._alembic_state
        first_entered = threading.Event()
        release_first = threading.Event()
        state_calls = 0
        state_calls_lock = threading.Lock()

        async def gated_state():
            nonlocal state_calls
            with state_calls_lock:
                state_calls += 1
                call_number = state_calls
            if call_number == 1:
                first_entered.set()
                released = await asyncio.to_thread(release_first.wait, 30)
                assert released, "test did not release the first init_db"
            return await original_state()

        monkeypatch.setattr(dbmod, "_alembic_state", gated_state)

        first = asyncio.create_task(dbmod.init_db())
        assert await asyncio.to_thread(first_entered.wait, 30)
        second = asyncio.create_task(dbmod.init_db())
        await asyncio.to_thread(_wait_for_advisory_waiter, sync_url)

        # The second starter is blocked on the advisory lock and has not read
        # Alembic state while the first still owns the migration critical section.
        assert state_calls == 1
        assert not second.done()
        release_first.set()
        await asyncio.wait_for(asyncio.gather(first, second), timeout=60)

        assert state_calls == 2
        with engine.connect() as conn:
            versions = [
                row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            ]
            assert versions == [head]
        _assert_session_preserved(engine)
        _assert_schema_matches_metadata(engine)
    finally:
        await async_engine.dispose()
        engine.dispose()


async def test_migration_lock_released_after_upgrade_failure_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    engine = create_engine(sync_url)
    async_engine = create_async_engine(_pg_async_url(sync_url))
    try:
        _reset_engine(engine)
        Base.metadata.create_all(engine)
        _stamp_revision(engine, LEGACY_REVISION)
        _patch_init_db_for_pg(monkeypatch, sync_url, async_engine)

        def _fail_upgrade(cfg, revision):  # noqa: ANN001
            raise RuntimeError("synthetic migration failure")

        monkeypatch.setattr(dbmod.command, "upgrade", _fail_upgrade)
        with pytest.raises(RuntimeError, match="synthetic migration failure"):
            await dbmod.init_db()

        probe = create_engine(sync_url)
        try:
            with probe.connect() as conn:
                acquired = conn.execute(
                    text("SELECT pg_try_advisory_lock(:key)"),
                    {"key": dbmod.MIGRATION_ADVISORY_LOCK_KEY},
                ).scalar_one()
                assert acquired is True
                conn.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": dbmod.MIGRATION_ADVISORY_LOCK_KEY},
                )
                conn.commit()
        finally:
            probe.dispose()
    finally:
        await async_engine.dispose()
        engine.dispose()


# ─── SQLite-local: autogen exclusion ──────────────────────────────


def test_env_include_object_excludes_apscheduler_tables():
    env_path = _repo_root() / "alembic" / "env.py"
    source = env_path.read_text()
    tree = ast.parse(source)
    nodes = [
        node
        for node in tree.body
        if (
            isinstance(node, ast.Assign)
            and getattr(node.targets[0], "id", None) == "_APSCHEDULER_TABLES"
        )
        or (isinstance(node, ast.FunctionDef) and node.name == "include_object")
    ]
    assert len(nodes) == 2
    namespace: dict = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(env_path), "exec"), namespace)
    include_object = namespace["include_object"]
    for table in ("metadata", "tasks", "schedules", "jobs", "job_results"):
        assert include_object(None, table, "table", True, None) is False
    assert include_object(None, "config", "table", True, None) is True
    assert include_object(None, "jobs", "column", True, None) is True
    # Wired into both migration contexts.
    assert source.count("include_object=include_object") == 2
