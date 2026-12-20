"""Secret redaction for MCP errors and logs.

Defense in depth: the ampy3-client already redacts its own bearer token from
error objects, and this module redacts again before text reaches a model or a
log line. It handles configured secret values verbatim, Authorization headers,
Bearer credentials, `amp_` API tokens, `token=`-style pairs and URL userinfo.
No real credential is ever needed: tests use obvious fake values.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

__all__ = ["REDACTED", "SENSITIVE_KEY", "redact", "safe_message"]

REDACTED = "[REDACTED]"
_MAX_MESSAGE = 300

#: Parameter names whose values never belong in a log line.
SENSITIVE_KEY = re.compile(
    r"(?:^|_)(token|secret|password|passwd|pwd|credential|authorization|api_key|"
    r"content|body|data)(?:$|_)",
    re.IGNORECASE,
)

_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]+=*")
_AUTH_HEADER = re.compile(r"(?i)\b(proxy-authorization|authorization)\s*[:=]\s*[^\r\n]+")
_TOKEN_PAIR = re.compile(
    r"(?i)\b(access[_-]?token|api[_-]?key|api_token|password|passwd|refresh[_-]?token|secret|token)"
    r"\s*[:=]\s*[^\s,;&]+"
)
_AMP_TOKEN = re.compile(r"\bamp_[A-Za-z0-9_-]{8,}")
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+):([^@\s/]+)@")
_QUOTED = re.compile(r"'([^'\\]|\\.)*'|\"([^\"\\]|\\.)*\"")
_QUOTED_SECRET = re.compile(r"(?i)(token|secret|password|passwd|pwd|credential|api_key|bearer)")


def _redact_quoted(match: re.Match[str]) -> str:
    """Redact secret-looking or long quoted literals, keep short identifiers."""
    literal = match.group(0)
    inner = literal[1:-1]
    if _QUOTED_SECRET.search(inner) or len(inner) > 64:
        return REDACTED
    return literal


def redact(text: str, *, secrets: Iterable[str] = ()) -> str:
    """Replace configured secrets and credential-shaped substrings in `text`."""
    result = text
    for secret in sorted({secret for secret in secrets if secret}, key=len, reverse=True):
        result = result.replace(secret, REDACTED)
    result = _URL_USERINFO.sub(r"\1:" + REDACTED + "@", result)
    result = _BEARER.sub("Bearer " + REDACTED, result)
    result = _AUTH_HEADER.sub(r"\1: " + REDACTED, result)
    result = _TOKEN_PAIR.sub(r"\1=" + REDACTED, result)
    result = _AMP_TOKEN.sub(REDACTED, result)
    return _QUOTED.sub(_redact_quoted, result)


def safe_message(exc: BaseException | str, *, secrets: Iterable[str] = ()) -> str:
    """Render an exception or string as a bounded, redacted message."""
    if isinstance(exc, BaseException):
        text = str(exc).strip() or exc.__class__.__name__
    else:
        text = exc.strip()
    return redact(text, secrets=secrets)[:_MAX_MESSAGE]
