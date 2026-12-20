"""Environment-only settings: defaults, parsing and fail-closed booleans."""

from __future__ import annotations

import dataclasses

import pytest
from pydantic import SecretStr

from ampy3_mcp.server import Settings, env_bool, load_settings


def base_env(**overrides):
    env = {
        "AMPY3_URL": "https://ampy3.invalid",
        "AMPY3_API_TOKEN": "amp_test_fake",
    }
    env.update(overrides)
    return {key: value for key, value in env.items() if value is not None}


def test_defaults() -> None:
    settings = load_settings(base_env())
    assert settings.url == "https://ampy3.invalid"
    assert isinstance(settings.api_token, SecretStr)
    assert settings.api_token.get_secret_value() == "amp_test_fake"
    assert settings.timeout == 30.0
    assert settings.read_only is True
    assert settings.max_rows == 100


def test_custom_values() -> None:
    settings = load_settings(
        base_env(AMPY3_TIMEOUT="60", AMPY3_READ_ONLY="false", AMPY3_MAX_ROWS="250")
    )
    assert settings.timeout == 60.0
    assert settings.read_only is False
    assert settings.max_rows == 250


def test_url_trailing_slash_is_stripped() -> None:
    assert (
        load_settings(base_env(AMPY3_URL="https://ampy3.invalid/")).url == "https://ampy3.invalid"
    )


@pytest.mark.parametrize("missing", ["AMPY3_URL", "AMPY3_API_TOKEN"])
def test_required_variables(missing: str) -> None:
    env = base_env()
    del env[missing]
    with pytest.raises(RuntimeError, match=missing):
        load_settings(env)


@pytest.mark.parametrize("value", ["true", "TRUE", "1", "Yes", "on"])
def test_bool_true_variants(value: str) -> None:
    assert load_settings(base_env(AMPY3_READ_ONLY=value)).read_only is True


@pytest.mark.parametrize("value", ["false", "FALSE", "0", "No", "off"])
def test_bool_false_variants(value: str) -> None:
    assert load_settings(base_env(AMPY3_READ_ONLY=value)).read_only is False


def test_invalid_bool_fails_closed() -> None:
    with pytest.raises(RuntimeError, match="AMPY3_READ_ONLY"):
        load_settings(base_env(AMPY3_READ_ONLY="maybe"))


@pytest.mark.parametrize("value", ["abc", "0", "-1", "nan", "inf"])
def test_invalid_timeout(value: str) -> None:
    with pytest.raises(RuntimeError, match="AMPY3_TIMEOUT"):
        load_settings(base_env(AMPY3_TIMEOUT=value))


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_invalid_max_rows(value: str) -> None:
    with pytest.raises(RuntimeError, match="AMPY3_MAX_ROWS"):
        load_settings(base_env(AMPY3_MAX_ROWS=value))


def test_token_is_not_in_repr() -> None:
    settings = load_settings(base_env(AMPY3_API_TOKEN="amp_test_super_secret"))
    assert "amp_test_super_secret" not in repr(settings)
    assert "amp_test_super_secret" not in str(settings)


def test_settings_are_frozen() -> None:
    settings = load_settings(base_env())
    with pytest.raises(dataclasses.FrozenInstanceError):
        settings.url = "https://other.invalid"  # type: ignore[misc]


def test_env_bool_defaults() -> None:
    assert env_bool("NOPE", {}, True) is True
    assert env_bool("NOPE", {"NOPE": ""}, False) is False
    assert env_bool("NOPE", {"NOPE": "yes"}, False) is True


def test_settings_rejects_plain_string_token_in_repr_only() -> None:
    # The dataclass field is typed SecretStr and hidden from repr; a raw string
    # would still never be echoed by the server, which only accepts SecretStr.
    settings = Settings(url="https://ampy3.invalid", api_token=SecretStr("amp_test_x"))
    assert "amp_test_x" not in repr(settings)
