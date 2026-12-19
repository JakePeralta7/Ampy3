from pathlib import Path

import src.app.db as dbmod
from src.app import db


class FakeConnection:
    async def run_sync(self, function, *args, **kwargs):
        self.function = function

    async def execute(self, statement, parameters=None):
        return None

    async def commit(self):
        return None

    async def invalidate(self):
        return None


class FakeBeginContext:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc, traceback):
        return False


class FakeAsyncEngine:
    def __init__(self):
        self.connection = FakeConnection()
        self.begin_called = False

    def begin(self):
        self.begin_called = True
        return FakeBeginContext(self.connection)

    def connect(self):
        return FakeBeginContext(self.connection)


def _patch_state(monkeypatch, *, stamped, app_tables, known=None):
    """Stub the database-state probes init_db branches on."""

    async def _state():
        has_table = stamped is not None
        return has_table, list(stamped or [])

    async def _app_tables():
        return list(app_tables)

    monkeypatch.setattr(dbmod, "_alembic_state", _state)
    monkeypatch.setattr(dbmod, "_existing_app_tables", _app_tables)
    monkeypatch.setattr(
        dbmod,
        "_known_revisions",
        lambda cfg: (
            known or {"001_orm_schema_baseline", "002_sync_row_uniqueness", "003_match_confidence"}
        ),
    )


async def _seed_rules():
    return None


def _record_commands(monkeypatch, events):
    monkeypatch.setattr(
        db.command, "stamp", lambda config, revision: events.append(("stamp", revision))
    )
    monkeypatch.setattr(
        db.command, "upgrade", lambda config, revision: events.append(("upgrade", revision))
    )
    monkeypatch.setattr("src.app.match_rules.loader.seed_default_rules", _seed_rules)


async def test_init_db_bootstraps_and_stamps_a_fresh_database(monkeypatch):
    engine = FakeAsyncEngine()
    events: list[tuple[str, str]] = []

    monkeypatch.setattr(db, "async_engine", engine)
    _patch_state(monkeypatch, stamped=None, app_tables=[])
    _record_commands(monkeypatch, events)

    await db.init_db()

    assert engine.begin_called
    assert engine.connection.function.__self__ is db.Base.metadata
    assert engine.connection.function.__name__ == "create_all"
    assert events == [("stamp", "head")]


async def test_init_db_upgrades_a_managed_database_without_creating_tables(monkeypatch):
    engine = FakeAsyncEngine()
    events: list[tuple[str, str]] = []

    monkeypatch.setattr(db, "async_engine", engine)
    _patch_state(monkeypatch, stamped=["001_orm_schema_baseline"], app_tables=["config"])
    _record_commands(monkeypatch, events)

    await db.init_db()

    assert events == [("upgrade", "head")]
    assert not engine.begin_called


async def test_init_db_restamps_an_unknown_revision_to_baseline_then_upgrades(monkeypatch):
    engine = FakeAsyncEngine()
    events: list[tuple[str, str]] = []

    monkeypatch.setattr(db, "async_engine", engine)
    _patch_state(monkeypatch, stamped=["002_sync_run_execution_id"], app_tables=["config"])
    _record_commands(monkeypatch, events)

    async def _restamp():
        events.append(("restamp", "001_orm_schema_baseline"))

    monkeypatch.setattr(dbmod, "_restamp_to_baseline", _restamp)

    await db.init_db()

    assert events == [("restamp", "001_orm_schema_baseline"), ("upgrade", "head")]
    assert not engine.begin_called


async def test_init_db_stamps_baseline_for_unmanaged_app_tables(monkeypatch):
    """App tables without any version stamp must not be silently stamped head."""
    engine = FakeAsyncEngine()
    events: list[tuple[str, str]] = []

    monkeypatch.setattr(db, "async_engine", engine)
    _patch_state(monkeypatch, stamped=None, app_tables=["config", "user_sessions"])
    _record_commands(monkeypatch, events)

    await db.init_db()

    assert events == [("stamp", "001_orm_schema_baseline"), ("upgrade", "head")]
    assert not engine.begin_called


async def test_init_db_treats_an_empty_version_table_as_unmanaged(monkeypatch):
    engine = FakeAsyncEngine()
    events: list[tuple[str, str]] = []

    monkeypatch.setattr(db, "async_engine", engine)
    _patch_state(monkeypatch, stamped=[], app_tables=["config"])
    _record_commands(monkeypatch, events)

    await db.init_db()

    assert events == [("stamp", "001_orm_schema_baseline"), ("upgrade", "head")]
    assert not engine.begin_called


async def test_init_db_bootstraps_when_version_table_empty_and_no_app_tables(monkeypatch):
    engine = FakeAsyncEngine()
    events: list[tuple[str, str]] = []

    monkeypatch.setattr(db, "async_engine", engine)
    _patch_state(monkeypatch, stamped=[], app_tables=[])
    _record_commands(monkeypatch, events)

    await db.init_db()

    assert engine.begin_called
    assert events == [("stamp", "head")]


def test_ensure_session_factory_reuses_app_state():
    from types import SimpleNamespace

    app = SimpleNamespace(state=SimpleNamespace())
    sentinel = object()
    app.state.session_factory = sentinel
    assert db.ensure_session_factory(app) is sentinel


def test_ensure_session_factory_caches_the_module_factory():
    from types import SimpleNamespace

    app = SimpleNamespace(state=SimpleNamespace())
    factory = db.ensure_session_factory(app)
    assert factory is db.AsyncSessionLocal
    assert app.state.session_factory is factory
    assert db.ensure_session_factory(app) is factory


def test_ensure_session_factory_builds_from_app_settings():
    from types import SimpleNamespace

    from src.app.settings import Settings

    settings_obj = Settings()
    app = SimpleNamespace(state=SimpleNamespace(settings=settings_obj))
    factory = db.ensure_session_factory(app)
    assert app.state.session_factory is factory
    assert str(app.state.engine.url).startswith("postgresql+asyncpg://")
    assert factory.kw["expire_on_commit"] is True


def test_alembic_has_orm_baseline_revision():
    versions_dir = Path(__file__).parents[1] / "alembic" / "versions"
    revisions = sorted(
        path.name for path in versions_dir.glob("*.py") if path.name != "__init__.py"
    )

    assert "001_orm_schema_baseline.py" in revisions
