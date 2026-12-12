"""Shared utility for parsing trusted proxies configuration."""

import ipaddress
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


def parse_trusted_proxies(value: Any) -> list[str]:
    """Parse trusted proxies from comma-separated string or JSON array.

    Validates each entry as a valid CIDR or IP address.

    Args:
        value: String (comma-separated or JSON array) or list of strings

    Returns:
        List of validated CIDR/IP strings
    """
    if not isinstance(value, str):
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return value

    raw = value.strip()
    if not raw:
        return []

    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except ValueError:
            logger.warning("trusted_proxies is not valid JSON — falling back to a plain list")
        else:
            items = [str(item).strip() for item in parsed if str(item).strip()]
            return _validate_cidr_items(items)

    items = [part.strip() for part in raw.split(",") if part.strip()]
    return _validate_cidr_items(items)


def is_trusted_proxy(ip: str, trusted_proxies: list[str]) -> bool:
    """Return whether *ip* falls inside one of the configured CIDR ranges."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for cidr in trusted_proxies:
        try:
            if address in ipaddress.ip_network(cidr, strict=False):
                return True
        except ValueError:
            continue
    return False


def _parse_forwarded_chain(header: str | None) -> list[str]:
    """Split a comma-separated forwarded header into stripped entries."""
    if not header:
        return []
    return [part.strip() for part in header.split(",") if part.strip()]


def _first_untrusted_hop_index(chain: list[str], trusted_proxies: list[str]) -> int | None:
    """Index of the first untrusted hop walking *chain* from the right.

    Each trusted proxy appends the address it received the connection from,
    so everything to the right of the first untrusted entry was appended by
    trusted infrastructure and is believable, while entries further left may
    have been spoofed by that untrusted client itself. Returns ``None`` when
    every hop in the chain is trusted.
    """
    for index in range(len(chain) - 1, -1, -1):
        if not is_trusted_proxy(chain[index], trusted_proxies):
            return index
    return None


def resolve_client_ip(
    peer_ip: str | None,
    forwarded_for: str | None,
    *,
    behind_proxy: bool,
    trusted_proxies: list[str],
) -> str | None:
    """Resolve the real client IP by right-walking ``X-Forwarded-For``.

    The peer-trust gate is kept: forwarded headers are only honoured when
    the direct peer is a trusted proxy (and ``behind_proxy`` is on), so a
    direct client cannot spoof its address. When the peer is trusted, walk
    the chain from the right skipping trusted hops; the first untrusted
    entry is the client. Entries left of it were supplied (or spoofed) by
    that client and are ignored. If every hop is trusted, the leftmost
    entry is the original client inside the trusted network.
    """
    if not peer_ip:
        return None
    if not behind_proxy or not is_trusted_proxy(peer_ip, trusted_proxies):
        return peer_ip
    chain = _parse_forwarded_chain(forwarded_for)
    if not chain:
        return peer_ip
    index = _first_untrusted_hop_index(chain, trusted_proxies)
    if index is None:
        return chain[0]
    return chain[index]


def forwarded_proto(
    peer_ip: str | None,
    forwarded_header: str | None,
    *,
    behind_proxy: bool,
    trusted_proxies: list[str],
    forwarded_for: str | None = None,
) -> str | None:
    """Return the forwarded protocol for the first untrusted hop.

    An arbitrary client must never be able to influence cookie security or
    other scheme-dependent behaviour by spoofing ``X-Forwarded-Proto``: the
    header is honoured only when the direct peer is trusted. When
    ``forwarded_for`` is supplied, the protocol entry at the same position
    as the first untrusted hop (right-walking ``X-Forwarded-For``) is
    returned, so entries a spoofing client appended on the left are ignored.
    Without an ``X-Forwarded-For`` chain the first protocol entry is used,
    matching the previous single-proxy behaviour.
    """
    if not behind_proxy or not peer_ip or not is_trusted_proxy(peer_ip, trusted_proxies):
        return None
    protos = [part.strip().lower() for part in (forwarded_header or "").split(",") if part.strip()]
    if not protos:
        return None
    chain = _parse_forwarded_chain(forwarded_for)
    if not chain:
        return protos[0]
    index = _first_untrusted_hop_index(chain, trusted_proxies)
    if index is None:
        index = 0
    # Some proxies append X-Forwarded-For without appending a protocol
    # entry; clamp rather than index past the end of the shorter chain.
    return protos[min(index, len(protos) - 1)]


def _validate_cidr_items(items: list[str]) -> list[str]:
    """Validate a list of CIDR/IP strings."""
    validated = []
    for item in items:
        try:
            # Accept both CIDR (192.168.1.0/24) and bare IPs (192.168.1.1)
            # ip_network with strict=False accepts bare IPs as /32 or /128
            ipaddress.ip_network(item, strict=False)
            validated.append(item)
        except ValueError:
            logger.warning("Invalid CIDR in trusted_proxies, ignoring: %s", item)
    return validated
