"""The single source of the package version.

``pyproject.toml`` is the only place a version literal lives; this module reads
the installed distribution metadata instead of duplicating it.
"""

import importlib.metadata

#: Marker used when the package runs from a source checkout that is not installed.
DEVELOPMENT_VERSION = "0.0.0.dev0"


def _installed_version() -> str:
    """Installed distribution version, or a clearly-marked development fallback."""
    try:
        return importlib.metadata.version("ampy3-client")
    except importlib.metadata.PackageNotFoundError:
        return DEVELOPMENT_VERSION


__version__ = _installed_version()
