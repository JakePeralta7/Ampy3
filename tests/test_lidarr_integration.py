"""Lidarr integration: framework global scope, adapter, gateway, preview/add flow."""

from __future__ import annotations

import asyncio
import json
import ssl
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api import integrations as integrations_api
from app.api.presenters.integrations import preview_out
from app.auth.dependencies import CurrentUser
from app.core.errors import (
    ConflictError,
    NotFoundError,
    UpstreamUnavailableError,
    ValidationFailedError,
)
from app.core.integrations import IntegrationRegistry
from app.core.integrations.base import GLOBAL_TARGET_ID, Capability
from app.core.integrations.grouping import make_artist_key
from app.core.integrations.lidarr import integration as lidarr_integration_module
from app.core.integrations.lidarr.config import LidarrConnectionConfig, LidarrProbeConfig
from app.core.integrations.lidarr.gateway import (
    LidarrGateway,
    LidarrGatewayError,
    classify_lidarr_exception,
)
from app.core.integrations.lidarr.integration import LidarrIntegration
from app.core.integrations.lidarr.matching import classify_lookup
from app.core.integrations.lidarr.transport import (
    GuardedAsyncTransport,
    RedirectBlockedError,
    build_session,
)
from app.core.integrations.network import (
    HostResolutionError,
    NetworkGuardError,
    normalize_service_url,
    resolve_host_addresses,
)
from app.models import (
    DispatchDelivery,
    IntegrationConnection,
    LidarrAddAttempt,
    LidarrAddRun,
    LidarrArtistAdd,
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    ScheduleTarget,
    SyncRun,
    UserSession,
)
from app.schemas.integrations import (
    IntegrationConnectionTestRequest,
    IntegrationConnectionUpdate,
    IntegrationPushRequest,
    IntegrationResolveRequest,
)
from app.services import crypto, integration_service, lidarr_cache, lidarr_service
from app.services.integration_domain import ArtistSelection
from app.services.valkey import ValkeyService

BASE_URL = "https://lidarr.example.test:8686"
PUBLIC_IP = "93.184.216.34"
API_KEY = "lidarr-super-secret-api-key-value"
NEW_KEY = "lidarr-replacement-api-key-value"
USER = CurrentUser(plex_user_id="operator-1", username="operator")
MBID_RADIOHEAD = "11111111-1111-4111-8111-111111111111"
MBID_NIRVANA_UK = "22222222-2222-4222-8222-222222222222"
MBID_NIRVANA_US = "33333333-3333-4333-8333-333333333333"
MBID_ARTIST_X = "44444444-4444-4444-8444-444444444444"
MBID_KNOWN = "55555555-5555-4555-8555-555555555555"


def _base_config(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "base_url": BASE_URL,
        "root_folder_path": "/music",
        "quality_profile_id": 2,
        "metadata_profile_id": 3,
        "monitor_option": "future",
        "search_for_missing_albums": False,
        "allow_private_network": False,
        "allow_insecure_http": False,
        "api_key": API_KEY,
    }
    values.update(overrides)
    return values


def _base_config_without_api_key(**overrides: Any) -> dict[str, Any]:
    values = _base_config(**overrides)
    values.pop("api_key", None)
    return values


# ── Registry / metadata / config ────────────────────────────────


def test_lidarr_registered_global_metadata_fields_and_capabilities() -> None:
    assert set(IntegrationRegistry.ids()) == {"dispatch", "lidarr"}
    assert LidarrIntegration.scope == "global"
    assert LidarrIntegration.display_name == "Lidarr"
    assert LidarrIntegration.sensitive_keys == frozenset({"api_key"})
    assert LidarrIntegration.capabilities == frozenset(
        {
            Capability.TEST_CONNECTION,
            Capability.MANUAL_PUSH,
            Capability.PREVIEW_PUSH,
        }
    )
    fields = {field["key"]: field for field in LidarrIntegration.config_fields()}
    assert list(fields) == [
        "base_url",
        "api_key",
        "root_folder_path",
        "quality_profile_id",
        "metadata_profile_id",
        "monitor_option",
        "search_for_missing_albums",
        "allow_private_network",
        "allow_insecure_http",
    ]
    assert "monitored" not in fields
    assert fields["api_key"]["secret"] is True
    assert fields["api_key"]["type"] == "password"
    assert fields["root_folder_path"]["options_source"] == "draft_test_root_folders"
    assert fields["root_folder_path"]["type"] == "select"
    assert fields["quality_profile_id"]["options_source"] == "draft_test_quality_profiles"
    assert fields["metadata_profile_id"]["options_source"] == "draft_test_metadata_profiles"
    assert fields["base_url"]["confirm_on_change"] is True
    assert fields["monitor_option"]["options"] == [
        "all",
        "future",
        "missing",
        "existing",
        "latest",
        "first",
        "none",
    ]
    assert fields["monitor_option"]["option_labels"]["future"] == "Future albums only"
    assert all(not {"value", "default", "current"} & set(field) for field in fields.values())


def test_lidarr_config_defaults_bounds_and_secret_safety() -> None:
    config = LidarrConnectionConfig(**_base_config(api_key=None))
    assert config.monitor_option == "future"
    assert config.search_for_missing_albums is False
    assert config.monitored is True
    assert config.api_key is None

    secret_config = LidarrConnectionConfig(**_base_config())
    assert API_KEY not in repr(secret_config)
    assert API_KEY not in secret_config.model_dump_json()
    assert secret_config.model_dump(mode="json")["api_key"] == "**********"

    with pytest.raises(ValidationError):
        LidarrConnectionConfig(**_base_config(root_folder_path=""))
    with pytest.raises(ValidationError):
        LidarrConnectionConfig(**_base_config(root_folder_path="   "))
    with pytest.raises(ValidationError):
        LidarrConnectionConfig(**_base_config(quality_profile_id=0))
    with pytest.raises(ValidationError):
        LidarrConnectionConfig(**_base_config(metadata_profile_id=0))
    with pytest.raises(ValidationError):
        LidarrConnectionConfig(**_base_config(monitor_option="unknown"))
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        LidarrConnectionConfig(**_base_config(password="nope"))
    assert LidarrConnectionConfig(**_base_config(monitored=False)).monitored is True
    # Secret input must not be echoed in the validation error summary.
    with pytest.raises(ValidationError) as excinfo:
        LidarrConnectionConfig(
            **_base_config(api_key="secret-should-not-echo", quality_profile_id=-1)
        )
    assert "secret-should-not-echo" not in str(excinfo.value)


def test_lidarr_config_url_rules_and_probe_subset() -> None:
    for url, kwargs in (
        ("lidarr.example.test", {}),
        ("http://lidarr.example.test:8686", {}),
        ("https://user:pass@lidarr.example.test", {}),
        ("https://lidarr.example.test?x=1", {}),
        ("https://lidarr.example.test/#frag", {}),
        ("https://lidarr.example.test/api/v2", {}),
        (" https://lidarr.example.test ", {}),
    ):
        with pytest.raises(ValidationError):
            LidarrConnectionConfig(**_base_config(base_url=url, **kwargs))

    insecure = LidarrConnectionConfig(
        **_base_config(
            base_url="http://localhost:8686", allow_insecure_http=True, allow_private_network=True
        )
    )
    assert insecure.base_url == "http://localhost:8686"
    stripped = normalize_service_url(
        "https://lidarr.example.test/lidarr/api/v1/", strip_api_v1=True
    )
    assert stripped.path_prefix == "/lidarr"

    # Draft tests only require URL/key/network flags; folders/profiles arrive from the test.
    probe = LidarrProbeConfig.model_validate(
        {"base_url": BASE_URL, "api_key": API_KEY, "root_folder_path": "/ignored"}
    )
    assert probe.api_key is not None and probe.api_key.get_secret_value() == API_KEY


# ── Network / SSRF / transport guardrails ───────────────────────


def test_network_guard_blocks_private_and_metadata_unless_opted_in() -> None:
    blocked = [
        ("localhost", ["127.0.0.1"]),
        ("127.0.0.1", []),
        ("10.0.0.5", []),
        ("169.254.169.254", []),
        ("metadata.google.internal", ["169.254.169.254"]),
        ("2130706433", []),  # non-canonical numeric IPv4
        ("public.example", ["93.184.216.34", "10.0.0.8"]),
        ("public.example", ["::ffff:10.0.0.1"]),
    ]
    for host, answers in blocked:
        resolver = lambda _name, answers=answers: answers  # noqa: E731
        with pytest.raises(NetworkGuardError):
            resolve_host_addresses(host, resolver=resolver)

    allowed = resolve_host_addresses("127.0.0.1", allow_private_network=True)
    assert allowed == ("127.0.0.1",)
    public = resolve_host_addresses("public.example", resolver=lambda _: [PUBLIC_IP])
    assert public == (PUBLIC_IP,)
    with pytest.raises(HostResolutionError):
        resolve_host_addresses("public.example", resolver=lambda _: [])


async def test_transport_pins_resolved_ip_preserves_host_and_blocks_redirects() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True}, request=request)

    session = build_session(
        normalize_service_url(BASE_URL),
        resolver=lambda _: [PUBLIC_IP],
        inner=httpx.MockTransport(handler),
    )
    try:
        assert session.follow_redirects is False
        assert session.timeout.connect == 5.0
        assert session.timeout.read == 15.0
        response = await session.get(f"{BASE_URL}/api/v1/system/status")
    finally:
        await session.aclose()
    assert response.status_code == 200
    assert len(seen) == 1
    assert seen[0].url.host == PUBLIC_IP
    assert seen[0].headers["host"] == "lidarr.example.test:8686"
    assert seen[0].extensions.get("sni_hostname") == "lidarr.example.test"

    calls: list[httpx.Request] = []

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"location": "https://evil.example/"}, request=request)

    redirect_session = build_session(
        normalize_service_url(BASE_URL),
        resolver=lambda _: [PUBLIC_IP],
        inner=httpx.MockTransport(redirect_handler),
    )
    try:
        with pytest.raises(RedirectBlockedError):
            await redirect_session.get(f"{BASE_URL}/api/v1/artist/lookup?term=x")
    finally:
        await redirect_session.aclose()
    assert len(calls) == 1
    assert isinstance(redirect_session._transport, GuardedAsyncTransport)


def test_transport_rejects_origin_and_path_escape() -> None:
    import asyncio

    base = normalize_service_url(f"{BASE_URL}/lidarr")
    transport = GuardedAsyncTransport(
        base,
        resolver=lambda _: [PUBLIC_IP],
        inner=httpx.MockTransport(lambda request: httpx.Response(200)),
    )
    with pytest.raises(NetworkGuardError):
        asyncio.run(transport.handle_async_request(httpx.Request("GET", "https://evil.example/x")))
    with pytest.raises(NetworkGuardError):
        asyncio.run(transport.handle_async_request(httpx.Request("GET", f"{BASE_URL}/other/path")))
    asyncio.run(transport.aclose())


async def test_build_session_propagates_custom_tls_context_and_keeps_hardening() -> None:
    from app.core.tls import reset_tls_context, set_custom_ca_context

    custom_context = ssl.create_default_context()
    reset_tls_context()
    set_custom_ca_context(custom_context)
    session = build_session(normalize_service_url(BASE_URL))
    try:
        assert session.follow_redirects is False
        assert session.timeout.connect == 5.0
        assert session.timeout.read == 15.0
        assert session.timeout.write == 10.0
        assert session.timeout.pool == 5.0
        assert isinstance(session._transport, GuardedAsyncTransport)
        assert session._transport.inner._pool._ssl_context is custom_context
    finally:
        await session.aclose()
        reset_tls_context()


async def test_explicit_verify_false_is_rejected() -> None:
    base = normalize_service_url(BASE_URL)
    with pytest.raises(ValueError, match="verification cannot be disabled"):
        GuardedAsyncTransport(base, resolver=lambda _: [PUBLIC_IP], verify=False)
    with pytest.raises(ValueError, match="verification cannot be disabled"):
        build_session(base, resolver=lambda _: [PUBLIC_IP], verify=False)
    config = LidarrConnectionConfig(**_base_config())
    with pytest.raises(LidarrGatewayError) as excinfo:
        LidarrGateway(config, API_KEY, verify=False)
    assert excinfo.value.code == "config_error"
    assert "verification cannot be disabled" in excinfo.value.message


