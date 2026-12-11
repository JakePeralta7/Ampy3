"""Phase-0 probe: database stamped at a deleted Alembic revision.

Pre-0.1.32 databases can carry ``alembic_version = '002_sync_run_execution_id'``
(that revision file was deleted in cfbe6b5, along with 003-008). The current
``init_db`` managed branch runs ``command.upgrade(cfg, "head")`` unconditionally,
which fails during revision resolution, before any migration SQL runs.

Observed on a synthetic SQLite DB stamped at the deleted revision (Task 2
probe, 2026-12-11)::

    alembic.util.exc.CommandError: Can't locate revision identified by
    '002_sync_run_execution_id'
    (caused by alembic.script.revision.ResolutionError: No such revision or
    branch '002_sync_run_execution_id'; raised from src/app/db.py init_db ->
    command.upgrade(cfg, "head"))

The test encodes the desired behaviour (``init_db`` boots and reaches head)
and is marked xfail for the Task 6 fix (detect unknown revision, log loudly,
restamp to ``001_orm_schema_baseline``). This harness builds tables from the
*current* ORM metadata; Task 6 may need a baseline-era schema (without the
002 constraints / 003 column / 004 drops) for the post-fix upgrade legs to run
on SQLite — the current failure occurs at revision resolution, before any
dialect-specific migration SQL, so SQLite vs PostgreSQL does not affect the
reproduction itself.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, text

import src.app.models  # noqa: F401
from src.app import db as dbmod
from src.app.db import Base

DELETED_REVISION = "002_sync_run_execution_id"
HEAD_REVISION = "004_drop_mbid_columns"


def _alembic_config_for(url: str) -> Config:
    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic" / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Task 6 (migration safety): init_db upgrade path fails with "
        "CommandError \"Can't locate revision identified by "
        "'002_sync_run_execution_id'\" for databases stamped at a deleted "
        "revision. Unmark when unknown revisions are restamped and boot."
    ),
)
async def test_init_db_boots_from_deleted_revision_stamp(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'synthetic.db').as_posix()}"

    engine = create_engine(url)
    try:
        Base.metadata.create_all(engine)
        with engine.connect() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
                {"rev": DELETED_REVISION},
            )
            conn.commit()
    finally:
        engine.dispose()

    async def _is_managed() -> bool:
        return True

    async def _seed_rules() -> None:
        return None

    fake_settings = SimpleNamespace(require_auth=True, sync_database_url=url)
    monkeypatch.setattr(dbmod, "_alembic_config", lambda: _alembic_config_for(url))
    monkeypatch.setattr(dbmod, "_is_alembic_managed", _is_managed)
    monkeypatch.setattr(dbmod, "settings", fake_settings)
    monkeypatch.setattr("src.app.settings.settings", fake_settings)
    monkeypatch.setattr("src.app.match_rules.loader.seed_default_rules", _seed_rules)

    await dbmod.init_db()

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    finally:
        engine.dispose()
    assert [row[0] for row in rows] == [HEAD_REVISION]
