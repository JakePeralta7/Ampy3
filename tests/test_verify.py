"""Behavior tests for the Ampy3 ``tools/verify.py`` host adapter.

The generic argv step runner and PostgreSQL container/database context come
from ``quoin_devtools.verify``; these tests pin the host-owned pieces: the
digest-pinned CI image, Ampy3's database credentials/URL scheme, the CI-parity
``DATABASE_*`` environment mapping, one-time provisioning, cleanup, sequential
failure propagation and fail-closed no-database behavior.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from quoin_devtools.verify import PostgresDatabase, Step, StepResult

from tools import verify as verify_tool

ROOT = Path(__file__).resolve().parents[1]
DIGEST_PINNED_POSTGRES = re.compile(r"postgres:19-alpine@sha256:[0-9a-f]{64}")


def test_postgres_image_comes_from_the_ci_digest_pin() -> None:
    image = verify_tool._postgres_image()
    assert DIGEST_PINNED_POSTGRES.fullmatch(image)
    assert image in verify_tool.CI_PATH.read_text(encoding="utf-8")


def test_postgres_image_fails_closed_without_a_digest_pin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ci = tmp_path / "ci.yml"
    ci.write_text(
        "services:\n  postgres:\n    image: postgres:19-alpine\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(verify_tool, "CI_PATH", ci)
    with pytest.raises(
        RuntimeError,
        match=re.escape("ci.yml has no digest-pinned postgres service image to reuse"),
    ):
        verify_tool._postgres_image()


def test_postgres_database_delegates_with_ampy3_config(monkeypatch: pytest.MonkeyPatch) -> None:
    image = "postgres:19-alpine@sha256:" + "a" * 64
    database = PostgresDatabase(
        host="127.0.0.1",
        port=5433,
        user="ci_test",
        database="ampy3_test",
        password="local-secret",
        scheme="postgresql+psycopg",
    )
    captured: dict[str, object] = {}

    @contextmanager
    def fake_postgres_database(selected_image: str, **kwargs: object) -> Iterator[PostgresDatabase]:
        captured["image"] = selected_image
        captured.update(kwargs)
        yield database

    monkeypatch.setattr(verify_tool, "_postgres_image", lambda: image)
    monkeypatch.setattr(verify_tool, "postgres_database", fake_postgres_database)

    with verify_tool._postgres_database() as yielded:
        assert yielded is database

    assert captured == {
        "image": image,
        "user": "ci_test",
        "database": "ampy3_test",
        "scheme": "postgresql+psycopg",
        "env_var": "AMPY3_TEST_DATABASE_URL",
        "container_prefix": "ampy3-test-postgres",
        "ready_timeout": 90,
        "purpose": "PostgreSQL test steps",
        "echo": verify_tool._echo,
    }


def test_pg_env_mirrors_the_ci_job_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UNRELATED_SETTING", "keep")
    monkeypatch.delenv("AMPY3_TEST_DATABASE_URL", raising=False)
    url = "postgresql+psycopg://ci_test:pa%40ss@db.example:6543/ampy3_test"
    env = verify_tool._pg_env(PostgresDatabase.from_url(url))

    assert env["AMPY3_TEST_DATABASE_URL"] == url
    assert env["PYTHONPATH"] == "."
    assert env["DATABASE_USERNAME"] == "ci_test"
    assert env["DATABASE_PASSWORD"] == "pa@ss"
    assert env["DATABASE_HOST"] == "db.example"
    assert env["DATABASE_PORT"] == "6543"
    assert env["DATABASE_NAME"] == "ampy3_test"
    assert env["UNRELATED_SETTING"] == "keep"


def test_pg_env_preserves_ampy3_fallbacks_for_a_sparse_url() -> None:
    url = "postgresql://localhost"
    env = verify_tool._pg_env(PostgresDatabase.from_url(url))

    assert env["AMPY3_TEST_DATABASE_URL"] == url
    assert env["DATABASE_USERNAME"] == "ci_test"
    assert env["DATABASE_PASSWORD"] == ""
    assert env["DATABASE_HOST"] == "localhost"
    assert env["DATABASE_PORT"] == "5432"
    assert env["DATABASE_NAME"] == "ampy3_test"


def test_main_fails_closed_without_url_or_docker(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AMPY3_TEST_DATABASE_URL", raising=False)
    monkeypatch.setattr(verify_tool, "docker_available", lambda: False)

    assert verify_tool.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == verify_tool._NO_DATABASE_MESSAGE + "\n"


def test_main_provisions_postgres_once_reuses_env_and_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    calls: list[tuple[Step, Path | None, dict[str, str] | None, object]] = []
    database = PostgresDatabase(
        host="127.0.0.1",
        port=54329,
        user="ci_test",
        database="ampy3_test",
        password="local-secret",
        scheme="postgresql+psycopg",
    )

    @contextmanager
    def fake_database() -> Iterator[PostgresDatabase]:
        events.append("enter")
        try:
            yield database
        finally:
            events.append("exit")

    def fake_run_step(
        step: Step,
        *,
        root: Path | None = None,
        env: dict[str, str] | None = None,
        echo: object = print,
        runner: object = None,
    ) -> StepResult:
        events.append(f"run:{step.name}")
        calls.append((step, root, env, echo))
        return StepResult(name=step.name, returncode=0)

    monkeypatch.setattr(
        verify_tool,
        "COMMANDS",
        [
            ("Ruff check", "ruff check ."),
            ("Web tests", "web", "pnpm test"),
            ("Pytest", "python -m pytest"),
            ("Playwright critical journey (real backend)", "pnpm test:e2e:critical"),
        ],
    )
    monkeypatch.setattr(verify_tool, "_postgres_database", fake_database)
    monkeypatch.setattr(verify_tool, "run_step", fake_run_step)
    monkeypatch.delenv("AMPY3_TEST_DATABASE_URL", raising=False)
    monkeypatch.setattr(verify_tool, "docker_available", lambda: True)
    monkeypatch.setenv("UNRELATED_SETTING", "keep")

    assert verify_tool.main() == 0
    assert events == [
        "run:Ruff check",
        "run:Web tests",
        "enter",
        "run:Pytest",
        "run:Playwright critical journey (real backend)",
        "exit",
    ]

    assert [call[0].name for call in calls] == [
        "Ruff check",
        "Web tests",
        "Pytest",
        "Playwright critical journey (real backend)",
    ]
    assert all(call[1] == ROOT for call in calls)
    assert all(call[3] is verify_tool._echo for call in calls)
    assert calls[0][0].cwd == ""
    assert calls[1][0].cwd == "web"
    assert calls[0][2] is None
    assert calls[1][2] is None
    pg_env = calls[2][2]
    assert pg_env is not None
    assert pg_env is calls[3][2]
    assert pg_env["AMPY3_TEST_DATABASE_URL"] == database.url
    assert pg_env["PYTHONPATH"] == "."
    assert pg_env["DATABASE_USERNAME"] == "ci_test"
    assert pg_env["DATABASE_PASSWORD"] == "local-secret"
    assert pg_env["DATABASE_HOST"] == "127.0.0.1"
    assert pg_env["DATABASE_PORT"] == "54329"
    assert pg_env["DATABASE_NAME"] == "ampy3_test"
    assert pg_env["UNRELATED_SETTING"] == "keep"


def test_main_stops_at_the_first_failing_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def fake_run_step(step: Step, **kwargs: object) -> StepResult:
        seen.append(step.name)
        return StepResult(name=step.name, returncode=7)

    monkeypatch.setattr(
        verify_tool,
        "COMMANDS",
        [("First step", "first"), ("Second step", "second")],
    )
    monkeypatch.setattr(verify_tool, "run_step", fake_run_step)
    monkeypatch.setenv("AMPY3_TEST_DATABASE_URL", "postgresql://ci_test@localhost/ampy3_test")

    assert verify_tool.main() == 7
    assert seen == ["First step"]
    assert "All checks passed." not in capsys.readouterr().out


def test_main_reports_postgres_provisioning_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    @contextmanager
    def broken_database() -> Iterator[PostgresDatabase]:
        raise RuntimeError("cannot start the test database container")
        yield  # pragma: no cover - unreachable

    monkeypatch.setattr(verify_tool, "COMMANDS", [("Pytest", "python -m pytest")])
    monkeypatch.setattr(verify_tool, "_postgres_database", broken_database)
    monkeypatch.setattr(
        verify_tool,
        "run_step",
        lambda step, **kwargs: pytest.fail("run_step must not run without a database"),
    )
    monkeypatch.setenv("AMPY3_TEST_DATABASE_URL", "postgresql://ci_test@localhost/ampy3_test")

    assert verify_tool.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "FAILED: cannot start the test database container" in captured.err


def test_main_reports_invalid_configured_database_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(verify_tool, "COMMANDS", [("Pytest", "python -m pytest")])
    monkeypatch.setattr(
        verify_tool,
        "run_step",
        lambda step, **kwargs: pytest.fail("run_step must not run with an invalid database URL"),
    )
    monkeypatch.setenv("AMPY3_TEST_DATABASE_URL", "sqlite:///tmp/not-postgres.db")

    assert verify_tool.main() == 1
    captured = capsys.readouterr()
    assert captured.out == (
        "==> Test database: using AMPY3_TEST_DATABASE_URL from the environment\n"
    )
    assert "FAILED: database URL must be a PostgreSQL URL" in captured.err


def test_commands_table_keeps_the_ampy3_ci_step_shape() -> None:
    assert isinstance(verify_tool.COMMANDS, list)
    assert all(isinstance(entry, tuple) and len(entry) in (2, 3) for entry in verify_tool.COMMANDS)
    names = {entry[0] for entry in verify_tool.COMMANDS}
    assert {
        "Pytest",
        "Playwright critical journey (real backend)",
        "Verify uv.lock is current",
    } <= names
    assert all(isinstance(entry[-1], str) and entry[-1] for entry in verify_tool.COMMANDS)
