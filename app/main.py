"""Main entry point for the Ampy3 API."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import register_routers
from app.api.error_handlers import problem_response, register_exception_handlers
from app.auth.api_tokens import TokenPrincipal, authenticate_bearer
from app.auth.csrf import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    csrf_binding_id,
    csrf_token_matches,
    requires_csrf,
    set_csrf_cookie,
    verify_csrf_token,
)
from app.auth.router import _cookie_secure
from app.auth.tokens import purge_expired_sessions, verify_session
from app.core.api_tokens import (
    bearer_plaintext,
    is_csrf_never_exempt_path,
    is_token_forbidden_path,
    scopes_allow_method,
)
from app.core.cors import DynamicCORSMiddleware, validate_cors_settings
from app.core.http_middleware import (
    MetricsMiddleware,
    RequestBodyLimitMiddleware,
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
    SettingsContextMiddleware,
    TrustedProxyMiddleware,
)
from app.db import (
    AsyncSessionLocal,
    close_db,
    ensure_local_stub_session,
    init_db,
    reconfigure_engines_async,
    revoke_local_stub_session,
)
from app.log_config import setup_logging
from app.metrics import metrics_endpoint
from app.readiness import default_readiness_service, get_readiness_service
from app.schemas.system import HealthResponse, ReadinessResponse
from app.services import get_sync_target
from app.services.audit import log_security_event, set_audit_actor
from app.services.crypto import get_session_signing_key
from app.services.dashboard_realtime import (
    start_dashboard_subscriber,
    stop_dashboard_subscriber,
)
from app.services.scheduler import SchedulerService
from app.services.trusted_cas import refresh_tls_context
from app.settings import settings, settings_snapshot
from app.settings_context import current_settings
from app.startup import enforce_startup_gate as _enforce_startup_gate
from app.startup import (
    get_or_create_setup_token,
    invalidate_setup_token,
    load_settings_overrides_async,
    overrides_indicate_configured,
    resolve_configured,
    validate_worker_startup,
)

logger = logging.getLogger(__name__)
# Bootstrap logging at import time (before the DB is reachable). After startup
# loads config-table overrides, the UI-owned celery_log_level/log_format are
# applied (API process restart makes saved changes effective).
_ACTIVE_LOG_SETTINGS: tuple[str, str] = (
    "debug" if settings.debug else "info",
    settings.log_format,
)
setup_logging(level=_ACTIVE_LOG_SETTINGS[0], log_format=_ACTIVE_LOG_SETTINGS[1])

PUBLIC_PATHS = {
    "/api/auth/plex/login",
    "/api/auth/plex/callback",
    "/api/auth/oidc/config",
    "/api/auth/oidc/login",
    "/api/auth/oidc/callback",
    # First-boot setup is public; the endpoint itself rejects calls once a
    # secret_key row exists (409), so this is safe to expose pre-auth.
    "/api/v1/settings/setup",
    # Public setup-state probe (existence only, no secret material): the SPA
    # guard needs it before a session exists, in both auth modes.
    "/api/v1/settings/setup-status",
}


def enforce_startup_gate(*, allow_unconfigured: bool = False) -> None:
    """Shared gate bound to the API's settings object (kept patchable in tests)."""
    _enforce_startup_gate(settings, allow_unconfigured=allow_unconfigured)


def _is_configured(request: Request) -> bool:
    """Whether the instance has completed setup (a secret_key config row exists).

    The lifespan records the row-existence verdict on ``app.state`` and that
    verdict is authoritative when present -- an explicit ``False`` stays
    unconfigured even if a usable SECRET_KEY came from the environment.
    The working-secret fallback applies only before the lifespan has
    recorded any state (tests calling the app/middleware directly).
    """
    state = getattr(getattr(request, "app", None), "state", None)
    return resolve_configured(state, current_settings())