async def test_gateway_probe_and_hardened_payload_against_fake_http() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/v1/system/status":
            return httpx.Response(
                200,
                json={"version": "3.1.6.4889", "instanceName": "Lidarr Home"},
                request=request,
            )
        if request.url.path == "/api/v1/rootfolder":
            return httpx.Response(
                200, json=[{"id": 1, "path": "/music", "name": "Music"}], request=request
            )
        if request.url.path == "/api/v1/qualityprofile":
            return httpx.Response(200, json=[{"id": 2, "name": "Any"}], request=request)
        if request.url.path == "/api/v1/metadataprofile":
            return httpx.Response(200, json=[{"id": 3, "name": "Standard"}], request=request)
        return httpx.Response(404, json={"message": "not found"}, request=request)

    config = LidarrConnectionConfig(**_base_config())
    async with LidarrGateway(
        config,
        API_KEY,
        resolver=lambda _: [PUBLIC_IP],
        inner_transport=httpx.MockTransport(handler),
    ) as gateway:
        metadata = await gateway.probe()

    assert metadata == {
        "server_version": "3.1.6.4889",
        "instance_name": "Lidarr Home",
        "root_folders": [{"value": "/music", "label": "/music", "detail": "Music"}],
        "quality_profiles": [{"value": "2", "label": "Any", "detail": None}],
        "metadata_profiles": [{"value": "3", "label": "Standard", "detail": None}],
    }
    assert [request.url.path for request in requests] == [
        "/api/v1/system/status",
        "/api/v1/rootfolder",
        "/api/v1/qualityprofile",
        "/api/v1/metadataprofile",
    ]
    for request in requests:
        assert request.url.host == PUBLIC_IP
        assert request.headers["host"] == "lidarr.example.test:8686"
        assert request.headers["x-api-key"] == API_KEY
        assert "apikey" not in request.url.params

    # Credential rejection, rate limit, server error, redirect and TLS mapping.
    for status, expected in (
        (401, "credential_rejected"),
        (429, "rate_limited"),
        (503, "transient_error"),
        (400, "config_error"),
        (404, "config_error"),
    ):

        def status_handler(request: httpx.Request, status: int = status) -> httpx.Response:
            return httpx.Response(status, json={"message": "nope"}, request=request)

        bad = LidarrConnectionConfig(**_base_config())
        with pytest.raises(LidarrGatewayError) as excinfo:
            async with LidarrGateway(
                bad,
                API_KEY,
                resolver=lambda _: [PUBLIC_IP],
                inner_transport=httpx.MockTransport(status_handler),
            ) as gateway:
                await gateway.probe()
        assert excinfo.value.code == expected
        assert API_KEY not in excinfo.value.message
        assert API_KEY not in str(excinfo.value)

    def redirect_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "/login"}, request=request)

    with pytest.raises(LidarrGatewayError) as redirect_exc:
        async with LidarrGateway(
            config,
            API_KEY,
            resolver=lambda _: [PUBLIC_IP],
            inner_transport=httpx.MockTransport(redirect_handler),
        ) as gateway:
            await gateway.probe()
    assert redirect_exc.value.code == "config_error"
    assert "redirect" in redirect_exc.value.message.lower()

    cert_error = LidarrGatewayError("transient_error", "placeholder")
    _ = cert_error
    try:
        try:
            raise ssl.SSLCertVerificationError("bad cert")
        except ssl.SSLCertVerificationError as inner:
            raise RuntimeError("wrapper") from inner
    except RuntimeError as outer:
        mapped = classify_lidarr_exception(outer, API_KEY)
    assert mapped.code == "config_error"
    assert "TLS certificate" in mapped.message


async def test_gateway_add_payload_is_sanitized_duplicate_400_and_uncertain_post() -> None:
    posts: list[dict[str, Any]] = []
    gets: list[httpx.Request] = []
    state = {"exists": False, "post_status": 201}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/artist":
            gets.append(request)
            if state["exists"]:
                return httpx.Response(
                    200,
                    json=[{"id": 9, "foreignArtistId": MBID_RADIOHEAD, "artistName": "Radiohead"}],
                    request=request,
                )
            return httpx.Response(200, json=[], request=request)
        if request.method == "POST" and request.url.path == "/api/v1/artist":
            posts.append(json.loads(request.content.decode()))
            status = state["post_status"]
            if status == 201:
                return httpx.Response(
                    201,
                    json={"id": 10, "foreignArtistId": MBID_RADIOHEAD, "artistName": "Radiohead"},
                    request=request,
                )
            if status == 400:
                return httpx.Response(
                    400,
                    json=[{"errorMessage": "This artist has already been added."}],
                    request=request,
                )
            if status == 500:
                return httpx.Response(500, json={"message": "metadata down"}, request=request)
            return httpx.Response(status, request=request)
        return httpx.Response(404, request=request)

    config = LidarrConnectionConfig(
        **_base_config(search_for_missing_albums=True, monitor_option="all")
    )
    async with LidarrGateway(
        config,
        API_KEY,
        resolver=lambda _: [PUBLIC_IP],
        inner_transport=httpx.MockTransport(handler),
    ) as gateway:
        assert await gateway.add_artist(MBID_RADIOHEAD, "Radiohead") == "added"
    assert posts == [
        {
            "foreignArtistId": MBID_RADIOHEAD,
            "artistName": "Radiohead",
            "rootFolderPath": "/music",
            "qualityProfileId": 2,
            "metadataProfileId": 3,
            "monitored": True,
            "addOptions": {"monitor": "all", "searchForMissingAlbums": True},
        }
    ]
    assert len(gets) == 1

    # Duplicate 400 maps to exists (also pre-check catches existing before POST).
    posts.clear()
    state.update(exists=False, post_status=400)
    async with LidarrGateway(
        config,
        API_KEY,
        resolver=lambda _: [PUBLIC_IP],
        inner_transport=httpx.MockTransport(handler),
    ) as gateway:
        assert await gateway.add_artist(MBID_RADIOHEAD, "Radiohead") == "exists"
    assert len(posts) == 1

    posts.clear()
    state.update(exists=True, post_status=201)
    async with LidarrGateway(
        config,
        API_KEY,
        resolver=lambda _: [PUBLIC_IP],
        inner_transport=httpx.MockTransport(handler),
    ) as gateway:
        assert await gateway.add_artist(MBID_RADIOHEAD, "Radiohead") == "exists"
    assert posts == []

    # A 5xx after POST is reconciled by re-reading the MBID; if present -> added.
    posts.clear()
    state.update(exists=False, post_status=500)
    re_read = {"count": 0}

    def uncertain_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            re_read["count"] += 1
            present = re_read["count"] >= 2
            body = (
                [{"id": 9, "foreignArtistId": MBID_RADIOHEAD, "artistName": "Radiohead"}]
                if present
                else []
            )
            return httpx.Response(200, json=body, request=request)
        posts.append(json.loads(request.content.decode()))
        return httpx.Response(500, json={"message": "boom"}, request=request)

    async with LidarrGateway(
        config,
        API_KEY,
        resolver=lambda _: [PUBLIC_IP],
        inner_transport=httpx.MockTransport(uncertain_handler),
    ) as gateway:
        assert await gateway.add_artist(MBID_RADIOHEAD, "Radiohead") == "added"
    assert len(posts) == 1

    # SSRF: a private resolver answer is refused before any HTTP request.
    called: list[httpx.Request] = []
    ssrf_config = LidarrConnectionConfig(**_base_config(base_url="https://private.example:8686"))
    with pytest.raises(LidarrGatewayError) as ssrf_exc:
        async with LidarrGateway(
            ssrf_config,
            API_KEY,
            resolver=lambda _: ["10.0.0.5"],
            inner_transport=httpx.MockTransport(
                lambda request: called.append(request) or httpx.Response(200)
            ),
        ) as gateway:
            await gateway.probe()
    assert ssrf_exc.value.code == "config_error"
    assert called == []
    assert API_KEY not in ssrf_exc.value.message


async def test_gateway_lists_existing_artist_musicbrainz_ids() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json=[
                {"id": 1, "foreignArtistId": MBID_RADIOHEAD},
                {"id": 2, "mbId": MBID_NIRVANA_UK},
                {"id": 3, "artistName": "Missing id"},
                {"id": 4, "foreignArtistId": "  "},
            ],
            request=request,
        )

    config = LidarrConnectionConfig(**_base_config())
    async with LidarrGateway(
        config,
        API_KEY,
        resolver=lambda _: [PUBLIC_IP],
        inner_transport=httpx.MockTransport(handler),
    ) as gateway:
        foreign_ids = await gateway.list_artist_foreign_ids()

    assert foreign_ids == frozenset({MBID_RADIOHEAD, MBID_NIRVANA_UK})
    assert len(requests) == 1
    assert requests[0].url.path == "/api/v1/artist"
    assert "mbId" not in requests[0].url.params
    assert requests[0].headers["x-api-key"] == API_KEY


# ── Pure matching ───────────────────────────────────────────────


def test_matching_classifies_ready_ambiguous_low_confidence_not_found_exists() -> None:
    ready = classify_lookup(
        "Radiohead",
        [{"foreign_artist_id": MBID_RADIOHEAD, "artist_name": "Radiohead", "in_lidarr": False}],
    )
    assert ready.state == "ready"
    assert ready.candidates[0].foreign_artist_id == MBID_RADIOHEAD

    ambiguous = classify_lookup(
        "Nirvana",
        [
            {"foreign_artist_id": MBID_NIRVANA_UK, "artist_name": "Nirvana"},
            {"foreign_artist_id": MBID_NIRVANA_US, "artist_name": "Nirvana"},
        ],
    )
    assert ambiguous.state == "ambiguous"
    assert {c.foreign_artist_id for c in ambiguous.candidates} == {
        MBID_NIRVANA_UK,
        MBID_NIRVANA_US,
    }

    low = classify_lookup(
        "Artist X",
        [{"foreign_artist_id": MBID_ARTIST_X, "artist_name": "Artist Y"}],
    )
    assert low.state == "low_confidence"
    assert "preview" not in (low.message or "").lower()

    none = classify_lookup("Nobody", [])
    assert none.state == "not_found"

    exists = classify_lookup(
        "Known Artist",
        [{"foreign_artist_id": MBID_KNOWN, "artist_name": "Known Artist", "in_lidarr": True}],
    )
    assert exists.state == "exists"


# ── Fixtures for API/service tests ──────────────────────────────


class FakeLidarrGateway:
    """Async-context gateway double with programmable lookup/add outcomes."""

    lookup_results: ClassVar[dict[str, list[dict[str, Any]]]] = {}
    existing_mbids: ClassVar[set[str]] = set()
    add_outcomes: ClassVar[dict[str, Any]] = {}
    add_calls: ClassVar[list[tuple[str, str]]] = []
    add_base_urls: ClassVar[list[str]] = []
    lookup_calls: ClassVar[list[str]] = []
    existing_list_calls: ClassVar[int] = 0
    last_api_key: ClassVar[str | None] = None

    def __init__(self, config: Any, api_key: str) -> None:
        self.config = config
        type(self).last_api_key = api_key

    async def __aenter__(self) -> FakeLidarrGateway:
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def probe(self) -> dict[str, Any]:
        return {
            "server_version": "3.1.6",
            "instance_name": "Test Lidarr",
            "root_folders": [{"value": "/music", "label": "/music", "detail": None}],
            "quality_profiles": [{"value": "2", "label": "Any", "detail": None}],
            "metadata_profiles": [{"value": "3", "label": "Standard", "detail": None}],
        }

    async def lookup_artist(self, term: str) -> list[dict[str, Any]]:
        type(self).lookup_calls.append(term)
        return list(type(self).lookup_results.get(term, []))

    async def list_artist_foreign_ids(self) -> frozenset[str]:
        type(self).existing_list_calls += 1
        return frozenset(type(self).existing_mbids)

    async def artist_exists(self, foreign_artist_id: str) -> bool:
        return foreign_artist_id in type(self).existing_mbids

    async def add_artist(self, foreign_artist_id: str, artist_name: str) -> str:
        type(self).add_calls.append((foreign_artist_id, artist_name))
        type(self).add_base_urls.append(str(self.config.base_url))
        outcome = type(self).add_outcomes.get(foreign_artist_id, "added")
        if isinstance(outcome, BaseException):
            raise outcome
        return str(outcome)

    @classmethod
    def reset(cls) -> None:
        cls.lookup_results = {}
        cls.existing_mbids = set()
        cls.add_outcomes = {}
        cls.add_calls = []
        cls.add_base_urls = []
        cls.lookup_calls = []
        cls.existing_list_calls = 0
        cls.last_api_key = None


