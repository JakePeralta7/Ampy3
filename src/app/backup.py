"""Consistent logical backup producer: pg_dump -Fc plus a manifest.

Runs pg_dump (custom format) against the configured Ampy3 database and
writes a timestamped dump plus a JSON manifest into an operator-configured
output directory, while the application keeps running. Scheduling,
encryption and off-host shipping of the finished set are deliberately not
done here: they belong to whatever external backup tooling the operator
runs, and this module only defines the producer contract such tooling picks
up. See docs/operations/backup-restore.md.

Consistency: pg_dump takes a single-transaction snapshot (repeatable
read), so the dump is internally consistent at one point in time and the
app may stay live; concurrent writes simply appear or not as a whole. Long
dumps hold that snapshot open for their duration, so on large databases the
dump window and the table sizes dominate the cost.

Key custody is enforced by design: the database password is passed to
pg_dump through the PGPASSWORD environment variable (never argv,
manifests or logs), and the deployment wrap key
(AMPY3_SECRET_WRAP_KEY) is never read, copied or written by this module.
The manifest records separate-custody items by name only. Whether the
stored master key is wrapped is recorded as a boolean derived from the
wrapped:v1: prefix of the stored value; the value itself never enters
the output. When the master key is wrapped, a dump without its separately
custodied wrap key cannot decrypt the credential table (see
src/app/services/crypto.py); when it is not wrapped, the dump alone
contains the master key and must be treated as a secret.

The generic producer plumbing (pg_dump discovery, argv/environment, staged
writes, hashing, manifest envelope and JSON) comes from the exact-pinned
`quoin-backup` package (ADR 0020). Ampy3 keeps its database-facts read,
manifest payload fields, CLI summary and restore documentation.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from quoin_backup import (
    MANIFEST_ENVELOPE_VERSION,
    BackupError,
    BackupStaging,
    DatabaseFacts,
    ensure_output_dir,
    manifest_json,
    pg_dump_argv,
    pg_dump_env,
    redact_secret,
    utc_timestamp,
)
from quoin_backup import (
    resolve_output_dir as _resolve_output_dir,
)
from quoin_backup import (
    resolve_pg_dump as _resolve_pg_dump,
)
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from src.app import __version__
from src.app.settings_context import current_settings

_METHOD = "pg_dump -Fc (custom format)"
_WRAPPED_PREFIX = "wrapped:v1:"
_SECRET_KEY_ROW = "secret_key"
_PG_DUMP_ENV_VAR = "AMPY3_PG_DUMP_BIN"
_BACKUP_DIR_ENV_VAR = "AMPY3_BACKUP_DIR"


@dataclass(frozen=True)
class BackupResult:
    """A completed backup: manifest location and dump facts."""

    manifest_path: Path
    created_at: datetime
    dump_file_name: str
    sha256: str
    size_bytes: int
    database_name: str
    alembic_version: str
    master_key_wrapped: bool | None


def resolve_pg_dump(explicit: str | None) -> str:
    """Locate the pg_dump binary: CLI argument, then the
    AMPY3_PG_DUMP_BIN environment variable, then pg_dump on PATH.

    The app image ships postgresql-client-19 (see Dockerfile) to match the
    Postgres server major, so an in-image run finds pg_dump on PATH;
    operator-side runs can point
    AMPY3_PG_DUMP_BIN (or --pg-dump-bin) at any compatible binary.
    """
    return _resolve_pg_dump(explicit, env_var=_PG_DUMP_ENV_VAR)


def resolve_output_dir(explicit: Path | None) -> Path:
    """Where backup sets are written: CLI argument, then
    AMPY3_BACKUP_DIR, then <cwd>/data/backups (all operator
    configured; no path is baked into the application)."""
    return _resolve_output_dir(
        explicit,
        env_var=_BACKUP_DIR_ENV_VAR,
        default=Path.cwd() / "data" / "backups",
    )


def _read_database_facts(
    sync_database_url: str, *, password: str | None = None
) -> tuple[str, bool | None]:
    """Return (alembic_version, master_key_wrapped) read from the database.

    Fails closed: an unreadable or multiply stamped alembic_version
    means the dump schema version cannot be recorded, so no backup is
    produced. master_key_wrapped is None when no secret_key config row
    exists yet (unconfigured instance); otherwise it is whether the
    stored value carries the wrapped:v1: prefix. The stored value
    itself is never returned, logged or written to the manifest.
    """
    try:
        engine = create_engine(sync_database_url)
    except SQLAlchemyError as exc:
        raise BackupError(
            f"could not connect to the database: {redact_secret(str(exc), password)}"
        ) from exc
    try:
        with engine.connect() as conn:
            try:
                rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
            except SQLAlchemyError as exc:
                raise BackupError(
                    "could not read alembic_version from the database "
                    f"(is this an initialized Ampy3 database?): "
                    f"{redact_secret(str(exc), password)}"
                ) from exc
            if len(rows) != 1:
                raise BackupError(
                    "expected exactly one alembic_version stamp, "
                    f"found {len(rows)}; refusing to back up an unstamped "
                    "or multiply stamped database"
                )
            alembic_version = str(rows[0][0])
            try:
                row = conn.execute(
                    text("SELECT value FROM config WHERE key = :key"),
                    {"key": _SECRET_KEY_ROW},
                ).fetchone()
            except SQLAlchemyError as exc:
                raise BackupError(
                    f"could not read the config table from the database: "
                    f"{redact_secret(str(exc), password)}"
                ) from exc
            if row is None:
                return alembic_version, None
            return alembic_version, str(row[0]).startswith(_WRAPPED_PREFIX)
    except BackupError:
        raise
    except SQLAlchemyError as exc:
        raise BackupError(
            f"could not read database facts for the manifest: {redact_secret(str(exc), password)}"
        ) from exc
    finally:
        engine.dispose()


def create_backup(
    output_dir: Path,
    *,
    pg_dump_bin: str | None = None,
    now: datetime | None = None,
    database_name: str | None = None,
    host: str | None = None,
    port: int | None = None,
    username: str | None = None,
    password: str | None = None,
    sync_database_url: str | None = None,
) -> BackupResult:
    """Dump the configured database into output_dir plus a manifest.

    Writes <stamp>-ampy3.dump and <stamp>-manifest.json (UTC
    stamp). The dump is staged under a temporary name and renamed into
    place; the manifest is renamed last, so a set without a manifest is
    incomplete and must not be restored. On any failure this run staged
    and already-renamed files are removed and BackupError is raised.
    Earlier sets are never overwritten. Database connection parameters
    default to the deployment settings; tests may override them (including
    a SQLite sync_database_url for the manifest facts read).
    """
    created = now if now is not None else datetime.now(UTC)
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    created = created.astimezone(UTC)

    binary = resolve_pg_dump(pg_dump_bin)
    current = current_settings()
    db_name = database_name if database_name is not None else current.database_name
    db_host = host if host is not None else current.database_host
    db_port = port if port is not None else current.database_port
    db_username = username if username is not None else current.database_username
    db_password = password if password is not None else current.database_password
    facts_url = sync_database_url if sync_database_url is not None else current.sync_database_url
    alembic_version, master_key_wrapped = _read_database_facts(facts_url, password=db_password)

    output_dir = ensure_output_dir(output_dir)

    stamp = created.strftime("%Y%m%dT%H%M%S-%fZ")
    # A re-run inside the same microsecond (or a forced now) must never
    # clobber an earlier set.
    run_stamp = stamp
    suffix = 0
    while (output_dir / f"{run_stamp}-manifest.json").exists() or (
        output_dir / f"{run_stamp}-ampy3.dump"
    ).exists():
        suffix += 1
        run_stamp = f"{stamp}-{suffix}"

    dump_path = output_dir / f"{run_stamp}-ampy3.dump"
    manifest_path = output_dir / f"{run_stamp}-manifest.json"
    facts = DatabaseFacts(
        database=db_name,
        host=db_host,
        port=db_port,
        username=db_username,
        password=db_password,
    )
    staging = BackupStaging(output_dir)
    try:
        staged_dump = staging.stage(dump_path.name)
        argv = pg_dump_argv(binary, staged_dump, facts)
        env = pg_dump_env(facts, environ=os.environ)
        try:
            completed = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
        except OSError as exc:
            raise BackupError(f"could not run pg_dump ({binary}): {exc}") from exc
        if completed.returncode != 0:
            detail = redact_secret(completed.stderr.strip(), db_password)
            raise BackupError(
                f"pg_dump failed with exit code {completed.returncode}"
                + (f": {detail}" if detail else "")
            )
        if not staged_dump.is_file():
            raise BackupError("pg_dump exited 0 but produced no dump file")
        if staged_dump.stat().st_size == 0:
            raise BackupError("pg_dump produced an empty dump file")
        digest = staging.publish(staged_dump, dump_path)

        manifest = {
            "format_version": MANIFEST_ENVELOPE_VERSION,
            "app_version": __version__,
            "created_at": utc_timestamp(created),
            "method": _METHOD,
            "database": {"name": db_name, "alembic_version": alembic_version},
            "dump": {
                "file": digest.path.name,
                "sha256": digest.sha256,
                "size_bytes": digest.size_bytes,
            },
            "master_key_wrapped": master_key_wrapped,
            "separate_custody": [
                {
                    "name": "AMPY3_SECRET_WRAP_KEY",
                    "kind": "environment-variable",
                    "required_when": "master_key_wrapped is true",
                    "note": (
                        "Back up separately from the dump; contents are never "
                        "written to backup output by the producer."
                    ),
                }
            ],
            "filesystem_state": [],
        }
        staged_manifest = staging.stage(manifest_path.name)
        try:
            staged_manifest.write_text(manifest_json(manifest), encoding="utf-8")
        except OSError as exc:
            raise BackupError(f"could not write manifest: {exc}") from exc
        staging.publish(staged_manifest, manifest_path)
    except BaseException as exc:
        # Manifest-last + this cleanup: a failed run leaves nothing behind
        # that could be mistaken for a complete backup.
        staging.cleanup()
        if isinstance(exc, BackupError):
            raise
        if isinstance(exc, OSError):
            raise BackupError(f"backup failed: {exc}") from exc
        raise

    return BackupResult(
        manifest_path=manifest_path,
        created_at=created,
        dump_file_name=digest.path.name,
        sha256=digest.sha256,
        size_bytes=digest.size_bytes,
        database_name=db_name,
        alembic_version=alembic_version,
        master_key_wrapped=master_key_wrapped,
    )


def run_backup(output_dir: Path | None, pg_dump_bin: str | None) -> int:
    """CLI body shared by python -m src.app.backup invocations."""
    try:
        result = create_backup(resolve_output_dir(output_dir), pg_dump_bin=pg_dump_bin)
    except BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"Backup complete: {result.manifest_path}")
    print(f"  {result.dump_file_name} ({result.size_bytes} bytes, sha256 {result.sha256})")
    print(f"  database {result.database_name} at alembic {result.alembic_version}")
    if result.master_key_wrapped is False:
        print(
            "warning: the stored master key is NOT wrapped; this dump contains "
            "it in usable form. Treat the backup set as a secret.",
            file=sys.stderr,
        )
    elif result.master_key_wrapped is None:
        print(
            "warning: no secret_key config row found (unconfigured instance); "
            "the dump contains no credential material to pair with.",
            file=sys.stderr,
        )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m src.app.backup",
        description=(
            "Write a consistent pg_dump -Fc dump of the configured Ampy3 "
            "database plus a JSON manifest to the output directory. "
            "Scheduling, encryption and off-host shipping of the finished "
            "set are the operator external tooling."
        ),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help=(f"backup output directory (default: {_BACKUP_DIR_ENV_VAR}, else <cwd>/data/backups)"),
    )
    parser.add_argument(
        "--pg-dump-bin",
        default=None,
        help=(f"pg_dump binary to run (default: {_PG_DUMP_ENV_VAR}, else pg_dump on PATH)"),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    return run_backup(args.output_dir, args.pg_dump_bin)


if __name__ == "__main__":
    raise SystemExit(main())
