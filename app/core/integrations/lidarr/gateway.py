"""Hardened Lidarr gateway wrapping pyarr 7.0.1 ``AsyncLidarr``.

pyarr supplies only endpoint construction, API-key auth and the ``artist.add``
payload shape; Ampy3 owns the session (no redirects, TLS verification always
on, explicit timeouts, guarded DNS-pinned transport), error classification,
secret redaction, idempotent re-reads and payload sanitization.
"""

from __future__ import annotations

import contextlib
import ssl
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pyarr.exceptions import (
    PyarrAccessRestricted,
    PyarrBadGateway,
    PyarrBadRequest,
    PyarrConnectionError,
    PyarrError,
    PyarrMethodNotAllowed,
    PyarrResourceNotFound,
    PyarrServerError,
    PyarrUnauthorizedError,
)

from app.core.integrations.lidarr.config import LidarrConnectionConfig, LidarrProbeConfig
from app.core.integrations.lidarr.transport import RedirectBlockedError, build_session
from app.core.integrations.network import (
    HostResolutionError,
    NetworkGuardError,
    ServiceUrlError,
    normalize_service_url,
)

_MAX_MESSAGE = 300


class LidarrGatewayError(Exception):
    """Safe, classified Lidarr failure (never contains the API key)."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = _safe_message(message)
        super().__init__(self.message)


def _safe_message(message: str, *, api_key: str | None = None, limit: int = _MAX_MESSAGE) -> str:
    text = " ".join(str(message or "").split())
    if api_key:
        text = text.replace(api_key, "[redacted]")
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text or "Lidarr request failed."


def _has_ssl_cert_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ssl.SSLCertVerificationError):
            return True
        if isinstance(current, ssl.SSLError):
            return True
        current = current.__cause__ or current.__context__
    return False


def _find_cause(exc: BaseException, kinds: tuple[type[BaseException], ...]) -> BaseException | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, kinds):
            return current
        current = current.__cause__ or current.__context__
    return None


def _status_from_exception(exc: BaseException) -> int | None:
    args = getattr(exc, "args", ())
    if args and isinstance(args[0], int) and 100 <= args[0] <= 599:
        return args[0]
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if isinstance(status, int):
        return status
    return None


def classify_lidarr_exception(exc: BaseException, api_key: str | None = None) -> LidarrGatewayError:
    """Translate any gateway/transport/pyarr exception into a safe failure."""
    if isinstance(exc, LidarrGatewayError):
        return exc
    cause = _find_cause(exc, (RedirectBlockedError, NetworkGuardError, HostResolutionError))
    if isinstance(cause, RedirectBlockedError):
        return LidarrGatewayError("config_error", str(cause))
    if isinstance(cause, NetworkGuardError):
        return LidarrGatewayError("config_error", str(cause))
    if isinstance(cause, HostResolutionError):
        return LidarrGatewayError("transient_error", "Lidarr hostname could not be resolved.")
    if _has_ssl_cert_error(exc):
        return LidarrGatewayError(
            "config_error",
            "Lidarr TLS certificate verification failed. Check the URL and certificate.",
        )
    if _find_cause(exc, (httpx.TimeoutException, TimeoutError)) is not None:
        return LidarrGatewayError("transient_error", "Lidarr request timed out.")
    if isinstance(exc, PyarrUnauthorizedError):
        return LidarrGatewayError(
            "credential_rejected",
            "Lidarr rejected the API key (HTTP 401). Update the API key in Settings.",
        )
    if isinstance(exc, PyarrAccessRestricted):
        return LidarrGatewayError("config_error", "Lidarr denied access (HTTP 403).")
    if isinstance(exc, PyarrResourceNotFound):
        return LidarrGatewayError("config_error", "Lidarr resource not found (HTTP 404).")
    if isinstance(exc, PyarrMethodNotAllowed):
        return LidarrGatewayError("config_error", "Lidarr rejected the request method (HTTP 405).")
    if isinstance(exc, PyarrBadGateway):
        return LidarrGatewayError("transient_error", "Lidarr gateway error (HTTP 502).")
    if isinstance(exc, PyarrServerError):
        return LidarrGatewayError("transient_error", "Lidarr server error (HTTP 500).")
    if isinstance(exc, PyarrBadRequest):
        return LidarrGatewayError("config_error", "Lidarr rejected the request (HTTP 400).")
    if isinstance(exc, PyarrConnectionError):
        return LidarrGatewayError("transient_error", "Lidarr could not be reached.")
    status = _status_from_exception(exc)
    if status == 401:
        return LidarrGatewayError(
            "credential_rejected",
            "Lidarr rejected the API key (HTTP 401). Update the API key in Settings.",
        )
    if status in (403, 404, 405):
        return LidarrGatewayError("config_error", f"Lidarr rejected the request (HTTP {status}).")
    if status == 400:
        raw = exc.args[1] if len(exc.args) > 1 else str(exc)
        return LidarrGatewayError(
            "config_error",
            _safe_message(f"Lidarr rejected the request (HTTP 400): {raw}", api_key=api_key),
        )
    if status == 409:
        return LidarrGatewayError("conflict", "Lidarr reported a conflict while saving the change.")
    if status == 429:
        return LidarrGatewayError("rate_limited", "Lidarr rate-limited the request (HTTP 429).")
    if status is not None and status >= 500:
        return LidarrGatewayError("transient_error", f"Lidarr server error (HTTP {status}).")
    if isinstance(exc, PyarrError):
        return LidarrGatewayError("config_error", _safe_message(str(exc), api_key=api_key))
    raw = exc.args[1] if len(exc.args) > 1 else str(exc)
    return LidarrGatewayError(
        "transient_error", _safe_message(f"Lidarr request failed: {raw}", api_key=api_key)
    )


def _as_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise LidarrGatewayError("config_error", "Lidarr returned an unexpected response.")
    return [item for item in value if isinstance(item, dict)]


def _as_dict(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise LidarrGatewayError("config_error", "Lidarr returned an unexpected response.")
    return value


def _option_value_label(
    item: dict[str, Any], *, label_keys: tuple[str, ...]
) -> dict[str, Any] | None:
    raw_id = item.get("id")
    if raw_id is None or isinstance(raw_id, bool):
        return None
    try:
        value = str(int(raw_id))
    except TypeError, ValueError:
        return None
    label = next(
        (str(item.get(key)).strip() for key in label_keys if str(item.get(key) or "").strip()),
        f"Profile {value}",
    )
    return {"value": value, "label": label, "detail": None}


def _root_folder_options(data: Any) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in _as_list(data):
        path = str(item.get("path") or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        name = str(item.get("name") or "").strip()
        options.append(
            {
                "value": path,
                "label": path,
                "detail": name if name and name != path else None,
            }
        )
    return options


def _profile_options(data: Any) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in _as_list(data):
        option = _option_value_label(item, label_keys=("name",))
        if option is None or option["value"] in seen:
            continue
        seen.add(option["value"])
        if option["label"] == f"Profile {option['value']}" and str(item.get("name") or "").strip():
            option["label"] = str(item["name"]).strip()
        options.append(option)
    return options


def _sanitize_lookup_results(data: Any) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in _as_list(data):
        foreign = str(item.get("foreignArtistId") or item.get("mbId") or "").strip()
        name = str(item.get("artistName") or item.get("name") or "").strip()
        if not foreign or not name or foreign in seen:
            continue
        seen.add(foreign)
        dispos = item.get("disambiguation")
        results.append(
            {
                "foreign_artist_id": foreign[:64],
                "artist_name": name[:255],
                "disambiguation": str(dispos).strip()[:255] if dispos else None,
                "in_lidarr": bool(item.get("id")),
            }
        )
    return results


def _artist_present(data: Any) -> bool:
    if isinstance(data, list):
        return any(
            isinstance(item, dict) and (item.get("id") is not None or item.get("foreignArtistId"))
            for item in data
        )
    if isinstance(data, dict):
        return bool(data) and (data.get("id") is not None or bool(data.get("foreignArtistId")))
    return False


class LidarrGateway:
    """One short-lived authenticated Lidarr session."""

    def __init__(
        self,
        config: LidarrConnectionConfig | LidarrProbeConfig,
        api_key: str,
        *,
        resolver: Any = None,
        inner_transport: httpx.AsyncBaseTransport | None = None,
        verify: bool | ssl.SSLContext | None = None,
    ) -> None:
        if not api_key:
            raise LidarrGatewayError("config_error", "A Lidarr API key is required.")
        if verify is not None and verify is not True and not isinstance(verify, ssl.SSLContext):
            raise LidarrGatewayError("config_error", "TLS verification cannot be disabled.")
        try:
            self._base = normalize_service_url(
                config.base_url,
                allow_insecure_http=config.allow_insecure_http,
                strip_api_v1=True,
            )
        except ServiceUrlError as exc:
            raise LidarrGatewayError("config_error", str(exc)) from exc
        self._config = config
        self._api_key = api_key
        self._resolver = resolver
        self._inner_transport = inner_transport
        self._verify = verify
        self._session: httpx.AsyncClient | None = None
        self._client: Any = None

    async def __aenter__(self) -> LidarrGateway:
        from pyarr import AsyncLidarr

        try:
            self._session = build_session(
                self._base,
                allow_private_network=self._config.allow_private_network,
                resolver=self._resolver,
                inner=self._inner_transport,
                verify=self._verify,
            )
            self._client = AsyncLidarr(
                host=self._base.host,
                api_key=self._api_key,
                port=self._base.port,
                tls=(self._base.scheme == "https"),
                base_path=self._base.path_prefix,
                request_timeout=15,
                api_ver="v1",
                session=self._session,
                verify_ssl=True,
            )
        except LidarrGatewayError:
            await self._close_session()
            raise
        except Exception as exc:
            await self._close_session()
            raise classify_lidarr_exception(exc, self._api_key) from exc
        return self

    async def __aexit__(self, *_exc_info: Any) -> None:
        await self._close_session()

    async def _close_session(self) -> None:
        session = self._session
        self._session = None
        self._client = None
        if session is not None:
            with contextlib.suppress(Exception):
                await session.aclose()

    async def _request(self, operation: Callable[[], Awaitable[Any]]) -> Any:
        try:
            return await operation()
        except Exception as exc:
            raise classify_lidarr_exception(exc, self._api_key) from exc

    async def probe(self) -> dict[str, Any]:
        """Read system status, root folders and profiles; persist nothing."""
        status = await self._request(lambda: self._client.system.get_status())
        root_folders = await self._request(lambda: self._client.root_folder.get())
        quality_profiles = await self._request(lambda: self._client.quality_profile.get())
        metadata_profiles = await self._request(lambda: self._client.metadata_profile.get())
        status_dict = _as_dict(status)
        version = status_dict.get("version") or status_dict.get("serverVersion")
        instance = status_dict.get("instanceName") or status_dict.get("instance_name")
        return {
            "server_version": _safe_message(str(version), limit=80) if version else None,
            "instance_name": _safe_message(str(instance), limit=255) if instance else None,
            "root_folders": _root_folder_options(root_folders),
            "quality_profiles": _profile_options(quality_profiles),
            "metadata_profiles": _profile_options(metadata_profiles),
        }

    async def lookup_artist(self, term: str) -> list[dict[str, Any]]:
        data = await self._request(lambda: self._client.artist.lookup(term))
        return _sanitize_lookup_results(data)

    async def list_artist_foreign_ids(self) -> frozenset[str]:
        """Return MusicBrainz IDs for every artist already in Lidarr."""
        data = await self._request(lambda: self._client.artist.get())
        foreign_ids: set[str] = set()
        for item in _as_list(data):
            foreign = str(item.get("foreignArtistId") or item.get("mbId") or "").strip()
            if foreign:
                foreign_ids.add(foreign[:64])
        return frozenset(foreign_ids)

    async def artist_exists(self, foreign_artist_id: str) -> bool:
        data = await self._request(lambda: self._client.artist.get(mb_id=foreign_artist_id))
        return _artist_present(data)

    async def add_artist(self, foreign_artist_id: str, artist_name: str) -> str:
        """Add one sanitized artist; return ``added`` or ``exists``.

        Pre-checks by MBID, sends only ``foreignArtistId``/``artistName`` plus
        the configured add options, treats Lidarr's duplicate 400 as
        ``exists`` and reconciles uncertain POST failures by re-reading the
        MBID before reporting a transient error.
        """
        if await self.artist_exists(foreign_artist_id):
            return "exists"
        config = self._config
        if not isinstance(config, LidarrConnectionConfig):
            raise LidarrGatewayError("config_error", "Lidarr add requires a saved configuration.")
        payload = {"foreignArtistId": foreign_artist_id, "artistName": artist_name}
        try:
            await self._client.artist.add(
                payload,
                root_dir=config.root_folder_path,
                quality_profile_id=config.quality_profile_id,
                metadata_profile_id=config.metadata_profile_id,
                monitored=True,
                artist_monitor=config.monitor_option,
                search_for_missing_albums=config.search_for_missing_albums,
            )
            return "added"
        except Exception as exc:
            raw_message = " ".join(str(exc).split()).lower()
            if isinstance(exc, PyarrBadRequest) and "already been added" in raw_message:
                return "exists"
            error = classify_lidarr_exception(exc, self._api_key)
            if error.code == "rate_limited":
                raise error from exc
            if error.code in ("transient_error", "conflict"):
                try:
                    exists = await self.artist_exists(foreign_artist_id)
                except LidarrGatewayError:
                    exists = False
                if exists:
                    return "added"
                if error.code == "conflict":
                    raise LidarrGatewayError(
                        "transient_error",
                        "Lidarr reported a conflict while adding the artist; retry later.",
                    ) from exc
            raise error from exc


async def build_gateway(
    config: LidarrConnectionConfig | LidarrProbeConfig,
    api_key: str,
    *,
    resolver: Any = None,
    inner_transport: httpx.AsyncBaseTransport | None = None,
    verify: bool | ssl.SSLContext | None = None,
) -> LidarrGateway:
    """Build and enter a gateway (caller must ``async with`` or close it)."""
    gateway = LidarrGateway(
        config,
        api_key,
        resolver=resolver,
        inner_transport=inner_transport,
        verify=verify,
    )
    return await gateway.__aenter__()
