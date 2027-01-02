"""Prometheus /metrics: RED + process/platform/GC + one domain gauge (T66a).

Real-app cases go through main.app (TestClient, no lifespan/DB -- the
domain-gauge refresh monkeypatch keeps them DB-free); middleware-unit
cases use tiny FastAPI apps so template collapse and fault injection do
not depend on auth/DB state. The seeded-gauge case patches
app.db.AsyncSessionLocal at a file-backed SQLite factory, which the
endpoint's lazy refresh picks up on scrape.
"""

import re
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest
from quoin_metrics import FLEET_BUCKETS, HttpMetrics, render
from quoin_metrics import MetricsMiddleware as SharedMetricsMiddleware
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app import main, metrics
from app.core import http_middleware
from app.core.http_middleware import MetricsMiddleware
from app.db import Base
from app.models import ScheduledPlaylistSync, SyncRun, UserSession
from app.settings import settings

_HAS_PROC = Path("/proc/self/stat").exists()

_LABEL_RE = re.compile(r'(\w+)="((?:[^"\\]|\\.)*)"')


@pytest.fixture
def _scrape_without_db(monkeypatch):
    """Keep the on-scrape gauge refresh out of the database in unit cases."""

    async def _noop() -> None:
        return None

    monkeypatch.setattr(metrics, "refresh_sync_run_gauge", _noop)


@contextmanager
def _app_configured(value):
    """Save/restore app.state.configured (see test_unconfigured_gate)."""
    state = main.app.state
    try:
        old = state.configured
        had_old = True
    except AttributeError:
        old = None
        had_old = False
    state.configured = value
    try:
        yield
    finally:
        if had_old:
            state.configured = old
        else:
            with suppress(AttributeError, KeyError):
                del state.configured


def _client() -> TestClient:
    return TestClient(main.app, raise_server_exceptions=False)


def _registry_text() -> str:
    return generate_latest(metrics.REGISTRY).decode()


def _series(text: str, metric: str) -> dict[tuple[tuple[str, str], ...], float]:
    values: dict[tuple[tuple[str, str], ...], float] = {}
    # Greedy label capture: route templates contain braces themselves
    # (endpoint="/items/{item_id}"), so match to the closing brace that
    # precedes the trailing value.
    pattern = re.compile(rf"^{re.escape(metric)}(?:\{{(.*)\}})? ([0-9.eE+-]+)$", re.MULTILINE)
    for labels_text, raw_value in pattern.findall(text):
        labels = tuple(sorted(_LABEL_RE.findall(labels_text or "")))
        values[labels] = float(raw_value)
    return values


def _value(text: str, metric: str, **labels: str) -> float:
    series = _series(text, metric)
    return series.get(tuple(sorted(labels.items())), 0.0)


def _red_count(metric: str, **labels: str) -> float:
    return _value(_registry_text(), metric, **labels)


# -- Endpoint shape: RED + process/platform/GC + domain ---------------------


def test_metrics_serves_red_process_and_domain_series(_scrape_without_db):
    client = _client()
    assert client.get("/health").status_code == 200
    response = client.get("/metrics")
    assert response.status_code == 200
    assert response.headers["content-type"] == CONTENT_TYPE_LATEST
    text = response.text

    # RED: counter + histogram keyed by route template.
    assert (
        _value(text, "ampy3_http_requests_total", method="GET", endpoint="/health", status="200")
        >= 1
    )
    assert _series(text, "ampy3_http_request_duration_seconds_count")
    assert _series(text, "ampy3_http_request_duration_seconds_bucket")

    # Platform and GC collectors render on every platform; the process
    # collector only exposes series where /proc provides them (Linux CI).
    assert "# HELP python_info Python platform information" in text
    assert "# HELP python_gc_objects_collected_total " in text
    if _HAS_PROC:
        assert "process_resident_memory_bytes " in text
        assert "process_cpu_seconds_total " in text

    # Domain gauge present with both bounded status series.
    assert _series(text, "ampy3_sync_runs")

    # No duplicate-registration scrape errors leaked into the exposition.
    assert "Duplicated timeseries" not in text


