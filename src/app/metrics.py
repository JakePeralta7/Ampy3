"""Prometheus metrics for Ampy3 (scrape-ready only; Wave 5 / DP9).

Serves one explicit registry from the web process: HTTP RED series
(route templates only), the process/platform/GC collectors, and one
domain gauge (active sync runs by status). No Prometheus server is
shipped by this repo (DP9 ruling: the endpoint is collector-ready,
scrape-only) and there is no OTEL exporter (D15).

Process disposition: Ampy3 runs two process kinds -- the web service
(single uvicorn process, see docker/entrypoint.py; no --workers) and
Celery worker processes, which have no HTTP listener. Only the web
process imports this module and serves /metrics, so the in-process
collectors describe the web process. Worker-process metrics cannot be
exposed across processes without a multiprocess directory or a push
gateway; that redesign is deliberately out of scope. The domain gauge
is not worker-local state: it is a database count the web process can
read on scrape, so it stays truthful for runs claimed by workers.

Labels are bounded by construction: method is whitelisted to the
standard verbs (anything else collapses to OTHER), endpoint
is the matched route template (or the literal unmatched fallback),
status is the numeric HTTP status, and the domain gauge's status label
only ever carries pending/running. Raw paths, ids, and query strings
never reach a label.
"""

from __future__ import annotations

import asyncio
import logging
from threading import Lock
from weakref import WeakSet

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    GCCollector,
    Histogram,
    PlatformCollector,
    ProcessCollector,
    generate_latest,
)
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger(__name__)

# auto_describe is required for the platform and GC collectors: they only
# implement collect(), not describe(), so the registry discovers their series
# by collecting once at registration (and rejects duplicate names).
REGISTRY = CollectorRegistry(auto_describe=True)

# The web service is a single uvicorn process (docker/entrypoint.py passes no
# --workers), so the default in-process process, platform and GC collectors
# describe the serving process. prometheus_client multiprocess mode
# (PROMETHEUS_MULTIPROC_DIR) is intentionally not configured or supported:
# the Celery worker processes have no HTTP listener to scrape, and each web
# scrape reads the serving process's own statistics.
_runtime_collector_registries: WeakSet[CollectorRegistry] = WeakSet()
_runtime_collector_lock = Lock()


def register_runtime_collectors(registry: CollectorRegistry = REGISTRY) -> None:
    """Attach process/platform/GC collectors to registry once.

    Idempotent per registry: re-importing/reloading the module or reusing
    the app never registers duplicate collectors or timeseries.
    """
    with _runtime_collector_lock:
        if registry in _runtime_collector_registries:
            return
        ProcessCollector(registry=registry)
        PlatformCollector(registry=registry)
        GCCollector(registry=registry)
        _runtime_collector_registries.add(registry)


register_runtime_collectors()

HTTP_REQUESTS_TOTAL = Counter(
    "ampy3_http_requests_total",
    "Total number of HTTP requests",
    ["method", "endpoint", "status"],
    registry=REGISTRY,
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "ampy3_http_request_duration_seconds",
    "Duration of HTTP requests (time to first byte; see MetricsMiddleware)",
    ["method", "endpoint"],
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
    registry=REGISTRY,
)

# The one domain gauge: sync runs that are claimed but not terminal
# (pending/running -- the same pair the retention sweep spares and the
# pipeline claims against). Bounded enum label only.
ACTIVE_SYNC_RUN_STATUSES: tuple[str, ...] = ("pending", "running")
SYNC_RUNS = Gauge(
    "ampy3_sync_runs",
    "Sync runs awaiting or undergoing execution, by status (pending/running)",
    ["status"],
    registry=REGISTRY,
)
# Pre-seed both series so a scrape before the first successful refresh
# (e.g. database unreachable at boot) still exposes them at 0 rather than
# leaving the gauge absent.
for _status in ACTIVE_SYNC_RUN_STATUSES:
    SYNC_RUNS.labels(status=_status).set(0)

# Bound for the lazy on-scrape DB refresh, mirroring the readiness probe:
# a scrape must never hang on a saturated pool (pool_timeout is 30s).
_GAUGE_REFRESH_TIMEOUT_SECONDS = 2.0


# Deliberate deviation from the Gateway RED pattern (which labels with the
# raw ASGI method): Ampy3 records at an outermost pre-auth middleware,
# so an attacker-chosen method token would otherwise mint unbounded
# series (unauthenticated cardinality DoS). The method label is
# whitelisted at this single recording seam -- counter and histogram
# both go through it -- and everything else, including empty, becomes
# OTHER.
HTTP_METHOD_LABELS: frozenset[str] = frozenset(
    {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
)


def _method_label(method: str) -> str:
    return method if method in HTTP_METHOD_LABELS else "OTHER"


def record_http_request(method: str, endpoint: str, status: int, duration: float) -> None:
    """Record one HTTP request's RED observation. Callers fail open."""
    method_label = _method_label(method)
    HTTP_REQUESTS_TOTAL.labels(method=method_label, endpoint=endpoint, status=str(status)).inc()
    HTTP_REQUEST_DURATION_SECONDS.labels(method=method_label, endpoint=endpoint).observe(duration)


async def refresh_sync_run_gauge() -> None:
    """Refresh the sync-run gauge from live database state.

    One grouped COUNT over sync_runs filtered to the active statuses.
    Raises on database failure; the endpoint catches and serves the last
    known values instead of failing the scrape.
    """
    from sqlalchemy import func, select

    from src.app.db import AsyncSessionLocal
    from src.app.models import SyncRun

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(SyncRun.status, func.count(SyncRun.id))
            .where(SyncRun.status.in_(ACTIVE_SYNC_RUN_STATUSES))
            .group_by(SyncRun.status)
        )
        counts = {str(status): int(count) for status, count in result.all()}
    for status in ACTIVE_SYNC_RUN_STATUSES:
        SYNC_RUNS.labels(status=status).set(counts.get(status, 0))


async def metrics_endpoint(request: Request | None = None) -> Response:
    """GET /metrics: refresh the domain gauge lazily, then render.

    The refresh is bounded and fail-open (mirrors the Plogger ops
    endpoint): if the database is unreachable or slow, the scrape still
    returns 200 with the last known gauge values, so a database outage
    cannot take the RED/process series down with it. Only a failure of
    the registry render itself can 500 here. The request argument is
    injected by Starlette routing and intentionally unused.
    """
    try:
        await asyncio.wait_for(refresh_sync_run_gauge(), timeout=_GAUGE_REFRESH_TIMEOUT_SECONDS)
    except Exception as exc:  # noqa: BLE001 - scrape must stay available
        logger.warning("Sync-run gauge refresh failed; serving last known values: %s", exc)
    return Response(content=generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
