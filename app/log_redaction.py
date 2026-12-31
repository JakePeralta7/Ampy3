"""Host log-redaction policy on the shared ``quoin-web`` primitives.

Ampy3's part of the shared observability core (XAPP-05) now delegates the
credential-shape patterns, recursive value redactor and source-level record
filter to the exact-pinned ``quoin-web`` package (ADR 0030). This module keeps
only the host-owned policy piece: the single scoped exemption for the
first-run setup-token emission in ``app/startup.py`` (the operator retrieves
the per-boot token from the log and it dies once setup completes). Everything
else is redacted, including that emission's arguments (other than the token
placeholder itself), exception/stack text and caller extras.

``app.log_config`` re-exports the public names (``redact_text``,
``redact_value``, ``RedactionFilter``, ``RESERVED``) for the JSON formatter,
handler installation and uvicorn config.
"""

from __future__ import annotations

import logging
from typing import Any

from quoin_web import (
    RESERVED as RESERVED,
)
from quoin_web import (
    LogExemption,
    RedactionPolicy,
)
from quoin_web import (
    RedactionFilter as _QuoinRedactionFilter,
)
from quoin_web import (
    redact_text as _package_redact_text,
)
from quoin_web import (
    redact_value as _package_redact_value,
)

#: The exact first-run bootstrap template (app/startup.py
#: get_or_create_setup_token) whose %s arg is the per-boot setup token the
#: operator retrieves from the logs. The exemption matches that exact
#: logger+template pair only, so no other token shape rides through.
_BOOTSTRAP_LOGGER = "app.startup"
_BOOTSTRAP_TEMPLATE = (
    "Ampy3 setup token for this boot: %s "
    "(valid until setup completes, the attempt budget is exhausted, "
    "or the process restarts; keep it secret)"
)
_BOOTSTRAP_EXEMPTION = LogExemption(
    logger_name=_BOOTSTRAP_LOGGER,
    message_template=_BOOTSTRAP_TEMPLATE,
)

#: Host policy: quoin-web's safe defaults plus the one scoped setup-token
#: emission exemption.
REDACTION_POLICY = RedactionPolicy(exemptions=(_BOOTSTRAP_EXEMPTION,))


def _is_bootstrap_emission(record: logging.LogRecord) -> bool:
    """Whether *record* is the one exempted first-run setup-token emission."""
    return _BOOTSTRAP_EXEMPTION.matches(record)


def redact_text(text: str) -> str:
    """Strip credential-shaped values from one string of log text."""
    return _package_redact_text(text, policy=REDACTION_POLICY)


def redact_value(value: Any, key: str | None = None) -> Any:
    """Redact one extra/arg value; a secret-shaped key redacts it wholesale."""
    return _package_redact_value(value, key, policy=REDACTION_POLICY)


class RedactionFilter(_QuoinRedactionFilter):
    """Source-level redaction filter defaulting to Ampy3's host policy."""

    def __init__(self, name: str = "", *, policy: RedactionPolicy = REDACTION_POLICY) -> None:
        super().__init__(name, policy=policy)
