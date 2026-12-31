"""Backup producer tests: pg_dump stub for unit paths, real PG when gated.

Unit tests stub subprocess pg_dump (writing known bytes to the -f path the
producer passes) and read manifest facts from a small SQLite database
standing in for the configured Postgres. The integration test runs the
real pg_dump/pg_restore pair when AMPY3_TEST_DATABASE_URL is set and both
binaries are on PATH (the CI migration job shape); otherwise it skips.
"""

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from app import __version__
from app import backup as backup_mod
from app.backup import BackupError, create_backup, main, resolve_output_dir
from tests.postgres import (
    guard_database_name,
    is_configured,
    quote_identifier,
    require_sync_database_url,
)

_NOW = datetime(2026, 12, 15, 1, 2, 3, 456789, tzinfo=UTC)
_DB_PASSWORD = "db-password-sentinel"
_WRAP_KEY = "wrap-key-sentinel-value"
_STORED_SECRET = "wrapped:v1:STORED-SECRET-SENTINEL"
_PAYLOAD = b"PGDMP-stub-dump-bytes"


def _facts_db(
    tmp_path: Path,
    *,
    wrapped: bool = True,
    with_secret_row: bool = True,
    stamp_rows: int = 1,
    with_stamp_table: bool = True,
) -> str:
    """SQLite stand-in holding alembic_version + config facts; returns URL."""
    db_path = tmp_path / f"facts-{uuid.uuid4().hex[:8]}.db"
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)"))
            if with_stamp_table:
                conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
                for _ in range(stamp_rows):
                    conn.execute(text("INSERT INTO alembic_version VALUES ('099_test_head')"))
            if with_secret_row:
                stored = _STORED_SECRET if wrapped else "plaintext-master-sentinel"
                conn.execute(
                    text("INSERT INTO config (key, value) VALUES ('secret_key', :v)"),
                    {"v": stored},
                )
    finally:
        engine.dispose()
    return f"sqlite:///{db_path}"


def _install_stub_pg_dump(
    monkeypatch, *, fail: bool = False, stderr_text: str | None = None
) -> dict:
    """Stub pg_dump: records argv/env, writes payload to the -f path."""
    captured: dict = {}

    def fake_run(argv, env=None, capture_output=None, text=None, check=None):  # noqa: A002
        captured["argv"] = list(argv)
        captured["env"] = dict(env or {})
        target = Path(argv[argv.index("-f") + 1])
        target.write_bytes(b"PARTIAL-JUNK" if fail else _PAYLOAD)
        return subprocess.CompletedProcess(
            argv,
            1 if fail else 0,
            stdout="",
            stderr=(stderr_text if stderr_text is not None else "stub pg_dump exploded")
            if fail
            else "",
        )

    monkeypatch.setattr(backup_mod.shutil, "which", lambda _name: "/fake/pg_dump")
    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    return captured


def _run_producer(tmp_path: Path, facts_url: str, out_dir: Path | None = None):
    return create_backup(
        out_dir if out_dir is not None else tmp_path / "out",
        pg_dump_bin="pg_dump",
        now=_NOW,
        database_name="ampy3test",
        host="db.invalid",
        port=5544,
        username="backupuser",
        password=_DB_PASSWORD,
        sync_database_url=facts_url,
    )