class FakeListingValkey:
    """In-memory sync Valkey double for the Lidarr listing cache."""

    def __init__(self) -> None:
        self.store: dict[str, tuple[int, str]] = {}
        self.get_error: Exception | None = None
        self.set_error: Exception | None = None
        self.delete_error: Exception | None = None

    def get(self, key: str) -> str | None:
        if self.get_error is not None:
            raise self.get_error
        entry = self.store.get(key)
        return entry[1] if entry else None

    def setex(self, key: str, ttl: int, value: str) -> None:
        if self.set_error is not None:
            raise self.set_error
        self.store[key] = (ttl, value)

    def delete(self, key: str) -> int:
        if self.delete_error is not None:
            raise self.delete_error
        return 1 if self.store.pop(key, None) is not None else 0


@pytest.fixture(autouse=True)
def listing_cache(monkeypatch):
    instance = FakeListingValkey()
    monkeypatch.setattr(ValkeyService, "get_sync_instance", classmethod(lambda cls: instance))
    return instance


@pytest.fixture
def fake_gateway(monkeypatch):
    FakeLidarrGateway.reset()
    monkeypatch.setattr(lidarr_service, "LidarrGateway", FakeLidarrGateway)
    monkeypatch.setattr(lidarr_integration_module, "LidarrGateway", FakeLidarrGateway)
    return FakeLidarrGateway


@pytest.fixture
def audit_events(monkeypatch) -> list[dict]:
    events: list[dict] = []

    async def fake_log_event(event_type: str, summary: str, **kwargs) -> None:
        events.append({"event_type": event_type, "summary": summary, **kwargs})

    def fake_log_event_sync(event_type: str, summary: str, **kwargs) -> None:
        events.append({"event_type": event_type, "summary": summary, **kwargs})

    monkeypatch.setattr(integration_service, "log_event", fake_log_event)
    monkeypatch.setattr(integration_service, "log_event_sync", fake_log_event_sync)
    return events


@pytest.fixture
def enqueued_runs(monkeypatch) -> list[int]:
    ids: list[int] = []

    async def fake_enqueue(run_id: int, *, countdown: float | None = None) -> bool:
        ids.append(run_id)
        return True

    def fake_enqueue_sync(run_id: int, *, countdown: float | None = None) -> bool:
        ids.append(run_id)
        return True

    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run_async", fake_enqueue)
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", fake_enqueue_sync)
    return ids


async def _save_lidarr(
    session,
    *,
    config: dict[str, Any] | None = None,
    enabled: bool = True,
    expected: int | None = None,
):
    body = IntegrationConnectionUpdate(
        enabled=enabled,
        expected_revision=expected,
        config=_base_config() if config is None else config,
    )
    return await integration_service.save_connection(
        session,
        integration_id="lidarr",
        target_id=GLOBAL_TARGET_ID,
        body=body,
        if_match=None,
        actor_user_id=USER.plex_user_id,
    )


async def _seed_unmatched_tracks(session) -> None:
    now = datetime.now(UTC)
    session.add(
        UserSession(
            id="sess-1",
            plex_user_id=USER.plex_user_id,
            username="operator",
            plex_token="plex-token",
            expires_at=now + timedelta(days=1),
        )
    )
    sync = ScheduledPlaylistSync(
        user_id=USER.plex_user_id,
        source="deezer",
        source_url="https://www.deezer.com/playlist/1",
        target_playlist_name="Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=now + timedelta(days=1),
        last_synced_at=now,
    )
    session.add(sync)
    await session.flush()
    session.add(ScheduleTarget(sync_id=sync.id, target_id="Plex"))
    session.add(ScheduleTarget(sync_id=sync.id, target_id="Jellyfin"))
    tracks = [
        ("Radiohead", "Creep", "Pablo Honey", "t1"),
        ("Radiohead", "No Surprises", "OK Computer", "t2"),
        ("Nirvana", "Smells Like Teen Spirit", "Nevermind", "t3"),
        ("Artist X", "Song X", "Album X", "t4"),
        ("Nobody", "No Match", "Album N", "t5"),
        ("Known Artist", "Known Song", "Known Album", "t6"),
    ]
    for position, (artist, title, album, item_id) in enumerate(tracks, start=1):
        track = PlaylistTrack(
            sync_id=sync.id,
            position=position,
            source_title=title,
            source_artist=artist,
            source_album=album,
            source_duration_ms=180_000,
            item_id=item_id,
        )
        session.add(track)
        await session.flush()
        if artist == "Known Artist":
            session.add(
                PlaylistTrackTarget(
                    playlist_track_id=track.id,
                    target_id="Plex",
                    item_id="plex-known",
                    artist_name=artist,
                    title=title,
                )
            )
        elif artist == "Radiohead":
            # Matched for Plex but still unmatched for Jellyfin: a candidate.
            session.add(
                PlaylistTrackTarget(
                    playlist_track_id=track.id,
                    target_id="Plex",
                    item_id=f"plex-{item_id}",
                    artist_name=artist,
                    title=title,
                )
            )
    await session.commit()


def _configure_fake_preview(fake_gateway: type[FakeLidarrGateway]) -> None:
    fake_gateway.lookup_results = {
        "Radiohead": [
            {"foreign_artist_id": MBID_RADIOHEAD, "artist_name": "Radiohead", "in_lidarr": False}
        ],
        "Nirvana": [
            {"foreign_artist_id": MBID_NIRVANA_UK, "artist_name": "Nirvana"},
            {"foreign_artist_id": MBID_NIRVANA_US, "artist_name": "Nirvana"},
        ],
        "Artist X": [{"foreign_artist_id": MBID_ARTIST_X, "artist_name": "Artist Y"}],
        "Nobody": [],
        "Known Artist": [
            {"foreign_artist_id": MBID_KNOWN, "artist_name": "Known Artist", "in_lidarr": False}
        ],
    }
    fake_gateway.existing_mbids = {MBID_KNOWN}


# ── Metadata/API global scope/secret tests ──────────────────────


# ── Resolve tests ───────────────────────────────────────────────


async def test_resolve_by_mbid_returns_bounded_candidates_without_persisting(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    fake_gateway.existing_mbids = {MBID_RADIOHEAD}
    fake_gateway.lookup_results = {
        f"lidarr:{MBID_RADIOHEAD}": [
            {
                "foreign_artist_id": MBID_RADIOHEAD,
                "artist_name": "Radiohead",
                "disambiguation": "UK band",
            },
            {"foreign_artist_id": MBID_NIRVANA_US, "artist_name": "Radiohead-ish"},
        ]
    }
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    before = (row.revision, row.last_used_at, row.last_success_at, dict(row.config))

    response = await integrations_api.resolve_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        body=IntegrationResolveRequest(
            artist_key=make_artist_key("Radiohead"),
            foreign_artist_id=f"lidarr:{MBID_RADIOHEAD}",
        ),
        db=session,
        _user=USER,
    )

    assert response.artist_key == make_artist_key("Radiohead")
    assert len(response.candidates) == 2
    assert response.candidates[0].foreign_artist_id == MBID_RADIOHEAD
    assert response.candidates[0].artist_name == "Radiohead"
    assert response.candidates[0].disambiguation == "UK band"
    assert response.candidates[0].in_lidarr is True
    assert response.candidates[1].in_lidarr is False
    assert fake_gateway.lookup_calls == [f"lidarr:{MBID_RADIOHEAD}"]
    assert fake_gateway.existing_list_calls == 1

    assert (await session.execute(select(LidarrAddRun))).scalars().all() == []
    assert (await session.execute(select(LidarrArtistAdd))).scalars().all() == []
    await session.refresh(row)
    assert (row.revision, row.last_used_at, row.last_success_at) == before[:3]
    assert dict(row.config) == before[3]
    assert API_KEY not in response.model_dump_json()
    resolve_events = [e for e in audit_events if e["event_type"] == "integration.lidarr.resolved"]
    assert len(resolve_events) == 1
    assert resolve_events[0]["details"]["mode"] == "mbid"
    assert resolve_events[0]["details"]["candidate_count"] == 2
    assert API_KEY not in json.dumps(audit_events, default=str)


async def test_resolve_by_term_trims_bounds_and_uses_normal_lookup(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    fake_gateway.lookup_results = {
        "Radio head": [
            {"foreign_artist_id": f"00000000-0000-0000-0000-{i:012d}", "artist_name": f"Artist {i}"}
            for i in range(1, 8)
        ]
    }

    response = await integrations_api.resolve_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        body=IntegrationResolveRequest(
            artist_key=make_artist_key("Radiohead"),
            term="  Radio   head  ",
        ),
        db=session,
        _user=USER,
    )

    assert fake_gateway.lookup_calls == ["Radio head"]
    assert len(response.candidates) == 5  # bounded
    assert [c.artist_name for c in response.candidates] == [
        "Artist 1",
        "Artist 2",
        "Artist 3",
        "Artist 4",
        "Artist 5",
    ]


async def test_resolve_rejects_invalid_input_and_stale_artist(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)

    with pytest.raises(ValidationFailedError, match="exactly one"):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(artist_key=make_artist_key("Radiohead")),
            db=session,
            _user=USER,
        )

    with pytest.raises(ValidationFailedError, match="exactly one"):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(
                artist_key=make_artist_key("Radiohead"),
                foreign_artist_id=MBID_RADIOHEAD,
                term="Radiohead",
            ),
            db=session,
            _user=USER,
        )

    with pytest.raises(ValidationFailedError):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(
                artist_key=make_artist_key("Radiohead"), foreign_artist_id="not-a-uuid"
            ),
            db=session,
            _user=USER,
        )

    with pytest.raises(ValidationFailedError):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(artist_key=make_artist_key("Radiohead"), term="   "),
            db=session,
            _user=USER,
        )

    with pytest.raises(ValidationError):
        IntegrationResolveRequest(artist_key=make_artist_key("Radiohead"), term="x" * 121)

    with pytest.raises(ValidationFailedError, match="no longer an unmatched local artist"):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(artist_key="name:missing", term="Nobody"),
            db=session,
            _user=USER,
        )

    assert fake_gateway.lookup_calls == []
    assert fake_gateway.existing_list_calls == 0
    assert (await session.execute(select(LidarrAddRun))).scalars().all() == []


async def test_resolve_requires_enabled_keyed_non_circuit_open_connection(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)

    # not configured
    with pytest.raises(ConflictError):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(
                artist_key=make_artist_key("Radiohead"),
                term="Radiohead",
            ),
            db=session,
            _user=USER,
        )

    await _save_lidarr(session, enabled=False)
    with pytest.raises(ConflictError):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(
                artist_key=make_artist_key("Radiohead"),
                term="Radiohead",
            ),
            db=session,
            _user=USER,
        )

    # enabled but circuit open
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    row.enabled = True
    row.state = "circuit_open"
    row.last_error_code = "credential_rejected"
    await session.commit()

    with pytest.raises(ConflictError, match="API key"):
        await integrations_api.resolve_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationResolveRequest(
                artist_key=make_artist_key("Radiohead"),
                term="Radiohead",
            ),
            db=session,
            _user=USER,
        )

    assert fake_gateway.lookup_calls == []
    assert (await session.execute(select(LidarrAddRun))).scalars().all() == []


