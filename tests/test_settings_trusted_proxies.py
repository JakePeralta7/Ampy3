"""TRUSTED_PROXIES env parsing: compose forwards an empty string by default.

Regression coverage for the crash-loop where pydantic-settings
JSON-decoded the ``list[str]`` env value before the ``mode="before"``
validator could handle ``""`` / comma-separated values.
"""

import pytest

from src.app.settings import Settings


def test_trusted_proxies_empty_env_var_is_empty_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "")
    assert Settings().trusted_proxies == []


def test_trusted_proxies_comma_separated_env_var(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8,192.168.1.1")
    assert Settings().trusted_proxies == ["10.0.0.0/8", "192.168.1.1"]


def test_trusted_proxies_json_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", '["10.0.0.0/8", "192.168.1.1"]')
    assert Settings().trusted_proxies == ["10.0.0.0/8", "192.168.1.1"]


def test_trusted_proxies_unset_env_var_defaults_to_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    assert Settings().trusted_proxies == []
