"""Ampy3 parity for the quoin-backup producer adoption (ADR 0020).

Runs the host producer and the package producer over the same dump
payload and database facts, then compares the shared envelope, the dump
digest and the JSON rendering. Ampy3's payload fields and separate-custody
item stay host-owned and are checked explicitly.
"""

import hashlib
import json
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path

import quoin_backup
from quoin_backup import DatabaseFacts, ManifestEnvelope, SeparateCustodyItem
from sqlalchemy import create_engine, text

from src.app import __version__
from src.app import backup as backup_mod
from src.app.backup import create_backup

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 15, 1, 2, 3, 456789, tzinfo=UTC)
DB_PASSWORD = "db-password-sentinel"
PAYLOAD = b"PGDMP-stub-dump-bytes"


def _facts_db(tmp_path: Path) -> str:
    db_path = tmp_path / f"facts-{uuid.uuid4().hex[:8]}.db"
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)"))
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32))"))
            conn.execute(text("INSERT INTO alembic_version VALUES ('099_test_head')"))
            conn.execute(
                text("INSERT INTO config (key, value) VALUES ('secret_key', :v)"),
                {"v": "wrapped:v1:STORED-SECRET"},
            )
    finally:
        engine.dispose()
    return f"sqlite:///{db_path}"


def test_quoin_backup_is_exact_pinned() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"quoin-backup==0.1.0"' in pyproject
    assert quoin_backup.__version__ == "0.1.0"


def test_host_error_and_helpers_are_package_backed() -> None:
    assert backup_mod.BackupError is quoin_backup.BackupError
    assert backup_mod.BackupStaging is quoin_backup.BackupStaging
    assert backup_mod.DatabaseFacts is quoin_backup.DatabaseFacts
    assert backup_mod.redact_secret is quoin_backup.redact_secret


def test_manifest_matches_quoin_backup_envelope_and_dump_hash(tmp_path, monkeypatch) -> None:
    def fake_run(argv, env=None, capture_output=None, text=None, check=None):  # noqa: A002
        Path(argv[argv.index("-f") + 1]).write_bytes(PAYLOAD)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    result = create_backup(
        tmp_path / "out",
        pg_dump_bin=sys.executable,
        now=NOW,
        database_name="ampy3test",
        host="db.invalid",
        port=5544,
        username="backupuser",
        password=DB_PASSWORD,
        sync_database_url=_facts_db(tmp_path),
    )

    manifest_text = result.manifest_path.read_text(encoding="utf-8")
    manifest = json.loads(manifest_text)
    envelope = ManifestEnvelope(
        app_version=__version__, method="pg_dump -Fc (custom format)"
    ).as_dict(NOW)
    for field in ("format_version", "app_version", "created_at", "method"):
        assert manifest[field] == envelope[field]

    digest = quoin_backup.hash_file(result.manifest_path.parent / result.dump_file_name)
    assert manifest["dump"] == {
        "file": digest.path.name,
        "sha256": digest.sha256,
        "size_bytes": digest.size_bytes,
    }
    assert manifest["dump"]["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
    assert manifest["database"] == {"name": "ampy3test", "alembic_version": "099_test_head"}
    assert manifest["master_key_wrapped"] is True
    assert manifest["filesystem_state"] == []
    assert manifest["separate_custody"][0]["required_when"] == "master_key_wrapped is true"
    assert manifest_text == quoin_backup.manifest_json(manifest)


def test_host_producer_matches_package_producer_for_same_fixture(tmp_path, monkeypatch) -> None:
    def fake_run(argv, env=None, capture_output=None, text=None, check=None):  # noqa: A002
        Path(argv[argv.index("-f") + 1]).write_bytes(PAYLOAD)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def package_runner(argv, **kwargs):
        Path(argv[argv.index("-f") + 1]).write_bytes(PAYLOAD)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(backup_mod.subprocess, "run", fake_run)
    host = create_backup(
        tmp_path / "host",
        pg_dump_bin=sys.executable,
        now=NOW,
        database_name="ampy3test",
        host="db.invalid",
        port=5544,
        username="backupuser",
        password=DB_PASSWORD,
        sync_database_url=_facts_db(tmp_path),
    )
    facts = DatabaseFacts(
        database="ampy3test",
        host="db.invalid",
        port=5544,
        username="backupuser",
        password=DB_PASSWORD,
    )
    package = quoin_backup.create_backup(
        tmp_path / "package",
        facts=facts,
        app_version=__version__,
        method="pg_dump -Fc (custom format)",
        pg_dump_bin=sys.executable,
        separate_custody=(
            SeparateCustodyItem(
                name="AMPY3_SECRET_WRAP_KEY",
                kind="environment-variable",
                note="host-owned custody",
            ),
        ),
        now=NOW,
        runner=package_runner,
    )

    host_manifest = json.loads(host.manifest_path.read_text(encoding="utf-8"))
    package_manifest = package.manifest
    for field in ("format_version", "app_version", "created_at", "method"):
        assert host_manifest[field] == package_manifest[field]
    assert host_manifest["dump"]["sha256"] == package_manifest["dump"]["sha256"]
    assert host_manifest["dump"]["size_bytes"] == package_manifest["dump"]["size_bytes"]
    # Host payload extras stay host-owned; the package knows only the envelope.
    assert set(package_manifest) == set(quoin_backup.ENVELOPE_FIELDS) | {"dump"}
    assert {"database", "master_key_wrapped", "filesystem_state"} <= set(host_manifest)


def test_redaction_covers_raw_and_encoded_password_forms() -> None:
    from urllib.parse import quote, quote_plus

    secret = "p@ss word/+"
    text = f"raw={secret} quote={quote(secret, safe='')} plus={quote_plus(secret)}"
    redacted = backup_mod.redact_secret(text, secret)
    assert secret not in redacted
    assert quote(secret, safe="") not in redacted
    assert quote_plus(secret) not in redacted
    assert redacted.count("***") == 3


def test_dsn_facts_never_repr_the_password() -> None:
    facts = DatabaseFacts.from_dsn("postgresql+psycopg://user:p%40ss@db.example:5544/ampy3")
    assert (facts.database, facts.host, facts.port, facts.username) == (
        "ampy3",
        "db.example",
        5544,
        "user",
    )
    assert facts.password == "p@ss"
    assert "p@ss" not in repr(facts)
    assert "p@ss" not in facts.safe_dsn
    assert "***" in facts.safe_dsn
