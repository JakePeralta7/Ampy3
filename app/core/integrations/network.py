"""Shared outbound-service URL validation and SSRF network policy.

Used by integration adapters that build their own hardened HTTP clients
(currently Lidarr). The guard mirrors Dispatch's URL guard semantics without
depending on any integration adapter: absolute HTTP(S) URLs only, no userinfo,
query or fragment, plain HTTP only with an explicit opt-in, and loopback /
private / link-local / reserved / metadata destinations refused unless the
connection explicitly allows a private network. Hostnames are resolved and
every answer validated; the caller pins a validated address at connect time so
DNS rebinding between validation and connect cannot change the destination.

Everything here is import-cheap (stdlib only) so integration metadata/config
modules can import it without pulling in HTTP clients or services.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import SplitResult, urlsplit

DEFAULT_PORTS: dict[str, int] = {"http": 80, "https": 443}

#: Hostnames that always mean "this machine" or a metadata service.
BLOCKED_HOSTNAMES = frozenset(
    {"localhost", "metadata", "metadata.google.internal", "metadata.goog"}
)

Resolver = Callable[[str], Iterable[str]]

#: One label of a numeric IPv4 form: decimal, octal or hex, with shorthand.
_NUMERIC_LABEL_RE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|0[0-7]*|[1-9][0-9]*)$")
_API_PATH_RE = re.compile(r"/api/(?P<version>[^/]+)")


class ServiceUrlError(ValueError):
    """The configured service URL is malformed or disallowed by policy."""


class NetworkGuardError(ServiceUrlError):
    """The destination host or address is refused by the SSRF policy."""


class HostResolutionError(RuntimeError):
    """A hostname could not be resolved into an address."""


@dataclass(frozen=True, slots=True)
class NormalizedServiceUrl:
    """One validated service base URL split into origin and path prefix."""

    scheme: str
    host: str
    port: int
    path_prefix: str

    @property
    def host_for_header(self) -> str:
        return f"[{self.host}]" if ":" in self.host else self.host

    @property
    def host_header(self) -> str:
        """The ``Host`` header value (default port omitted)."""
        if self.port == DEFAULT_PORTS[self.scheme]:
            return self.host_for_header
        return f"{self.host_for_header}:{self.port}"

    @property
    def origin(self) -> str:
        return f"{self.scheme}://{self.host_header}"


def _port(parts: SplitResult) -> int:
    try:
        port = parts.port
    except ValueError as exc:
        raise ServiceUrlError(f"invalid port in URL: {parts.netloc!r}") from exc
    if port is not None:
        return port
    return DEFAULT_PORTS[parts.scheme]


def normalize_service_url(
    url: str,
    *,
    allow_insecure_http: bool = False,
    strip_api_v1: bool = False,
) -> NormalizedServiceUrl:
    """Validate and normalize an absolute service base URL.

    Plain HTTP requires ``allow_insecure_http=True``. Userinfo, query strings
    and fragments are rejected. With ``strip_api_v1`` a trailing ``/api/v1``
    (or another API version, which is rejected) is removed so the stored base
    is the instance root or reverse-proxy prefix.
    """
    if not isinstance(url, str) or not url.strip():
        raise ServiceUrlError("base URL must be a non-empty absolute URL")
    if url != url.strip():
        raise ServiceUrlError("base URL must not have surrounding whitespace")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ServiceUrlError(f"base URL must be absolute http(s), got {url!r}")
    if parts.scheme == "http" and not allow_insecure_http:
        raise ServiceUrlError("plain http base URLs require allow_insecure_http=True; use https")
    if not parts.hostname:
        raise ServiceUrlError(f"base URL has no host: {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ServiceUrlError("base URL must not contain userinfo")
    if parts.query or parts.fragment:
        raise ServiceUrlError("base URL must not contain a query or fragment")
    port = _port(parts)
    path = parts.path.rstrip("/")
    if strip_api_v1:
        match = _API_PATH_RE.search(path)
        if match is not None:
            if match.group("version") != "v1":
                raise ServiceUrlError(
                    f"base URL targets /api/{match.group('version')}; Ampy3 only speaks /api/v1"
                )
            if path != path[: match.end()]:
                raise ServiceUrlError("base URL must end at the instance root or /api/v1")
            path = path[: match.start()].rstrip("/")
    return NormalizedServiceUrl(
        scheme=parts.scheme,
        host=parts.hostname.lower(),
        port=port,
        path_prefix=path,
    )


def _default_resolver(hostname: str) -> tuple[str, ...]:
    """Resolve every A/AAAA answer for ``hostname``."""
    infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for family, _type, _proto, _canonname, sockaddr in infos:
        if family in (socket.AF_INET, socket.AF_INET6):
            addresses.append(str(sockaddr[0]))
    return tuple(addresses)


def _is_numeric_hostname(name: str) -> bool:
    labels = name.split(".")
    return bool(labels) and all(_NUMERIC_LABEL_RE.fullmatch(label) is not None for label in labels)


def _require_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address, hostname: str) -> None:
    candidates = [address]
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        candidates.append(address.ipv4_mapped)
    for candidate in candidates:
        if not candidate.is_global:
            raise NetworkGuardError(
                f"URL guard blocks {hostname!r} resolving to non-public address {candidate}"
                " (set allow_private_network=True to opt in)"
            )


def validate_resolved_addresses(
    hostname: str,
    addresses: Iterable[str],
    *,
    allow_private_network: bool = False,
) -> tuple[str, ...]:
    """Validate every resolved answer; return them as canonical strings."""
    normalized = tuple(str(address) for address in addresses)
    if not normalized:
        raise HostResolutionError(f"could not resolve hostname {hostname!r}")
    if allow_private_network:
        return normalized
    for answer in normalized:
        try:
            address = ipaddress.ip_address(answer.split("%", 1)[0])
        except ValueError as exc:
            raise NetworkGuardError(
                f"URL guard got invalid address {answer!r} for hostname {hostname!r}"
            ) from exc
        _require_public(address, hostname)
    return normalized


def validate_host_policy(hostname: str, *, allow_private_network: bool = False) -> None:
    """Refuse blocked literal local/numeric hosts before any DNS lookup."""
    if allow_private_network:
        return
    name = hostname.lower().rstrip(".")
    if not name:
        raise NetworkGuardError(f"URL guard blocks empty hostname {hostname!r}")
    if name in BLOCKED_HOSTNAMES or name.endswith(".localhost"):
        raise NetworkGuardError(f"URL guard blocks local hostname {hostname!r}")
    try:
        literal = ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        if isinstance(literal, ipaddress.IPv4Address) and str(literal) != name:
            raise NetworkGuardError(f"URL guard blocks non-canonical numeric host {hostname!r}")
        _require_public(literal, hostname)
        return
    if _is_numeric_hostname(name):
        raise NetworkGuardError(f"URL guard blocks non-canonical numeric host {hostname!r}")


def resolve_host_addresses(
    hostname: str,
    *,
    allow_private_network: bool = False,
    resolver: Resolver | None = None,
) -> tuple[str, ...]:
    """Apply the host policy and resolve to validated addresses.

    Literal IPs resolve to themselves; hostnames go through ``resolver``
    (default ``socket.getaddrinfo``) and every answer is validated unless the
    private-network opt-in is set.
    """
    validate_host_policy(hostname, allow_private_network=allow_private_network)
    name = hostname.lower().rstrip(".")
    try:
        literal = ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        literal = None
    if literal is not None:
        return (str(literal),)
    resolve = resolver if resolver is not None else _default_resolver
    try:
        answers = tuple(str(address) for address in resolve(hostname))
    except NetworkGuardError:
        raise
    except Exception as exc:
        raise HostResolutionError(
            f"could not resolve hostname {hostname!r}: {type(exc).__name__}"
        ) from exc
    return validate_resolved_addresses(
        hostname,
        answers,
        allow_private_network=allow_private_network,
    )
