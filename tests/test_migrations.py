"""Migration harness tests (Task 6).

PostgreSQL-gated tests (skipped with a reason when
``AMPY3_TEST_DATABASE_URL`` is unset; run by the CI migration job):

* 001 -> head upgrade on a populated baseline-era database seeded with the
  duplicate rows migration 002 was written to dedupe, asserting the exact
  survivors (most-targets/lowest-id for tracks, newest/id-desc for active
  runs, terminal runs untouched) plus migrated schema == ``Base.metadata``
  for every application table (this is the assertion that would have
  caught the ``sync_run_tracks`` MBID drift 005 fixes);
* fresh-database boot (``create_all`` + stamp head) schema equivalence;
* unmanaged-tables boot (baseline-era tables, no version stamp) upgrades
  to head instead of being silently stamped there.

SQLite-local tests (no server needed): migration 005's existence guard in
both directions, and the APScheduler autogenerate exclusion in
``alembic/env.py``. A pure ``alembic upgrade head`` from an empty database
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

import src.app.models  # noqa: F401
from alembic import command
from src.app import db as dbmod
from src.app.db import Base

BASELINE = "001_orm_schema_baseline"
MBID_COLUMNS = ("source_mbid", "source_artist_mbid", "source_album_mbid")
INTEGRATION_TABLES = (
    "integration_connection",
    "dispatch_artist_task",
    "dispatch_track_pointer",
    "dispatch_delivery",
)
SKIP_REASON = (
    "AMPY3_TEST_DATABASE_URL not set: PostgreSQL migration tests run in the CI migration job"
)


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


def _create_baseline_era_schema(engine, *, stamp: str | None = BASELINE) -> None:
    """Current tables mutated back to the 001 baseline shape (see probe)."""
    Base.metadata.create_all(engine)
    mbid_ddl = ", ".join(f"ADD COLUMN {col} VARCHAR(36)" for col in MBID_COLUMNS)
    with engine.begin() as conn:
        conn.execute(text("DROP INDEX IF EXISTS ix_playlist_tracks_sync_item"))
        conn.execute(text("DROP INDEX IF EXISTS uq_sync_run_active_execution"))
        conn.execute(text("ALTER TABLE playlist_tracks DROP CONSTRAINT uq_playlist_track_position"))
        conn.execute(text("ALTER TABLE playlist_track_targets DROP COLUMN match_score"))
        conn.execute(text(f"ALTER TABLE playlist_tracks {mbid_ddl}"))
        conn.execute(text(f"ALTER TABLE sync_run_tracks {mbid_ddl}"))
        if stamp is not None:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
                {"rev": stamp},
            )


def _assert_schema_matches_metadata(engine) -> None:
    with engine.connect() as conn:
        inspector = inspect(conn)
        for table_name, table in Base.metadata.tables.items():
            reflected = {col["name"] for col in inspector.get_columns(table_name)}
            assert reflected == {col.name for col in table.columns}, table_name
            assert not (set(MBID_COLUMNS) & reflected), table_name


def _insert_returning_id(conn, statement: str, params: dict) -> int:
    return conn.execute(text(statement), params).scalar_one()


def _seed_populated_baseline(conn) -> dict[str, int]:
    sync_id = _insert_returning_id(
        conn,
        """
        INSERT INTO scheduled_playlist_syncs
            (user_id, source, source_url, target_playlist_name,
             schedule_interval, is_active, next_sync_at, matched_count, failed_count)
        VALUES ('user1', 'youtube_music', 'https://example.test/pl', 'Mix',
                'daily', TRUE, :next_sync, 0, 0) RETURNING id
        """,
        {"next_sync": datetime(2026, 1, 1, tzinfo=UTC)},
    )
    ids = {"sync": sync_id}

    def track(title: str, position: int, targets: list[str]) -> int:
        track_id = _insert_returning_id(
            conn,
            """
            INSERT INTO playlist_tracks (sync_id, position, source_title)
            VALUES (:sync, :pos, :title) RETURNING id
            """,
            {"sync": sync_id, "pos": position, "title": title},
        )
        for target in targets:
            conn.execute(
                text(
                    """
                    INSERT INTO playlist_track_targets
                        (playlist_track_id, target_id, item_id)
                    VALUES (:track, :target, 'item-1')
                    """
                ),
                {"track": track_id, "target": target},
            )
        return track_id

    # Position 1 duplicates: B wins (most targets, then lowest id over C).
    ids["track_a"] = track("A", 1, ["Plex"])
    ids["track_b"] = track("B", 1, ["Plex", "Jellyfin"])
    ids["track_c"] = track("C", 1, ["Plex", "Jellyfin"])
    ids["track_d"] = track("D", 2, [])

    def run(status: str, created_at: str, execution_id: str | None = "exec-1") -> int:
        return _insert_returning_id(
            conn,
            """
            INSERT INTO sync_runs
                (sync_id, target_id, status, matched_count, failed_count,
                 execution_id, created_at)
            VALUES (:sync, 'Plex', :status, 0, 0, :exec, :created) RETURNING id
            """,
            {
                "sync": sync_id,
                "status": status,
                "exec": execution_id,
                "created": datetime.fromisoformat(created_at),
            },
        )

    ids["run_old"] = run("running", "2026-01-01T00:00:00+00:00")
    ids["run_newer"] = run("running", "2026-01-02T00:00:00+00:00")
    # Same timestamp as run_newer: id DESC makes this the active survivor.
    ids["run_survivor"] = run("running", "2026-01-02T00:00:00+00:00")
    ids["run_failed_1"] = run("failed", "2026-01-03T00:00:00+00:00")
    ids["run_failed_2"] = run("failed", "2026-01-04T00:00:00+00:00")
    return ids


def test_populated_baseline_upgrade_to_head_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    # alembic/env.py overrides the cfg URL with settings.sync_database_url.
    monkeypatch.setattr("src.app.settings.settings", SimpleNamespace(sync_database_url=sync_url))
    head = _head_revision(sync_url)
    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        _create_baseline_era_schema(engine)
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
            ids = _seed_populated_baseline(conn)

        command.upgrade(_alembic_config_for(sync_url), "head")

        with engine.connect() as conn:
            versions = [
                row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            ]
            assert versions == [head]

            remaining_tracks = (
                conn.execute(text("SELECT id FROM playlist_tracks WHERE position = 1"))
                .scalars()
                .all()
            )
            assert remaining_tracks == [ids["track_b"]]
            assert conn.execute(
                text("SELECT id FROM playlist_tracks WHERE position = 2")
            ).scalars().all() == [ids["track_d"]]
            assert (
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM playlist_track_targets "
                        "WHERE playlist_track_id = :track"
                    ),
                    {"track": ids["track_b"]},
                ).scalar_one()
                == 2
            )

            active = (
                conn.execute(
                    text(
                        """
                    SELECT id FROM sync_runs
                    WHERE execution_id = 'exec-1' AND status IN ('running', 'pending')
                    """
                    )
                )
                .scalars()
                .all()
            )
            assert active == [ids["run_survivor"]]
            terminal = (
                conn.execute(
                    text(
                        """
                    SELECT id FROM sync_runs
                    WHERE execution_id = 'exec-1' AND status = 'failed' ORDER BY id
                    """
                    )
                )
                .scalars()
                .all()
            )
            assert terminal == [ids["run_failed_1"], ids["run_failed_2"]]

        _assert_schema_matches_metadata(engine)

        # 005 downgrade/upgrade cycle is guarded and reversible.
        cfg = _alembic_config_for(sync_url)
        command.downgrade(cfg, "004_drop_mbid_columns")
        with engine.connect() as conn:
            cols = {c["name"] for c in inspect(conn).get_columns("sync_run_tracks")}
        assert set(MBID_COLUMNS) <= cols
        command.upgrade(cfg, "head")
        _assert_schema_matches_metadata(engine)
    finally:
        engine.dispose()


def _patch_init_db_for_pg(monkeypatch, sync_url: str, async_engine) -> None:
    async def _seed_rules() -> None:
        return None

    fake_settings = SimpleNamespace(require_auth=True, sync_database_url=sync_url)
    monkeypatch.setattr(dbmod, "_alembic_config", lambda: _alembic_config_for(sync_url))
    monkeypatch.setattr(dbmod, "async_engine", async_engine)
    monkeypatch.setattr("src.app.settings.settings", fake_settings)
    monkeypatch.setattr("src.app.match_rules.loader.seed_default_rules", _seed_rules)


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


async def test_unmanaged_tables_boot_upgrades_instead_of_stamping_head_postgres(monkeypatch):
    sync_url = _pg_sync_url()
    head = _head_revision(sync_url)
    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        _create_baseline_era_schema(engine, stamp=None)
        await _init_db_against_pg(monkeypatch, sync_url)
        with engine.connect() as conn:
            versions = [
                row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            ]
        assert versions == [head]
        _assert_schema_matches_metadata(engine)
    finally:
        engine.dispose()


def test_009_creates_integration_tables_postgres(monkeypatch):
    """009 creates (and downgrades) the four integration tables on PostgreSQL."""
    sync_url = _pg_sync_url()
    monkeypatch.setattr("src.app.settings.settings", SimpleNamespace(sync_database_url=sync_url))
    head = _head_revision(sync_url)
    engine = create_engine(sync_url)
    try:
        _reset_engine(engine)
        Base.metadata.create_all(engine)
        # Simulate a pre-009 database: the tables do not exist yet.
        with engine.begin() as conn:
            for table in reversed(INTEGRATION_TABLES):
                conn.execute(text(f"DROP TABLE {table} CASCADE"))
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text(
                    "INSERT INTO alembic_version (version_num) VALUES ('008_sync_run_latest_index')"
                )
            )

        cfg = _alembic_config_for(sync_url)
        command.upgrade(cfg, "head")

        with engine.connect() as conn:
            versions = [
                row[0] for row in conn.execute(text("SELECT version_num FROM alembic_version"))
            ]
            assert versions == [head]
            inspector = inspect(conn)
            for table in INTEGRATION_TABLES:
                assert inspector.has_table(table)
                reflected = {column["name"] for column in inspector.get_columns(table)}
                assert reflected == {column.name for column in Base.metadata.tables[table].columns}
            assert "uq_dispatch_artist_task_active" in {
                index["name"] for index in inspector.get_indexes("dispatch_artist_task")
            }

        # Dedupe uniqueness is real on PostgreSQL.
        with engine.begin() as conn:
            connection_id = conn.execute(
                text(
                    "INSERT INTO integration_connection "
                    "(integration_id, target_id, created_by) "
                    "VALUES ('dispatch', 'Plex', 'operator-1') RETURNING id"
                )
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO dispatch_delivery "
                    "(connection_id, kind, dedupe_key, correlation_id) "
                    "VALUES (:cid, 'run', 'run:1', 'corr-1')"
                ),
                {"cid": connection_id},
            )
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO dispatch_delivery "
                    "(connection_id, kind, dedupe_key, correlation_id) "
                    "VALUES (:cid, 'run', 'run:1', 'corr-2')"
                ),
                {"cid": connection_id},
            )

        # The artist-task unique index is partial: one live episode per artist,
        # a second one once the first is terminal.
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO dispatch_artist_task "
                    "(connection_id, project_id, artist_key, artist_display, "
                    "dispatch_task_id, state) "
                    "VALUES (:cid, 1, 'artist-1', 'Artist', 10, 'active')"
                ),
                {"cid": connection_id},
            )
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO dispatch_artist_task "
                    "(connection_id, project_id, artist_key, artist_display, "
                    "dispatch_task_id, state) "
                    "VALUES (:cid, 1, 'artist-1', 'Artist', 11, 'failed')"
                ),
                {"cid": connection_id},
            )
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE dispatch_artist_task SET state = 'resolved' "
                    "WHERE artist_key = 'artist-1'"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO dispatch_artist_task "
                    "(connection_id, project_id, artist_key, artist_display, "
                    "dispatch_task_id, state) "
                    "VALUES (:cid, 1, 'artist-1', 'Artist', 12, 'active')"
                ),
                {"cid": connection_id},
            )

        # Downgrade is real, and re-upgrading restores the metadata schema.
        command.downgrade(cfg, "008_sync_run_latest_index")
        with engine.connect() as conn:
            remaining = set(inspect(conn).get_table_names())
        assert not set(INTEGRATION_TABLES) & remaining
        command.upgrade(cfg, "head")
        _assert_schema_matches_metadata(engine)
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
        _create_baseline_era_schema(engine)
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
            ids = _seed_populated_baseline(conn)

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
            remaining_tracks = (
                conn.execute(text("SELECT id FROM playlist_tracks WHERE position = 1"))
                .scalars()
                .all()
            )
            assert remaining_tracks == [ids["track_b"]]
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
        _create_baseline_era_schema(engine)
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


# ─── SQLite-local: 005 guard + autogen exclusion ───────────────────


def _run_005_on_sqlite(tmp_path, monkeypatch, *, with_mbids: bool) -> None:
    url = f"sqlite:///{(tmp_path / 'm005.db').as_posix()}"
    mbid_ddl = (
        ", source_mbid VARCHAR(36), source_artist_mbid VARCHAR(36), source_album_mbid VARCHAR(36)"
        if with_mbids
        else ""
    )
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE sync_run_tracks ("
                    "id INTEGER PRIMARY KEY, run_id INTEGER NOT NULL, "
                    f"position INTEGER NOT NULL DEFAULT 0{mbid_ddl})"
                )
            )
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES ('004_drop_mbid_columns')")
            )
    finally:
        engine.dispose()

    fake_settings = SimpleNamespace(sync_database_url=url)
    monkeypatch.setattr("src.app.settings.settings", fake_settings)
    cfg = _alembic_config_for(url)

    def columns() -> set[str]:
        eng = create_engine(url)
        try:
            with eng.connect() as conn:
                return {c["name"] for c in inspect(conn).get_columns("sync_run_tracks")}
        finally:
            eng.dispose()

    command.upgrade(cfg, "head")
    assert not (set(MBID_COLUMNS) & columns())

    command.downgrade(cfg, "004_drop_mbid_columns")
    assert set(MBID_COLUMNS) <= columns()

    command.upgrade(cfg, "head")
    assert not (set(MBID_COLUMNS) & columns())


def test_005_drops_sync_run_track_mbids_sqlite(tmp_path, monkeypatch):
    _run_005_on_sqlite(tmp_path, monkeypatch, with_mbids=True)


def test_005_skips_columns_already_absent_sqlite(tmp_path, monkeypatch):
    _run_005_on_sqlite(tmp_path, monkeypatch, with_mbids=False)


def test_007_adds_source_isrc_sqlite(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'm007.db').as_posix()}"
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            for table in ("playlist_tracks", "sync_run_tracks"):
                conn.execute(
                    text(
                        f"CREATE TABLE {table} "
                        "(id INTEGER PRIMARY KEY, position INTEGER NOT NULL DEFAULT 0)"
                    )
                )
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text(
                    "INSERT INTO alembic_version (version_num) VALUES ('006_snapshot_match_score')"
                )
            )
    finally:
        engine.dispose()

    fake_settings = SimpleNamespace(sync_database_url=url)
    monkeypatch.setattr("src.app.settings.settings", fake_settings)
    cfg = _alembic_config_for(url)

    def columns(table: str) -> set[str]:
        eng = create_engine(url)
        try:
            with eng.connect() as conn:
                return {c["name"] for c in inspect(conn).get_columns(table)}
        finally:
            eng.dispose()

    tables = ("playlist_tracks", "sync_run_tracks")
    command.upgrade(cfg, "head")
    assert all("source_isrc" in columns(t) for t in tables)

    command.downgrade(cfg, "006_snapshot_match_score")
    assert all("source_isrc" not in columns(t) for t in tables)

    command.upgrade(cfg, "head")
    assert all("source_isrc" in columns(t) for t in tables)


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


def test_010_creates_and_drops_api_tokens_sqlite(tmp_path, monkeypatch):
    """010 adds the api_tokens table on SQLite and its downgrade removes it."""
    url = f"sqlite:///{(tmp_path / 'm010.db').as_posix()}"
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text(
                    "INSERT INTO alembic_version (version_num) VALUES ('009_dispatch_integration')"
                )
            )
    finally:
        engine.dispose()

    monkeypatch.setattr("src.app.settings.settings", SimpleNamespace(sync_database_url=url))
    cfg = _alembic_config_for(url)
    command.upgrade(cfg, "head")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            inspector = inspect(conn)
            assert inspector.has_table("api_tokens")
            reflected = {column["name"] for column in inspector.get_columns("api_tokens")}
            assert reflected == {
                column.name for column in Base.metadata.tables["api_tokens"].columns
            }
            unique = {
                constraint["column_names"][0]
                for constraint in inspector.get_unique_constraints("api_tokens")
            }
            assert "token_hash" in unique
    finally:
        engine.dispose()

    command.downgrade(cfg, "009_dispatch_integration")
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            assert not inspect(conn).has_table("api_tokens")
    finally:
        engine.dispose()