def _unconfigured_allows(request: Request) -> bool:
    """The only /api routes served while unconfigured.

    The setup POST itself, plus the public setup-status probe the SPA needs
    to learn that setup is incomplete (and redirect to the wizard) instead
    of bouncing an unauthenticated fresh install to the login page.
    """
    path = request.url.path.rstrip("/") or "/"
    return (
        (request.method == "POST" and path == "/api/v1/settings/setup")
        or (request.method == "GET" and path == "/api/v1/settings/setup-status")
        or (request.method == "GET" and path == "/api/auth/oidc/config")
    )


# ── Lifespan (replaces deprecated on_event) ─────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _ACTIVE_LOG_SETTINGS
    logger.info("Starting Ampy3 API...")

    # Composition root: request handlers and probes resolve the process
    # settings snapshot, the session factory and the readiness service from
    # app.state instead of importing module-level singletons. The factories
    # are mutated in place by reconfigure_engines_async() below, so these
    # references stay valid across the startup pool rebuild.
    app.state.settings = settings_snapshot()
    app.state.session_factory = AsyncSessionLocal
    app.state.readiness_service = default_readiness_service()

    # Initialize database. Fail hard: an unreachable schema means every
    # request would 500 — refusing to start surfaces the problem immediately.
    await init_db()
    logger.info("Database initialized successfully.")

    # Load DB-stored settings overrides (decrypts sensitive keys) *before*
    # the secret-key gate: the working key normally lives in the config table.
    try:
        overrides = await load_settings_overrides_async()
        # Configured = a secret_key config row exists (row-existence check on
        # the raw overrides; the stored value is never decrypted for this).
        configured = overrides_indicate_configured(overrides)
    except Exception as e:
        # Unknown config state: fail closed rather than assume a fresh install.
        logger.warning("Could not load settings overrides: %s", e)
        configured = True
    # Overrides mutate the process settings in place; re-version the immutable
    # view request handlers resolve from app.state (EAB-43).
    app.state.settings = settings_snapshot()

    # Apply UI-owned startup-bound settings now that the config table has been
    # read: DB pool/statement timeouts rebuild the engines, and logging
    # level/format take effect for this API process (saved changes apply on the
    # next process restart). Both are best-effort and never block startup.
    try:
        await reconfigure_engines_async()
    except Exception as e:
        logger.warning("Could not apply stored database pool settings: %s", e)
    try:
        desired_log_settings = (settings.celery_log_level, settings.log_format)
        if desired_log_settings != _ACTIVE_LOG_SETTINGS:
            setup_logging(level=desired_log_settings[0], log_format=desired_log_settings[1])
            _ACTIVE_LOG_SETTINGS = desired_log_settings
    except Exception as e:
        logger.warning("Could not apply stored logging settings: %s", e)

    # Explicit unconfigured state for the session-middleware gate. Setup
    # flips this to True in-process once the wizard completes.
    app.state.configured = configured

    # Fail closed: production requires a SECRET_KEY so token encryption at
    # rest is never keyed from a fixed, well-known value. A fresh install
    # (no secret_key row yet) may boot so the setup wizard can store one.
    enforce_startup_gate(allow_unconfigured=not configured)
    # Same validator the worker uses: a configured instance must not run with
    # ciphertext its current key cannot decrypt.
    validate_worker_startup(configured)

    # Validate CORS-related settings (require_auth + app_url) after DB overrides.
    validate_cors_settings()

    # Load the trusted custom-CA bundle before outbound TLS clients (Plex,
    # Lidarr, OIDC, ...) are constructed. Best-effort and fail-closed: on any
    # error the process keeps public-root verification only.
    try:
        await refresh_tls_context()
        logger.info("Trusted CA TLS context refreshed.")
    except Exception as e:
        logger.warning("Could not refresh trusted CA TLS context: %s", e)

    if configured:
        # A completed setup burns any bootstrap token minted while fresh.
        invalidate_setup_token()
    else:
        # Generate (and log) the one-time setup token for this boot. It is
        # never exposed via the API; the operator reads it from this log.
        get_or_create_setup_token()
        logger.warning(
            "Ampy3 is not configured yet: only the setup endpoint (plus its "
            "public setup-status probe), health checks, and static assets are "
            "served. Complete setup in the wizard using the setup token above."
        )

    # Align the local stub session row with the persisted auth choice:
    # created (random id) only when configured with auth off, revoked when
    # configured with auth on. Never seeded before overrides load.
    if configured:
        try:
            if settings.require_auth:
                await revoke_local_stub_session()
            else:
                await ensure_local_stub_session()
        except Exception as e:
            logger.warning("Failed to sync local stub session: %s", e)

    # Persist the configured flag and publish it so the worker can start.
    # The flag also covers workers starting after the publish.
    if configured:
        try:
            from app.services import get_valkey_client

            valkey = get_valkey_client()
            await valkey.set("app:configured", "1")
            await valkey.publish("app:configured", "1")
            logger.info("Published app:configured signal to Valkey")
        except Exception as e:
            logger.warning("Failed to publish app:configured signal: %s", e)

    if not settings.require_auth:
        logger.warning(
            "REQUIRE_AUTH=false — the API is running WITHOUT authentication. "
            "Do not expose this instance to untrusted networks."
        )

    # Purge expired sessions on startup
    try:
        await purge_expired_sessions()
    except Exception as e:
        logger.warning("Could not purge expired sessions: %s", e)

    try:
        plex_target = await get_sync_target("Plex")
        sections = await plex_target.get_sections()
        if not sections:
            logger.warning("Plex Client started but returned no library sections.")
        else:
            logger.info("Plex Client initialized successfully (%d sections).", len(sections))
    except Exception as e:
        logger.warning("Could not initialize PlexClient on startup: %s", e)

    try:
        await SchedulerService.start()
        logger.info("APScheduler started - scheduled syncs are now active")
    except Exception as e:
        logger.warning("Failed to start APScheduler: %s", e)

    try:
        start_dashboard_subscriber()
    except Exception as e:
        logger.warning("Failed to start dashboard realtime subscriber: %s", e)

    yield

    # Shutdown
    try:
        await stop_dashboard_subscriber()
    except Exception as e:
        logger.warning("Failed to stop dashboard realtime subscriber: %s", e)

    try:
        await SchedulerService.stop()
    except Exception as e:
        logger.warning("Failed to stop APScheduler: %s", e)

    try:
        plex_target = await get_sync_target("Plex")
        await plex_target.close()
    except Exception:
        pass
    try:
        await close_db()
    except Exception as e:
        logger.warning("Failed to close database connections: %s", e)
    logger.info("Ampy3 API shut down gracefully.")


