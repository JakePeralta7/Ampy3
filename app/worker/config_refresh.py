"""TLS/config refresh helpers for the worker process.

Extracted from ``tasks.py`` to keep config/TLS refresh concerns in a
focused sibling module while task registration stays in ``tasks.py``.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _refresh_tls_if_changed() -> None:
    """Best-effort trusted-CA refresh before worker sync/target work.

    Resets cached target instances (Plex, Jellyfin, ...) when the effective
    TLS verify context changed so a CA add/delete applies without a restart.
    """
    try:
        from app.services.trusted_cas import refresh_tls_context_sync_and_reset_targets

        refresh_tls_context_sync_and_reset_targets()
    except Exception:
        logger.warning("Trusted CA TLS context refresh failed", exc_info=True)
