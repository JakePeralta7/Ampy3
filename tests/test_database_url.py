"""The database URL must survive special characters in the password."""

from sqlalchemy.engine import make_url

from src.app.settings import Settings


def _settings(password: str) -> Settings:
    return Settings(
        DATABASE_USERNAME="user",
        DATABASE_PASSWORD=password,
    )


def test_password_with_url_reserved_characters_round_trips():
    password = "p@ss:w/rd#1?x"
    settings = _settings(password)

    url = make_url(settings.database_url)

    assert url.password == password
    assert url.username == "user"
    assert url.host == settings.database_host
    assert url.database == settings.database_name


def test_sync_url_selects_the_psycopg_dialect_and_keeps_the_password():
    settings = _settings("p@ss:w/rd#1?x")

    url = make_url(settings.sync_database_url)

    assert url.drivername == "postgresql+psycopg"
    assert url.password == "p@ss:w/rd#1?x"


def test_plain_credentials_still_render_a_usable_url():
    settings = _settings("simple")

    assert settings.database_url.startswith("postgresql://")
    assert settings.sync_database_url.startswith("postgresql+psycopg://")