# ── App ─────────────────────────────────────────────────────────────────

docs_url = "/docs" if settings.app_env != "production" else None
redoc_url = "/redoc" if settings.app_env != "production" else None
openapi_url = "/openapi.json" if settings.app_env != "production" else None

app = FastAPI(
    title="Ampy3 Sync API",
    description=(
        "Sync playlists from YouTube Music (and other sources) to Plex/Jellyfin "
        "using configurable match rules."
    ),
    version=__version__,
    redirect_slashes=False,
    docs_url=docs_url,
    redoc_url=redoc_url,
    openapi_url=openapi_url,
    lifespan=lifespan,
    openapi_tags=[
        {"name": "auth", "description": "Plex SSO authentication"},
        {
            "name": "playlists",
            "description": "Target playlist listing, search, sync, and track management",
        },
        {
            "name": "scheduled-syncs",
            "description": "Scheduled sync CRUD and manual trigger actions",
        },
        {"name": "match-rules", "description": "Music matching rule configuration and testing"},
        {
            "name": "settings",
            "description": "Runtime configuration (Plex, Jellyfin, YouTube Music)",
        },
        {"name": "targets", "description": "Available sync target platforms"},
        {"name": "sources", "description": "Available sync source platforms and auth testing"},
        {"name": "audit", "description": "Audit log querying"},
    ],
)

