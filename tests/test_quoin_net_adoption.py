"""Ampy3 parity for the quoin-net request-trust adoption (ADR 0019).

The reference helpers below are the pre-adoption Ampy3 implementations,
copied verbatim into the test so the package-backed host helpers can be
compared case by case. Host policy stays Ampy3's: lenient entries,
``behind_proxy``, HOP invalid hops and ALIGNED X-Forwarded-Proto.
"""

import ipaddress
import json
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from quoin_net import (
    InvalidHopPolicy,
    SchemePolicy,
    TrustedNetworks,
    apply_forwarded_headers,
    origin_tuple,
)

from src.app.api import websocket as ws_api
from src.app.core import trusted_proxies as host_proxies
from src.app.core.http_middleware import TrustedProxyMiddleware
from src.app.settings import settings

ROOT = Path(__file__).resolve().parents[1]


# ── Pre-adoption reference implementations ─────────────────────────────


def _old_validate(items):
    validated = []
    for item in items:
        try:
            ipaddress.ip_network(item, strict=False)
        except ValueError:
            continue
        validated.append(item)
    return validated


def _old_parse(value):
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
            pass
        else:
            return _old_validate([str(item).strip() for item in parsed if str(item).strip()])
    return _old_validate([part.strip() for part in raw.split(",") if part.strip()])


def _old_is_trusted(ip, trusted_proxies):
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


def _old_chain(header):
    if not header:
        return []
    return [part.strip() for part in header.split(",") if part.strip()]


def _old_first_untrusted(chain, trusted_proxies):
    for index in range(len(chain) - 1, -1, -1):
        if not _old_is_trusted(chain[index], trusted_proxies):
            return index
    return None


def _old_resolve_client(peer_ip, forwarded_for, *, behind_proxy, trusted_proxies):
    if not peer_ip:
        return None
    if not behind_proxy or not _old_is_trusted(peer_ip, trusted_proxies):
        return peer_ip
    chain = _old_chain(forwarded_for)
    if not chain:
        return peer_ip
    index = _old_first_untrusted(chain, trusted_proxies)
    if index is None:
        return chain[0]
    return chain[index]


def _old_forwarded_proto(
    peer_ip, forwarded_header, *, behind_proxy, trusted_proxies, forwarded_for=None
):
    if not behind_proxy or not peer_ip or not _old_is_trusted(peer_ip, trusted_proxies):
        return None
    protos = [part.strip().lower() for part in (forwarded_header or "").split(",") if part.strip()]
    if not protos:
        return None
    chain = _old_chain(forwarded_for)
    if not chain:
        return protos[0]
    index = _old_first_untrusted(chain, trusted_proxies)
    if index is None:
        index = 0
    return protos[min(index, len(protos) - 1)]


def _old_origin_tuple(value):
    if not value:
        return None
    try:
        parsed = urlsplit(value.strip())
        port = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in ("http", "https", "ws", "wss") or not host:
        return None
    if scheme == "ws":
        scheme = "http"
    elif scheme == "wss":
        scheme = "https"
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


# ── Dependency pin and package identity ────────────────────────────────


def test_quoin_net_is_exact_pinned() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"quoin-net==0.1.0"' in pyproject
    import quoin_net

    assert quoin_net.__version__ == "0.1.0"


def test_host_helpers_are_package_backed() -> None:
    assert host_proxies.TrustedNetworks is TrustedNetworks
    assert host_proxies.InvalidHopPolicy is InvalidHopPolicy
    assert host_proxies.SchemePolicy is SchemePolicy


# ── Configuration parsing ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        "",
        "10.0.0.0/8,192.168.1.1",
        '["10.0.0.0/8", "192.168.1.1"]',
        "10.0.0.0/8, bogus",
        "192.168.1.5/24,10.0.0.0/8,10.0.0.0/8",
        "[not json",
        ["10.0.0.0/8", " 192.168.1.1 ", ""],
    ],
)
def test_parse_trusted_proxies_matches_pre_adoption(value) -> None:
    assert host_proxies.parse_trusted_proxies(value) == _old_parse(value)


def test_parse_keeps_raw_text_and_duplicates() -> None:
    # The configured text round-trips (settings storage parity); only the
    # compiled matcher normalizes internally.
    assert host_proxies.parse_trusted_proxies("192.168.1.5/24,10.0.0.0/8,10.0.0.0/8") == [
        "192.168.1.5/24",
        "10.0.0.0/8",
        "10.0.0.0/8",
    ]


# ── Matcher ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "address",
    [
        "10.1.2.3",
        "192.168.1.77",
        "192.168.2.1",
        "::1",
        "2001:db8::1",
        "bogus",
        "",
    ],
)
def test_is_trusted_proxy_matches_pre_adoption(address) -> None:
    configured = ["10.0.0.0/8", "192.168.1.5/24", "bogus", "::1", "10.0.0.0/8"]
    assert host_proxies.is_trusted_proxy(address, configured) == _old_is_trusted(
        address, configured
    )


# ── Forwarded client resolution (HOP policy) ───────────────────────────


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "behind_proxy"),
    [
        ("203.0.113.9", "1.2.3.4", True),
        ("10.0.0.2", "203.0.113.5", False),
        ("10.0.0.2", None, True),
        ("10.0.0.2", " , ", True),
        ("10.0.0.2", "203.0.113.5, 10.0.0.1", True),
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", True),
        ("10.0.0.2", "10.0.0.1, 10.0.0.3", True),
        ("10.0.0.2", "198.51.100.7, bogus", True),
        ("10.0.0.2", "bogus, 198.51.100.7", True),
        ("10.0.0.2", "198.51.100.7, 2001:db8::7", True),
        ("2001:db8::5", "9.9.9.9, 198.51.100.7", True),
        ("unknown", "1.1.1.1", True),
    ],
)
def test_resolve_client_ip_matches_pre_adoption(peer, forwarded_for, behind_proxy) -> None:
    trusted = ["10.0.0.0/8", "2001:db8::/32"]
    assert host_proxies.resolve_client_ip(
        peer, forwarded_for, behind_proxy=behind_proxy, trusted_proxies=trusted
    ) == _old_resolve_client(
        peer, forwarded_for, behind_proxy=behind_proxy, trusted_proxies=trusted
    )


# ── Forwarded scheme resolution (ALIGNED policy) ───────────────────────


@pytest.mark.parametrize(
    ("peer", "forwarded_for", "forwarded_proto"),
    [
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", "https, http, http"),
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", "http, https, http"),
        ("203.0.113.9", "1.2.3.4", "https"),
        ("10.0.0.2", "10.0.0.1, 10.0.0.3", "https, http"),
        ("10.0.0.2", "1.2.3.4, 203.0.113.5, 10.0.0.1", "https"),
        ("10.0.0.2", None, "https"),
        ("10.0.0.2", None, ""),
        ("10.0.0.2", None, "https, http"),
    ],
)
def test_forwarded_proto_matches_pre_adoption(peer, forwarded_for, forwarded_proto) -> None:
    trusted = ["10.0.0.0/8"]
    assert host_proxies.forwarded_proto(
        peer,
        forwarded_proto,
        behind_proxy=True,
        trusted_proxies=trusted,
        forwarded_for=forwarded_for,
    ) == _old_forwarded_proto(
        peer,
        forwarded_proto,
        behind_proxy=True,
        trusted_proxies=trusted,
        forwarded_for=forwarded_for,
    )


def test_forwarded_proto_normalizes_websocket_schemes() -> None:
    # quoin-net normalizes ws/wss to http/https in the core; Ampy3 only
    # ever compares against https, so the trust decision is unchanged.
    assert (
        host_proxies.forwarded_proto(
            "10.0.0.2", "wss", behind_proxy=True, trusted_proxies=["10.0.0.0/8"]
        )
        == "https"
    )
    assert (
        host_proxies.forwarded_proto(
            "10.0.0.2", "ftp", behind_proxy=True, trusted_proxies=["10.0.0.0/8"]
        )
        is None
    )


# ── Host/Origin ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com",
        "https://example.com:443",
        "http://example.com:8080",
        "ws://example.com",
        "wss://example.com",
        "http://[::1]:8000",
        "http://[::1]",
        "",
        "not a url",
        "ftp://example.com",
    ],
)
def test_origin_tuple_matches_pre_adoption(value) -> None:
    assert origin_tuple(value) == _old_origin_tuple(value)


def test_origin_tuple_rejects_userinfo() -> None:
    # Documented quoin-net hardening (ADR 0019): credentials in an Origin
    # are rejected instead of silently reduced to the host.
    assert _old_origin_tuple("http://user:pass@example.com") == ("http", "example.com", 80)
    assert origin_tuple("http://user:pass@example.com") is None


class _FakeWebSocket:
    def __init__(self, headers=None, url=None):
        self.headers = headers or {}
        self.url = url


@pytest.mark.parametrize(
    ("origin", "url", "host", "app_url", "expected"),
    [
        ("https://app.example.com", None, None, "https://app.example.com", True),
        (
            "http://localhost:8000",
            "http://localhost:8000/api/v1/ws/syncs",
            "localhost:8000",
            "https://app.example.com",
            True,
        ),
        (
            "http://localhost",
            "http://localhost:8000/api/v1/ws/syncs",
            "localhost",
            "https://app.example.com",
            True,
        ),
        (
            "https://localhost:8000",
            "http://localhost:8000/api/v1/ws/syncs",
            "localhost:8000",
            "https://app.example.com",
            False,
        ),
        ("https://evil.example.com", None, None, "https://app.example.com", False),
        ("ftp://app.example.com", None, None, "https://app.example.com", False),
        (None, None, None, "https://app.example.com", True),
        (
            "http://[::1]:8000",
            "http://[::1]:8000/api/v1/ws/syncs",
            "[::1]:8000",
            "https://app.example.com",
            True,
        ),
    ],
)
def test_ws_origin_matches_pre_adoption(origin, url, host, app_url, expected, monkeypatch) -> None:
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "app_url", app_url)
    headers = {}
    if origin:
        headers["origin"] = origin
    if host:
        headers["host"] = host
    fake = _FakeWebSocket(headers=headers, url=url)
    assert ws_api._origin_allowed(fake) is expected


# ── ASGI adapter ───────────────────────────────────────────────────────


def _scope(headers, *, kind="http", client=("10.0.0.2", 1234), scheme="http"):
    return {
        "type": kind,
        "client": client,
        "scheme": scheme,
        "headers": headers,
    }


def test_apply_forwarded_headers_preserves_ampy3_policy() -> None:
    trusted = TrustedNetworks(["10.0.0.0/8"], policy=host_proxies.InvalidEntryPolicy.SKIP)
    scope = _scope(
        [
            (b"x-forwarded-for", b"1.2.3.4, 203.0.113.5, 10.0.0.1"),
            (b"x-forwarded-proto", b"https, http, http"),
        ]
    )
    apply_forwarded_headers(
        scope,
        trusted,
        invalid_hop=InvalidHopPolicy.HOP,
        scheme_policy=SchemePolicy.ALIGNED,
    )
    assert scope["client"] == ("203.0.113.5", 1234)
    assert scope["scheme"] == "http"


def test_apply_forwarded_headers_aligns_https_and_websocket_scheme() -> None:
    trusted = TrustedNetworks(["10.0.0.0/8"])
    scope = _scope(
        [
            (b"x-forwarded-for", b"1.2.3.4, 203.0.113.5, 10.0.0.1"),
            (b"x-forwarded-proto", b"http, https, http"),
        ],
        kind="websocket",
        scheme="ws",
    )
    apply_forwarded_headers(
        scope,
        trusted,
        invalid_hop=InvalidHopPolicy.HOP,
        scheme_policy=SchemePolicy.ALIGNED,
    )
    assert scope["scheme"] == "wss"


def test_apply_forwarded_headers_ignores_untrusted_peer() -> None:
    scope = _scope(
        [(b"x-forwarded-for", b"1.2.3.4"), (b"x-forwarded-proto", b"https")],
        client=("203.0.113.9", 4321),
    )
    apply_forwarded_headers(scope, TrustedNetworks(["10.0.0.0/8"]))
    assert scope["client"] == ("203.0.113.9", 4321)
    assert scope["scheme"] == "http"


async def test_trusted_proxy_middleware_respects_behind_proxy(monkeypatch) -> None:
    seen = {}

    async def app(scope, receive, send):
        seen["scope"] = scope

    scope = _scope([(b"x-forwarded-for", b"203.0.113.5"), (b"x-forwarded-proto", b"https")])
    monkeypatch.setattr(settings, "behind_proxy", False)
    monkeypatch.setattr(settings, "trusted_proxies", ["10.0.0.0/8"])
    await TrustedProxyMiddleware(app)(scope, None, None)
    assert seen["scope"]["client"] == ("10.0.0.2", 1234)
    assert seen["scope"]["scheme"] == "http"

    scope = _scope([(b"x-forwarded-for", b"203.0.113.5"), (b"x-forwarded-proto", b"https")])
    monkeypatch.setattr(settings, "behind_proxy", True)
    await TrustedProxyMiddleware(app)(scope, None, None)
    assert seen["scope"]["client"] == ("203.0.113.5", 1234)
    assert seen["scope"]["scheme"] == "https"


# ── Single resolver layer ─────────────────────────────────────────────


def test_uvicorn_proxy_layer_is_not_configured() -> None:
    entrypoint = (ROOT / "docker" / "entrypoint.py").read_text(encoding="utf-8")
    assert '"--proxy-headers"' not in entrypoint
    assert '"--forwarded-allow-ips=' not in entrypoint
