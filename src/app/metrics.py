"""Prometheus metrics for Ampy3 (scrape-ready only; Wave 5 / DP9).

Serves one explicit registry from the web process: HTTP RED series
(route templates only), the process/platform/GC collectors, and one
domain gauge (active sync runs by status). No Prometheus server is
shipped by this repo (DP9 ruling: the endpoint is collector-ready,
scrape-only) and there is no OTEL exporter (D15).

The HTTP RED pair, its fleet bucket set, the runtime collector bootstrap,
the fail-open ASGI seam and the text render come from quoin-metrics; this
module keeps Ampy3's registry, its exact method-label bounding and its
domain gauge.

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

from prometheus_client import CollectorRegistry, Gauge
from quoin_metrics import HttpMetrics, render
from quoin_metrics import register_runtime_collectors as _register_runtime_collectors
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


def register_runtime_collectors(registry: CollectorRegistry = REGISTRY) -> None:
    """Attach process/platform/GC collectors to registry once.

    Thin Ampy3 wrapper over 'quoin_metrics.register_runtime_collectors',
    kept so existing callers keep the no-argument call shape. Idempotent
    per registry: re-importing/reloading the module or reusing the app
    never registers duplicate collectors or timeseries.
    """
    _register_runtime_collectors(registry)


register_runtime_collectors()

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


class _Ampy3HttpMetrics(HttpMetrics):
    """Shared RED pair with Ampy3's exact method-label bounding.

    quoin-metrics uppercases known verbs before bounding; Ampy3 records at
    an outermost pre-auth seam and has always matched the verbatim method
    against the uppercase whitelist, so a lowercase or non-standard token
    collapses to OTHER instead of being folded into a known verb.
    """

    def record(self, method: str, route: str, status: int, duration: float) -> None:
        super().record(_method_label(method), route, status, duration)


HTTP_METRICS = _Ampy3HttpMetrics(
    "ampy3",
    REGISTRY,
    route_label="endpoint",
    method_label="method",
    status_label="status",
)
HTTP_REQUESTS_TOTAL = HTTP_METRICS.requests
HTTP_REQUEST_DURATION_SECONDS = HTTP_METRICS.duration


def record_http_request(method: str, endpoint: str, status: int, duration: float) -> None:
    """Record one HTTP request's RED observation through the shared pair."""
    HTTP_METRICS.record(method, endpoint, status, duration)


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
    body, content_type = render(REGISTRY)
    return Response(content=body, media_type=content_type)
