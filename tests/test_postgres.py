"""Pure guard/normalization tests for Ampy3's PostgreSQL test-database helper.

The generic URL guard, normalization and identifier quoting come from the
exact-pinned ``quoin-devtools`` package; these tests need no PostgreSQL server
and run under ``pytest --noconftest`` as well as the normal suite.
"""

from __future__ import annotations

import pytest

from tests import postgres


def test_test_database_env_names_are_ampy3_owned() -> None:
    assert postgres.TEST_DATABASE_URL_ENV == "AMPY3_TEST_DATABASE_URL"
    assert postgres.FALLBACK_TEST_DATABASE_URL_ENV == "TEST_DATABASE_URL"
    assert postgres.DESTRUCTIVE_OVERRIDE_ENV == "AMPY3_TEST_ALLOW_DESTRUCTIVE"
    assert postgres.DATABASE_NAME_MARKER == "_test"


def test_missing_or_empty_test_database_url_is_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(postgres.TEST_DATABASE_URL_ENV, raising=False)
    monkeypatch.delenv(postgres.FALLBACK_TEST_DATABASE_URL_ENV, raising=False)
    assert postgres.is_configured() is False
    assert postgres.sync_database_url() is None
    assert postgres.async_database_url() is None
    with pytest.raises(pytest.UsageError, match=f"{postgres.TEST_DATABASE_URL_ENV} is not set"):
        postgres.require_sync_database_url()
    with pytest.raises(pytest.UsageError, match=f"{postgres.TEST_DATABASE_URL_ENV} is not set"):
        postgres.require_async_database_url()

    for raw in ("", "   "):
        monkeypatch.setenv(postgres.TEST_DATABASE_URL_ENV, raw)
        assert postgres.is_configured() is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "postgres://guard@127.0.0.1:5432/ampy3_test",
            "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_test",
        ),
        (
            "  postgresql://guard@127.0.0.1:5432/ampy3_test?sslmode=disable  ",
            "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_test?sslmode=disable",
        ),
        (
            "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_test",
            "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_test",
        ),
        (
            "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_test",
            "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_test",
        ),
    ],
)
def test_sync_url_normalizes_to_psycopg(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    monkeypatch.setenv(postgres.TEST_DATABASE_URL_ENV, raw)
    monkeypatch.delenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, raising=False)
    assert postgres.sync_database_url() == expected
    assert postgres.require_sync_database_url() == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "postgres://guard@127.0.0.1:5432/ampy3_test",
            "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_test",
        ),
        (
            "postgresql://guard@127.0.0.1:5432/ampy3_test",
            "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_test",
        ),
        (
            "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_test",
            "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_test",
        ),
        (
            "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_test",
            "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_test",
        ),
    ],
)
def test_async_url_normalizes_to_asyncpg(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    monkeypatch.setenv(postgres.TEST_DATABASE_URL_ENV, raw)
    monkeypatch.delenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, raising=False)
    assert postgres.async_database_url() == expected
    assert postgres.require_async_database_url() == expected


def test_legacy_test_database_url_env_is_supported_and_guarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(postgres.TEST_DATABASE_URL_ENV, raising=False)
    monkeypatch.delenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, raising=False)
    monkeypatch.setenv(
        postgres.FALLBACK_TEST_DATABASE_URL_ENV,
        "postgres://guard@127.0.0.1:5432/ampy3_test",
    )
    assert postgres.sync_database_url() == "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_test"

    monkeypatch.setenv(
        postgres.FALLBACK_TEST_DATABASE_URL_ENV,
        "postgresql://guard:super-secret-password@127.0.0.1:5432/ampy3",
    )
    with pytest.raises(pytest.UsageError, match="Refusing destructive test fixtures") as exc:
        postgres.sync_database_url()
    assert "super-secret-password" not in str(exc.value)


@pytest.mark.parametrize("name", ["ampy3", "ampy3_prod", "production"])
def test_guard_rejects_a_non_disposable_database(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(
        postgres.TEST_DATABASE_URL_ENV,
        f"postgresql://guard:super-secret-password@127.0.0.1:5432/{name}",
    )
    monkeypatch.delenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, raising=False)
    for getter in (postgres.sync_database_url, postgres.async_database_url):
        with pytest.raises(pytest.UsageError, match="Refusing destructive test fixtures") as exc:
            getter()
        text = str(exc.value)
        assert "Refusing destructive test fixtures" in text
        assert name in text
        assert "contains '_test'" in text
        assert f"{postgres.DESTRUCTIVE_OVERRIDE_ENV}=1" in text
        assert "super-secret-password" not in text
        assert "guard:" not in text


def test_guard_requires_exact_destructive_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "postgresql://guard@127.0.0.1:5432/ampy3_custom"
    monkeypatch.setenv(postgres.TEST_DATABASE_URL_ENV, url)
    for value in ("", "0", "true", "yes", "2"):
        monkeypatch.setenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, value)
        with pytest.raises(pytest.UsageError, match="Refusing destructive test fixtures"):
            postgres.sync_database_url()

    monkeypatch.setenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, "1")
    assert postgres.sync_database_url() == "postgresql+psycopg://guard@127.0.0.1:5432/ampy3_custom"
    assert postgres.async_database_url() == "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_custom"


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (
            "mysql://guard:super-secret-password@127.0.0.1:3306/ampy3_test",
            "must be a PostgreSQL URL",
        ),
        (
            "not-a-postgres-url-super-secret-password",
            "is not a PostgreSQL URL",
        ),
    ],
)
def test_non_postgres_urls_fail_closed_without_echoing_credentials(
    monkeypatch: pytest.MonkeyPatch, raw: str, message: str
) -> None:
    monkeypatch.setenv(postgres.TEST_DATABASE_URL_ENV, raw)
    for override in (None, "1"):
        if override is None:
            monkeypatch.delenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, raising=False)
        else:
            monkeypatch.setenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, override)
        with pytest.raises(pytest.UsageError) as exc:
            postgres.sync_database_url()
        text = str(exc.value)
        assert message in text
        assert "super-secret-password" not in text
        assert "guard:" not in text


def test_scratch_database_name_guard_is_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, raising=False)
    with pytest.raises(pytest.UsageError, match="Refusing destructive test fixtures"):
        postgres.guard_database_name("ampy3_prod")
    postgres.guard_database_name("ampy3_e2e_test")

    monkeypatch.setenv(postgres.DESTRUCTIVE_OVERRIDE_ENV, "1")
    postgres.guard_database_name("ampy3_custom")


def test_normalize_helper_and_identifier_quoting() -> None:
    assert (
        postgres.normalize_database_url(
            "postgresql://guard@127.0.0.1:5432/ampy3_test", driver="asyncpg"
        )
        == "postgresql+asyncpg://guard@127.0.0.1:5432/ampy3_test"
    )
    with pytest.raises(pytest.UsageError, match="must be a PostgreSQL URL"):
        postgres.normalize_database_url("sqlite:///tmp/not-postgres.db", driver="psycopg")
    assert postgres.quote_identifier('weird"name') == '"weird""name"'
    with pytest.raises(ValueError, match="non-empty string"):
        postgres.quote_identifier("")