def test_metrics_scrape_does_not_feed_itself(_scrape_without_db):
    client = _client()
    client.get("/metrics")
    client.get("/metrics")
    series = _series(_registry_text(), "ampy3_http_requests_total")
    assert all(dict(labels).get("endpoint") != "/metrics" for labels in series)


def test_register_runtime_collectors_is_idempotent():
    registry = CollectorRegistry(auto_describe=True)
    metrics.register_runtime_collectors(registry)
    metrics.register_runtime_collectors(registry)
    text = generate_latest(registry).decode()
    assert text.count("# HELP python_info ") == 1
    assert text.count("# HELP python_gc_objects_collected_total ") == 1
    if _HAS_PROC:
        assert text.count("# HELP process_resident_memory_bytes ") == 1


def test_register_runtime_collectors_is_idempotent_on_module_registry():
    metrics.register_runtime_collectors()
    metrics.register_runtime_collectors()
    text = _registry_text()
    assert text.count("# HELP python_info ") == 1
    assert text.count("# HELP python_gc_objects_collected_total ") == 1


def test_repeated_app_reuse_serves_metrics_without_duplicates(_scrape_without_db):
    for _ in range(2):
        response = _client().get("/metrics")
        assert response.status_code == 200
        assert response.text.count("# HELP python_info ") == 1
        assert response.text.count("# HELP python_gc_objects_collected_total ") == 1
        assert "Duplicated timeseries" not in response.text


# -- Template collapse, fallback, bounded labels -----------------------------


def test_two_ids_collapse_to_one_template_series():
    app = FastAPI()
    app.add_middleware(MetricsMiddleware)

    @app.get("/items/{item_id}")
    def get_item(item_id: int):
        return {"item_id": item_id}

    client = TestClient(app, raise_server_exceptions=False)
    labels = {"method": "GET", "endpoint": "/items/{item_id}", "status": "200"}
    before = _red_count("ampy3_http_requests_total", **labels)
    assert client.get("/items/101").status_code == 200
    assert client.get("/items/202").status_code == 200
    after = _red_count("ampy3_http_requests_total", **labels)
    assert after - before == 2

    series = _series(_registry_text(), "ampy3_http_requests_total")
    endpoints = {dict(lbls).get("endpoint", "") for lbls in series}
    assert "/items/{item_id}" in endpoints
    assert not any("101" in ep or "202" in ep for ep in endpoints)


def _fallback_404_count(text: str) -> float:
    # Bounded fallbacks for unknown paths: 'unmatched' when no route at
    # all matched (fresh checkout, no SPA build), or the SPA catch-all
    # template '/{path:path}' when web/dist exists locally and its
    # handler answers the JSON 404 for api-space paths.
    series = _series(text, "ampy3_http_requests_total")
    return sum(
        value
        for labels, value in series.items()
        if dict(labels).get("method") == "GET"
        and dict(labels).get("status") == "404"
        and dict(labels).get("endpoint") in {"unmatched", "/{path:path}"}
    )


def test_custom_method_tokens_collapse_to_other_series():
    # Outermost pre-auth recording must never mint a series per
    # attacker-chosen method token: non-whitelisted methods collapse
    # to OTHER at the single recording seam (counter and histogram).
    client = TestClient(_tiny_app(), raise_server_exceptions=False)
    labels = {"method": "OTHER", "endpoint": "/items/{item_id}", "status": "405"}
    before = _red_count("ampy3_http_requests_total", **labels)
    assert client.request("PURGE", "/items/1").status_code == 405
    assert client.request("FROBNICATE", "/items/2").status_code == 405
    after = _red_count("ampy3_http_requests_total", **labels)
    assert after - before == 2

    series = _series(_registry_text(), "ampy3_http_requests_total")
    methods = {dict(lbls).get("method", "") for lbls in series}
    assert "OTHER" in methods
    assert methods.isdisjoint({"PURGE", "FROBNICATE"})