# ── Session middleware ──────────────────────────────────────────────────


@app.middleware("http")
async def session_middleware(request: Request, call_next):
    """Extract and validate the session cookie on every request.

    When ``REQUIRE_AUTH=false`` this is a no-op.  When enabled, every
    ``/api/*`` request (except public paths) must carry a valid signed
    cookie.  The decoded user dict is stored on ``request.state.user``.

    Mutating API requests must also echo the CSRF cookie in
    ``X-CSRF-Token`` (signed double-submit, bound to the session; see
    ``auth/csrf.py``); the check runs before any handler so a forged
    request never reaches business logic. Rejections (401/403) are
    written to the audit log sampled per event type -- see
    ``services/audit.py:log_security_event``.
    """
    request.state.user = None
    path = request.url.path

    # Bearer is the only API credential besides the session cookie: it is
    # resolved before CSRF so a token that actually validates can waive it
    # (never on login/logout/OIDC/setup), and a present-but-invalid token
    # fails closed with a uniform 401 -- it never falls back to the cookie.
    bearer = bearer_plaintext(request.headers) if path.startswith("/api/") else None
    token_principal = None
    if bearer is not None:
        token_principal = await authenticate_bearer(bearer)
        if token_principal is None:
            await log_security_event(
                "security.bearer_rejected",
                "Invalid API bearer token rejected",
                resource_type="http",
                resource_id=path,
                details={"method": request.method, "path": path},
                actor_user_id=None,
            )
            return _no_store(
                _ensure_csrf_cookie(
                    problem_response(
                        request,
                        status=401,
                        code="invalid_token",
                        detail="invalid token",
                    ),
                    request,
                )
            )
        if is_token_forbidden_path(path, request.method):
            return _no_store(
                _ensure_csrf_cookie(
                    problem_response(
                        request,
                        status=403,
                        code="scope_forbidden",
                        detail="API token may not access this endpoint",
                    ),
                    request,
                )
            )
        if not scopes_allow_method(token_principal.scopes, request.method):
            return _no_store(
                _ensure_csrf_cookie(
                    problem_response(
                        request,
                        status=403,
                        code="insufficient_scope",
                        detail="API token lacks the required scope",
                    ),
                    request,
                )
            )

    if (
        requires_csrf(request)
        and not (token_principal is not None and not is_csrf_never_exempt_path(path))
        and not csrf_token_matches(request)
    ):
        await log_security_event(
            "security.csrf_rejected",
            "CSRF token missing or invalid",
            resource_type="http",
            resource_id=path,
            details={"method": request.method, "path": path},
            actor_user_id=None,
        )
        return _ensure_csrf_cookie(
            problem_response(
                request,
                status=403,
                code="csrf_error",
                detail="CSRF token missing or invalid",
            ),
            request,
        )

    # Unconfigured-state gate: until setup persists a secret_key row, every
    # /api/* route except the setup POST and the setup-status probe is denied
    # -- including when require_auth is off (auth-off is only reachable as a
    # persisted post-setup choice). Health, static SPA/assets, and
    # CSRF-cookie issuance (needed by the wizard) stay available.
    if (
        path.startswith("/api/")
        and not _is_configured(request)
        and not _unconfigured_allows(request)
    ):
        await log_security_event(
            "security.unauthenticated",
            "Request denied while unconfigured",
            resource_type="http",
            resource_id=path,
            details={"method": request.method, "path": path, "reason": "not_configured"},
            actor_user_id=None,
        )
        response = problem_response(
            request, status=401, code="not_configured", detail="not configured"
        )
        return _ensure_csrf_cookie(response, request)

    if not current_settings().require_auth:
        # A validated bearer still wins when auth is off: token management is
        # disabled, but the token is honoured for ordinary API calls and its
        # scopes stay enforced (fail-closed, never the local stub).
        if token_principal is not None:
            return _no_store(await _serve_token(request, token_principal, call_next))
        # Mirror the stub user returned by ``get_current_user`` so audit
        # entries raised in no-auth mode are attributed to the same identity
        # the API acts as.
        set_audit_actor({"plex_user_id": "local"})
        try:
            response = await call_next(request)
        finally:
            set_audit_actor(None)
        return _ensure_csrf_cookie(response, request)

    # Only enforce on API routes
    if not path.startswith("/api/"):
        set_audit_actor(None)
        return _ensure_csrf_cookie(await call_next(request), request)

    # Allow public auth endpoints
    if path in PUBLIC_PATHS:
        set_audit_actor(None)
        return _ensure_csrf_cookie(await call_next(request), request)

    async def _unauthenticated(reason: str):
        await log_security_event(
            "security.unauthenticated",
            "Unauthenticated API request rejected",
            resource_type="http",
            resource_id=path,
            details={"method": request.method, "path": path, "reason": reason},
            actor_user_id=None,
        )
        return _ensure_csrf_cookie(
            problem_response(request, status=401, detail="unauthenticated"), request
        )

    if token_principal is not None:
        return _no_store(await _serve_token(request, token_principal, call_next))

    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return await _unauthenticated("missing_session")

    try:
        signing_key = get_session_signing_key()
    except RuntimeError:
        # No usable secret: refuse rather than verify against a well-known key.
        return await _unauthenticated("no_signing_key")

    user = await verify_session(token, signing_key)
    if user is None:
        return await _unauthenticated("invalid_session")

    request.state.user = user
    set_audit_actor(user)
    try:
        response = await call_next(request)
    finally:
        set_audit_actor(None)
    return _ensure_csrf_cookie(response, request)