async def test_lidarr_mutating_routes_require_csrf(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    import app.main as main

    monkeypatch.setattr(main, "log_security_event", AsyncMock())
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        preview = await client.post(
            f"/api/v1/integrations/lidarr/connections/{GLOBAL_TARGET_ID}/preview"
        )
        push = await client.post(
            f"/api/v1/integrations/lidarr/connections/{GLOBAL_TARGET_ID}/push",
            json={"selection": []},
        )
        resolve = await client.post(
            f"/api/v1/integrations/lidarr/connections/{GLOBAL_TARGET_ID}/resolve",
            json={"artist_key": "name:test", "term": "Test"},
        )
    assert preview.status_code == 403
    assert "CSRF" in preview.json()["detail"]
    assert push.status_code == 403
    assert "CSRF" in push.json()["detail"]
    assert resolve.status_code == 403
    assert "CSRF" in resolve.json()["detail"]


async def test_list_integrations_metadata_includes_lidarr_scope(session) -> None:
    items = await integrations_api.list_integrations(_user=USER)
    lidarr = next(item for item in items if item.id == "lidarr")
    assert lidarr.scope == "global"
    assert lidarr.display_name == "Lidarr"
    assert "preview_push" in lidarr.capabilities
    keys = [field.key for field in lidarr.config_fields]
    assert "monitored" not in keys
    assert "api_key" in keys


async def test_global_connection_save_list_validation_and_secret_non_echo(
    session, audit_events, fake_gateway
) -> None:
    with pytest.raises(NotFoundError):
        await integration_service.save_connection(
            session,
            integration_id="lidarr",
            target_id="Plex",
            body=IntegrationConnectionUpdate(enabled=True, config=_base_config()),
            if_match=None,
            actor_user_id=USER.plex_user_id,
        )
    saved = await _save_lidarr(session)
    assert saved.target_id == GLOBAL_TARGET_ID
    assert saved.target_name == "All sync targets"
    assert saved.configured is True
    assert saved.enabled is True
    assert saved.secrets_set == {"api_key": True}
    assert saved.revision == 1
    rows = await integrations_api.list_connections("lidarr", db=session, _user=USER)
    assert len(rows) == 1
    assert rows[0].target_id == GLOBAL_TARGET_ID
    dumped = json.dumps(rows[0].model_dump(mode="json"))
    assert API_KEY not in dumped
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    assert "api_key" not in row.config
    assert API_KEY not in row.secrets["api_key"]
    assert crypto.decrypt_token(row.secrets["api_key"]) == API_KEY
    assert API_KEY not in json.dumps(audit_events, default=str)
    assert row.secrets["api_key"] not in json.dumps(audit_events, default=str)


async def test_draft_test_returns_options_persists_nothing_and_uses_stored_key(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _save_lidarr(session, enabled=True)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    original = (dict(row.config), dict(row.secrets), row.revision)

    # Draft probes only need URL/key/network flags: root/profiles can be blank.
    response = await integrations_api.test_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        body=IntegrationConnectionTestRequest(config={"base_url": BASE_URL}),
        db=session,
        _user=USER,
    )
    assert response.ok is True
    assert response.server_version == "3.1.6"
    assert response.instance_name == "Test Lidarr"
    assert [o.value for o in response.root_folders] == ["/music"]
    assert [o.value for o in response.quality_profiles] == ["2"]
    assert [o.value for o in response.metadata_profiles] == ["3"]
    assert fake_gateway.last_api_key == API_KEY
    assert API_KEY not in response.model_dump_json()
    assert [event["event_type"] for event in audit_events] == [
        "integration.lidarr.saved",
        "integration.lidarr.connection_tested",
    ]
    assert API_KEY not in json.dumps(audit_events, default=str)

    # Draft key wins; stored row is untouched.
    await integrations_api.test_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        body=IntegrationConnectionTestRequest(config={"api_key": "draft-secret-key"}),
        db=session,
        _user=USER,
    )
    assert fake_gateway.last_api_key == "draft-secret-key"
    await session.refresh(row)
    assert (dict(row.config), dict(row.secrets), row.revision) == original
    assert enqueued_runs == []


async def test_draft_test_failure_is_safe_and_never_echoes_key(session, fake_gateway) -> None:
    class FailingGateway(FakeLidarrGateway):
        async def __aenter__(self):
            raise LidarrGatewayError(
                "credential_rejected",
                "Lidarr rejected the API key (HTTP 401). Update the API key in Settings.",
            )

    lidarr_integration_module.LidarrGateway = FailingGateway  # type: ignore[misc]
    try:
        response = await integrations_api.test_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            body=IntegrationConnectionTestRequest(config=_base_config()),
            db=session,
            _user=USER,
        )
    finally:
        lidarr_integration_module.LidarrGateway = fake_gateway  # type: ignore[misc]
    assert response.ok is False
    assert response.error_code == "credential_rejected"
    assert API_KEY not in response.model_dump_json()


# ── Preview tests ───────────────────────────────────────────────


async def test_preview_classifies_candidates_without_persisting(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    _configure_fake_preview(fake_gateway)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    before = (row.revision, row.last_used_at, row.last_success_at, dict(row.config))

    response = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    by_name = {item.artist_display: item for item in response.items}
    assert by_name["Radiohead"].match_state == "ready"
    assert by_name["Radiohead"].track_count == 2
    assert by_name["Radiohead"].playlist_count == 1
    assert by_name["Radiohead"].candidates[0].foreign_artist_id == MBID_RADIOHEAD
    assert by_name["Nirvana"].match_state == "ambiguous"
    assert len(by_name["Nirvana"].candidates) == 2
    assert by_name["Artist X"].match_state == "low_confidence"
    assert "preview" not in (by_name["Artist X"].message or "").lower()
    assert by_name["Nobody"].match_state == "not_found"
    assert by_name["Known Artist"].match_state == "exists"
    assert by_name["Known Artist"].candidates[0].in_lidarr is True
    assert response.unmatched_count == 5
    assert response.already_in_lidarr_count == 1
    assert response.truncated is False
    assert response.offset == 0
    assert response.page_size == 20

    assert (await session.execute(select(LidarrAddRun))).scalars().all() == []
    assert (await session.execute(select(LidarrArtistAdd))).scalars().all() == []
    await session.refresh(row)
    assert (row.revision, row.last_used_at, row.last_success_at) == before[:3]
    assert dict(row.config) == before[3]
    assert API_KEY not in response.model_dump_json()
    preview_events = [e for e in audit_events if e["event_type"] == "integration.lidarr.previewed"]
    assert len(preview_events) == 1
    details = preview_events[0]["details"]
    assert details["unmatched_count"] == 5
    assert details["ready"] == 1
    assert details["offset"] == 0
    assert details["page_size"] == 20
    assert API_KEY not in json.dumps(audit_events, default=str)
    assert "Radiohead" not in json.dumps(details)

    stale = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER, offset=20
    )
    assert stale.offset == 0
    assert stale.page_size == 20
    assert len(stale.items) == 5
    assert stale.truncated is False


async def test_preview_filters_by_artist_name_and_returns_provenance_examples(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    _configure_fake_preview(fake_gateway)

    response = await integrations_api.preview_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        q="  RADIO  ",
    )

    assert [item.artist_display for item in response.items] == ["Radiohead"]
    assert response.q == "RADIO"
    assert response.unmatched_count == 5
    assert response.filtered_unmatched_count == 1
    assert response.offset == 0
    assert response.truncated is False
    # q is applied before lookup/classification: only the filtered artist is looked up.
    assert fake_gateway.lookup_calls == ["Radiohead"]
    assert fake_gateway.existing_list_calls == 1

    radiohead = response.items[0]
    assert radiohead.match_state == "ready"
    assert len(radiohead.examples) == 2
    assert radiohead.examples[0].track_title == "Creep"
    assert radiohead.examples[0].playlist_name == "Mix"
    assert radiohead.examples[0].sync_id is not None
    assert {example.track_title for example in radiohead.examples} == {"Creep", "No Surprises"}

    # Filter applies before paging/classification: no match returns empty page but keeps totals.
    empty = await integrations_api.preview_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        q="zzzz-no-match",
    )
    assert empty.items == []
    assert empty.unmatched_count == 5
    assert empty.filtered_unmatched_count == 0
    assert empty.q == "zzzz-no-match"
    assert empty.offset == 0
    assert fake_gateway.lookup_calls == ["Radiohead"]
    assert fake_gateway.existing_list_calls == 1

    # Stale offset is clamped within the filtered result set.
    clamped = await integrations_api.preview_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        q="a",
        offset=999,
    )
    assert clamped.unmatched_count == 5
    assert clamped.filtered_unmatched_count == 4  # Radiohead, Nirvana, Artist X, Known Artist
    assert clamped.q == "a"
    assert clamped.offset == 0
    assert len(clamped.items) == 4
    # Only filtered page artists are looked up; Radiohead was already cached.
    assert fake_gateway.lookup_calls == ["Radiohead", "Artist X", "Known Artist", "Nirvana"]
    assert fake_gateway.existing_list_calls == 1

    preview_events = [e for e in audit_events if e["event_type"] == "integration.lidarr.previewed"]
    assert preview_events[-1]["details"]["unmatched_count"] == 5
    assert preview_events[-1]["details"]["filtered_unmatched_count"] == 4
    assert "zzzz-no-match" not in json.dumps(preview_events[-1]["details"])

    # Whitespace-only q normalizes to no filter.
    unfiltered = await integrations_api.preview_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        q="   ",
    )
    assert unfiltered.q is None
    assert unfiltered.unmatched_count == 5
    assert unfiltered.filtered_unmatched_count == 5
    assert len(unfiltered.items) == 5
    # Remaining uncached artist ("Nobody") is now looked up too.
    assert fake_gateway.lookup_calls == [
        "Radiohead",
        "Artist X",
        "Known Artist",
        "Nirvana",
        "Nobody",
    ]
    assert fake_gateway.existing_list_calls == 1


async def test_preview_examples_are_deduped_and_capped_to_three(
    session, fake_gateway, enqueued_runs
) -> None:
    now = datetime.now(UTC)
    session.add(
        UserSession(
            id="sess-1",
            plex_user_id=USER.plex_user_id,
            username="operator",
            plex_token="plex-token",
            expires_at=now + timedelta(days=1),
        )
    )
    sync = ScheduledPlaylistSync(
        user_id=USER.plex_user_id,
        source="deezer",
        source_url="https://www.deezer.com/playlist/dup",
        target_playlist_name="Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=now + timedelta(days=1),
        last_synced_at=now,
    )
    session.add(sync)
    await session.flush()
    session.add(ScheduleTarget(sync_id=sync.id, target_id="Plex"))
    # duplicate title should dedupe by (sync,title,playlist)
    titles = ["T1", "T2", "T3", "T4", "T1"]
    for position, title in enumerate(titles, start=1):
        session.add(
            PlaylistTrack(
                sync_id=sync.id,
                position=position,
                source_title=title,
                source_artist="Artist Dedupe",
                source_album="Album",
                source_duration_ms=180_000,
                item_id=f"dup-{position}",
            )
        )
    await session.commit()
    await _save_lidarr(session)
    fake_gateway.lookup_results = {"Artist Dedupe": []}
    fake_gateway.existing_mbids = set()

    response = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )

    assert response.unmatched_count == 1
    item = response.items[0]
    assert item.artist_display == "Artist Dedupe"
    assert len(item.examples) == 3
    assert [example.track_title for example in item.examples] == ["T1", "T2", "T3"]
    assert all(example.playlist_name == "Mix" for example in item.examples)
    assert all(example.sync_id == sync.id for example in item.examples)


async def test_preview_caps_and_requires_enabled_configured_connection(
    session, fake_gateway, enqueued_runs
) -> None:
    # Unconfigured -> 409, zero outbound.
    with pytest.raises(ConflictError) as excinfo:
        await integrations_api.preview_connection(
            "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
        )
    assert excinfo.value.details["code"] == "connection_not_configured"
    assert fake_gateway.lookup_calls == []

    # Disabled -> 409, zero outbound.
    await _save_lidarr(session, enabled=False)
    with pytest.raises(ConflictError):
        await integrations_api.preview_connection(
            "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
        )
    assert fake_gateway.lookup_calls == []

    # Invalid target id -> 404, zero outbound.
    await _save_lidarr(session, enabled=True, expected=1)
    with pytest.raises(NotFoundError):
        await integrations_api.preview_connection("lidarr", "Plex", db=session, _user=USER)
    assert fake_gateway.lookup_calls == []