def test_unmatched_404_collapses_to_bounded_fallback(_scrape_without_db, monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    before = _fallback_404_count(_registry_text())
    with _app_configured(True):
        response = _client().get("/api/v1/definitely-not-a-route-xyz")
    assert response.status_code == 404
    after = _fallback_404_count(_registry_text())
    assert after - before >= 1

    series = _series(_registry_text(), "ampy3_http_requests_total")
    endpoints = {dict(lbls).get("endpoint", "") for lbls in series}
    assert endpoints & {"unmatched", "/{path:path}"}
    assert not any("definitely-not-a-route-xyz" in ep for ep in endpoints)


def test_labels_remain_bounded(_scrape_without_db, monkeypatch):
    monkeypatch.setattr(settings, "require_auth", False)
    client = _client()
    client.get("/health")
    with _app_configured(True):
        client.get("/api/v1/definitely-not-a-route-xyz")
    text = client.get("/metrics").text

    allowed = {
        "ampy3_http_requests_total": {"method", "endpoint", "status"},
        "ampy3_http_request_duration_seconds": {"method", "endpoint"},
        "ampy3_http_request_duration_seconds_count": {"method", "endpoint"},
        "ampy3_http_request_duration_seconds_sum": {"method", "endpoint"},
        "ampy3_http_request_duration_seconds_bucket": {"method", "endpoint", "le"},
        "ampy3_sync_runs": {"status"},
    }
    for metric, names_allowed in allowed.items():
        for labels in _series(text, metric):
            assert {name for name, _ in labels} <= names_allowed, (metric, labels)

    gauge_statuses = {
        dict(labels)["status"] for labels in _series(text, "ampy3_sync_runs") if dict(labels)
    }
    assert gauge_statuses <= {"pending", "running"}


# -- Auth gate placement -------------------------------------------------------


def test_auth_gate_does_not_block_scrape(_scrape_without_db, monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    client = _client()
    with _app_configured(True):
        # Scrape is reachable unauthenticated; the API gate is still live.
        assert client.get("/metrics").status_code == 200
        assert client.get("/api/v1/settings/").status_code == 401


def test_unconfigured_gate_does_not_block_scrape(_scrape_without_db, monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    with _app_configured(False):
        assert _client().get("/metrics").status_code == 200


# -- Fail-open collection --------------------------------------------------------


def _tiny_app():
    app = FastAPI()
    app.add_middleware(MetricsMiddleware)

    @app.get("/items/{item_id}")
    def get_item(item_id: int):
        return {"item_id": item_id}

    @app.get("/boom")
    def boom():
        raise RuntimeError("handler exploded")

    return app


def test_metrics_fault_injection_does_not_break_request(monkeypatch):
    def _explode(*args, **kwargs):
        raise RuntimeError("metrics backend down")

    monkeypatch.setattr(metrics.HTTP_METRICS, "record", _explode)
    client = TestClient(_tiny_app(), raise_server_exceptions=False)
    response = client.get("/items/7")
    assert response.status_code == 200
    assert response.json() == {"item_id": 7}
    # Even the downstream-exception path stays fail-open for recording.
    assert client.get("/boom").status_code == 500


def test_downstream_exception_recorded_as_500():
    labels = {"method": "GET", "endpoint": "/boom", "status": "500"}
    before = _red_count("ampy3_http_requests_total", **labels)
    client = TestClient(_tiny_app(), raise_server_exceptions=False)
    assert client.get("/boom").status_code == 500
    after = _red_count("ampy3_http_requests_total", **labels)
    assert after - before == 1


# -- quoin-metrics adoption parity ---------------------------------------------


def test_http_metric_contract_matches_current_series_and_buckets():
    assert issubclass(http_middleware.MetricsMiddleware, SharedMetricsMiddleware)
    assert isinstance(metrics.HTTP_METRICS, HttpMetrics)
    assert metrics.HTTP_REQUESTS_TOTAL is metrics.HTTP_METRICS.requests
    assert metrics.HTTP_REQUEST_DURATION_SECONDS is metrics.HTTP_METRICS.duration
    assert metrics.HTTP_METRICS.requests._labelnames == ("method", "endpoint", "status")
    assert metrics.HTTP_METRICS.duration._labelnames == ("method", "endpoint")
    assert tuple(metrics.HTTP_METRICS.duration._upper_bounds) == (*FLEET_BUCKETS, float("inf"))
    # The fleet set is exactly the pre-adoption Ampy3 literal.
    assert FLEET_BUCKETS == (0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)

    metrics.HTTP_METRICS.record("GET", "/__contract__", 204, 0.0)
    text = _registry_text()
    counter_labels = (("endpoint", "/__contract__"), ("method", "GET"), ("status", "204"))
    assert counter_labels in _series(text, "ampy3_http_requests_total")
    bucket_labels = [
        dict(labels)
        for labels in _series(text, "ampy3_http_request_duration_seconds_bucket")
        if dict(labels).get("endpoint") == "/__contract__"
    ]
    assert {float(labels["le"]) for labels in bucket_labels if labels["le"] != "+Inf"} == set(
        FLEET_BUCKETS
    )


def test_render_matches_metrics_endpoint_contract():
    metrics.HTTP_METRICS.record("GET", "/__render__", 200, 0.0)
    body, content_type = render(metrics.REGISTRY)
    assert content_type == CONTENT_TYPE_LATEST
    assert b'endpoint="/__render__"' in body
    assert b"ampy3_http_request_duration_seconds_bucket" in body


def test_metrics_middleware_skips_scrape_and_assets():
    app = FastAPI()
    app.add_middleware(MetricsMiddleware)

    @app.get("/items/{item_id}")
    def get_item(item_id: int):
        return {"item_id": item_id}

    @app.get("/metrics")
    def scrape():
        return "metrics"

    @app.get("/assets/{asset_path:path}")
    def asset(asset_path: str):
        return asset_path

    client = TestClient(app, raise_server_exceptions=False)
    item_labels = {"method": "GET", "endpoint": "/items/{item_id}", "status": "200"}
    before = _red_count("ampy3_http_requests_total", **item_labels)
    assert client.get("/items/1").status_code == 200
    assert client.get("/metrics").status_code == 200
    assert client.get("/assets/app.js").status_code == 200
    assert _red_count("ampy3_http_requests_total", **item_labels) - before == 1

    endpoints = {
        dict(labels).get("endpoint", "")
        for labels in _series(_registry_text(), "ampy3_http_requests_total")
    }
    assert "/metrics" not in endpoints
    assert not any(endpoint.startswith("/assets/") for endpoint in endpoints)


async def test_non_http_scopes_pass_through_unrecorded():
    seen: list[str] = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        raise AssertionError("nothing should be sent")

    middleware = MetricsMiddleware(app)
    await middleware({"type": "websocket", "path": "/__ws__"}, receive, send)
    assert seen == ["websocket"]
    endpoints = {
        dict(labels).get("endpoint", "")
        for labels in _series(_registry_text(), "ampy3_http_requests_total")
    }
    assert "/__ws__" not in endpoints


async def test_duration_stops_at_response_start(monkeypatch):
    """Protects: HTTP request duration stops at response headers (TTFB) and
    never includes streamed body time; the fake clock isolates the assertion
    from wall-clock timing."""
    endpoint = "/__ttfb__"
    counter_labels = {"method": "GET", "endpoint": endpoint, "status": "200"}
    before_count = _red_count("ampy3_http_requests_total", **counter_labels)
    before_sum = _value(
        _registry_text(),
        "ampy3_http_request_duration_seconds_sum",
        method="GET",
        endpoint=endpoint,
    )
    recorded_at_start: list[float] = []

    import quoin_metrics.middleware as metrics_middleware

    clock = [100.0]
    monkeypatch.setattr(
        metrics_middleware,
        "time",
        SimpleNamespace(perf_counter=lambda: clock[0]),
    )

    async def app(scope, receive, send):
        clock[0] = 100.25  # handler time before response headers
        await send({"type": "http.response.start", "status": 200, "headers": []})
        recorded_at_start.append(
            _red_count("ampy3_http_requests_total", **counter_labels) - before_count
        )
        clock[0] = 105.0  # streamed body time must not affect TTFB latency
        await send({"type": "http.response.body", "body": b"ok"})

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        return None

    middleware = MetricsMiddleware(app)
    scope = {
        "type": "http",
        "method": "GET",
        "path": endpoint,
        "route": SimpleNamespace(path=endpoint),
    }
    await middleware(scope, receive, send)
    after_sum = _value(
        _registry_text(),
        "ampy3_http_request_duration_seconds_sum",
        method="GET",
        endpoint=endpoint,
    )

    assert recorded_at_start == [1.0]
    assert after_sum - before_sum == pytest.approx(0.25)


async def test_exception_before_response_records_500_and_reraises():
    endpoint = "/__boom__"
    labels = {"method": "GET", "endpoint": endpoint, "status": "500"}
    before = _red_count("ampy3_http_requests_total", **labels)

    async def app(scope, receive, send):
        raise RuntimeError("handler exploded")

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        raise AssertionError("no response should be sent")

    middleware = MetricsMiddleware(app)
    scope = {
        "type": "http",
        "method": "GET",
        "path": endpoint,
        "route": SimpleNamespace(path=endpoint),
    }
    with pytest.raises(RuntimeError, match="handler exploded"):
        await middleware(scope, receive, send)
    assert _red_count("ampy3_http_requests_total", **labels) - before == 1


def test_method_label_whitelist_keeps_verbatim_case():
    endpoint = "/__method__"
    other = {"method": "OTHER", "endpoint": endpoint, "status": "200"}
    get = {"method": "GET", "endpoint": endpoint, "status": "200"}
    before_other = _red_count("ampy3_http_requests_total", **other)
    before_get = _red_count("ampy3_http_requests_total", **get)

    # quoin-metrics folds lowercase known verbs to uppercase; Ampy3 has
    # always matched the verbatim method against its uppercase whitelist.
    metrics.HTTP_METRICS.record("get", endpoint, 200, 0.0)
    assert _red_count("ampy3_http_requests_total", **other) - before_other == 1
    assert _red_count("ampy3_http_requests_total", **get) - before_get == 0

    metrics.HTTP_METRICS.record("GET", endpoint, 200, 0.0)
    assert _red_count("ampy3_http_requests_total", **get) - before_get == 1


# -- Domain gauge against seeded live state --------------------------------------


def test_domain_gauge_reflects_seeded_pending_runs(tmp_path, monkeypatch):
    sync_engine = create_engine(f"sqlite:///{(tmp_path / 'metrics.db').as_posix()}")
    Base.metadata.create_all(sync_engine)
    factory = sessionmaker(bind=sync_engine, expire_on_commit=False)
    now = datetime.now(UTC)
    with factory() as db:
        db.add(
            UserSession(
                id="metrics-session",
                plex_user_id="metrics-user",
                username="metrics-user",
                plex_token="test-token",
                expires_at=now + timedelta(days=1),
            )
        )
        db.flush()
        db.add(
            ScheduledPlaylistSync(
                user_id="metrics-user",
                source_url="https://example.invalid/playlist",
                target_playlist_name="Metrics Target",
                next_sync_at=now + timedelta(days=1),
            )
        )
        db.flush()
        sync_id = db.query(ScheduledPlaylistSync).one().id
        for status in ("pending", "pending", "running", "completed"):
            db.add(SyncRun(sync_id=sync_id, target_id="Plex", status=status))
        db.commit()

    async_engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'metrics.db').as_posix()}"
    )
    async_factory = async_sessionmaker(async_engine, expire_on_commit=False)
    monkeypatch.setattr(db_module, "AsyncSessionLocal", async_factory)
    try:
        response = _client().get("/metrics")
        assert response.status_code == 200
        assert _value(response.text, "ampy3_sync_runs", status="pending") == 2.0
        assert _value(response.text, "ampy3_sync_runs", status="running") == 1.0
    finally:
        # The registry is process-global: do not leak seeded counts.
        for status in metrics.ACTIVE_SYNC_RUN_STATUSES:
            metrics.SYNC_RUNS.labels(status=status).set(0)