def test_success_manifest_hash_and_facts(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    monkeypatch.setenv("AMPY3_SECRET_WRAP_KEY", _WRAP_KEY)
    result = _run_producer(tmp_path, _facts_db(tmp_path))

    manifest = json.loads(result.manifest_path.read_text(encoding="utf-8"))
    dump_path = result.manifest_path.parent / result.dump_file_name
    assert manifest["format_version"] == 1
    assert manifest["app_version"] == __version__
    assert manifest["created_at"] == "2026-12-15T01:02:03.456789Z"
    assert manifest["database"] == {"name": "ampy3test", "alembic_version": "099_test_head"}
    assert manifest["dump"]["file"] == result.dump_file_name
    assert manifest["dump"]["sha256"] == hashlib.sha256(_PAYLOAD).hexdigest()
    assert manifest["dump"]["size_bytes"] == len(_PAYLOAD)
    assert manifest["master_key_wrapped"] is True
    assert manifest["separate_custody"][0]["name"] == "AMPY3_SECRET_WRAP_KEY"
    assert manifest["filesystem_state"] == []
    assert dump_path.read_bytes() == _PAYLOAD
    assert result.sha256 == manifest["dump"]["sha256"]
    assert result.alembic_version == "099_test_head"


def test_password_not_in_argv_and_secrets_absent_from_output(tmp_path, monkeypatch):
    captured = _install_stub_pg_dump(monkeypatch)
    monkeypatch.setenv("AMPY3_SECRET_WRAP_KEY", _WRAP_KEY)
    result = _run_producer(tmp_path, _facts_db(tmp_path))

    argv = captured["argv"]
    assert all(_DB_PASSWORD not in arg for arg in argv)
    assert captured["env"]["PGPASSWORD"] == _DB_PASSWORD
    assert "-Fc" in argv
    out_dir = result.manifest_path.parent
    for path in out_dir.iterdir():
        blob = path.read_bytes()
        assert _WRAP_KEY.encode() not in blob, path.name
        assert _DB_PASSWORD.encode() not in blob, path.name
        assert b"STORED-SECRET-SENTINEL" not in blob, path.name


def test_pg_dump_failure_leaves_no_publishable_set(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch, fail=True, stderr_text=f"boom pw={_DB_PASSWORD}")
    out_dir = tmp_path / "out"
    with pytest.raises(BackupError, match="pg_dump failed with exit code 1") as excinfo:
        _run_producer(tmp_path, _facts_db(tmp_path), out_dir)
    # pg_dump stderr is surfaced for diagnosability, but a credential echoed
    # into it must be redacted before it can reach logs.
    assert _DB_PASSWORD not in str(excinfo.value)
    assert "boom pw=***" in str(excinfo.value)
    assert list(out_dir.iterdir()) == []


def test_missing_binary_clear_error_and_cli_exit(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(backup_mod.shutil, "which", lambda _name: None)
    out_dir = tmp_path / "out"
    with pytest.raises(BackupError, match="pg_dump binary not found"):
        create_backup(out_dir, pg_dump_bin="pg_dump", sync_database_url=_facts_db(tmp_path))
    assert not out_dir.exists()

    rc = main(["--output-dir", str(tmp_path / "cli-out"), "--pg-dump-bin", "pg_dump"])
    assert rc == 1
    assert "pg_dump binary not found" in capsys.readouterr().err


def test_rerun_same_timestamp_never_clobbers(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    facts_url = _facts_db(tmp_path)
    first = _run_producer(tmp_path, facts_url)
    first_manifest_text = first.manifest_path.read_text(encoding="utf-8")
    second = _run_producer(tmp_path, facts_url)

    assert second.manifest_path != first.manifest_path
    assert second.dump_file_name != first.dump_file_name
    assert first.manifest_path.read_text(encoding="utf-8") == first_manifest_text
    out_dir = first.manifest_path.parent
    assert len(list(out_dir.glob("*-manifest.json"))) == 2
    assert len(list(out_dir.glob("*.dump"))) == 2


def test_missing_or_multiple_stamp_fails_closed(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    out_dir = tmp_path / "out"
    with pytest.raises(BackupError, match="alembic_version"):
        _run_producer(tmp_path, _facts_db(tmp_path, with_stamp_table=False), out_dir)
    assert not out_dir.exists()

    with pytest.raises(BackupError, match="exactly one alembic_version stamp"):
        _run_producer(tmp_path, _facts_db(tmp_path, stamp_rows=2), out_dir)


def test_unwrapped_and_missing_master_key_recorded(tmp_path, monkeypatch):
    _install_stub_pg_dump(monkeypatch)
    unwrapped = _run_producer(tmp_path, _facts_db(tmp_path, wrapped=False))
    manifest = json.loads(unwrapped.manifest_path.read_text(encoding="utf-8"))
    assert manifest["master_key_wrapped"] is False

    other = tmp_path / "case2"
    other.mkdir()
    missing = _run_producer(other, _facts_db(other, with_secret_row=False), other / "out")
    manifest2 = json.loads(missing.manifest_path.read_text(encoding="utf-8"))
    assert manifest2["master_key_wrapped"] is None


def test_cli_success_exit_zero(tmp_path, monkeypatch, capsys):
    _install_stub_pg_dump(monkeypatch)
    facts_url = _facts_db(tmp_path)
    monkeypatch.setattr(
        backup_mod, "_read_database_facts", lambda _url, **_kw: ("099_test_head", True)
    )
    _ = facts_url  # facts read stubbed above; url value unused
    rc = main(["--output-dir", str(tmp_path / "cli-ok")])
    assert rc == 0
    assert "Backup complete" in capsys.readouterr().out
    assert list((tmp_path / "cli-ok").glob("*-manifest.json"))


def test_resolve_output_dir_precedence(tmp_path, monkeypatch):
    explicit = tmp_path / "explicit"
    monkeypatch.setenv("AMPY3_BACKUP_DIR", str(tmp_path / "from-env"))
    assert resolve_output_dir(explicit) == explicit
    assert resolve_output_dir(None) == tmp_path / "from-env"
    monkeypatch.delenv("AMPY3_BACKUP_DIR")
    monkeypatch.chdir(tmp_path)
    assert resolve_output_dir(None) == tmp_path / "data" / "backups"


def _sync_url(raw: str, database: str | None = None) -> str:
    from sqlalchemy.engine import make_url

    url = make_url(raw)
    if database is not None:
        url = url.set(database=database)
    sync = url.set(drivername="postgresql+psycopg")
    return sync.render_as_string(hide_password=False)


@pytest.mark.skipif(
    not is_configured() or shutil.which("pg_dump") is None or shutil.which("pg_restore") is None,
    reason=(
        "real-PG backup test needs AMPY3_TEST_DATABASE_URL and pg_dump/pg_restore "
        "on PATH (CI migration job shape)"
    ),
)
def test_real_postgres_dump_restore_round_trip(tmp_path):
    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from sqlalchemy.engine import make_url

    import app.models  # noqa: F401
    from app.db import Base
    from app.services.crypto import (
        DecryptionError,
        encrypt_token_with_key,
        unwrap_secret_key,
        wrap_secret_key,
    )

    raw = require_sync_database_url()
    base_url = make_url(raw)
    suffix = uuid.uuid4().hex[:8]
    src_db = f"ampy3_test_bk_src_{suffix}"
    dst_db = f"ampy3_test_bk_dst_{suffix}"
    guard_database_name(src_db)
    guard_database_name(dst_db)
    admin_url = (
        make_url(raw)
        .set(database="postgres")
        .set(drivername="postgresql+psycopg")
        .render_as_string(hide_password=False)
    )
    src_url = _sync_url(raw, src_db)
    dst_url = _sync_url(raw, dst_db)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    pg_password = base_url.password or ""

    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert len(heads) == 1
    head = heads[0]

    master = "round-trip-master-key"
    wrap = "round-trip-wrap-key"
    plain_token = "plain-ytmusic-auth-payload"
    try:
        with admin.connect() as conn:
            conn.execute(text(f"CREATE DATABASE {quote_identifier(src_db)}"))
            conn.execute(text(f"CREATE DATABASE {quote_identifier(dst_db)}"))
        src_engine = create_engine(src_url)
        try:
            Base.metadata.create_all(src_engine)
            with src_engine.begin() as conn:
                # alembic_version is Alembic-managed, not in Base.metadata:
                # create the stamp table create_all cannot, then stamp head.
                conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
                conn.execute(text("INSERT INTO alembic_version VALUES (:rev)"), {"rev": head})
                conn.execute(
                    text("INSERT INTO config (key, value) VALUES ('secret_key', :v)"),
                    {"v": wrap_secret_key(master, wrap)},
                )
                conn.execute(
                    text("INSERT INTO config (key, value) VALUES ('ytmusic_auth', :v)"),
                    {"v": encrypt_token_with_key(plain_token, master)},
                )
                conn.execute(
                    text(
                        "INSERT INTO user_sessions"
                        " (id, plex_user_id, username, plex_token, expires_at)"
                        " VALUES ('sess-u1', 'u1', 'User One', 'sess-token', :exp)"
                    ),
                    {"exp": datetime(2099, 1, 1, tzinfo=UTC)},
                )
                sync_id = conn.execute(
                    text(
                        "INSERT INTO scheduled_playlist_syncs"
                        " (user_id, source, source_url, target_playlist_name,"
                        " schedule_interval, is_active, next_sync_at,"
                        " matched_count, failed_count)"
                        " VALUES ('u1', 'youtube_music', 'https://example.test/pl',"
                        " 'Mix', 'daily', TRUE, :next_sync, 0, 0) RETURNING id"
                    ),
                    {"next_sync": datetime(2026, 1, 1, tzinfo=UTC)},
                ).scalar_one()
                conn.execute(
                    text(
                        "INSERT INTO playlist_tracks (sync_id, position, source_title)"
                        " VALUES (:sync, 1, 'Drill Song')"
                    ),
                    {"sync": sync_id},
                )
        finally:
            src_engine.dispose()

        result = create_backup(
            tmp_path / "out",
            pg_dump_bin=shutil.which("pg_dump"),
            database_name=src_db,
            host=base_url.host or "127.0.0.1",
            port=base_url.port or 5432,
            username=base_url.username or "",
            password=pg_password,
            sync_database_url=src_url,
        )
        assert result.master_key_wrapped is True
        dump_path = result.manifest_path.parent / result.dump_file_name

        env = dict(os.environ)
        if pg_password:
            env["PGPASSWORD"] = pg_password
        restore = subprocess.run(
            [
                shutil.which("pg_restore"),
                "-h",
                base_url.host or "127.0.0.1",
                "-p",
                str(base_url.port or 5432),
                "-U",
                base_url.username or "",
                "-d",
                dst_db,
                "--no-owner",
                str(dump_path),
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert restore.returncode == 0, restore.stderr

        dst_engine = create_engine(dst_url)
        try:
            with dst_engine.connect() as conn:
                stamp = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                assert stamp == head
                stored_secret = conn.execute(
                    text("SELECT value FROM config WHERE key = 'secret_key'")
                ).scalar_one()
                assert unwrap_secret_key(stored_secret, wrap) == master
                with pytest.raises(DecryptionError):
                    unwrap_secret_key(stored_secret, "wrong-wrap-key")
                enc = conn.execute(
                    text("SELECT value FROM config WHERE key = 'ytmusic_auth'")
                ).scalar_one()
                from app.services.crypto import _fernet_for

                assert _fernet_for(master).decrypt(enc.encode()).decode() == plain_token
                joined = conn.execute(
                    text(
                        "SELECT count(*) FROM playlist_tracks t"
                        " JOIN scheduled_playlist_syncs s ON s.id = t.sync_id"
                    )
                ).scalar_one()
                assert joined == 1
        finally:
            dst_engine.dispose()
    finally:
        guard_database_name(src_db)
        guard_database_name(dst_db)
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {quote_identifier(src_db)} WITH (FORCE)"))
            conn.execute(text(f"DROP DATABASE IF EXISTS {quote_identifier(dst_db)} WITH (FORCE)"))
        admin.dispose()