async def test_preview_truncates_to_twenty_and_reports_error(
    session, fake_gateway, audit_events, enqueued_runs, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "PREVIEW_LOOKUP_SPACING_SECONDS", 0.0)
    now = datetime.now(UTC)
    session.add(
        UserSession(
            id="sess-1",
            plex_user_id=USER.plex_user_id,
            username="operator",
            plex_token="plex-token",
            expires_at=now + timedelta(days=1),
        )
    )
    sync = ScheduledPlaylistSync(
        user_id=USER.plex_user_id,
        source="deezer",
        source_url="https://www.deezer.com/playlist/1",
        target_playlist_name="Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=now + timedelta(days=1),
    )
    session.add(sync)
    await session.flush()
    session.add(ScheduleTarget(sync_id=sync.id, target_id="Plex"))
    for position in range(1, 26):
        session.add(
            PlaylistTrack(
                sync_id=sync.id,
                position=position,
                source_title=f"Song {position}",
                source_artist=f"Artist {position:02d}",
                source_album="Album",
                source_duration_ms=1000,
                item_id=f"t{position}",
            )
        )
    await session.commit()
    await _save_lidarr(session)

    response = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    assert len(response.items) == 20
    assert response.unmatched_count == 25
    assert response.truncated is True
    assert response.offset == 0
    assert response.page_size == 20
    assert len(fake_gateway.lookup_calls) == 20
    assert fake_gateway.lookup_calls == sorted(fake_gateway.lookup_calls)

    second = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER, offset=20
    )
    assert len(second.items) == 5
    assert second.unmatched_count == 25
    assert second.truncated is False
    assert second.offset == 20
    assert second.page_size == 20
    assert len(fake_gateway.lookup_calls) == 25
    preview_details = [
        event["details"]
        for event in audit_events
        if event["event_type"] == "integration.lidarr.previewed"
    ]
    assert preview_details[0]["offset"] == 0
    assert preview_details[-1]["offset"] == 20
    assert preview_details[-1]["truncated"] is False

    clamped = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER, offset=999
    )
    assert clamped.offset == 20
    assert clamped.page_size == 20
    assert len(clamped.items) == 5
    assert clamped.truncated is False

    class FailingGateway(FakeLidarrGateway):
        async def lookup_artist(self, term: str) -> list[dict[str, Any]]:
            raise LidarrGatewayError("transient_error", "Lidarr could not be reached.")

    lidarr_service.LidarrGateway = FailingGateway  # type: ignore[misc]
    try:
        with pytest.raises(UpstreamUnavailableError, match="Lidarr could not be reached"):
            await integrations_api.preview_connection(
                "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER, refresh=True
            )
    finally:
        lidarr_service.LidarrGateway = fake_gateway  # type: ignore[misc]


async def test_preview_counts_and_selects_artists_beyond_first_100_unmatched_rows(
    session, fake_gateway, audit_events, enqueued_runs, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "PREVIEW_LOOKUP_SPACING_SECONDS", 0.0)
    now = datetime.now(UTC)
    session.add(
        UserSession(
            id="sess-count",
            plex_user_id=USER.plex_user_id,
            username="operator",
            plex_token="plex-token",
            expires_at=now + timedelta(days=1),
        )
    )
    old_sync = ScheduledPlaylistSync(
        user_id=USER.plex_user_id,
        source="deezer",
        source_url="https://www.deezer.com/playlist/old",
        target_playlist_name="Old Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=now + timedelta(days=1),
        last_synced_at=now,
    )
    session.add(old_sync)
    await session.flush()
    session.add(ScheduleTarget(sync_id=old_sync.id, target_id="Plex"))
    for position in range(1, 102):
        session.add(
            PlaylistTrack(
                sync_id=old_sync.id,
                position=position,
                source_title=f"Old Song {position:03d}",
                source_artist=f"Old Artist {position:03d}",
                source_album="Old Album",
                source_duration_ms=1000,
                item_id=f"old-{position}",
            )
        )
    new_sync = ScheduledPlaylistSync(
        user_id=USER.plex_user_id,
        source="youtube_music",
        source_url="https://music.youtube.com/playlist?list=new",
        target_playlist_name="New Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=now + timedelta(days=1),
        last_synced_at=now,
    )
    session.add(new_sync)
    await session.flush()
    session.add(ScheduleTarget(sync_id=new_sync.id, target_id="Plex"))
    session.add(
        PlaylistTrack(
            sync_id=new_sync.id,
            position=1,
            source_title="New Song",
            source_artist="Late Artist",
            source_album="New Album",
            source_duration_ms=1000,
            item_id="new-1",
        )
    )
    await session.commit()
    await _save_lidarr(session)

    grouping = await lidarr_service.load_unmatched_artist_groups(session)
    assert grouping.total_unmatched_entries == 102
    assert "Late Artist" in {group.artist_display for group in grouping.artists}

    response = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    assert response.unmatched_count == 102
    assert response.truncated is True
    assert len(response.items) == 20
    preview_events = [
        event for event in audit_events if event["event_type"] == "integration.lidarr.previewed"
    ]
    assert preview_events[-1]["details"]["unmatched_count"] == 102

    late_key = next(
        group.artist_key for group in grouping.artists if group.artist_display == "Late Artist"
    )
    accepted = await integrations_api.push_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        body=IntegrationPushRequest(
            selection=[
                {
                    "artist_key": late_key,
                    "foreign_artist_id": "66666666-6666-4666-8666-666666666666",
                }
            ]
        ),
    )
    assert accepted.delivery_id > 0
    assert enqueued_runs == [accepted.delivery_id]


async def test_preview_counts_playlists_and_sorts_before_paginating(
    session, fake_gateway, audit_events, enqueued_runs, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "PREVIEW_LOOKUP_SPACING_SECONDS", 0.0)
    await _seed_unmatched_tracks(session)
    now = datetime.now(UTC)
    second_sync = ScheduledPlaylistSync(
        user_id=USER.plex_user_id,
        source="deezer",
        source_url="https://www.deezer.com/playlist/2",
        target_playlist_name="Second Mix",
        schedule_interval="daily",
        is_active=True,
        next_sync_at=now + timedelta(days=1),
        last_synced_at=now,
    )
    session.add(second_sync)
    await session.flush()
    session.add(ScheduleTarget(sync_id=second_sync.id, target_id="Plex"))
    for position, (artist, title, album, item_id) in enumerate(
        [
            ("Radiohead", "Creep", "Pablo Honey", "t1"),
            ("Nirvana", "Smells Like Teen Spirit", "Nevermind", "t3"),
            ("Artist X", "Song X 2", "Album X", "t4b"),
            ("Known Artist", "Known Song", "Known Album", "t6"),
        ],
        start=1,
    ):
        session.add(
            PlaylistTrack(
                sync_id=second_sync.id,
                position=position,
                source_title=title,
                source_artist=artist,
                source_album=album,
                source_duration_ms=180_000,
                item_id=item_id,
            )
        )
    await session.commit()
    await _save_lidarr(session)
    _configure_fake_preview(fake_gateway)

    by_artist = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    assert [item.artist_display for item in by_artist.items] == [
        "Artist X",
        "Known Artist",
        "Nirvana",
        "Nobody",
        "Radiohead",
    ]
    counts = {
        item.artist_display: (item.track_count, item.playlist_count) for item in by_artist.items
    }
    assert counts == {
        "Artist X": (2, 2),
        "Known Artist": (1, 2),
        "Nirvana": (1, 2),
        "Nobody": (1, 1),
        "Radiohead": (2, 2),
    }

    tracks_desc = await integrations_api.preview_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        sort_by="tracks",
        sort_order="desc",
    )
    assert [item.artist_display for item in tracks_desc.items] == [
        "Artist X",
        "Radiohead",
        "Known Artist",
        "Nirvana",
        "Nobody",
    ]
    assert [item.track_count for item in tracks_desc.items] == [2, 2, 1, 1, 1]

    playlists_desc = await integrations_api.preview_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        sort_by="playlists",
        sort_order="desc",
    )
    assert [item.artist_display for item in playlists_desc.items] == [
        "Artist X",
        "Known Artist",
        "Nirvana",
        "Radiohead",
        "Nobody",
    ]
    assert [item.playlist_count for item in playlists_desc.items] == [2, 2, 2, 2, 1]


async def test_preview_caches_lidarr_lookups_and_refresh_bypasses(
    session, fake_gateway, audit_events, enqueued_runs, listing_cache, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "PREVIEW_LOOKUP_SPACING_SECONDS", 0.0)
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    _configure_fake_preview(fake_gateway)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()

    first = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    assert len(fake_gateway.lookup_calls) == 5
    assert fake_gateway.existing_list_calls == 1

    cached = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    assert cached.model_dump() == first.model_dump()
    assert len(fake_gateway.lookup_calls) == 5
    assert fake_gateway.existing_list_calls == 1

    existing_key = lidarr_cache.existing_artist_ids_cache_key(row.id, row.revision)
    assert listing_cache.store[existing_key][0] == (
        lidarr_cache.EXISTING_ARTIST_IDS_CACHE_TTL_SECONDS
    )
    radiohead = next(item for item in first.items if item.artist_display == "Radiohead")
    lookup_key = lidarr_cache.lookup_cache_key(row.id, row.revision, radiohead.artist_key)
    assert listing_cache.store[lookup_key][0] == lidarr_cache.LOOKUP_CACHE_TTL_SECONDS
    assert all(API_KEY not in payload for _ttl, payload in listing_cache.store.values())

    refreshed = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER, refresh=True
    )
    assert refreshed.model_dump() == first.model_dump()
    assert len(fake_gateway.lookup_calls) == 10
    assert fake_gateway.existing_list_calls == 2


async def test_preview_cache_failures_are_fail_open(
    session, fake_gateway, audit_events, enqueued_runs, listing_cache, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "PREVIEW_LOOKUP_SPACING_SECONDS", 0.0)
    listing_cache.get_error = ConnectionError("valkey down")
    listing_cache.set_error = ConnectionError("valkey down")
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    _configure_fake_preview(fake_gateway)

    response = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    assert response.unmatched_count == 5
    assert len(fake_gateway.lookup_calls) == 5
    assert fake_gateway.existing_list_calls == 1


async def test_preview_slow_cache_is_bounded_and_fail_open(
    session, fake_gateway, audit_events, enqueued_runs, listing_cache, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "PREVIEW_LOOKUP_SPACING_SECONDS", 0.0)
    monkeypatch.setattr(lidarr_cache, "CACHE_OPERATION_TIMEOUT_SECONDS", 0.02)
    entered = threading.Event()
    finished = threading.Event()
    release = threading.Event()

    def blocking_get(_key: str) -> str | None:
        entered.set()
        release.wait()
        finished.set()
        return None

    def blocking_setex(_key: str, _ttl: int, _value: str) -> None:
        entered.set()
        release.wait()
        finished.set()

    monkeypatch.setattr(listing_cache, "get", blocking_get)
    monkeypatch.setattr(listing_cache, "setex", blocking_setex)
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    _configure_fake_preview(fake_gateway)

    try:
        # The bounded cache timeout must let the preview return while the
        # blocked cache worker is still parked; if the timeout is removed or
        # raised for any leg, wait_for fails this test fast instead of letting
        # a worker-side timer mask the missing bound.
        response = await asyncio.wait_for(
            integrations_api.preview_connection("lidarr", GLOBAL_TARGET_ID, db=session, _user=USER),
            timeout=1.0,
        )
        assert entered.wait(timeout=1.0)
        assert not finished.is_set()
    finally:
        release.set()

    assert response.unmatched_count == 5
    assert len(fake_gateway.lookup_calls) == 5
    assert fake_gateway.existing_list_calls == 1


# ── Push validation / worker tests ──────────────────────────────


async def test_push_selection_validates_and_enqueues_run(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    _configure_fake_preview(fake_gateway)
    preview = await integrations_api.preview_connection(
        "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
    )
    radiohead_key = next(i.artist_key for i in preview.items if i.artist_display == "Radiohead")

    with pytest.raises(ValidationFailedError):
        await integrations_api.push_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            db=session,
            _user=USER,
            body=IntegrationPushRequest(selection=[]),
        )
    with pytest.raises(ValidationFailedError):
        await integrations_api.push_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            db=session,
            _user=USER,
            body=IntegrationPushRequest(
                selection=[{"artist_key": "unknown", "foreign_artist_id": MBID_RADIOHEAD}]
            ),
        )
    with pytest.raises(ValidationFailedError):
        await integrations_api.push_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            db=session,
            _user=USER,
            body=IntegrationPushRequest(
                selection=[{"artist_key": radiohead_key, "foreign_artist_id": "not-a-uuid"}]
            ),
        )

    accepted = await integrations_api.push_connection(
        "lidarr",
        GLOBAL_TARGET_ID,
        db=session,
        _user=USER,
        body=IntegrationPushRequest(
            selection=[
                {"artist_key": radiohead_key, "foreign_artist_id": MBID_RADIOHEAD},
            ]
        ),
    )
    assert accepted.delivery_id > 0
    assert accepted.correlation_id
    run = await session.get(LidarrAddRun, accepted.delivery_id)
    assert run is not None
    assert run.state == "pending"
    assert run.payload["items"][0]["foreign_artist_id"] == MBID_RADIOHEAD
    assert API_KEY not in json.dumps(run.payload)
    assert fake_gateway.add_calls == []
    assert enqueued_runs == [run.id]

    # One open run per connection.
    with pytest.raises(ConflictError) as running_exc:
        await integrations_api.push_connection(
            "lidarr",
            GLOBAL_TARGET_ID,
            db=session,
            _user=USER,
            body=IntegrationPushRequest(
                selection=[{"artist_key": radiohead_key, "foreign_artist_id": MBID_RADIOHEAD}]
            ),
        )
    assert running_exc.value.details["code"] == "lidarr_run_in_progress"