def _token_user(principal: TokenPrincipal) -> dict:
    """The request identity for a validated bearer caller.

    The owner id is the audit actor; the token name is display-only and
    neither the plaintext nor its digest ever appears here.
    """
    return {
        "plex_user_id": principal.owner_id,
        "username": f"api-token:{principal.name}",
        "email": None,
        "thumb": None,
        "plex_token": "",
        "session_id": None,
        "auth_method": "token",
        "api_token_id": principal.id,
        "token_scopes": list(principal.scopes),
    }


async def _serve_token(request: Request, principal: TokenPrincipal, call_next):  # noqa: ANN001
    """Run the handler as the token principal with audit attribution."""
    user = _token_user(principal)
    request.state.user = user
    set_audit_actor(user)
    try:
        return await call_next(request)
    finally:
        set_audit_actor(None)


def _no_store(response):  # noqa: ANN001, ANN202
    """Token-authenticated responses must never be cached."""
    response.headers["Cache-Control"] = "no-store"
    return response


def _ensure_csrf_cookie(response, request: Request):  # noqa: ANN001, ANN202
    """Give the client a CSRF token cookie if it does not have a valid one.

    A token is (re)issued when the client has none, when it fails
    signature verification for the request's current binding (login,
    logout, secret rotation, and auth-mode transitions all change the
    binding or the signing key), or never when the handler already set
    a fresh CSRF cookie on this response (login/logout/rotate handlers
    rotate explicitly for their post-transition binding).
    """
    try:
        raw_headers = response.headers.raw
    except AttributeError:
        raw_headers = []
    for key, value in raw_headers:
        if key.lower() == b"set-cookie" and value.startswith(f"{CSRF_COOKIE}=".encode()):
            return response
    token = request.cookies.get(CSRF_COOKIE)
    if token and verify_csrf_token(token, csrf_binding_id(request)):
        return response
    set_csrf_cookie(response, request, secure=_cookie_secure(request))
    return response


