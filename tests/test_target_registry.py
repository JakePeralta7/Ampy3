"""Regression tests for sync target registration.

Targets self-register when ``src.app.core.targets`` is imported. That package
auto-imports its children, so a target implemented as a *subpackage* (``plex/``,
``jellyfin/``) must be imported too — skipping packages leaves the registry
empty and every lookup fails with ``Unknown target 'X'. Available: (none)``.

The registration check runs in a subprocess so the registry starts empty and
cannot be populated by another test module's imports.
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

_CHECK = """
import src.app.services  # noqa: F401  (service layer must be enough)
from src.app.core.targets.registry import TargetRegistry

print(",".join(TargetRegistry.ids()))
print(",".join(TargetRegistry.factory_ids()))
"""


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return SimpleNamespace(all=lambda: self._rows)


class _Session:
    """Async-session stand-in that serves a fixed set of config rows."""

    def __init__(self, rows):
        self._rows = rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def execute(self, stmt):
        return _Result(self._rows)


def test_importing_services_registers_all_targets():
    result = subprocess.run(
        [sys.executable, "-c", _CHECK],
        cwd=REPO_ROOT,
        env={**os.environ, "PYTHONPATH": "src"},
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stderr
    targets, factories = result.stdout.strip().splitlines()

    assert targets == "Jellyfin,Plex"
    assert factories == "Jellyfin,Plex"


def test_every_target_exposes_factory_metadata():
    """``get_factory()`` returns the bound ``create`` callable, not the class.

    Configuration discovery reads ``REQUIRED_KEYS``/``SENSITIVE_KEYS``/
    ``target_class`` off the factory *class*. Reading them off the callable
    raised ``AttributeError`` and made ``/api/v1/targets/configured`` return
    500, so the schedule form reported that no targets were configured.
    """
    import src.app.core.targets  # noqa: F401 — trigger registrations
    from src.app.core.targets.registry import TargetRegistry

    for target_id in TargetRegistry.ids():
        factory_class = TargetRegistry.get_factory_class(target_id)

        assert factory_class is not None, f"{target_id} has no factory class"
        assert isinstance(factory_class.REQUIRED_KEYS, list)
        assert factory_class.target_class is TargetRegistry.get(target_id)


async def test_configured_targets_are_discovered_from_factory_metadata(monkeypatch):
    import src.app.core.targets  # noqa: F401 — trigger registrations
    import src.app.db as db_module
    from src.app.core.targets.registry import TargetRegistry
    from src.app.services.crypto import encrypt_token
    from src.app.services.target import TargetService

    required: set[str] = set()
    sensitive: set[str] = set()
    for target_id in TargetRegistry.ids():
        factory_class = TargetRegistry.get_factory_class(target_id)
        required.update(factory_class.REQUIRED_KEYS)
        sensitive.update(factory_class.SENSITIVE_KEYS)

    # Sensitive stored values are ciphertext at rest: the shared loader
    # decrypts them, so the fixture must store real encrypted values.
    rows = [
        SimpleNamespace(key=key, value=encrypt_token("stored") if key in sensitive else "stored")
        for key in required
    ]
    monkeypatch.setattr(db_module, "AsyncSessionLocal", lambda: _Session(rows))

    configured = await TargetService.get_configured_targets()

    assert set(configured) == set(TargetRegistry.ids())


def test_target_factory_rejects_mismatched_target_id():
    """@target_factory must enforce the same guard as @register_target.

    A target class declaring a different ``target_id`` in its class body than
    the factory's registration key would otherwise register under the key
    while ``list_targets()`` reports the declared id.
    """
    from src.app.core.targets.base import BaseTarget
    from src.app.core.targets.factory import TargetFactory, target_factory

    class _Target(BaseTarget):
        target_id = "DeclaredId"
        display_name = "Fake"

    with pytest.raises(ValueError, match="does not match registration key"):

        @target_factory("RegisteredId", "Fake")
        class _Factory(TargetFactory):
            REQUIRED_KEYS = []
            target_class = _Target