def _seed_sync_connection(
    sync_db_factory,
    *,
    enabled: bool = True,
    state: str = "ok",
    api_key: str | None = API_KEY,
    config: dict[str, Any] | None = None,
) -> int:
    with sync_db_factory() as db:
        connection = IntegrationConnection(
            integration_id="lidarr",
            target_id=GLOBAL_TARGET_ID,
            enabled=enabled,
            auto_push=False,
            config=_base_config(api_key=None) if config is None else config,
            secrets={"api_key": crypto.encrypt_token(api_key)} if api_key else {},
            revision=1,
            state=state,
            created_by=USER.plex_user_id,
        )
        db.add(connection)
        db.commit()
        return connection.id


def _seed_run(
    sync_db_factory,
    connection_id: int,
    items: list[dict[str, str]],
    *,
    state: str = "pending",
    attempts: int = 0,
) -> int:
    with sync_db_factory() as db:
        run = LidarrAddRun(
            connection_id=connection_id,
            correlation_id=str(uuid.uuid4()),
            state=state,
            payload={"connection_id": connection_id, "target_id": GLOBAL_TARGET_ID, "items": items},
            counts={},
            skipped={},
            attempts=attempts,
        )
        db.add(run)
        db.commit()
        return run.id


def test_worker_adds_artists_idempotently_and_audits_without_secrets(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    items = [
        {
            "artist_key": "artist:radiohead",
            "artist_display": "Radiohead",
            "foreign_artist_id": MBID_RADIOHEAD,
        },
        {
            "artist_key": "artist:nirvana",
            "artist_display": "Nirvana",
            "foreign_artist_id": MBID_NIRVANA_UK,
        },
    ]
    run_id = _seed_run(sync_db_factory, connection_id, items)
    fake_gateway.add_outcomes = {MBID_RADIOHEAD: "added", MBID_NIRVANA_UK: "exists"}

    outcome = lidarr_service.process_lidarr_add_run(
        run_id, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway, sleep=lambda _: None
    )
    assert outcome == "done"
    assert fake_gateway.add_calls == [
        (MBID_RADIOHEAD, "Radiohead"),
        (MBID_NIRVANA_UK, "Nirvana"),
    ]
    assert fake_gateway.last_api_key == API_KEY
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run is not None
        assert run.state == "done"
        assert run.counts["added"] == 1
        assert run.counts["existing"] == 1
        assert run.counts["failed"] == 0
        rows = db.execute(select(LidarrArtistAdd)).scalars().all()
        assert {row.foreign_artist_id for row in rows} == {MBID_RADIOHEAD, MBID_NIRVANA_UK}
        assert {row.state for row in rows} == {"added", "exists"}
        connection = db.get(IntegrationConnection, connection_id)
        assert connection is not None
        assert connection.last_error_code is None
        assert connection.last_success_at is not None
        assert connection.revision == 1

    event_types = [e["event_type"] for e in audit_events]
    assert "integration.lidarr.artist_added" in event_types
    assert "integration.lidarr.artist_exists" in event_types
    dumped = json.dumps(audit_events, default=str)
    assert API_KEY not in dumped
    assert "Radiohead" not in dumped

    # Idempotency: a later run selecting the same MBID makes no outbound call.
    fake_gateway.add_calls.clear()
    run2 = _seed_run(sync_db_factory, connection_id, [items[0]])
    outcome2 = lidarr_service.process_lidarr_add_run(
        run2, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway, sleep=lambda _: None
    )
    assert outcome2 == "done"
    assert fake_gateway.add_calls == []
    assert any(
        e["event_type"] == "integration.lidarr.artist_exists" and e["details"]["run_id"] == run2
        for e in audit_events
    )


def test_worker_add_invalidates_cached_lidarr_artist_ids(
    sync_db_factory, audit_events, fake_gateway, listing_cache
) -> None:
    connection_id = _seed_sync_connection(sync_db_factory)
    cache_key = lidarr_cache.existing_artist_ids_cache_key(connection_id, 1)
    listing_cache.store[cache_key] = (
        lidarr_cache.EXISTING_ARTIST_IDS_CACHE_TTL_SECONDS,
        "[]",
    )
    run_id = _seed_run(
        sync_db_factory,
        connection_id,
        [
            {
                "artist_key": "artist:radiohead",
                "artist_display": "Radiohead",
                "foreign_artist_id": MBID_RADIOHEAD,
            }
        ],
    )

    outcome = lidarr_service.process_lidarr_add_run(
        run_id, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway, sleep=lambda _: None
    )

    assert outcome == "done"
    assert cache_key not in listing_cache.store


def test_worker_transient_retries_bounded_then_succeeds(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    enqueued: list[tuple[int, float | None]] = []
    monkeypatch.setattr(
        lidarr_service,
        "_enqueue_lidarr_run",
        lambda run_id, countdown=None: enqueued.append((run_id, countdown)) or True,
    )
    connection_id = _seed_sync_connection(sync_db_factory)
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    fake_gateway.add_outcomes = {
        MBID_RADIOHEAD: LidarrGatewayError("transient_error", "Lidarr could not be reached.")
    }
    clock = [datetime(2026, 12, 28, 12, 0, tzinfo=UTC)]

    outcome = lidarr_service.process_lidarr_add_run(
        run_id,
        session_factory=sync_db_factory,
        gateway_cls=FakeLidarrGateway,
        now=lambda: clock[0],
        sleep=lambda _: None,
    )
    assert outcome == "pending_retry"
    assert enqueued and enqueued[0][0] == run_id and enqueued[0][1] == 60.0
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run.state == "pending"
        assert run.attempts == 1
        assert run.next_attempt_at is not None

    # Not due yet -> skipped_not_due, zero outbound.
    fake_gateway.add_calls.clear()
    assert (
        lidarr_service.process_lidarr_add_run(
            run_id,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            now=lambda: clock[0],
            sleep=lambda _: None,
        )
        == "skipped_not_due"
    )
    assert fake_gateway.add_calls == []

    # Second transient failure -> pending again; third attempt succeeds.
    clock[0] += timedelta(seconds=120)
    assert (
        lidarr_service.process_lidarr_add_run(
            run_id,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            now=lambda: clock[0],
            sleep=lambda _: None,
        )
        == "pending_retry"
    )
    fake_gateway.add_outcomes[MBID_RADIOHEAD] = "added"
    clock[0] += timedelta(seconds=600)
    outcome = lidarr_service.process_lidarr_add_run(
        run_id,
        session_factory=sync_db_factory,
        gateway_cls=FakeLidarrGateway,
        now=lambda: clock[0],
        sleep=lambda _: None,
    )
    assert outcome == "done"
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run.state == "done"
        assert run.counts["added"] == 1
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.state == "added"
        assert row.attempts == 3


def test_worker_permanent_failure_and_caps(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    fake_gateway.add_outcomes = {
        MBID_RADIOHEAD: LidarrGatewayError("validation_failed", "Lidarr rejected the payload.")
    }
    outcome = lidarr_service.process_lidarr_add_run(
        run_id, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway, sleep=lambda _: None
    )
    assert outcome == "failed"
    with sync_db_factory() as db:
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.state == "failed"
        assert row.last_error_code == "validation_failed"
        run = db.get(LidarrAddRun, run_id)
        assert run.state == "failed"
        assert run.counts["failed"] == 1

    # Daily cap: 50 attempts already made today -> new item skipped, zero outbound.
    fake_gateway.add_calls.clear()
    cap_connection = connection_id
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    with sync_db_factory() as db:
        for index in range(50):
            db.add(
                LidarrArtistAdd(
                    connection_id=cap_connection,
                    artist_key=f"artist:{index}",
                    artist_display=f"Artist {index}",
                    foreign_artist_id=str(uuid.uuid4()),
                    state="added",
                    attempts=1,
                    updated_at=now,
                )
            )
        db.commit()
    cap_item = {
        "artist_key": "artist:cap",
        "artist_display": "Cap Artist",
        "foreign_artist_id": "66666666-6666-4666-8666-666666666666",
    }
    cap_run = _seed_run(sync_db_factory, cap_connection, [cap_item])
    outcome = lidarr_service.process_lidarr_add_run(
        cap_run,
        session_factory=sync_db_factory,
        gateway_cls=FakeLidarrGateway,
        now=lambda: now,
        sleep=lambda _: None,
    )
    assert outcome == "done"
    assert fake_gateway.add_calls == []
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, cap_run)
        assert run.counts["skipped"] == 1
        assert run.skipped["daily_cap"] == 1
    assert any(
        e["event_type"] == "integration.lidarr.artist_skipped"
        and e["details"]["reason"] == "daily_cap"
        for e in audit_events
    )


def test_worker_401_opens_credential_circuit_until_key_edit(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    items = [
        {
            "artist_key": "artist:radiohead",
            "artist_display": "Radiohead",
            "foreign_artist_id": MBID_RADIOHEAD,
        },
        {
            "artist_key": "artist:nirvana",
            "artist_display": "Nirvana",
            "foreign_artist_id": MBID_NIRVANA_UK,
        },
    ]
    run_id = _seed_run(sync_db_factory, connection_id, items)
    fake_gateway.add_outcomes = {
        MBID_RADIOHEAD: LidarrGatewayError(
            "credential_rejected",
            "Lidarr rejected the API key (HTTP 401). Update the API key in Settings.",
        )
    }
    outcome = lidarr_service.process_lidarr_add_run(
        run_id, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway, sleep=lambda _: None
    )
    assert outcome == "failed_credential"
    assert len(fake_gateway.add_calls) == 1
    with sync_db_factory() as db:
        connection = db.get(IntegrationConnection, connection_id)
        assert connection.state == "circuit_open"
        assert connection.last_error_code == "credential_rejected"
        run = db.get(LidarrAddRun, run_id)
        assert run.state == "failed"
        assert run.counts["skipped"] == 1
        assert run.skipped["credential_rejected"] == 1
        rows = db.execute(select(LidarrArtistAdd)).scalars().all()
        assert {row.state for row in rows} == {"failed"}
    assert API_KEY not in json.dumps(audit_events, default=str)

    # New run while the circuit is open makes zero outbound calls.
    fake_gateway.add_calls.clear()
    blocked_run = _seed_run(sync_db_factory, connection_id, [items[0]])
    assert (
        lidarr_service.process_lidarr_add_run(
            blocked_run,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            sleep=lambda _: None,
        )
        == "skipped_circuit_open"
    )
    assert fake_gateway.add_calls == []


def test_worker_disabled_unconfigured_invalid_and_sync_isolation(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    connection_id = _seed_sync_connection(sync_db_factory)
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.enabled = False
        db.commit()
    disabled_run = _seed_run(sync_db_factory, connection_id, [item])
    assert (
        lidarr_service.process_lidarr_add_run(
            disabled_run, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway
        )
        == "retired_disconnected"
    )
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.enabled = True
        conn.secrets = {}
        db.commit()
    no_key_run = _seed_run(sync_db_factory, connection_id, [item])
    assert (
        lidarr_service.process_lidarr_add_run(
            no_key_run, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway
        )
        == "retired_no_key"
    )
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.secrets = {"api_key": crypto.encrypt_token(API_KEY)}
        conn.config = _base_config(api_key=None, quality_profile_id=0)
        db.commit()
    bad_run = _seed_run(sync_db_factory, connection_id, [item])
    assert (
        lidarr_service.process_lidarr_add_run(
            bad_run, session_factory=sync_db_factory, gateway_cls=FakeLidarrGateway
        )
        == "failed_config"
    )
    assert fake_gateway.add_calls == []

    # After-sync hook never creates a Lidarr add run or Dispatch delivery.
    enabled_id = connection_id
    with sync_db_factory() as db:
        conn = db.get(IntegrationConnection, connection_id)
        conn.config = _base_config(api_key=None)
        db.commit()
    now = datetime.now(UTC)
    with sync_db_factory() as db:
        user = UserSession(
            id="sess-sync",
            plex_user_id=USER.plex_user_id,
            username="operator",
            plex_token="plex-token",
            expires_at=now + timedelta(days=1),
        )
        sync = ScheduledPlaylistSync(
            user_id=USER.plex_user_id,
            source="deezer",
            source_url="https://www.deezer.com/playlist/1",
            target_playlist_name="Mix",
            schedule_interval="daily",
            is_active=True,
            next_sync_at=now + timedelta(days=1),
        )
        db.add_all([user, sync])
        db.flush()
        run = SyncRun(sync_id=sync.id, target_id="Plex", status="completed")
        db.add(run)
        # Connection auto_push true for the global Lidarr row must still be ignored.
        conn = db.get(IntegrationConnection, enabled_id)
        conn.auto_push = True
        db.commit()
        sync_id = sync.id
    monkeypatch.setattr(integration_service, "SessionLocal", sync_db_factory)
    assert (
        integration_service.after_sync_completed(
            sync_id=sync_id, target_id="Plex", user_id=USER.plex_user_id
        )
        == 0
    )
    with sync_db_factory() as db:
        assert db.execute(select(DispatchDelivery)).scalars().all() == []
        assert db.execute(select(LidarrAddRun)).scalars().all()  # only seeded runs
    assert fake_gateway.add_calls == []


async def test_key_edit_rearms_credential_circuit_and_base_url_change_retires_runs(
    session, audit_events, fake_gateway, enqueued_runs
) -> None:
    await _save_lidarr(session, enabled=True)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    row.state = "circuit_open"
    row.last_error_code = "credential_rejected"
    row.last_error_summary = "Lidarr rejected the API key (HTTP 401)."
    run = LidarrAddRun(
        connection_id=row.id,
        correlation_id="corr-cred",
        state="failed",
        payload={},
        counts={},
        skipped={},
        attempts=1,
        last_error_code="credential_rejected",
        last_error_summary="Lidarr rejected the API key (HTTP 401).",
    )
    add_row = LidarrArtistAdd(
        connection_id=row.id,
        artist_key="artist:radiohead",
        artist_display="Radiohead",
        foreign_artist_id=MBID_RADIOHEAD,
        state="failed",
        attempts=1,
        last_error_code="credential_rejected",
    )
    session.add_all([run, add_row])
    await session.commit()

    saved = await _save_lidarr(session, config=_base_config(api_key=NEW_KEY), expected=1)
    assert saved.state == "ok"
    assert saved.last_error_code is None
    assert saved.secrets_set == {"api_key": True}
    await session.refresh(row)
    await session.refresh(run)
    await session.refresh(add_row)
    assert crypto.decrypt_token(row.secrets["api_key"]) == NEW_KEY
    assert run.state == "pending"
    assert run.attempts == 0
    assert run.last_error_code is None
    assert add_row.state == "pending"
    assert add_row.attempts == 0
    assert enqueued_runs == [run.id]

    # Changing the Lidarr URL retires open runs and clears old-server tracking
    # so the same artists can be added to the new server.
    run.state = "done"
    run.lease_token = None
    await session.commit()
    open_run = LidarrAddRun(
        connection_id=row.id,
        correlation_id="corr-old-server",
        state="pending",
        payload={},
        counts={},
        skipped={},
        attempts=0,
    )
    session.add(open_run)
    await session.commit()
    await _save_lidarr(
        session,
        config=_base_config(api_key=NEW_KEY, base_url="https://93.184.216.34:8686"),
        expected=2,
    )
    await session.refresh(open_run)
    assert open_run.state == "dead"
    assert open_run.last_error_code == "server_changed"
    assert (await session.execute(select(LidarrArtistAdd))).scalars().all() == []
    assert (await session.execute(select(LidarrAddAttempt))).scalars().all() == []


async def test_disconnect_retires_local_rows_and_clears_secret(
    session, audit_events, fake_gateway
) -> None:
    await _save_lidarr(session, enabled=True)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    run = LidarrAddRun(
        connection_id=row.id,
        correlation_id="corr-1",
        state="pending",
        payload={},
        counts={},
        skipped={},
    )
    add_row = LidarrArtistAdd(
        connection_id=row.id,
        artist_key="artist:radiohead",
        artist_display="Radiohead",
        foreign_artist_id=MBID_RADIOHEAD,
        state="pending",
        attempts=0,
    )
    session.add_all([run, add_row])
    await session.commit()

    await integrations_api.disconnect_connection("lidarr", GLOBAL_TARGET_ID, db=session, user=USER)
    await session.refresh(row)
    await session.refresh(run)
    await session.refresh(add_row)
    assert row.enabled is False
    assert row.secrets == {}
    assert row.state == "disconnected"
    assert row.revision == 2
    assert run.state == "dead"
    assert run.last_error_code == "connection_disconnected"
    assert add_row.state == "skipped"
    assert add_row.last_error_code == "connection_disconnected"
    assert fake_gateway.add_calls == []
    assert any(e["event_type"] == "integration.lidarr.secret_cleared" for e in audit_events)


async def test_last_add_run_projection_and_connection_presenter(
    session, fake_gateway, audit_events, enqueued_runs
) -> None:
    await _save_lidarr(session)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    run = LidarrAddRun(
        connection_id=row.id,
        correlation_id="corr-projection",
        state="done",
        payload={},
        counts={"added": 2, "existing": 1, "failed": 0, "skipped": 0, "ambiguous": 0},
        skipped={"daily_cap": 1},
        attempts=1,
        last_error_code=None,
        last_error_summary=None,
    )
    session.add(run)
    await session.commit()
    rows = await integrations_api.list_connections("lidarr", db=session, _user=USER)
    out = rows[0]
    assert out.last_add_run is not None
    assert out.last_add_run.run_id == run.id
    assert out.last_add_run.counts["added"] == 2
    assert out.last_add_run.skipped == {"daily_cap": 1}
    assert API_KEY not in out.model_dump_json()

    from app.services.integration_domain import PreviewArtistView, PreviewResultView

    presented = preview_out(
        PreviewResultView(
            items=[
                PreviewArtistView(
                    artist_key="artist:x",
                    artist_display="X",
                    track_count=1,
                    match_state="ready",
                )
            ],
            unmatched_count=1,
            already_in_lidarr_count=0,
            truncated=False,
        )
    )
    assert presented.items[0].artist_key == "artist:x"


# ── Review follow-up regressions ────────────────────────────────


async def test_preview_enforces_bounded_deadline(
    session, fake_gateway, audit_events, enqueued_runs, monkeypatch
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)

    class SlowGateway(FakeLidarrGateway):
        async def lookup_artist(self, term: str) -> list[dict[str, Any]]:
            await asyncio.Event().wait()
            return []

    monkeypatch.setattr(lidarr_service, "LidarrGateway", SlowGateway)
    monkeypatch.setattr(lidarr_service, "PREVIEW_DEADLINE_SECONDS", 0.01)
    with pytest.raises(UpstreamUnavailableError, match="timed out") as excinfo:
        await integrations_api.preview_connection(
            "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
        )
    message = str(excinfo.value)
    assert "missing artists" in message
    assert "preview" not in message.lower()
    assert "fewer unmatched" not in message.lower()


@pytest.mark.slow
async def test_base_url_change_resets_history_and_re_adds_on_new_server(
    tmp_path, fake_gateway, audit_events, enqueued_runs
) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.orm import sessionmaker

    from app.db import Base

    db_path = tmp_path / "lidarr-server-change.db"
    async_engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with async_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async_factory = async_sessionmaker(async_engine, class_=AsyncSession, expire_on_commit=False)
    sync_engine = create_engine(
        f"sqlite:///{db_path.as_posix()}", connect_args={"check_same_thread": False}
    )
    sync_factory = sessionmaker(bind=sync_engine, expire_on_commit=False)
    new_base = "https://lidarr-b.example.test:8686"
    try:
        async with async_factory() as session:
            await _seed_unmatched_tracks(session)
            await _save_lidarr(session)
            _configure_fake_preview(fake_gateway)
            preview = await integrations_api.preview_connection(
                "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
            )
            radiohead_key = next(
                item.artist_key for item in preview.items if item.artist_display == "Radiohead"
            )
            first = await integrations_api.push_connection(
                "lidarr",
                GLOBAL_TARGET_ID,
                db=session,
                _user=USER,
                body=IntegrationPushRequest(
                    selection=[{"artist_key": radiohead_key, "foreign_artist_id": MBID_RADIOHEAD}]
                ),
            )
            assert (
                await asyncio.to_thread(
                    lidarr_service.process_lidarr_add_run,
                    first.delivery_id,
                    session_factory=sync_factory,
                    gateway_cls=FakeLidarrGateway,
                    sleep=lambda _: None,
                )
                == "done"
            )
            assert fake_gateway.add_base_urls == [BASE_URL]

            row = (await session.execute(select(IntegrationConnection))).scalar_one()
            session.add(
                LidarrArtistAdd(
                    connection_id=row.id,
                    artist_key="artist:nirvana",
                    artist_display="Nirvana",
                    foreign_artist_id=MBID_NIRVANA_UK,
                    state="pending",
                    attempts=0,
                )
            )
            pending_run = LidarrAddRun(
                connection_id=row.id,
                correlation_id="corr-pending-server-a",
                state="pending",
                payload={
                    "connection_id": row.id,
                    "target_id": GLOBAL_TARGET_ID,
                    "items": [
                        {
                            "artist_key": "artist:nirvana",
                            "artist_display": "Nirvana",
                            "foreign_artist_id": MBID_NIRVANA_UK,
                        }
                    ],
                },
                counts={},
                skipped={},
                attempts=0,
            )
            session.add(pending_run)
            await session.commit()
            pending_run_id = pending_run.id

            await _save_lidarr(
                session,
                config=_base_config(base_url=new_base),
                enabled=True,
                expected=1,
            )
            await session.refresh(pending_run)
            assert pending_run.state == "dead"
            assert pending_run.last_error_code == "server_changed"
            assert (await session.execute(select(LidarrArtistAdd))).scalars().all() == []
            assert (await session.execute(select(LidarrAddAttempt))).scalars().all() == []

            preview_b = await integrations_api.preview_connection(
                "lidarr", GLOBAL_TARGET_ID, db=session, _user=USER
            )
            radiohead_b_key = next(
                item.artist_key for item in preview_b.items if item.artist_display == "Radiohead"
            )
            second = await integrations_api.push_connection(
                "lidarr",
                GLOBAL_TARGET_ID,
                db=session,
                _user=USER,
                body=IntegrationPushRequest(
                    selection=[{"artist_key": radiohead_b_key, "foreign_artist_id": MBID_RADIOHEAD}]
                ),
            )
            assert second.delivery_id != pending_run_id
            assert (
                await asyncio.to_thread(
                    lidarr_service.process_lidarr_add_run,
                    second.delivery_id,
                    session_factory=sync_factory,
                    gateway_cls=FakeLidarrGateway,
                    sleep=lambda _: None,
                )
                == "done"
            )
            assert fake_gateway.add_calls == [
                (MBID_RADIOHEAD, "Radiohead"),
                (MBID_RADIOHEAD, "Radiohead"),
            ]
            assert fake_gateway.add_base_urls == [BASE_URL, new_base]
    finally:
        await async_engine.dispose()
        sync_engine.dispose()


def test_worker_retries_failed_artist_after_config_fix_on_reselection(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    fake_gateway.add_outcomes = {
        MBID_RADIOHEAD: LidarrGatewayError("validation_failed", "Lidarr rejected the payload.")
    }
    assert (
        lidarr_service.process_lidarr_add_run(
            run_id,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            sleep=lambda _: None,
        )
        == "failed"
    )
    with sync_db_factory() as db:
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.state == "failed"
        assert row.last_error_code == "validation_failed"
        assert row.attempts == 1

    # The operator fixes the configuration and explicitly reselects the artist.
    fake_gateway.add_calls.clear()
    fake_gateway.add_outcomes = {MBID_RADIOHEAD: "added"}
    retry_run = _seed_run(sync_db_factory, connection_id, [item])
    assert (
        lidarr_service.process_lidarr_add_run(
            retry_run,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            sleep=lambda _: None,
        )
        == "done"
    )
    assert fake_gateway.add_calls == [(MBID_RADIOHEAD, "Radiohead")]
    with sync_db_factory() as db:
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.state == "added"
        assert row.attempts == 1
        assert row.last_error_code is None


def test_worker_retries_exhausted_transient_artist_on_reselection(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    fake_gateway.add_outcomes = {
        MBID_RADIOHEAD: LidarrGatewayError("transient_error", "Lidarr is unavailable.")
    }
    clock = [datetime(2026, 12, 28, 12, 0, tzinfo=UTC)]
    for expected, advance in (
        ("pending_retry", timedelta(seconds=120)),
        ("pending_retry", timedelta(seconds=600)),
        ("failed", None),
    ):
        outcome = lidarr_service.process_lidarr_add_run(
            run_id,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            now=lambda: clock[0],
            sleep=lambda _: None,
        )
        assert outcome == expected
        if advance is not None:
            clock[0] += advance
    with sync_db_factory() as db:
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.state == "failed"
        assert row.attempts == 3
    assert len(fake_gateway.add_calls) == 3

    fake_gateway.add_outcomes = {MBID_RADIOHEAD: "added"}
    retry_run = _seed_run(sync_db_factory, connection_id, [item])
    assert (
        lidarr_service.process_lidarr_add_run(
            retry_run,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            now=lambda: clock[0],
            sleep=lambda _: None,
        )
        == "done"
    )
    assert len(fake_gateway.add_calls) == 4
    with sync_db_factory() as db:
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.state == "added"
        assert row.attempts == 1


def test_worker_lease_fencing_rejects_stale_token_and_refreshes_lease(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run is not None
        run.state = "in_flight"
        run.lease_token = "new-holder-token"
        run.lease_expires_at = now + timedelta(minutes=1)
        run.attempts = 1
        db.commit()

    prep = lidarr_service._prepare_attempt(
        sync_db_factory,
        run_id=run_id,
        connection_id=connection_id,
        item=item,
        reference=now,
        lease_token="stale-holder-token",
    )
    assert prep == {"action": "lease_lost"}
    recorded = lidarr_service._record_outcome(
        sync_db_factory,
        run_id=run_id,
        connection_id=connection_id,
        row_id=1,
        foreign_artist_id=MBID_RADIOHEAD,
        artist_key="artist:radiohead",
        outcome="added",
        error=None,
        reference=now,
        lease_token="stale-holder-token",
    )
    assert recorded == {"lease_lost": True}
    assert lidarr_service._finalize_run(
        sync_db_factory,
        run_id=run_id,
        connection_id=connection_id,
        payload={"items": [item]},
        credential_error=False,
        transient_error=None,
        reference=now,
        lease_token="stale-holder-token",
    ) == ("skipped_lease_lost", None)
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run is not None
        assert run.state == "in_flight"
        assert run.lease_token == "new-holder-token"
        assert db.execute(select(LidarrArtistAdd)).scalars().all() == []
        assert db.execute(select(LidarrAddAttempt)).scalars().all() == []
    assert fake_gateway.add_calls == []

    later = now + timedelta(minutes=5)
    prep = lidarr_service._prepare_attempt(
        sync_db_factory,
        run_id=run_id,
        connection_id=connection_id,
        item=item,
        reference=later,
        lease_token="new-holder-token",
    )
    assert prep["action"] == "attempt"
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run is not None
        assert lidarr_service._ensure_utc(run.lease_expires_at) == (
            later + lidarr_service.RUN_LEASE_DURATION
        )
        assert lidarr_service._ensure_utc(run.updated_at) == later
        assert len(db.execute(select(LidarrAddAttempt)).scalars().all()) == 1


def test_worker_takes_over_expired_lease_and_adds_once(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run is not None
        run.state = "in_flight"
        run.lease_token = "old-worker-token"
        run.lease_expires_at = now - timedelta(seconds=1)
        run.attempts = 1
        run.updated_at = now - timedelta(minutes=30)
        db.commit()
    outcome = lidarr_service.process_lidarr_add_run(
        run_id,
        session_factory=sync_db_factory,
        gateway_cls=FakeLidarrGateway,
        now=lambda: now,
        sleep=lambda _: None,
    )
    assert outcome == "done"
    assert fake_gateway.add_calls == [(MBID_RADIOHEAD, "Radiohead")]


async def test_open_run_partial_unique_index_maps_conflict(
    session, fake_gateway, enqueued_runs
) -> None:
    await _seed_unmatched_tracks(session)
    await _save_lidarr(session)
    connection_id = (await session.execute(select(IntegrationConnection))).scalar_one().id
    existing = LidarrAddRun(
        connection_id=connection_id,
        correlation_id="corr-open-1",
        state="pending",
        payload={},
        counts={},
        skipped={},
        attempts=0,
    )
    session.add(existing)
    await session.commit()
    existing_id = existing.id

    # The partial unique index rejects a second open run even without the
    # service's advisory check (the two-writer race condition).
    second = LidarrAddRun(
        connection_id=connection_id,
        correlation_id="corr-open-2",
        state="in_flight",
        payload={},
        counts={},
        skipped={},
        attempts=1,
    )
    session.add(second)
    with pytest.raises(IntegrityError):
        await session.commit()
    await session.rollback()

    third = LidarrAddRun(
        connection_id=connection_id,
        correlation_id="corr-open-3",
        state="pending",
        payload={},
        counts={},
        skipped={},
        attempts=0,
    )
    with pytest.raises(ConflictError) as excinfo:
        await lidarr_service._persist_lidarr_run(session, third)
    assert excinfo.value.details["code"] == "lidarr_run_in_progress"

    existing = await session.get(LidarrAddRun, existing_id)
    assert existing is not None
    existing.state = "done"
    await session.commit()
    fourth = LidarrAddRun(
        connection_id=connection_id,
        correlation_id="corr-open-4",
        state="pending",
        payload={},
        counts={},
        skipped={},
        attempts=0,
    )
    await lidarr_service._persist_lidarr_run(session, fourth)
    assert fourth.id > existing_id


@pytest.mark.parametrize(
    ("circuit_state", "error_code"),
    [("circuit_open", "credential_rejected"), ("half_open", "transient_error")],
)
async def test_unrelated_enabled_save_preserves_active_circuit(
    session, enqueued_runs, circuit_state, error_code
) -> None:
    await _save_lidarr(session, enabled=True)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    row.state = circuit_state
    row.last_error_code = error_code
    row.last_error_summary = "circuit open"
    await session.commit()

    saved = await _save_lidarr(
        session,
        config=_base_config_without_api_key(monitor_option="missing"),
        enabled=True,
        expected=1,
    )
    assert saved.state == circuit_state
    assert saved.last_error_code == error_code
    await session.refresh(row)
    assert row.state == circuit_state
    assert row.last_error_code == error_code
    assert row.config["monitor_option"] == "missing"


async def test_api_key_replacement_clears_credential_circuit(session, enqueued_runs) -> None:
    await _save_lidarr(session, enabled=True)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    row.state = "circuit_open"
    row.last_error_code = "credential_rejected"
    row.last_error_summary = "Lidarr rejected the API key (HTTP 401)."
    await session.commit()

    saved = await _save_lidarr(
        session,
        config=_base_config(api_key=NEW_KEY),
        enabled=True,
        expected=1,
    )
    assert saved.state == "ok"
    assert saved.last_error_code is None
    await session.refresh(row)
    assert crypto.decrypt_token(row.secrets["api_key"]) == NEW_KEY


async def test_key_replaced_while_disabled_rearms_then_enable_enqueues(
    session, audit_events, enqueued_runs
) -> None:
    await _save_lidarr(session, enabled=False)
    row = (await session.execute(select(IntegrationConnection))).scalar_one()
    add_row = LidarrArtistAdd(
        connection_id=row.id,
        artist_key="artist:radiohead",
        artist_display="Radiohead",
        foreign_artist_id=MBID_RADIOHEAD,
        state="failed",
        attempts=1,
        last_error_code="credential_rejected",
    )
    run = LidarrAddRun(
        connection_id=row.id,
        correlation_id="corr-disabled-cred",
        state="failed",
        payload={},
        counts={},
        skipped={},
        attempts=1,
        last_error_code="credential_rejected",
    )
    session.add_all([add_row, run])
    await session.commit()

    saved = await _save_lidarr(
        session,
        config=_base_config(api_key=NEW_KEY),
        enabled=False,
        expected=1,
    )
    assert saved.enabled is False
    await session.refresh(add_row)
    await session.refresh(run)
    assert add_row.state == "pending"
    assert add_row.attempts == 0
    assert add_row.last_error_code is None
    assert run.state == "pending"
    assert run.attempts == 0
    assert run.last_error_code is None
    assert enqueued_runs == []

    enabled = await _save_lidarr(
        session,
        config=_base_config_without_api_key(),
        enabled=True,
        expected=2,
    )
    assert enabled.enabled is True
    assert enabled.state == "ok"
    assert enqueued_runs == [run.id]


def _seed_attempts(sync_db_factory: Any, connection_id: int, count: int, when: datetime) -> None:
    with sync_db_factory() as db:
        for _ in range(count):
            db.add(
                LidarrAddAttempt(
                    connection_id=connection_id,
                    foreign_artist_id=str(uuid.uuid4()),
                    attempted_at=when,
                )
            )
        db.commit()


def test_daily_cap_counts_attempt_ledger_and_leaves_cap_skipped_row_untouched(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    old_updated = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
    _seed_attempts(sync_db_factory, connection_id, 50, now)
    with sync_db_factory() as db:
        db.add(
            LidarrArtistAdd(
                connection_id=connection_id,
                artist_key="artist:radiohead",
                artist_display="Radiohead",
                foreign_artist_id=MBID_RADIOHEAD,
                state="failed",
                attempts=1,
                last_error_code="validation_failed",
                updated_at=old_updated,
            )
        )
        db.commit()
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    outcome = lidarr_service.process_lidarr_add_run(
        run_id,
        session_factory=sync_db_factory,
        gateway_cls=FakeLidarrGateway,
        now=lambda: now,
        sleep=lambda _: None,
    )
    assert outcome == "done"
    assert fake_gateway.add_calls == []
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run is not None
        assert run.counts["skipped"] == 1
        assert run.skipped == {"daily_cap": 1}
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.state == "failed"
        assert row.last_error_code == "validation_failed"
        assert row.attempts == 1
        assert lidarr_service._ensure_utc(row.updated_at) == old_updated


def test_daily_cap_counts_retried_attempts_in_ledger(
    sync_db_factory, audit_events, fake_gateway, monkeypatch
) -> None:
    monkeypatch.setattr(lidarr_service, "_enqueue_lidarr_run", lambda run_id, countdown=None: True)
    connection_id = _seed_sync_connection(sync_db_factory)
    clock = [datetime(2026, 12, 28, 12, 0, tzinfo=UTC)]
    _seed_attempts(sync_db_factory, connection_id, 49, clock[0])
    item = {
        "artist_key": "artist:radiohead",
        "artist_display": "Radiohead",
        "foreign_artist_id": MBID_RADIOHEAD,
    }
    run_id = _seed_run(sync_db_factory, connection_id, [item])
    fake_gateway.add_outcomes = {
        MBID_RADIOHEAD: LidarrGatewayError("transient_error", "Lidarr is unavailable.")
    }
    assert (
        lidarr_service.process_lidarr_add_run(
            run_id,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            now=lambda: clock[0],
            sleep=lambda _: None,
        )
        == "pending_retry"
    )
    assert len(fake_gateway.add_calls) == 1
    clock[0] += timedelta(seconds=120)
    assert (
        lidarr_service.process_lidarr_add_run(
            run_id,
            session_factory=sync_db_factory,
            gateway_cls=FakeLidarrGateway,
            now=lambda: clock[0],
            sleep=lambda _: None,
        )
        == "done"
    )
    assert len(fake_gateway.add_calls) == 1
    with sync_db_factory() as db:
        run = db.get(LidarrAddRun, run_id)
        assert run is not None
        assert run.skipped == {"daily_cap": 1}
        row = db.execute(select(LidarrArtistAdd)).scalar_one()
        assert row.attempts == 1
        assert row.state == "pending"