# CORS must wrap session_middleware so unauthenticated OPTIONS preflights
# get CORS headers instead of a bare 401. The body-size cap sits outside
# CORS (oversized bodies are rejected before any routing/auth work) and
# the security-headers middleware sits outside that so even early
# 401/403/413 responses carry the security headers.
# MetricsMiddleware sits just inside RequestIdMiddleware (so the
# request-id test's outermost fact is unchanged) but outside the
# security/body-limit/CORS/session chain, so even their early
# 401/403/413 responses are counted. RequestIdMiddleware is outermost
# of all (added last): it binds the correlation ID before any of the
# above run (so their rejection logs carry it) and stamps X-Request-ID
# onto every response they produce.
app.add_middleware(DynamicCORSMiddleware)
app.add_middleware(RequestBodyLimitMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(MetricsMiddleware)
app.add_middleware(TrustedProxyMiddleware)
app.add_middleware(SettingsContextMiddleware)
app.add_middleware(RequestIdMiddleware)

# ── Routers ─────────────────────────────────────────────────────────────

register_routers(app)

# Domain errors (services) map to HTTP statuses in one place.
register_exception_handlers(app)


@app.get("/health", response_model=HealthResponse)
async def health():
    """Liveness probe for container healthchecks."""
    return {"status": "ok"}


# Prometheus scrape endpoint (DP9: collector-ready only, no Prometheus
# shipped by this repo). Plain Starlette route -- deliberately not an
# APIRoute, so it stays out of the generated OpenAPI/SPA schema.
# Unauthenticated by design: the session gate only applies to /api/*,
# so /metrics stays reachable for scrapes with REQUIRE_AUTH on (and
# before setup completes). Restrict it at the reverse proxy / network
# ACL -- see docs/operations/monitoring.md.
app.add_route("/metrics", metrics_endpoint, methods=["GET"])


# The probe service is resolved from app.state (see app/readiness.py):
# tests inject one instead of patching database internals, and the route
# stays a thin parse/call/serialize layer.


@app.get(
    "/health/ready",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "Not ready"}},
)
@app.get(
    "/readyz",
    response_model=ReadinessResponse,
    responses={503: {"model": ReadinessResponse, "description": "Not ready"}},
)
async def health_ready(request: Request):
    """Readiness probe: report OK only when the database is reachable.

    ``/readyz`` is the canonical alias siblinged to the liveness path
    ``/health``; ``/health/ready`` is kept verbatim as the legacy alias.
    Both return the same typed body at 200/503, never raise, and carry
    ``Cache-Control: no-store``.
    """
    database = await get_readiness_service(request.app).database_status()
    ready = database == "ok"
    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "checks": {"database": database},
        },
        headers={"Cache-Control": "no-store"},
    )


# ── Static files / SPA ──────────────────────────────────────────────────

web_dist_path = Path(__file__).parent.parent / "web" / "dist"
if web_dist_path.exists():
    app.mount("/assets", StaticFiles(directory=web_dist_path / "assets"), name="assets")

    @app.get("/{path:path}")
    async def serve_spa(path: str, request: Request):
        """Serve SPA - return index.html for browser (non-API) routes.

        Unknown API-space and probe-shaped paths are machine paths:
        they answer JSON 404, never SPA HTML, so no checker probing
        an unregistered ops path can mistake the shell for health.
        The real probe routes (/health, /health/ready, /readyz) are
        registered above and never reach this catch-all on GET.
        """
        first_segment = path.split("/", 1)[0]
        if (
            path == "api"
            or path.startswith("api/")
            or first_segment in {"health", "healthz", "ready", "readyz", "livez", "healthcheck"}
        ):
            return problem_response(request, status=404, detail="Not Found")
        # Confine file serving to the web dist directory to prevent path traversal
        web_dist_resolved = web_dist_path.resolve()
        requested = (web_dist_resolved / path).resolve()
        if requested.is_file() and requested.is_relative_to(web_dist_resolved):
            return FileResponse(requested)
        return FileResponse(
            web_dist_path / "index.html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )
