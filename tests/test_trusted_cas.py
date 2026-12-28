"""Trusted CA certificate parsing, TLS trust, service/API and outbound wiring."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import ssl
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import certifi
import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi import FastAPI
from fastapi.responses import Response
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.api import trusted_cas as trusted_cas_api
from app.api.error_handlers import register_exception_handlers
from app.api.trusted_cas import router as trusted_cas_router
from app.auth.api_tokens import TokenPrincipal
from app.auth.dependencies import CurrentUser, get_current_user
from app.core import tls as tls_module
from app.core import trusted_ca as trusted_ca_core
from app.core.errors import ConflictError, NotFoundError, ValidationFailedError
from app.core.tls import (
    build_ssl_context,
    loaded_ca_digest,
    reset_tls_context,
    set_custom_ca_context,
    tls_context_initialized,
    tls_verify,
)
from app.core.trusted_ca import (
    MAX_CERTIFICATES,
    MAX_CONTENT_BYTES,
    TrustedCAValidationError,
    bundle_digest,
    canonicalize_certificate,
)
from app.db import get_async_session
from app.models import TrustedCA
from app.services import trusted_cas as trusted_cas_service
from app.settings import settings

USER = CurrentUser(plex_user_id="operator-1", username="operator")


def _make_certificate(common_name: str = "Ampy3 Test CA") -> tuple[str, Any]:
    """Generate a throwaway self-signed CA certificate at test runtime."""
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Ampy3 Test"),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii"), key


def _private_key_pem(key: Any) -> str:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")


def _make_ca_and_server_cert(
    tmp_path: Any,
    *,
    dns_names: tuple[str, ...] = ("localhost", "lidarr.example.test"),
) -> tuple[str, Any, Any]:
    """Create a throwaway CA and a server leaf signed by it for TLS probes."""
    now = datetime.now(UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Ampy3 Test Root CA"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Ampy3 Test"),
        ]
    )
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_subject)
        .issuer_name(ca_subject)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    server_key = ec.generate_private_key(ec.SECP256R1())
    server_subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    san = [x509.DNSName(name) for name in dns_names]
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(server_subject)
        .issuer_name(ca_subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
            critical=False,
        )
        .sign(ca_key, hashes.SHA256())
    )
    cert_path = tmp_path / "server-cert.pem"
    key_path = tmp_path / "server-key.pem"
    cert_path.write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        server_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return ca_cert.public_bytes(serialization.Encoding.PEM).decode("ascii"), cert_path, key_path


async def _handle_tls_http(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await reader.readuntil(b"\r\n\r\n")
        body = b"<MediaContainer/>"
        response = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/xml\r\n"
            + f"Content-Length: {len(body)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + body
        )
        writer.write(response)
        await writer.drain()
    except asyncio.IncompleteReadError, ConnectionError, OSError, ssl.SSLError:
        pass
    finally:
        writer.close()
        with contextlib.suppress(Exception):
            await writer.wait_closed()


@contextlib.asynccontextmanager
async def _tls_http_server(tmp_path: Any) -> AsyncIterator[tuple[str, int]]:
    ca_pem, cert_path, key_path = _make_ca_and_server_cert(tmp_path)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    server = await asyncio.start_server(_handle_tls_http, "127.0.0.1", 0, ssl=server_ctx)
    try:
        port = server.sockets[0].getsockname()[1]
        yield ca_pem, port
    finally:
        server.close()
        await server.wait_closed()


def _request(method: str = "GET", path: str = "/api/v1/settings/trusted-cas", headers=None):
    state = type("State", (), {"configured": True})()
    return type(
        "Request",
        (),
        {
            "method": method,
            "url": type("Url", (), {"path": path})(),
            "cookies": {},
            "headers": headers or {},
            "client": None,
            "state": state,
            "app": type("App", (), {"state": state})(),
        },
    )()


async def _call_next(_request):  # noqa: ANN001, ANN202
    return Response(status_code=200)


@pytest.fixture(autouse=True)
def _clean_tls_context():
    reset_tls_context()
    yield
    reset_tls_context()


@pytest.fixture
def audit_events(monkeypatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []

    async def fake_log_event(event_type: str, summary: str, **kwargs: Any) -> None:
        events.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(trusted_cas_service, "log_event", fake_log_event)
    return events


# ── Core parsing / canonicalisation ─────────────────────────────


def test_canonicalize_single_multi_crlf_reorder_and_fingerprint() -> None:
    first, _ = _make_certificate("First CA")
    second, _ = _make_certificate("Second CA")

    single = canonicalize_certificate(first)
    assert single.certificate_count == 1
    assert single.canonical_pem.startswith("-----BEGIN CERTIFICATE-----\n")
    assert single.canonical_pem.endswith("-----END CERTIFICATE-----\n")
    assert single.fingerprint == hashlib.sha256(single.canonical_pem.encode("ascii")).hexdigest()

    # CRLF, surrounding whitespace and extra blank lines normalise to the same bundle.
    crlf = first.replace("\n", "\r\n")
    assert canonicalize_certificate(f"\n\n  {crlf}  \n").fingerprint == single.fingerprint

    # Order, duplicate blocks and formatting do not change bundle identity.
    combined = canonicalize_certificate(first + "\n" + second)
    reordered = canonicalize_certificate(second + "\r\n\r\n" + first + first)
    assert reordered.canonical_pem == combined.canonical_pem
    assert reordered.fingerprint == combined.fingerprint
    assert reordered.certificate_count == 2


def test_canonicalize_rejects_invalid_private_garbage_and_bounds() -> None:
    cert, key = _make_certificate()
    private = _private_key_pem(key)
    marker = "SUBMITTED-CONTENT-MARKER"

    cases = [
        ("", trusted_ca_core.EMPTY_MESSAGE),
        ("   \n\t", trusted_ca_core.EMPTY_MESSAGE),
        ("x" * (MAX_CONTENT_BYTES + 1), trusted_ca_core.TOO_LARGE_MESSAGE),
        (private, trusted_ca_core.PRIVATE_KEY_MESSAGE),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nAAAA\n-----END RSA PRIVATE KEY-----\n",
            trusted_ca_core.PRIVATE_KEY_MESSAGE,
        ),
        (
            "-----BEGIN EC PRIVATE KEY-----\nAAAA\n-----END EC PRIVATE KEY-----\n",
            trusted_ca_core.PRIVATE_KEY_MESSAGE,
        ),
        (
            "-----BEGIN ENCRYPTED PRIVATE KEY-----\nAAAA\n-----END ENCRYPTED PRIVATE KEY-----\n",
            trusted_ca_core.PRIVATE_KEY_MESSAGE,
        ),
        (
            "-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----\n",
            trusted_ca_core.PRIVATE_KEY_MESSAGE,
        ),
        (
            "-----BEGIN CERTIFICATE REQUEST-----\nAAAA\n-----END CERTIFICATE REQUEST-----\n",
            trusted_ca_core.INVALID_MESSAGE,
        ),
        (
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\nAAAA\n-----END PGP PUBLIC KEY BLOCK-----\n",
            trusted_ca_core.INVALID_MESSAGE,
        ),
        (f"garbage {marker}\n{cert}", trusted_ca_core.INVALID_MESSAGE),
        (f"{cert}trailing {marker}", trusted_ca_core.INVALID_MESSAGE),
        (cert.replace("-----END CERTIFICATE-----", ""), trusted_ca_core.INVALID_MESSAGE),
        (
            "-----BEGIN CERTIFICATE-----\nnot-base64!\n-----END CERTIFICATE-----\n",
            trusted_ca_core.INVALID_MESSAGE,
        ),
        (
            "-----BEGIN CERTIFICATE-----\n-----BEGIN CERTIFICATE-----\nAAAA\n"
            "-----END CERTIFICATE-----\n",
            trusted_ca_core.INVALID_MESSAGE,
        ),
    ]
    for content, expected in cases:
        with pytest.raises(TrustedCAValidationError) as excinfo:
            canonicalize_certificate(content)
        assert str(excinfo.value) == expected
        assert marker not in str(excinfo.value)
        if private not in content:
            assert "BEGIN PRIVATE KEY" not in str(excinfo.value)


def test_canonicalize_rejects_too_many_blocks() -> None:
    cert, _ = _make_certificate()
    content = "\n".join([cert] * (MAX_CERTIFICATES + 1))
    with pytest.raises(TrustedCAValidationError) as excinfo:
        canonicalize_certificate(content)
    assert str(excinfo.value) == trusted_ca_core.TOO_MANY_MESSAGE


def test_bundle_digest_is_order_independent() -> None:
    assert bundle_digest(["a", "b"]) == bundle_digest(["b", "a", "a"])
    assert bundle_digest([]) == hashlib.sha256(b"").hexdigest()


# ── TLS context ─────────────────────────────────────────────────


def test_build_ssl_context_includes_certifi_and_custom_ca() -> None:
    cert, _ = _make_certificate()
    assert build_ssl_context([]) is None
    context = build_ssl_context([cert])
    assert context is not None
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    custom_der = x509.load_pem_x509_certificate(cert.encode("ascii")).public_bytes(
        serialization.Encoding.DER
    )
    assert custom_der in context.get_ca_certs(binary_form=True)
    public_context = ssl.create_default_context(cafile=certifi.where())
    assert len(context.get_ca_certs()) >= len(public_context.get_ca_certs()) + 1


def test_tls_verify_defaults_true_swaps_atomically_and_never_false() -> None:
    cert, _ = _make_certificate()
    context = build_ssl_context([cert])
    assert tls_verify() is True
    set_custom_ca_context(context, digest=bundle_digest(["fp"]))
    assert tls_verify() is context
    assert tls_context_initialized() is True
    assert loaded_ca_digest() == bundle_digest(["fp"])
    reset_tls_context()
    assert tls_verify() is True
    assert tls_context_initialized() is False
    assert loaded_ca_digest() is None


def test_invalid_build_does_not_replace_existing_context() -> None:
    cert, _ = _make_certificate()
    context = build_ssl_context([cert])
    set_custom_ca_context(context)
    with pytest.raises(ssl.SSLError):
        build_ssl_context(["not a certificate"])
    assert tls_verify() is context


# ── Service CRUD / audit / refresh ──────────────────────────────


async def test_create_list_detail_delete_audit_and_context(session, audit_events, caplog) -> None:
    cert, _ = _make_certificate("Internal Lidarr CA")
    single = canonicalize_certificate(cert)

    created = await trusted_cas_service.create_trusted_ca(
        session, name="  Internal Lidarr CA  ", content=cert.replace("\n", "\r\n")
    )
    assert created.name == "Internal Lidarr CA"
    assert created.content == single.canonical_pem
    assert created.fingerprint == single.fingerprint
    assert isinstance(tls_verify(), ssl.SSLContext)
    assert loaded_ca_digest() == bundle_digest([single.fingerprint])

    listed = await trusted_cas_service.list_trusted_cas(session)
    assert [row.id for row in listed] == [created.id]
    got = await trusted_cas_service.get_trusted_ca(session, created.id)
    assert got.content == single.canonical_pem

    assert [event["event_type"] for event in audit_events] == ["settings.trusted_ca_created"]
    event = audit_events[0]
    assert event["resource_type"] == "trusted_ca"
    assert event["resource_id"] == str(created.id)
    assert event["details"] == {
        "ca_id": created.id,
        "name": created.name,
        "fingerprint": single.fingerprint,
    }
    dumped = json.dumps(audit_events, default=str)
    assert single.canonical_pem not in dumped
    assert "BEGIN CERTIFICATE" not in dumped
    assert single.canonical_pem not in caplog.text

    await trusted_cas_service.delete_trusted_ca(session, created.id)
    assert (await trusted_cas_service.list_trusted_cas(session)) == []
    # Last CA removed -> back to default public-root verification.
    assert tls_verify() is True
    assert loaded_ca_digest() == bundle_digest([])
    assert [event["event_type"] for event in audit_events] == [
        "settings.trusted_ca_created",
        "settings.trusted_ca_deleted",
    ]
    deleted_event = audit_events[1]
    assert deleted_event["details"] == {
        "ca_id": created.id,
        "name": "Internal Lidarr CA",
        "fingerprint": single.fingerprint,
    }
    assert single.canonical_pem not in json.dumps(audit_events, default=str)


async def test_create_duplicate_precheck_and_integrity_race(
    session, audit_events, monkeypatch
) -> None:
    cert, _ = _make_certificate("Duplicate CA")
    await trusted_cas_service.create_trusted_ca(session, name="First", content=cert)
    context_before = tls_verify()

    with pytest.raises(ConflictError) as excinfo:
        await trusted_cas_service.create_trusted_ca(
            session, name="Second", content="\n\n" + cert.replace("\n", "\r\n") + "\n\n"
        )
    assert excinfo.value.details == {"code": "trusted_ca_exists"}
    assert tls_verify() is context_before
    assert len(audit_events) == 1

    # Simulate a concurrent insert winning between the pre-check and commit.
    other_cert, _ = _make_certificate("Race CA")
    real_commit = session.commit
    commit_calls = {"count": 0}

    async def racing_commit():
        commit_calls["count"] += 1
        raise IntegrityError("INSERT", None, Exception("duplicate key"))

    monkeypatch.setattr(session, "commit", racing_commit)
    with pytest.raises(ConflictError) as race_exc:
        await trusted_cas_service.create_trusted_ca(session, name="Race", content=other_cert)
    assert race_exc.value.details == {"code": "trusted_ca_exists"}
    assert tls_verify() is context_before
    monkeypatch.setattr(session, "commit", real_commit)
    assert commit_calls["count"] == 1


async def test_create_validation_errors_never_echo_content_or_change_context(
    session, audit_events, monkeypatch
) -> None:
    cert, key = _make_certificate("Valid CA")
    await trusted_cas_service.create_trusted_ca(session, name="Valid", content=cert)
    context_before = tls_verify()

    private = _private_key_pem(key)
    with pytest.raises(ValidationFailedError) as excinfo:
        await trusted_cas_service.create_trusted_ca(session, name="Bad key", content=private)
    assert excinfo.value.details["content"] == trusted_ca_core.PRIVATE_KEY_MESSAGE
    assert private.splitlines()[1] not in json.dumps(excinfo.value.details)

    marker = "SECRET-CONTENT-MARKER"
    with pytest.raises(ValidationFailedError) as garbage_exc:
        await trusted_cas_service.create_trusted_ca(
            session, name="Garbage", content=f"{marker} not a certificate"
        )
    assert marker not in str(garbage_exc.value)
    assert marker not in json.dumps(garbage_exc.value.details)

    with pytest.raises(ValidationFailedError) as name_exc:
        await trusted_cas_service.create_trusted_ca(session, name="   ", content=cert)
    assert name_exc.value.details == {"name": "Name must not be blank"}

    # Build-before-commit failure leaves no row and the previous context active.
    second_cert, _ = _make_certificate("Second CA")

    def fail_build(_contents):
        raise RuntimeError("simulated ssl failure")

    monkeypatch.setattr(trusted_cas_service, "build_ssl_context", fail_build)
    with pytest.raises(ValidationFailedError) as build_exc:
        await trusted_cas_service.create_trusted_ca(session, name="Second", content=second_cert)
    assert build_exc.value.details["content"]
    monkeypatch.undo()
    assert tls_verify() is context_before
    rows = (await session.execute(select(TrustedCA))).scalars().all()
    assert [row.name for row in rows] == ["Valid"]
    assert len(audit_events) == 1


async def test_delete_not_found_and_multi_row_order(session, audit_events) -> None:
    with pytest.raises(NotFoundError):
        await trusted_cas_service.delete_trusted_ca(session, 999)
    with pytest.raises(NotFoundError):
        await trusted_cas_service.get_trusted_ca(session, 999)

    first, _ = _make_certificate("First CA")
    second, _ = _make_certificate("Second CA")
    await trusted_cas_service.create_trusted_ca(session, name="First", content=first)
    await trusted_cas_service.create_trusted_ca(session, name="Second", content=second)
    listed = await trusted_cas_service.list_trusted_cas(session)
    assert [row.name for row in listed] == ["Second", "First"]


async def test_refresh_malformed_row_falls_back_to_public_roots_and_digest_skip(
    session, caplog, monkeypatch
) -> None:
    cert, _ = _make_certificate("Valid CA")
    valid = canonicalize_certificate(cert)
    session.add(
        TrustedCA(
            name="Corrupt",
            content="not a certificate " + "CORRUPT-CONTENT-MARKER",
            fingerprint="f" * 64,
        )
    )
    await session.commit()
    caplog.set_level("WARNING")

    await trusted_cas_service.refresh_tls_context(session)
    assert tls_verify() is True
    assert "CORRUPT-CONTENT-MARKER" not in caplog.text
    assert tls_verify() is not False

    # A healthy bundle refreshes; an unchanged digest skips rebuilding.
    session.add(
        TrustedCA(name="Healthy", content=valid.canonical_pem, fingerprint=valid.fingerprint)
    )
    await session.commit()
    calls = {"count": 0}
    original_build = trusted_cas_service.build_ssl_context

    def counting_build(contents):
        calls["count"] += 1
        return original_build(contents)

    monkeypatch.setattr(trusted_cas_service, "build_ssl_context", counting_build)
    await trusted_cas_service.refresh_tls_context(session)
    # One failed custom-build attempt plus the public-only fallback build.
    assert calls["count"] == 2
    assert tls_verify() is True  # corrupt row still forces public-only fallback
    await trusted_cas_service.refresh_tls_context(session)
    assert calls["count"] == 2

    await session.delete(
        (await session.execute(select(TrustedCA).where(TrustedCA.name == "Corrupt"))).scalar_one()
    )
    await session.commit()
    await trusted_cas_service.refresh_tls_context(session)
    assert calls["count"] == 3
    assert isinstance(tls_verify(), ssl.SSLContext)


def test_sync_refresh_from_factory_fail_closed_on_query_error(sync_db_factory) -> None:
    cert, _ = _make_certificate("Worker CA")
    single = canonicalize_certificate(cert)
    with sync_db_factory() as db:
        db.add(
            TrustedCA(
                name="Worker CA", content=single.canonical_pem, fingerprint=single.fingerprint
            )
        )
        db.commit()

    trusted_cas_service.refresh_tls_context_sync(sync_db_factory)
    assert isinstance(tls_verify(), ssl.SSLContext)

    def broken_factory():
        raise RuntimeError("database offline")

    trusted_cas_service.refresh_tls_context_sync(broken_factory)
    assert tls_verify() is True


# ── API routes ──────────────────────────────────────────────────


def _api_app(session: Any, *, with_user: bool = True) -> FastAPI:
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(trusted_cas_router, prefix="/api/v1")

    async def _session_override():
        yield session

    app.dependency_overrides[get_async_session] = _session_override
    if with_user:
        app.dependency_overrides[get_current_user] = lambda: USER
    return app


async def test_api_crud_statuses_problem_details_and_no_content_echo(session, audit_events) -> None:
    app = _api_app(session)
    transport = httpx.ASGITransport(app=app)
    cert, _ = _make_certificate("API CA")
    single = canonicalize_certificate(cert)

    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        listed = await client.get("/api/v1/settings/trusted-cas")
        assert listed.status_code == 200
        assert listed.json() == []

        created = await client.post(
            "/api/v1/settings/trusted-cas",
            json={"name": " API CA ", "content": cert},
        )
        assert created.status_code == 201
        body = created.json()
        assert body["name"] == "API CA"
        assert body["fingerprint"] == single.fingerprint
        assert "content" not in body
        ca_id = body["id"]

        listed = await client.get("/api/v1/settings/trusted-cas")
        assert listed.status_code == 200
        assert [row["id"] for row in listed.json()] == [ca_id]
        assert "content" not in listed.json()[0]

        detail = await client.get(f"/api/v1/settings/trusted-cas/{ca_id}")
        assert detail.status_code == 200
        assert detail.json()["content"] == single.canonical_pem

        duplicate = await client.post(
            "/api/v1/settings/trusted-cas", json={"name": "Again", "content": cert}
        )
        assert duplicate.status_code == 409
        assert duplicate.headers["content-type"] == "application/problem+json"
        assert duplicate.json()["detail"] == "This certificate already exists"

        marker = "ECHO-MARKER-SHOULD-NOT-APPEAR"
        invalid = await client.post(
            "/api/v1/settings/trusted-cas",
            json={"name": "Bad", "content": f"{marker} not-a-cert"},
        )
        assert invalid.status_code == 422
        assert invalid.headers["content-type"] == "application/problem+json"
        assert invalid.json()["code"] == "validation_error"
        assert invalid.json()["errors"][0]["field"] == "content"
        assert marker not in invalid.text

        blank_name = await client.post(
            "/api/v1/settings/trusted-cas", json={"name": "   ", "content": cert}
        )
        assert blank_name.status_code == 422
        assert blank_name.json()["errors"][0]["field"] == "name"
        assert cert.splitlines()[1] not in blank_name.text

        missing = await client.get("/api/v1/settings/trusted-cas/999")
        assert missing.status_code == 404
        assert missing.headers["content-type"] == "application/problem+json"

        deleted = await client.delete(f"/api/v1/settings/trusted-cas/{ca_id}")
        assert deleted.status_code == 204
        assert deleted.content == b""

        missing_delete = await client.delete(f"/api/v1/settings/trusted-cas/{ca_id}")
        assert missing_delete.status_code == 404


async def test_api_route_requires_current_user(monkeypatch) -> None:
    monkeypatch.setattr(settings, "require_auth", True)
    app = _api_app(None, with_user=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/api/v1/settings/trusted-cas")
    assert response.status_code == 401


async def test_trusted_cas_routes_are_csrf_protected_and_bearer_forbidden(monkeypatch) -> None:
    from app import main

    monkeypatch.setattr(main, "log_security_event", AsyncMock())
    monkeypatch.setattr(settings, "secret_key", "k" * 32)
    monkeypatch.setattr(settings, "require_auth", True)

    # Mutating requests need CSRF even with a browser session.
    for method, path in (
        ("POST", "/api/v1/settings/trusted-cas"),
        ("DELETE", "/api/v1/settings/trusted-cas/1"),
    ):
        response = await main.session_middleware(_request(method=method, path=path), _call_next)
        assert response.status_code == 403
        assert json.loads(response.body)["code"] == "csrf_error"

    # Bearer tokens are forbidden for the whole settings family.
    principal = TokenPrincipal(
        id=7,
        owner_id="owner-1",
        name="cli",
        scopes=("read", "write"),
        expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    monkeypatch.setattr(main, "authenticate_bearer", AsyncMock(return_value=principal))
    for method in ("GET", "POST", "DELETE"):
        response = await main.session_middleware(
            _request(
                method=method,
                path="/api/v1/settings/trusted-cas",
                headers={"authorization": "Bearer amp_ok"},
            ),
            _call_next,
        )
        assert response.status_code == 403
        assert json.loads(response.body)["code"] == "scope_forbidden"


async def test_multi_replica_refresh_before_lidarr_operation(session, monkeypatch) -> None:
    cert, _ = _make_certificate("Replica CA")
    single = canonicalize_certificate(cert)
    session.add(
        TrustedCA(name="Replica CA", content=single.canonical_pem, fingerprint=single.fingerprint)
    )
    await session.commit()
    # This replica has not loaded the new row yet.
    reset_tls_context()
    assert tls_verify() is True

    captured: dict[str, Any] = {}

    from pydantic import BaseModel

    class FakeConfig(BaseModel):
        base_url: str

    class FakeLidarrIntegration:
        display_name = "Lidarr"
        scope = "global"
        config_model = FakeConfig
        sensitive_keys = frozenset()
        test_event = "connection_tested"

        @classmethod
        def validate_test_draft(cls, merged):
            return cls.config_model.model_validate(merged)

        @classmethod
        async def test_connection(cls, draft):
            captured["verify"] = tls_verify()
            return {"ok": True}

    from app.api import integrations as integrations_api
    from app.core.integrations.registry import IntegrationRegistry
    from app.schemas.integrations import IntegrationConnectionTestRequest

    original = IntegrationRegistry.get("lidarr")
    IntegrationRegistry.register("lidarr", FakeLidarrIntegration)  # type: ignore[arg-type]
    try:
        response = await integrations_api.test_connection(
            "lidarr",
            "__global__",
            body=IntegrationConnectionTestRequest(
                config={"base_url": "https://lidarr.example.test"}
            ),
            db=session,
            _user=USER,
        )
    finally:
        IntegrationRegistry.register("lidarr", original)
    assert response.ok is True
    assert isinstance(captured["verify"], ssl.SSLContext)
    assert tls_verify() is captured["verify"]


# ── Outbound client wiring ──────────────────────────────────────


async def test_oidc_plex_jellyfin_and_transport_use_custom_ca_context(monkeypatch) -> None:
    from app.auth import oidc
    from app.auth import plex as plex_auth
    from app.core.integrations.lidarr.transport import build_session
    from app.core.integrations.network import normalize_service_url
    from app.core.targets.jellyfin.client import JellyfinClient
    from app.core.targets.plex.client import PlexClient

    cert, _ = _make_certificate("Client CA")
    context = build_ssl_context([cert])
    assert context is not None
    set_custom_ca_context(context)

    # Authlib forwards verify to its httpx client.
    monkeypatch.setattr(oidc, "_make_transport", lambda: None)
    oidc_client = oidc._make_client(client_id="ampy3", redirect_uri="https://app.test/cb")
    try:
        assert oidc_client._transport._pool._ssl_context is context
    finally:
        await oidc_client.aclose()

    # Plex and Jellyfin server clients (public plex.tv auth calls stay default).
    plex_client = PlexClient("token", "https://plex.example.test")
    try:
        assert plex_client.client._transport._pool._ssl_context is context
    finally:
        await plex_client.close()

    jellyfin_client = JellyfinClient("key", "https://jellyfin.example.test", "user")
    try:
        assert jellyfin_client.client._transport._pool._ssl_context is context
    finally:
        await jellyfin_client.close()

    # Plex server machine-identifier probe passes verify; Plex.tv auth client
    # construction stays on default public roots.
    captured: dict[str, Any] = {}

    class FakeResp:
        status_code = 200
        headers = {}
        text = '<MediaContainer machineIdentifier="M1"></MediaContainer>'

        def raise_for_status(self):
            return None

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            captured.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url, headers=None):
            return FakeResp()

    with monkeypatch.context() as mp:
        mp.setattr(plex_auth.httpx, "AsyncClient", FakeAsyncClient)
        machine_id, error = await plex_auth.PlexAuthClient().fetch_machine_identifier(
            "https://plex.example.test:32400", "token"
        )
    assert (machine_id, error) == ("M1", None)
    assert captured["verify"] is context
    assert captured["follow_redirects"] is False

    # Lidarr hardened transport resolves tls_verify() at session build time and
    # applies it to the inner TLS transport while preserving hardening flags.
    session = build_session(normalize_service_url("https://lidarr.example.test:8686"))
    try:
        assert session.follow_redirects is False
        assert session.timeout.connect == 5.0
        assert session.timeout.read == 15.0
        assert session._transport.inner._pool._ssl_context is context
    finally:
        await session.aclose()

    # Explicit verify override also reaches the session transport.
    explicit = build_session(normalize_service_url("https://lidarr.example.test:8686"), verify=True)
    try:
        assert explicit._transport.inner._pool._ssl_context is not context
    finally:
        await explicit.aclose()


async def test_worker_startup_and_lidarr_task_refresh_tls(monkeypatch) -> None:
    from app.worker import app as worker_app
    from app.worker import integration_tasks, recovery

    calls: list[str] = []
    monkeypatch.setattr(worker_app, "_load_db_settings_overrides", lambda: False)
    monkeypatch.setattr(worker_app, "_validate_startup", lambda cfg: None)
    monkeypatch.setattr(worker_app, "setup_logging", lambda **kw: None)
    monkeypatch.setattr(recovery, "reap_orphaned_runs_safely", lambda: None)
    monkeypatch.setattr(
        trusted_cas_service,
        "refresh_tls_context_sync",
        lambda *a, **k: calls.append("worker"),
    )
    worker_app._on_worker_init()

    monkeypatch.setattr(integration_tasks, "_refresh_integration_config", lambda: None)
    monkeypatch.setattr(integration_tasks, "_refresh_tls_context", lambda: calls.append("task"))
    from app.services import lidarr_service

    monkeypatch.setattr(lidarr_service, "process_lidarr_add_run", lambda run_id: "done")
    result = integration_tasks.lidarr_add_task.run(1)
    assert result["status"] == "SUCCESS"
    assert calls == ["worker", "task"]


# ── Real TLS handshake / cached client / worker refresh ─────────


class _FakeCachedTarget:
    def __init__(self, target_id: str) -> None:
        self.target_id = target_id
        self.closed = False

    async def close(self) -> None:
        self.closed = True


async def test_real_tls_handshake_custom_ca_plain_and_guarded(tmp_path) -> None:
    from app.core.integrations.lidarr.transport import build_session
    from app.core.integrations.network import normalize_service_url

    async with _tls_http_server(tmp_path) as (ca_pem, port):
        context = build_ssl_context([ca_pem])
        assert context is not None
        url = f"https://localhost:{port}/"

        # Public-only roots reject the ephemeral CA.
        async with httpx.AsyncClient(verify=True) as client:
            with pytest.raises(httpx.ConnectError):
                await client.get(url)

        # Plain httpx accepts the same server when given the custom context.
        async with httpx.AsyncClient(verify=context) as client:
            response = await client.get(url)
            assert response.status_code == 200

        # tls_verify() feeds the custom context to plain httpx.
        reset_tls_context()
        set_custom_ca_context(context)
        async with httpx.AsyncClient(verify=tls_verify()) as client:
            response = await client.get(url)
            assert response.status_code == 200

        # GuardedAsyncTransport (Lidarr) also completes a real handshake with
        # the custom context and fails closed with public-only roots.
        base = normalize_service_url(f"https://lidarr.example.test:{port}")
        target_url = f"https://lidarr.example.test:{port}/api/v1/system/status"

        async with httpx.AsyncClient(verify=True) as public_client:
            with pytest.raises(httpx.ConnectError):
                await public_client.get(target_url)

        guarded = build_session(
            base,
            allow_private_network=True,
            resolver=lambda _: ["127.0.0.1"],
        )
        try:
            response = await guarded.get(target_url)
            assert response.status_code == 200
        finally:
            await guarded.aclose()

        reset_tls_context()
        public_guarded = build_session(
            base,
            allow_private_network=True,
            resolver=lambda _: ["127.0.0.1"],
        )
        try:
            with pytest.raises(httpx.ConnectError):
                await public_guarded.get(target_url)
        finally:
            await public_guarded.aclose()


async def test_cached_plex_jellyfin_clients_and_target_cache_follow_ca_add_delete(
    tmp_path, session, audit_events, monkeypatch
) -> None:
    from app.core.targets.jellyfin.client import JellyfinClient
    from app.core.targets.plex.client import PlexClient
    from app.services.target import TargetService

    instances: dict[str, Any] = {}
    monkeypatch.setattr(TargetService, "_instances", instances)

    async with _tls_http_server(tmp_path) as (ca_pem, port):
        reset_tls_context()
        base = f"https://localhost:{port}"
        plex = PlexClient("token", base)
        jellyfin = JellyfinClient("key", base, "user-1")
        try:
            # Materialise both clients before the CA exists: public roots reject.
            with pytest.raises(httpx.ConnectError):
                await plex.client.get("/library/sections")
            with pytest.raises(httpx.ConnectError):
                await jellyfin.client.get("/Users/user-1")

            old_plex_client = plex.client
            old_jellyfin_client = jellyfin.client
            cached_plex = _FakeCachedTarget("Plex")
            cached_jellyfin = _FakeCachedTarget("Jellyfin")
            instances.update({"Plex": cached_plex, "Jellyfin": cached_jellyfin})

            created = await trusted_cas_service.create_trusted_ca(
                session, name="Local Plex/Jellyfin CA", content=ca_pem
            )

            assert cached_plex.closed is True
            assert cached_jellyfin.closed is True
            assert instances == {}
            assert plex.client is not old_plex_client
            assert jellyfin.client is not old_jellyfin_client
            assert (await plex.client.get("/library/sections")).status_code == 200
            assert (await jellyfin.client.get("/Users/user-1")).status_code == 200

            cached_plex2 = _FakeCachedTarget("Plex")
            cached_jellyfin2 = _FakeCachedTarget("Jellyfin")
            instances.update({"Plex": cached_plex2, "Jellyfin": cached_jellyfin2})

            await trusted_cas_service.delete_trusted_ca(session, created.id)

            assert cached_plex2.closed is True
            assert cached_jellyfin2.closed is True
            assert instances == {}
            # Same long-lived client objects now fall back to public roots.
            with pytest.raises(httpx.ConnectError):
                await plex.client.get("/library/sections")
            with pytest.raises(httpx.ConnectError):
                await jellyfin.client.get("/Users/user-1")
        finally:
            instances.clear()
            await plex.close()
            await jellyfin.close()
            await asyncio.sleep(0)


async def test_delete_maps_stale_data_error_to_not_found(session_factory, audit_events) -> None:
    cert, _ = _make_certificate("Stale Delete CA")
    async with session_factory() as creator:
        created = await trusted_cas_service.create_trusted_ca(creator, name="Stale", content=cert)
        ca_id = created.id

    async with session_factory() as stale, session_factory() as janitor:
        # Load into stale's identity map, then let another session delete it.
        assert (await trusted_cas_service.get_trusted_ca(stale, ca_id)).id == ca_id
        await trusted_cas_service.delete_trusted_ca(janitor, ca_id)
        with pytest.raises(NotFoundError):
            await trusted_cas_service.delete_trusted_ca(stale, ca_id)

    deleted_events = [
        event for event in audit_events if event["event_type"] == "settings.trusted_ca_deleted"
    ]
    assert len(deleted_events) == 1


async def test_concurrent_ca_mutations_serialize_and_publish_committed_bundle(
    session_factory, audit_events
) -> None:
    first, _ = _make_certificate("Concurrent A")
    second, _ = _make_certificate("Concurrent B")
    fp_first = canonicalize_certificate(first).fingerprint
    fp_second = canonicalize_certificate(second).fingerprint

    async with session_factory() as s1, session_factory() as s2:
        created_a, created_b = await asyncio.gather(
            trusted_cas_service.create_trusted_ca(s1, name="A", content=first),
            trusted_cas_service.create_trusted_ca(s2, name="B", content=second),
        )
    async with session_factory() as check:
        rows = list((await check.execute(select(TrustedCA))).scalars().all())
    assert {row.fingerprint for row in rows} == {fp_first, fp_second}
    assert loaded_ca_digest() == bundle_digest([fp_first, fp_second])

    async with session_factory() as s1, session_factory() as s2:
        await asyncio.gather(
            trusted_cas_service.delete_trusted_ca(s1, created_a.id),
            trusted_cas_service.delete_trusted_ca(s2, created_b.id),
        )
    assert tls_verify() is True
    assert loaded_ca_digest() == bundle_digest(())

    async with session_factory() as seed:
        seeded = await trusted_cas_service.create_trusted_ca(seed, name="C", content=first)
    async with session_factory() as s1, session_factory() as s2:
        await asyncio.gather(
            trusted_cas_service.create_trusted_ca(s1, name="D", content=second),
            trusted_cas_service.delete_trusted_ca(s2, seeded.id),
        )
    async with session_factory() as check:
        rows = list((await check.execute(select(TrustedCA))).scalars().all())
    assert [row.fingerprint for row in rows] == [fp_second]
    assert loaded_ca_digest() == bundle_digest([fp_second])


async def test_refresh_tls_context_resets_targets_only_on_change(session, audit_events) -> None:
    from app.services.target import TargetService

    cert, _ = _make_certificate("Refresh Target CA")
    await trusted_cas_service.create_trusted_ca(session, name="Refresh", content=cert)
    assert isinstance(tls_verify(), ssl.SSLContext)

    plex = _FakeCachedTarget("Plex")
    jellyfin = _FakeCachedTarget("Jellyfin")
    TargetService._instances = {"Plex": plex, "Jellyfin": jellyfin}
    try:
        changed = await trusted_cas_service.refresh_tls_context_and_reset_targets(session)
        assert changed is False
        assert TargetService._instances == {"Plex": plex, "Jellyfin": jellyfin}
        assert plex.closed is False and jellyfin.closed is False

        other_cert, _ = _make_certificate("Other Replica CA")
        single = canonicalize_certificate(other_cert)
        session.add(
            TrustedCA(name="Other", content=single.canonical_pem, fingerprint=single.fingerprint)
        )
        await session.commit()

        changed = await trusted_cas_service.refresh_tls_context_and_reset_targets(session)
        assert changed is True
        assert TargetService._instances == {}
        assert plex.closed is True and jellyfin.closed is True
    finally:
        TargetService._instances = {}


async def test_target_service_operations_refresh_tls_before_use(monkeypatch) -> None:
    from app.core.errors import TargetNotConfiguredError
    from app.core.targets.plex import PlexTargetFactory
    from app.services import trusted_cas as trusted_cas_module
    from app.services.target import TargetService

    calls: list[str] = []

    async def fake_refresh(session=None, *, force=False):
        calls.append("refresh")
        return False

    monkeypatch.setattr(trusted_cas_module, "refresh_tls_context_and_reset_targets", fake_refresh)

    cached = _FakeCachedTarget("Plex")
    monkeypatch.setattr(TargetService, "_instances", {"Plex": cached})
    monkeypatch.setattr(TargetService, "_cached_fp", "fp")
    monkeypatch.setattr(TargetService, "_fp_last_checked", time.monotonic())
    monkeypatch.setattr("app.services.target._config_fingerprint", lambda: "fp")
    assert await TargetService.get_target_async("Plex") is cached
    assert calls == ["refresh"]

    async def fail_load(cls, overrides=None):
        raise TargetNotConfiguredError("missing target config")

    monkeypatch.setattr(PlexTargetFactory, "load_config", classmethod(fail_load))
    ok, error = await TargetService.test_target_connection("Plex", {})
    assert ok is False
    assert "missing target config" in (error or "")
    assert calls == ["refresh", "refresh"]


def test_worker_refresh_updates_tls_and_resets_plex_jellyfin_targets(
    sync_db_factory, monkeypatch
) -> None:
    import app.db as db_module
    from app.services.target import TargetService
    from app.worker import tasks

    cert, _ = _make_certificate("Worker Sync CA")
    single = canonicalize_certificate(cert)
    monkeypatch.setattr(db_module, "SessionLocal", sync_db_factory)
    reset_tls_context()
    with sync_db_factory() as db:
        db.add(
            TrustedCA(
                name="Worker Sync CA",
                content=single.canonical_pem,
                fingerprint=single.fingerprint,
            )
        )
        db.commit()

    tasks._reset_fingerprint_cache()
    monkeypatch.setattr(tasks, "_config_fingerprint", lambda: "fp-same")
    monkeypatch.setattr(TargetService, "_processed_fp", "fp-same")
    plex = _FakeCachedTarget("Plex")
    jellyfin = _FakeCachedTarget("Jellyfin")
    TargetService._instances = {"Plex": plex, "Jellyfin": jellyfin}
    try:
        tasks._refresh_config_if_changed()
        assert isinstance(tls_verify(), ssl.SSLContext)
        assert TargetService._instances == {}
        assert plex.closed is True and jellyfin.closed is True

        with sync_db_factory() as db:
            db.execute(delete(TrustedCA))
            db.commit()
        plex2 = _FakeCachedTarget("Plex")
        jellyfin2 = _FakeCachedTarget("Jellyfin")
        TargetService._instances = {"Plex": plex2, "Jellyfin": jellyfin2}

        tasks._refresh_config_if_changed()
        assert tls_verify() is True
        assert TargetService._instances == {}
        assert plex2.closed is True and jellyfin2.closed is True
    finally:
        TargetService._instances = {}
        tasks._reset_fingerprint_cache()


def test_sync_target_task_refreshes_tls_before_non_lidarr_pipeline(
    sync_db_factory, monkeypatch
) -> None:
    import app.db as db_module
    from app.services.target import TargetService
    from app.worker import tasks

    cert, _ = _make_certificate("Worker Plex Sync CA")
    single = canonicalize_certificate(cert)
    monkeypatch.setattr(db_module, "SessionLocal", sync_db_factory)
    with sync_db_factory() as db:
        db.add(
            TrustedCA(
                name="Worker Plex Sync CA",
                content=single.canonical_pem,
                fingerprint=single.fingerprint,
            )
        )
        db.commit()
    reset_tls_context()

    tasks._reset_fingerprint_cache()
    monkeypatch.setattr(tasks, "_config_fingerprint", lambda: "fp-same")
    monkeypatch.setattr(TargetService, "_processed_fp", "fp-same")
    cached = _FakeCachedTarget("Plex")
    TargetService._instances = {"Plex": cached}
    captured: dict[str, Any] = {}

    def fake_run_target(self, track_items):
        captured["tls"] = tls_verify()
        captured["instances"] = dict(TargetService._instances)
        return {"matched": 0, "failed": 0}

    monkeypatch.setattr(tasks, "register_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "unregister_sync_task", lambda *a, **k: None)
    monkeypatch.setattr(tasks, "log_event_sync", lambda *a, **k: None)
    monkeypatch.setattr(tasks.SyncPipeline, "run_target", fake_run_target)
    monkeypatch.setattr(tasks.integration_service, "after_sync_completed", lambda **kwargs: 1)
    try:
        result = tasks.sync_target_task.run(
            sync_id=42,
            target_id="Plex",
            track_items=[],
            user_id="operator-1",
        )
        assert result == {"status": "SUCCESS", "stats": {"matched": 0, "failed": 0}}
        assert isinstance(captured["tls"], ssl.SSLContext)
        assert captured["instances"] == {}
        assert cached.closed is True
    finally:
        TargetService._instances = {}
        tasks._reset_fingerprint_cache()
