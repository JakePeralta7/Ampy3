"""TRUSTED_PROXIES parsing is UI-owned and no longer read from env.

The legacy env var is filtered from the live Settings source and imported once
at startup when the config row is absent. The comma/JSON parsing validator is
regression-covered through explicit Settings construction (the same path a
stored row takes on load).
"""

import pytest

from src.app.settings import Settings


def test_trusted_proxies_env_var_is_ignored_live(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRUSTED_PROXIES", "10.0.0.0/8,192.168.1.1")
    assert Settings().trusted_proxies == []


def test_trusted_proxies_empty_value_parses_to_empty_list() -> None:
    assert Settings(trusted_proxies="").trusted_proxies == []


def test_trusted_proxies_comma_separated_value() -> None:
    assert Settings(trusted_proxies="10.0.0.0/8,192.168.1.1").trusted_proxies == [
        "10.0.0.0/8",
        "192.168.1.1",
    ]


def test_trusted_proxies_json_value() -> None:
    assert Settings(trusted_proxies='["10.0.0.0/8", "192.168.1.1"]').trusted_proxies == [
        "10.0.0.0/8",
        "192.168.1.1",
    ]


def test_trusted_proxies_default_is_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TRUSTED_PROXIES", raising=False)
    assert Settings().trusted_proxies == []
