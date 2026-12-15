#!/usr/bin/env python
"""Database bootstrap and Alembic migration utility.

Fresh databases are created from the current ORM models and stamped at the
Alembic baseline. Use Alembic migrations for every schema change after that.

Usage:
    python migrate.py bootstrap  # Create/stamp a fresh database, or apply upgrades
    python migrate.py upgrade    # Apply pending migrations to a stamped database
    python migrate.py status     # Show current Alembic revision
    python migrate.py autogen    # Generate a new migration from model changes
"""

import asyncio
import sys

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from src.app.db import init_db, upgrade_to_head
from src.app.settings import settings


def _alembic_cfg() -> Config:
    cfg = Config(
        "alembic/alembic.ini",
        attributes={"configure_alembic_logging": True},
    )
    cfg.set_main_option("sqlalchemy.url", settings.sync_database_url)
    return cfg


def _current_revision() -> str | None:
    engine = create_engine(settings.sync_database_url)
    try:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).fetchone()
            return row[0] if row else None
    except Exception:
        return None
    finally:
        engine.dispose()


def _known_revisions() -> set[str]:
    from alembic.script import ScriptDirectory

    return {rev.revision for rev in ScriptDirectory.from_config(_alembic_cfg()).walk_revisions()}


def _existing_app_tables() -> list[str]:
    from sqlalchemy import inspect

    import src.app.models  # noqa: F401
    from src.app.db import Base

    engine = create_engine(settings.sync_database_url)
    try:
        with engine.connect() as conn:
            present = set(inspect(conn).get_table_names())
            return sorted(name for name in Base.metadata.tables if name in present)
    except Exception:
        return []
    finally:
        engine.dispose()


def upgrade() -> None:
    """Apply pending migrations to an Alembic-managed database."""
    print(f"Current revision: {_current_revision()}")
    asyncio.run(upgrade_to_head())
    print(f"New revision:     {_current_revision()}")


def bootstrap() -> None:
    """Create and stamp a fresh database, or upgrade an existing one."""
    print(f"Current revision: {_current_revision()}")
    asyncio.run(init_db())
    print(f"New revision:     {_current_revision()}")


def status() -> None:
    current = _current_revision()
    print(f"Current revision: {current}")
    if current is not None and current not in _known_revisions():
        print(
            f"WARNING: revision {current!r} is not present in alembic/versions/ "
            "(deleted revision). init_db will log this loudly, restamp to "
            "001_orm_schema_baseline and upgrade to head."
        )
    elif current is None:
        app_tables = _existing_app_tables()
        if app_tables:
            print(
                f"WARNING: no Alembic version stamp, but application tables exist: "
                f"{app_tables}. init_db will stamp 001_orm_schema_baseline and "
                "upgrade to head (not silently stamp head)."
            )
        else:
            print("No version stamp and no application tables: init_db treats this as fresh.")
    command.history(_alembic_cfg())


def autogen() -> None:
    msg = input("Migration message: ").strip() or "auto"
    command.revision(_alembic_cfg(), message=msg, autogenerate=True)


if __name__ == "__main__":
    actions = {"bootstrap": bootstrap, "upgrade": upgrade, "status": status, "autogen": autogen}
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in actions:
        print(f"Usage: python migrate.py [{' | '.join(actions)}]")
        sys.exit(1)
    try:
        actions[action]()
    except Exception as e:
        print(f"Error: {e}")
        import traceback

        traceback.print_exc()
        sys.exit(1)
