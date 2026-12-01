"""Regression tests for sync target registration.

Targets self-register when ``src.app.core.targets`` is imported. That package
auto-imports its children, so a target implemented as a *subpackage* (``plex/``,
``jellyfin/``, ``youtube_music/``) must be imported too — skipping packages
leaves the registry empty and every lookup fails with
``Unknown target 'X'. Available: (none)``.

The registration check runs in a subprocess so the registry starts empty and
cannot be populated by another test module's imports.
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]

_CHECK = """
import src.app.services  # noqa: F401  (service layer must be enough)
from src.app.core.targets.registry import TargetRegistry

print(",".join(sorted(TargetRegistry._targets)))
print(",".join(sorted(TargetRegistry._factories)))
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

    assert targets == "Jellyfin,Plex,YouTube Music"
    assert factories == "Jellyfin,Plex,YouTube Music"


def test_every_target_exposes_factory_metadata():
    """``get_factory()`` returns the bound ``create`` callable, not the class.

    Configuration discovery reads ``REQUIRED_KEYS``/``SENSITIVE_KEYS``/
    ``target_class`` off the factory *class*. Reading them off the callable
    raised ``AttributeError`` and made ``/api/v1/targets/configured`` return
    500, so the schedule form reported that no targets were configured.
    """
    import src.app.core.targets  # noqa: F401 — trigger registrations
    from src.app.core.targets.registry import TargetRegistry

    for target_id in TargetRegistry._targets:
        factory_class = TargetRegistry.get_factory_class(target_id)

        assert factory_class is not None, f"{target_id} has no factory class"
        assert isinstance(factory_class.REQUIRED_KEYS, list)
        assert factory_class.target_class is TargetRegistry.get(target_id)


async def test_configured_targets_are_discovered_from_factory_metadata(monkeypatch):
    import src.app.core.targets  # noqa: F401 — trigger registrations
    import src.app.db as db_module
    from src.app.core.targets.registry import TargetRegistry
    from src.app.services.target import TargetService

    required: set[str] = set()
    for target_id in TargetRegistry._targets:
        required.update(TargetRegistry.get_factory_class(target_id).REQUIRED_KEYS)

    rows = [SimpleNamespace(key=key, value="stored") for key in required]
    monkeypatch.setattr(db_module, "AsyncSessionLocal", lambda: _Session(rows))

    configured = await TargetService.get_configured_targets()

    assert set(configured) == set(TargetRegistry._targets)
