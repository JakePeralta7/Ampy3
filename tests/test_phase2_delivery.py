"""Regressions for Phase 2 reliability and delivery hardening."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.app import worker
from src.app.services import crypto
from src.app.services.scheduler import SchedulerService
from src.app.settings import Settings
from src.app.startup import validate_worker_startup

ROOT = Path(__file__).resolve().parents[1]
OLD_KEY = "o" * 32
FOREIGN_KEY = "x" * 32


def _settings(**kwargs) -> Settings:
    return Settings(_env_file=None, database_username="u", database_password="p", **kwargs)


def test_load_overrides_records_decrypt_failures(monkeypatch):
    s = _settings()
    monkeypatch.setattr("src.app.settings.settings", s)
    monkeypatch.setattr(crypto, "_MULTIFERNET", None)
    monkeypatch.setattr(crypto, "_SESSION_KEY", None)
    s.secret_key = OLD_KEY
    foreign = crypto.encrypt_token_with_key("foreign", FOREIGN_KEY)

    s.load_overrides({"secret_key": OLD_KEY, "plex_token": foreign})

    assert s.failed_decryptions == {"plex_token"}


def test_load_overrides_ignores_bootstrap_keys_and_applies_ui_owned_startup_keys():
    s = _settings()
    env_broker = "redis://env-broker:6379/0"
    s.celery_broker_url = env_broker
    s.celery_worker_concurrency = 1
    s.celery_log_level = "info"
    s.db_pool_timeout_seconds = 30
    s.max_bulk_operations = 100

    s.load_overrides(
        {
            "secret_key": OLD_KEY,
            "celery_broker_url": "redis://db-broker:6379/0",
            "database_password": "db-supplied",
            "ampy3_secret_wrap_key": "db-supplied",
            "celery_worker_concurrency": 8,
            "celery_log_level": "debug",
            "db_pool_timeout_seconds": 12,
            "max_bulk_operations": 250,
        }
    )

    # Bootstrap env-only keys ignore stale config rows.
    assert s.celery_broker_url == env_broker
    assert s.database_password != "db-supplied"
    assert s.ampy3_secret_wrap_key != "db-supplied"
    # UI-owned runtime keys (including moved logging/concurrency/pool knobs)
    # load from the config table.
    assert s.celery_worker_concurrency == 8
    assert s.celery_log_level == "debug"
    assert s.db_pool_timeout_seconds == 12
    assert s.max_bulk_operations == 250


def test_load_overrides_ignores_stale_setup_token_row():
    """A config row written by the removed env-token registration is inert.

    ``ampy3_setup_token`` is no longer a Settings field nor an env-only key,
    so ``load_overrides`` skips it as an unknown key (the ``model_fields``
    gate) instead of erroring or applying it.
    """
    s = _settings()
    s.load_overrides({"secret_key": OLD_KEY, "ampy3_setup_token": "stale-stored-value"})

    assert s.secret_key == OLD_KEY
    assert not hasattr(s, "ampy3_setup_token")


def test_worker_startup_fails_closed_on_bad_ciphertext():
    s = _settings()
    s.secret_key = OLD_KEY
    s.failed_decryptions = {"plex_token"}

    with pytest.raises(RuntimeError, match="plex_token"):
        validate_worker_startup(True, s)


def test_worker_uses_shared_startup_validator():
    source = (ROOT / "src" / "app" / "worker" / "app.py").read_text(encoding="utf-8")
    assert "load_settings_overrides_sync" in source
    assert "validate_worker_startup(configured)" in source


class FakeScheduler:
    def __init__(self, schedules):
        self.schedules = {schedule.id: schedule for schedule in schedules}
        self.fail_on: set[str] = set()

    async def get_schedules(self):
        return list(self.schedules.values())

    async def add_schedule(
        self,
        func_or_task_id,
        trigger=None,
        *,
        id=None,
        args=None,
        kwargs=None,
        paused=False,
        coalesce=None,
        misfire_grace_time=None,
        max_jitter=None,
        job_result_expiration_time=0,
        conflict_policy=None,
    ):
        # Explicit signature: kwargs the restore path must not pass (e.g.
        # ``job_executor``) raise TypeError instead of being swallowed.
        job_id = id
        if job_id in self.fail_on:
            raise RuntimeError("add failed")
        self.schedules[job_id] = SimpleNamespace(
            id=job_id,
            task_id=func_or_task_id,
            trigger=trigger,
            args=args or (),
            kwargs=kwargs or {},
            paused=paused,
            coalesce=coalesce,
            misfire_grace_time=misfire_grace_time,
            max_jitter=max_jitter,
            job_result_expiration_time=job_result_expiration_time,
        )

    async def remove_schedule(self, job_id):
        self.schedules.pop(job_id)


async def test_failed_schedule_reload_restores_previous_jobs():
    previous = SimpleNamespace(
        id="sync_1",
        task_id="src.app.services.scheduler:_dispatch_targets",
        trigger="old-trigger",
        args=(),
        kwargs={"marker": "old"},
        paused=False,
        coalesce=None,
        misfire_grace_time=None,
        max_jitter=None,
        job_result_expiration_time=0,
    )
    scheduler = FakeScheduler([previous])
    scheduler.fail_on = {"sync_2"}
    specs = [
        {"id": "sync_1", "trigger": "new-trigger", "kwargs": {"marker": "new"}},
        {"id": "sync_2", "trigger": "new-trigger", "kwargs": {"marker": "new"}},
    ]

    with pytest.raises(RuntimeError, match="add failed"):
        await SchedulerService._apply_schedule_specs(scheduler, specs)

    assert scheduler.schedules["sync_1"].kwargs == {"marker": "old"}
    assert "sync_2" not in scheduler.schedules


async def test_restore_schedule_against_real_apscheduler():
    """Rollback restore works against the real APScheduler 4.0.0a6 surface."""
    from apscheduler import AsyncScheduler
    from apscheduler.datastores.memory import MemoryDataStore

    sync = SimpleNamespace(
        id=1,
        schedule_interval="every_6h",
        next_sync_at=datetime.now(UTC),
        source_url="https://example.invalid/list",
        source="youtube_music",
        target_ids=["Plex"],
        target_playlist_name="Mix",
        user_id="owner-1",
    )
    spec = SchedulerService._spec_from_sync(sync)
    async with AsyncScheduler(data_store=MemoryDataStore()) as scheduler:
        await SchedulerService._add_spec(scheduler, spec)
        (original,) = await scheduler.get_schedules()

        changed = SchedulerService._spec_from_sync(sync)
        changed["kwargs"] = {**changed["kwargs"], "target_playlist_name": "Changed"}
        await SchedulerService._add_spec(scheduler, changed)

        await SchedulerService._restore_schedule(scheduler, original)

        (restored,) = await scheduler.get_schedules()
        assert restored.id == original.id
        assert restored.kwargs == original.kwargs
        assert restored.args == original.args
        assert restored.paused == original.paused


def test_celery_uses_split_acks_settings():
    conf = worker.celery_app.conf
    assert conf.task_acks_on_failure is True
    assert conf.task_acks_on_timeout is True

    source = (ROOT / "src" / "app" / "worker" / "app.py").read_text(encoding="utf-8")
    assert "task_acks_on_failure_or_timeout" not in source
    assert "task_acks_on_failure=True" in source
    assert "task_acks_on_timeout=True" in source


def test_compose_requires_credentials_and_pins_images():
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    assert "DATABASE_USERNAME:?Set DATABASE_USERNAME" in compose
    assert "DATABASE_PASSWORD:?Set DATABASE_PASSWORD" in compose
    assert "SECRET_KEY=" not in compose
    # UI-owned runtime settings (including APP_URL and moved logging,
    # concurrency, and DB pool/statement timeouts) are not forwarded as env;
    # only bootstrap env.
    for name in (
        "APP_URL",
        "OIDC_ENABLED",
        "OIDC_CLIENT_SECRET",
        "REQUIRE_AUTH",
        "HISTORY_RETENTION_ENABLED",
        "CELERY_WORKER_CONCURRENCY",
        "CELERY_LOG_LEVEL",
        "LOG_FORMAT",
        "DB_POOL_TIMEOUT_SECONDS",
        "DB_STATEMENT_TIMEOUT_MS",
    ):
        assert f"{name}=" not in compose
    assert compose.count("sha256:") >= 2
    assert "timeout: 5s" in compose


def test_dockerfile_uses_pinned_toolchain_and_includes_migrate_cli():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    # Base images are tag+digest pinned so a moved tag cannot change the build.
    assert "FROM python:3.15-slim@sha256:" in dockerfile
    assert "FROM node:26-alpine@sha256:" in dockerfile
    assert "pnpm@12.21.0" in dockerfile
    assert "COPY migrate.py ./migrate.py" in dockerfile
    # Python dependencies come from the hashed lockfile, not pyproject ranges.
    assert "--require-hashes" in dockerfile
    assert "requirements.lock" in dockerfile


def test_lockfiles_are_committed_and_hashed():
    """The image and CI must install from pinned, hashed requirement sets."""
    root = ROOT
    assert (root / "uv.lock").exists()
    runtime = (root / "requirements.lock").read_text(encoding="utf-8")
    dev = (root / "requirements-dev.lock").read_text(encoding="utf-8")

    assert "--hash=sha256:" in runtime
    assert "--hash=sha256:" in dev
    # The dev set is the runtime set plus test/tooling deps.
    assert "pytest==" in dev
    assert "pytest==" not in runtime


def test_ci_enforces_lockfile_audit_secret_scan_and_type_ratchet():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "uv lock --check" in ci
    assert "pip-audit -r requirements.lock" in ci
    assert "gitleaks" in ci
    assert "mypy --strict --follow-imports=silent" in ci
    assert "pip install --require-hashes -r requirements-dev.lock" in ci


def test_ci_smoke_test_builds_full_stack_and_cleans_up():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "workflow_call:" in ci
    assert "python bump_version.py check" in ci
    assert "docker compose up --build --wait -d postgres valkey web worker" in ci
    assert "/api/v1/settings/setup" in ci
    assert "docker compose restart worker" in ci
    assert "'celery' in cmd" in ci
    assert "get_driver_name() == 'psycopg'" in ci
    assert "if: always()" in ci
    assert "health/ready" in ci


def test_release_is_gated_and_version_checked():
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "uses: ./.github/workflows/ci.yml" in release
    assert "needs: ci" in release
    assert "cancel-in-progress: false" in release
    assert "Verify tag matches project version" in release


def test_dev_overlay_matches_pinned_pnpm_and_resets_ports():
    overlay = (ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")
    assert "pnpm@12.21.0" in overlay
    assert "ports: !reset []" in overlay
    # Container-side install must not write Linux binaries into the host
    # web/node_modules tree: a named volume shadows it in the container.
    assert "frontend_node_modules:/app/web/node_modules" in overlay


def test_worker_module_exposes_celery_app():
    assert worker.celery_app.main == "ampy3"
