"""Host adapter over quoin-net request-trust primitives.

Ampy3 policy is kept here, not in the package (ADR 0019):

- trusted entries come from the JSON-array-or-comma-separated setting and
  invalid entries are skipped with a warning (lenient matching);
- forwarded headers are honoured only when ``behind_proxy`` is on and the
  direct peer is a configured proxy;
- the right-to-left walk keeps the first bad hop as the client boundary
  (``InvalidHopPolicy.HOP``);
- ``X-Forwarded-Proto`` is aligned to that same hop
  (``SchemePolicy.ALIGNED``), so a spoofed leftmost value cannot change
  cookie or HSTS decisions.

The helpers below are the host's stable API; parsing, matching and
resolution are quoin-net's. Configured entries stay raw (order and
duplicates preserved) so stored settings round-trip unchanged, while the
compiled matcher normalizes them internally.
"""

import json
import logging
from functools import lru_cache
from typing import Any

from quoin_net import (
    InvalidEntryPolicy,
    InvalidHopPolicy,
    SchemePolicy,
    TrustedNetworks,
    is_trusted_peer,
    parse_network,
    resolve_client,
    resolve_scheme,
)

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


@lru_cache(maxsize=32)
def _compiled(entries: tuple[str, ...]) -> TrustedNetworks:
    """Compiled matcher for one entry tuple (cached by quoin-net)."""
    return TrustedNetworks(entries, policy=InvalidEntryPolicy.SKIP)


def trusted_networks(entries: list[str]) -> TrustedNetworks:
    """Return the immutable matcher for a configured entry list."""
    return _compiled(tuple(entries))


def is_trusted_proxy(ip: str, trusted_proxies: list[str]) -> bool:
    """Return whether *ip* falls inside one of the configured CIDR ranges."""
    return trusted_networks(trusted_proxies).trusts(ip)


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
    if not behind_proxy:
        return peer_ip
    trusted = trusted_networks(trusted_proxies)
    if not is_trusted_peer(peer_ip, trusted):
        return peer_ip
    return resolve_client(
        peer_ip,
        forwarded_for,
        trusted,
        invalid_hop=InvalidHopPolicy.HOP,
    )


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
    Without an ``X-Forwarded-For`` chain the first protocol entry is used.
    """
    if not behind_proxy or not peer_ip:
        return None
    trusted = trusted_networks(trusted_proxies)
    if not is_trusted_peer(peer_ip, trusted):
        return None
    return resolve_scheme(
        peer_ip,
        forwarded_header,
        trusted,
        forwarded_for=forwarded_for,
        scheme_policy=SchemePolicy.ALIGNED,
    )


def _validate_cidr_items(items: list[str]) -> list[str]:
    """Validate a list of CIDR/IP strings, keeping their configured text."""
    validated = []
    for item in items:
        if parse_network(item) is None:
            logger.warning("Invalid CIDR in trusted_proxies, ignoring: %s", item)
            continue
        validated.append(item)
    return validated
