"""Alembic environment configuration."""

import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context

# Ensure project root is on sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# this is the Alembic Config object
config = context.config

# Interpret the config file for Python logging — but only when asked to
# (`python migrate.py` sets ``configure_alembic_logging``). When Alembic runs
# inside the app via `src/app/db.py:init_db()`, the application's own logging
# config (`src/app/log_config.py`) is already active; calling `fileConfig`
# here would reset the root handler and silently disable every app logger.
if config.attributes.get("configure_alembic_logging") and config.config_file_name is not None:
    fileConfig(config.config_file_name)

# add your model's MetaData object here
from src.app.db import Base  # noqa: E402
from src.app.models import (  # noqa: E402
    AuditLog,
    Config,
    MatchRule,
    PlaylistTrack,
    ScheduledPlaylistSync,
)

target_metadata = Base.metadata

# Tables owned by the APScheduler SQLAlchemy datastore (see
# ``SchedulerService.create_async``). They live in the same database but are
# not part of the application schema: autogenerate must never propose
# creating or dropping them.
_APSCHEDULER_TABLES = frozenset({"metadata", "tasks", "schedules", "jobs", "job_results"})


def include_object(object, name, type_, reflected, compare_to):
    """Exclude APScheduler datastore tables from autogenerate comparisons."""
    return not (type_ == "table" and name in _APSCHEDULER_TABLES)


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""

    from src.app.settings import settings

    configuration = config.get_section(config.config_ini_section)
    configuration["sqlalchemy.url"] = settings.sync_database_url

    context.configure(
        url=configuration["sqlalchemy.url"],
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode using a synchronous engine."""

    from sqlalchemy import create_engine

    from src.app.settings import settings

    connectable = create_engine(
        settings.sync_database_url,
        poolclass=None,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata, include_object=include_object
        )

        with context.begin_transaction():
            context.run_migrations()

    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
