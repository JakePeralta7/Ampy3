"""Server URL validation for sync targets.

Target configuration accepts user-supplied base URLs that are used for
authenticated HTTP clients. Validation constrains them to http(s) with an
explicit hostname, and rejects embedded credentials plus query/fragment
components, so a configured URL cannot smuggle a different origin or leak the
token into an unexpected place.

Note: this is *not* an SSRF control. The address space is deliberately not
restricted (an admin may target a LAN Plex/Jellyfin host), so private,
loopback and link-local addresses are accepted by design.
"""

from urllib.parse import parse_qs, urlparse, urlsplit


class InvalidServerUrlError(ValueError):
    """Raised when a target server URL does not pass validation."""


def source_id_from_url(url: str) -> str:
    """Extract the exact playlist id from a source playlist URL.

    Handles both known shapes — the query form (YouTube Music
    ``/playlist?list=PLabc``) and the path form (Deezer
    ``/playlist/123456``). Returns ``""`` when neither is present; ids are
    never substring-matched.
    """
    parts = urlsplit(url)
    values = parse_qs(parts.query).get("list")
    if values:
        return values[0]
    segments = [segment for segment in parts.path.split("/") if segment]
    if len(segments) >= 2 and segments[-2] == "playlist":
        return segments[-1]
    return ""


def validate_server_url(url: str, *, field: str = "url") -> str:
    """Validate and return a normalized target server URL.

    Enforces http/https scheme and a non-empty hostname; rejects userinfo,
    query strings, and fragments. A trailing slash is preserved so callers
    can ``rstrip("/")`` as they already do.

    Raises:
        InvalidServerUrlError: if the URL is malformed or uses a disallowed
            shape.
    """
    stripped = url.strip()
    if not stripped:
        raise InvalidServerUrlError(f"{field} must not be empty")

    try:
        parsed = urlparse(stripped)
    except ValueError as exc:
        raise InvalidServerUrlError(f"{field} is not a valid URL") from exc

    if parsed.scheme not in ("http", "https"):
        raise InvalidServerUrlError(f"{field} must be an http(s) URL")
    if not parsed.hostname:
        raise InvalidServerUrlError(f"{field} must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise InvalidServerUrlError(f"{field} must not contain user credentials")
    if parsed.query:
        raise InvalidServerUrlError(f"{field} must not contain a query string")
    if parsed.fragment:
        raise InvalidServerUrlError(f"{field} must not contain a fragment")

    return stripped


def validate_app_url(url: str, *, field: str = "app_url") -> str:
    """Validate an ``app_url`` value and return it origin-normalized.

    ``app_url`` is the instance's public *origin* (it feeds the CORS
    allow-list and the Plex OAuth forward URL), so the same rules as
    :func:`validate_server_url` apply -- http(s) scheme, explicit
    hostname, no embedded credentials, query string, or fragment -- and
    the result is normalized to ``scheme://host[:port]``: any path is
    dropped because an origin never carries one.

    Raises:
        InvalidServerUrlError: if the URL is malformed or disallowed.
    """
    stripped = url.strip() if isinstance(url, str) else ""
    if not stripped:
        raise InvalidServerUrlError(f"{field} must not be empty")

    try:
        parsed = urlparse(stripped)
        # Accessing .port raises ValueError for a malformed/out-of-range port.
        port = parsed.port
        hostname = parsed.hostname
    except ValueError as exc:
        raise InvalidServerUrlError(f"{field} is not a valid URL") from exc

    if parsed.scheme not in ("http", "https"):
        raise InvalidServerUrlError(f"{field} must be an http(s) URL")
    if not hostname:
        raise InvalidServerUrlError(f"{field} must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise InvalidServerUrlError(f"{field} must not contain user credentials")
    if parsed.query:
        raise InvalidServerUrlError(f"{field} must not contain a query string")
    if parsed.fragment:
        raise InvalidServerUrlError(f"{field} must not contain a fragment")

    host = f"[{hostname}]" if ":" in hostname else hostname
    origin = f"{parsed.scheme}://{host}"
    if port is not None:
        origin = f"{origin}:{port}"
    return origin
