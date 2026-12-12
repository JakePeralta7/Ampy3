"""Task 13: performance and scalability measurements as assertions.

Each test counts the expensive operation (YAML compiles, target searches,
SQL statements, upstream fetches) rather than asserting wall-clock speed:

* rule compile-once (spy on validate/layout, executor plan reuse);
* in-run target search cache hits and Plex artist-expansion reuse,
  including exact-ID/duration criteria sensitivity;
* Finalize single track load + SQL latest-per-target stats;
* history/pipeline read paths (no per-run track loading, window SQL);
* list_schedules EXISTS running flag (real sqlite);
* config fingerprint targeted keys + framing;
* YT cache keys (limit + session tag + auth snapshot once) and
  per-key singleflight;
* TargetService fingerprint self-check and worker check TTL;
* retention sweep safety rails (sqlite) and migration 008 guard.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import yaml
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import src.app.models  # noqa: F401
from alembic import command
from src.app.core.models import TrackMetadata
from src.app.core.search_cache import (
    TargetSearchCache,
    cached_search,
    current_search_cache,
    search_cache_key,
)
from src.app.core.services.matcher import MatchEngine, clear_rule_canvas_cache
from src.app.core.targets.plex.search import PlexSearchManager
from src.app.db import Base
from src.app.models import (
    AuditLog,
    MatchRule,
    PlaylistTrack,
    PlaylistTrackTarget,
    ScheduledPlaylistSync,
    SyncRun,
    SyncRunTrack,
)
from src.app.services.config_fingerprint import (
    TARGET_FINGERPRINT_KEYS,
    _fingerprint_for_rows,
)

_RULE_YAML = yaml.safe_dump(
    {
        "name": "T13",
        "nodes": {
            "source": {"type": "track_source"},
            "search": {
                "type": "search",
                "config": {
                    "fields": ["search_title", "search_artist"],
                    "max_results": 25,
                },
            },
            "match": {
                "type": "match_fuzzy",
                "config": {
                    "title_threshold": 0.75,
                    "title_weight": 0.6,
                    "artist_weight": 0.4,
                },
            },
            "output": {"type": "match_output"},
        },
        "edges": [
            {"from": "source", "to": "search"},
            {"from": "search", "to": "match", "target_handle": "candidates"},
            {"from": "match", "to": "output"},
        ],
    },
    sort_keys=False,
)


def _rule(rule_id: int = 7, yaml_text: str = _RULE_YAML) -> SimpleNamespace:
    return SimpleNamespace(id=rule_id, name="T13", priority=0, yaml_content=yaml_text)


class _CountingTarget:
    """Target stub counting search_library calls."""

    target_id = "Counting"

    def __init__(self) -> None:
        self.search_calls: list[dict] = []

    async def search_library(self, title="", artist="", album="", genre="", **kwargs):  # noqa: ANN001
        self.search_calls.append({"title": title, "artist": artist, "album": album, **kwargs})
        return [
            {
                "item_id": "item-1",
                "title": title or "Song",
                "artist_name": artist or "Artist",
                "album_name": album or "",
                "duration_ms": kwargs.get("duration_ms") or 200_000,
            }
        ]

    async def search_title_only(self, title: str):  # noqa: ANN001
        return await self.search_library(title=title)

    async def search_artist_tracks(self, artist: str, genre: str = ""):  # noqa: ANN001
        return await self.search_library(artist=artist)


# ── Rule compile-once ─────────────────────────────────────────────


async def test_engine_compiles_rule_once_across_tracks(monkeypatch):
    import src.app.match_rules.parser as parser_mod
    import src.app.match_rules.validator as validator_mod

    clear_rule_canvas_cache()
    counts = {"validate": 0, "canvas": 0}
    orig_validate = validator_mod.validate_rule_yaml
    orig_canvas = parser_mod.yaml_to_canvas

    def counting_validate(text):  # noqa: ANN001
        counts["validate"] += 1
        return orig_validate(text)

    def counting_canvas(rule_def):  # noqa: ANN001
        counts["canvas"] += 1
        return orig_canvas(rule_def)

    monkeypatch.setattr(validator_mod, "validate_rule_yaml", counting_validate)
    monkeypatch.setattr(parser_mod, "yaml_to_canvas", counting_canvas)

    engine = MatchEngine(_CountingTarget())
    rule = _rule()
    for i in range(3):
        matches = await engine.run(
            TrackMetadata(title=f"Song {i}", artist_name="Artist", album_name="Album"),
            rules=[rule],
        )
        assert matches

    # One compile for the whole MatchPhase-equivalent run of tracks.
    assert counts == {"validate": 1, "canvas": 1}
    # Executor plan compiled once and reused (same canvas identity).
    assert len(engine._executor._plans) == 1

    # A changed YAML body under the same rule id recompiles exactly once.
    changed = _RULE_YAML.replace("0.75", "0.74")
    await engine.run(TrackMetadata(title="Song", artist_name="Artist"), rules=[_rule(7, changed)])
    assert counts == {"validate": 2, "canvas": 2}


async def test_rule_list_rendering_uses_compile_cache(monkeypatch):
    import src.app.match_rules.validator as validator_mod

    clear_rule_canvas_cache()
    counts = {"validate": 0}
    orig_validate = validator_mod.validate_rule_yaml

    def counting_validate(text):  # noqa: ANN001
        counts["validate"] += 1
        return orig_validate(text)

    monkeypatch.setattr(validator_mod, "validate_rule_yaml", counting_validate)

    from src.app.services.match_rules import MatchRuleService

    rule = MatchRule(
        id=9,
        name="T13 render",
        priority=0,
        is_active=True,
        is_default=False,
        yaml_content=_RULE_YAML,
    )
    first = MatchRuleService._model_to_out(rule)
    second = MatchRuleService._model_to_out(rule)

    assert counts["validate"] == 1
    assert first["canvas"]["nodes"] and second["canvas"]["nodes"]


# ── In-run search cache ───────────────────────────────────────────


async def test_search_cache_dedupes_identical_criteria_within_run():
    target = _CountingTarget()
    engine = MatchEngine(target)
    track = TrackMetadata(
        title="Song", artist_name="Artist", album_name="Album", duration_ms=200_000
    )

    first = await engine.run(track, rules=[_rule()])
    second = await engine.run(track, rules=[_rule()])

    assert first and second
    assert len(target.search_calls) == 1


async def test_search_cache_key_includes_exact_id_and_duration_criteria():
    target = _CountingTarget()
    engine = MatchEngine(target)
    base = TrackMetadata(title="Song", artist_name="Artist", duration_ms=200_000)

    await engine.run(base, rules=[_rule()])
    # Same track + ISRC: a different search (exact-ID path may pre-select
    # differently), so it must miss the cache.
    with_isrc = TrackMetadata(
        title="Song", artist_name="Artist", duration_ms=200_000, isrc="DEZ032400001"
    )
    await engine.run(with_isrc, rules=[_rule()])
    # Repeat of the ISRC search hits.
    await engine.run(with_isrc, rules=[_rule()])
    assert len(target.search_calls) == 2

    # Different duration also changes Plex pre-selection: another miss.
    other_duration = TrackMetadata(
        title="Song", artist_name="Artist", duration_ms=100_000, isrc="DEZ032400001"
    )
    await engine.run(other_duration, rules=[_rule()])
    assert len(target.search_calls) == 3


def test_search_cache_key_normalizes_case_and_whitespace():
    key_a = search_cache_key(
        "Plex", "search_library:t_a", title="  Blue   Monday ", artist="New Order"
    )
    key_b = search_cache_key("Plex", "search_library:t_a", title="blue monday", artist="NEW ORDER")
    key_c = search_cache_key("Plex", "search_library:t_a", title="blue monday", artist="New Order!")
    assert key_a == key_b
    assert key_a != key_c


def test_search_cache_stores_deep_copies():
    cache = TargetSearchCache()
    key = search_cache_key("Plex", "x", title="Song")
    original = [{"item_id": "1", "title": "Song"}]
    cache.set(key, original)
    original[0]["title"] = "Mutated"
    hit = cache.get(key)
    assert hit == [{"item_id": "1", "title": "Song"}]
    hit[0]["title"] = "Mutated again"
    assert cache.get(key) == [{"item_id": "1", "title": "Song"}]


# ── Plex artist-expansion cache ───────────────────────────────────


class _FakePlexHttp:
    """Minimal httpx stand-in for PlexSearchManager._get_xml/_expand_artists."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def get(self, url, params=None):  # noqa: ANN001
        self.calls.append(url)

        class _Resp:
            def __init__(self, text):  # noqa: ANN001
                self.text = text

            def raise_for_status(self):
                return None

        if url == "/search":
            return _Resp(
                '<MediaContainer><Directory key="/library/metadata/1/children" '
                'title="Artist"/></MediaContainer>'
            )
        if url.endswith("/allLeaves"):
            return _Resp(
                "<MediaContainer>"
                '<Track key="/library/metadata/10" title="Song" duration="200000" '
                'index="1" grandparentTitle="Artist" parentTitle="Album"/>'
                "</MediaContainer>"
            )
        raise AssertionError(f"unexpected Plex url {url}")


async def test_plex_artist_expansion_cached_per_run():
    http = _FakePlexHttp()
    manager = PlexSearchManager(SimpleNamespace(client=http))
    cache = TargetSearchCache()
    token = current_search_cache.set(cache)
    try:
        first = await manager.search_artist_tracks("Artist")
        second = await manager.search_artist_tracks("Artist")
        # Internal whole-catalogue pass of a title+artist+album search
        # reuses the same cached expansion.
        picked = await manager._search_by_title_artist_album(
            "Song", "Artist", album="Album", duration_ms=200_000
        )
    finally:
        current_search_cache.reset(token)

    assert first == second and len(first) == 1
    assert picked and picked[0]["title"] == "Song"
    assert http.calls.count("/search") == 1
    assert sum(1 for url in http.calls if url.endswith("/allLeaves")) == 1

    # Outside a run the cache is inactive: calls go through again.
    await manager.search_artist_tracks("Artist")
    assert http.calls.count("/search") == 2


# ── Finalize: single load + SQL latest-per-target ─────────────────


class _FakeResult:
    def __init__(self, rows):  # noqa: ANN001
        self._rows = rows

    def scalars(self):  # noqa: ANN001
        return self

    def all(self):  # noqa: ANN001
        return self._rows

    def unique(self):  # noqa: ANN001
        return self

    def first(self):  # noqa: ANN001
        return self._rows[0] if self._rows else None


class _FakeSyncDB:
    """Sync-session fake keyed by the statement's first entity type."""

    def __init__(self) -> None:
        self.calls: list = []
        self.by_entity: dict = {}

    def execute(self, stmt, _params=None, **_kwargs):  # noqa: ANN001
        self.calls.append(stmt)
        entity = None
        try:
            entity = stmt.column_descriptions[0]["type"]
        except Exception:  # noqa: BLE001
            entity = None
        return _FakeResult(self.by_entity.get(entity, []))

    def get(self, model, pk):  # noqa: ANN001
        for row in self.by_entity.get(model, []):
            if getattr(row, "id", None) == pk:
                return row
        return None

    def flush(self):
        return None

    def statements_for(self, model) -> list:
        selected = []
        for stmt in self.calls:
            try:
                if stmt.column_descriptions[0]["type"] is model:
                    selected.append(stmt)
            except Exception:  # noqa: BLE001
                continue
        return selected


def _compiled(stmt) -> str:  # noqa: ANN001
    return str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_finalize_loads_playlist_tracks_once(monkeypatch):
    from contextlib import nullcontext

    from src.app.worker.phases import FinalizePhase

    db = _FakeSyncDB()
    run = SyncRun(sync_id=1, target_id="Plex", status="running", execution_id="e1")
    run.id = 5
    run_track = SyncRunTrack(run_id=5, position=0, item_id="src1", source_title="Song")
    run_track.id = 100
    track = PlaylistTrack(sync_id=1, position=0, source_title="Song", item_id="src1")
    track.id = 50
    track.targets.append(
        PlaylistTrackTarget(playlist_track_id=50, target_id="Plex", item_id="m1", title="Song")
    )
    db.by_entity[SyncRun] = [run]
    db.by_entity[SyncRunTrack] = [run_track]
    db.by_entity[PlaylistTrack] = [track]

    captured: dict = {}

    def fake_sync_playlist(self, ctx, matched_ids):  # noqa: ANN001
        captured["ids"] = matched_ids
        return "pl-1"

    monkeypatch.setattr(FinalizePhase, "_sync_target_playlist", fake_sync_playlist)
    monkeypatch.setattr(FinalizePhase, "_update_stats", lambda self, db_, ctx: None)

    ctx = SimpleNamespace(
        sync_id=1,
        target_id="Plex",
        sync_run_id=5,
        execution_id="e1",
        playlist_title="Mix",
        source_url="https://example.test/pl",
        session=lambda: nullcontext(db),
    )
    result = FinalizePhase().execute(ctx, {"matched": 1, "failed": 0, "sync_run_id": 5})

    assert result.success
    assert captured["ids"] == ["m1"]
    # Exactly one PlaylistTrack select served snapshot + collect.
    assert len(db.statements_for(PlaylistTrack)) == 1


def test_update_stats_latest_per_target_in_sql():
    from src.app.worker.phases import FinalizePhase

    db = _FakeSyncDB()
    record = ScheduledPlaylistSync(
        id=1,
        user_id="u",
        source="youtube_music",
        source_url="https://example.test/pl",
        target_playlist_name="Mix",
        schedule_interval="daily",
        next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    record.error_message = "earlier failure"
    completed = SyncRun(sync_id=1, target_id="Plex", status="completed", execution_id="e1")
    completed.id = 11
    completed.matched_count = 5
    completed.failed_count = 1
    running = SyncRun(sync_id=1, target_id="Jellyfin", status="running", execution_id="e2")
    running.id = 12
    running.matched_count = 99
    running.failed_count = 99
    db.by_entity[ScheduledPlaylistSync] = [record]
    db.by_entity[SyncRun] = [completed, running]

    ctx = SimpleNamespace(sync_id=1, target_id="Plex")
    FinalizePhase()._update_stats(db, ctx)

    # The fake returns what SQL would return (latest per target): the
    # running sibling is excluded from the sums, error stays visible.
    assert record.matched_count == 5
    assert record.failed_count == 1
    assert record.error_message == "earlier failure"
    run_sql = " ".join(_compiled(stmt).lower() for stmt in db.statements_for(SyncRun))
    assert "row_number()" in run_sql


# ── Read paths: history / pipeline ────────────────────────────────


class _FakeAsyncResult:
    def __init__(self, *, scalar=None, rows=None, first=None):  # noqa: ANN001
        self._scalar = scalar
        self._rows = rows or []
        self._first = first

    def scalar_one_or_none(self):  # noqa: ANN001
        return self._scalar

    def scalar_one(self):  # noqa: ANN001
        return self._scalar

    def scalars(self):  # noqa: ANN001
        return self

    def all(self):  # noqa: ANN001
        return self._rows

    def first(self):  # noqa: ANN001
        return self._first


class _FakeAsyncSession(AsyncSession):
    """Queue-driven async session recording every statement.

    Subclasses AsyncSession (without calling its __init__) because the
    service layer only accepts real AsyncSession instances.
    """

    def __init__(self, results):  # noqa: ANN001
        self._results = list(results)
        self.statements: list = []

    async def execute(self, stmt, _params=None, **_kwargs):  # noqa: ANN001
        self.statements.append(stmt)
        return self._results.pop(0)


async def test_history_query_has_no_track_load_and_sql_limit():
    from src.app.services.sync_service import SyncService

    run = SyncRun(sync_id=1, target_id="Plex", status="completed", execution_id="e1")
    run.id = 3
    run.matched_count = 4
    run.failed_count = 1
    run.created_at = datetime(2026, 1, 2, tzinfo=UTC)
    session = _FakeAsyncSession(
        [
            _FakeAsyncResult(scalar=SimpleNamespace(id=1, user_id="u1")),
            _FakeAsyncResult(rows=[run]),
        ]
    )

    out = await SyncService().get_sync_history(1, "u1", session=session)

    assert [r.id for r in out] == [3]
    assert len(session.statements) == 2
    history_sql = _compiled(session.statements[1]).lower()
    assert "limit 200" in history_sql
    assert "sync_run_tracks" not in history_sql
    assert "selectin" not in history_sql


async def test_pipeline_resolves_latest_per_target_in_sql(monkeypatch):
    from src.app.services import sync_service as sync_mod
    from src.app.services.sync_service import SyncService

    async def fake_fetch_phase(sync_id):  # noqa: ANN001
        return {"execution_id": "exec-1", "status": "completed"}

    monkeypatch.setattr(sync_mod, "get_fetch_phase_async", fake_fetch_phase)

    run = SyncRun(sync_id=1, target_id="Plex", status="completed", execution_id="exec-1")
    run.id = 8
    run.matched_count = 2
    run.failed_count = 0
    run.created_at = datetime(2026, 1, 2, tzinfo=UTC)
    session = _FakeAsyncSession(
        [
            _FakeAsyncResult(
                scalar=SimpleNamespace(
                    id=1, user_id="u1", source="deezer", target_playlist_name="Mix"
                )
            ),
            _FakeAsyncResult(first=("exec-1",)),
            _FakeAsyncResult(rows=[run]),
            _FakeAsyncResult(scalar=3),
        ]
    )

    response = await SyncService().get_sync_pipeline(1, "u1", run_id=8, session=session)

    assert [t.run_id for t in response.targets] == [8]
    # Statements: ownership, run anchor, latest-per-target window, count.
    # The full run history is never loaded.
    assert len(session.statements) == 4
    pipeline_sql = _compiled(session.statements[2]).lower()
    assert "row_number()" in pipeline_sql
    assert "sync_run_tracks" not in pipeline_sql


# ── list_schedules EXISTS flag (real sqlite) ──────────────────────


async def test_list_schedules_running_flag_via_exists():
    from src.app.services import schedule_service

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as db:
            sync = ScheduledPlaylistSync(
                user_id="u1",
                source="youtube_music",
                source_url="https://music.youtube.com/playlist?list=PL1",
                target_playlist_name="Mix",
                schedule_interval="daily",
                next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
            db.add(sync)
            await db.flush()
            db.add(
                SyncRun(
                    sync_id=sync.id,
                    target_id="Plex",
                    status="running",
                    execution_id="e1",
                )
            )
            await db.commit()

            listed = await schedule_service.list_schedules(db, user_id="u1")

            assert len(listed) == 1
            assert listed[0]._running_exists is True
            out = schedule_service.schedule_to_out(listed[0])
            assert out.status == "running"

            # Without the EXISTS flag, schedule_to_out falls back to the
            # loaded runs collection (transient instance, no DB needed).
            transient = ScheduledPlaylistSync(
                id=99,
                user_id="u1",
                source="youtube_music",
                source_url="https://music.youtube.com/playlist?list=PL1",
                target_playlist_name="Mix",
                schedule_interval="daily",
                is_active=True,
                next_sync_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
            transient.runs = [SyncRun(sync_id=1, target_id="Plex", status="completed")]
            assert schedule_service.schedule_to_out(transient).status is None
    finally:
        await engine.dispose()


# ── Config fingerprint ────────────────────────────────────────────


def test_fingerprint_ignores_unrelated_keys():
    base_rows = [("plex_token", "tok"), ("plex_host", "http://plex:32400")]
    with_noise = base_rows + [("app_url", "http://localhost:8000"), ("session_ttl_hours", "24")]
    assert _fingerprint_for_rows(base_rows) == _fingerprint_for_rows(with_noise)
    assert _fingerprint_for_rows(base_rows) != _fingerprint_for_rows(
        [("plex_token", "tok2"), ("plex_host", "http://plex:32400")]
    )
    assert set(TARGET_FINGERPRINT_KEYS) == {
        "plex_host",
        "plex_token",
        "jellyfin_server_url",
        "jellyfin_api_key",
        "jellyfin_user_id",
        "secret_key",
    }


def test_fingerprint_length_prefix_framing_unambiguous():
    left = _fingerprint_for_rows([("plex_token", "ab"), ("plex_host", "c")])
    right = _fingerprint_for_rows([("plex_token", "a"), ("plex_host", "bc")])
    assert left != right
    # Absent row vs present-empty value are distinct.
    assert _fingerprint_for_rows([("plex_token", "")]) != _fingerprint_for_rows([])


# ── YT cache keys + auth snapshot ─────────────────────────────────


class _FakeValkey:
    def __init__(self) -> None:
        self.store: dict[str, tuple[int, str]] = {}

    def get(self, key):  # noqa: ANN001
        entry = self.store.get(key)
        return entry[1] if entry else None

    def setex(self, key, ttl, value):  # noqa: ANN001
        self.store[key] = (ttl, value)


@pytest.fixture
def fake_valkey(monkeypatch):
    from src.app.services.valkey import ValkeyService

    instance = _FakeValkey()
    monkeypatch.setattr(ValkeyService, "get_sync_instance", classmethod(lambda cls: instance))
    return instance


async def _auth_none():
    return None


async def test_yt_playlist_key_includes_limit_and_session(fake_valkey, monkeypatch):
    from src.app.core.clients.ytmusic import YouTubeMusicClient

    client = YouTubeMusicClient()
    seen_kwargs: list[dict] = []

    async def fake_run(method_name, *args, **kwargs):  # noqa: ANN001
        seen_kwargs.append(kwargs)
        return {"title": "Mix", "tracks": []}

    monkeypatch.setattr(client, "_run", fake_run)
    monkeypatch.setattr("src.app.core.clients.ytmusic.get_ytmusic_auth", _auth_none)

    await client.get_playlist("PL1")
    await client.get_playlist("PL1", limit=25)
    await client.get_playlist("PL1")
    await client.get_playlist("PL1", limit=25)

    assert sorted(fake_valkey.store) == [
        "youtube_music:get_playlist:PL1:anon:limit:25",
        "youtube_music:get_playlist:PL1:anon:limit:None",
    ]
    # Every fetch received the anon snapshot explicitly (no re-read).
    assert all(kwargs.get("_auth") is None for kwargs in seen_kwargs)
    assert len(seen_kwargs) == 2


async def test_yt_playlist_auth_snapshot_resolved_once_per_call(fake_valkey, monkeypatch):
    from src.app.core.clients.ytmusic import YouTubeMusicClient

    calls = {"n": 0}
    auth_payload = {"Authorization": "SAPISIDHASH x"}

    async def counting_auth():
        calls["n"] += 1
        return auth_payload

    client = YouTubeMusicClient()
    captured: list = []

    async def fake_run(method_name, *args, **kwargs):  # noqa: ANN001
        captured.append(kwargs.get("_auth"))
        return {"title": "Mix", "tracks": []}

    monkeypatch.setattr(client, "_run", fake_run)
    monkeypatch.setattr("src.app.core.clients.ytmusic.get_ytmusic_auth", counting_auth)

    await client.get_playlist("PL9")

    assert calls["n"] == 1
    assert captured == [auth_payload]
    assert any(
        key.startswith("youtube_music:get_playlist:PL9:session:") for key in fake_valkey.store
    )


async def test_yt_search_key_session_tagged(fake_valkey, monkeypatch):
    from src.app.core.clients.ytmusic import YouTubeMusicClient

    client = YouTubeMusicClient()

    async def fake_run(method_name, *args, **kwargs):  # noqa: ANN001
        return []

    monkeypatch.setattr(client, "_run", fake_run)
    monkeypatch.setattr("src.app.core.clients.ytmusic.get_ytmusic_auth", _auth_none)

    await client.search_playlists("jazz")

    assert list(fake_valkey.store) == ["youtube_music:search_playlists:jazz:anon"]


# ── Singleflight ──────────────────────────────────────────────────


async def test_cached_singleflight_coalesces_concurrent_fetches(fake_valkey, monkeypatch):
    import asyncio

    from src.app.core.clients.deezer import DeezerClient

    client = DeezerClient()
    calls = {"n": 0}

    async def slow_get(endpoint, params=None):  # noqa: ANN001
        calls["n"] += 1
        await asyncio.sleep(0.05)
        return {"title": "Mix", "id": 1}

    monkeypatch.setattr(client, "_get", slow_get)

    first, second = await asyncio.gather(client.get_playlist("1"), client.get_playlist("1"))

    assert first == second == {"title": "Mix", "id": 1}
    assert calls["n"] == 1
    assert first is not second


async def test_cached_singleflight_propagates_error_and_retries(fake_valkey, monkeypatch):
    import asyncio

    from src.app.core.clients.deezer import DeezerClient

    client = DeezerClient()
    calls = {"n": 0}

    async def flaky_get(endpoint, params=None):  # noqa: ANN001
        calls["n"] += 1
        await asyncio.sleep(0.02)
        if calls["n"] == 1:
            raise RuntimeError("upstream down")
        return {"title": "Mix"}

    monkeypatch.setattr(client, "_get", flaky_get)

    results = await asyncio.gather(
        client.get_playlist("2"), client.get_playlist("2"), return_exceptions=True
    )
    assert all(isinstance(r, RuntimeError) for r in results)
    assert calls["n"] == 1

    # Failure was not cached and the in-flight entry was cleaned up.
    assert await client.get_playlist("2") == {"title": "Mix"}
    assert calls["n"] == 2


# ── TargetService self-check + worker fingerprint TTL ─────────────


async def test_target_service_self_check_rebuilds_on_fingerprint_change(monkeypatch):
    from src.app.services.target import TargetService

    class _FakeTarget:
        target_id = "Plex"

        def __init__(self) -> None:
            self.closed = False

        async def close(self):
            self.closed = True

    stale = _FakeTarget()
    monkeypatch.setattr(TargetService, "_instances", {"Plex": stale})
    monkeypatch.setattr(TargetService, "_cached_fp", "fp-old")
    monkeypatch.setattr(TargetService, "_fp_last_checked", 0.0)
    monkeypatch.setattr(TargetService, "_processed_fp", "fp-old")
    monkeypatch.setattr("src.app.services.target._config_fingerprint", lambda: "fp-new")

    await TargetService._self_check_fingerprint()

    assert stale.closed is True
    assert TargetService._instances == {}
    assert TargetService._cached_fp == "fp-new"

    # Unchanged fingerprint keeps the cache intact.
    fresh = _FakeTarget()
    monkeypatch.setattr(TargetService, "_instances", {"Plex": fresh})
    monkeypatch.setattr(TargetService, "_cached_fp", "fp-new")
    monkeypatch.setattr("src.app.services.target._config_fingerprint", lambda: "fp-new")
    await TargetService._self_check_fingerprint()
    assert TargetService._instances == {"Plex": fresh}
    assert fresh.closed is False


def test_worker_fingerprint_check_short_ttl(monkeypatch):
    from src.app.worker import tasks

    tasks._reset_fingerprint_cache()
    state = {"fp": "fp-1", "calls": 0, "resets": 0, "loads": 0}

    class _FakeTargetService:
        _processed_fp = "fp-1"

        @classmethod
        def reset(cls):
            state["resets"] += 1
            cls._processed_fp = None

    def counting_fp():
        state["calls"] += 1
        return state["fp"]

    monkeypatch.setattr(tasks, "TargetService", _FakeTargetService, raising=False)
    monkeypatch.setattr(tasks, "_config_fingerprint", counting_fp)
    monkeypatch.setattr(
        tasks,
        "load_settings_overrides_sync",
        lambda: state.__setitem__("loads", state["loads"] + 1),
        raising=False,
    )
    monkeypatch.setattr(tasks, "reset_crypto_caches", lambda: None, raising=False)
    monkeypatch.setattr(tasks, "invalidate_ytmusic_auth_cache", lambda: None, raising=False)

    # Unchanged: first call derives, second within TTL is skipped.
    tasks._refresh_config_if_changed()
    tasks._refresh_config_if_changed()
    assert state["calls"] == 1
    assert state["loads"] == 0

    # Within the TTL a DB-side change is not yet visible (that is the
    # documented trade); after expiry it is picked up and reloads.
    state["fp"] = "fp-2"
    tasks._refresh_config_if_changed()
    assert state["calls"] == 1
    cached_fp, cached_processed, _checked_at = tasks._fp_check_cache
    tasks._fp_check_cache = (cached_fp, cached_processed, 0.0)
    tasks._refresh_config_if_changed()
    assert state["calls"] == 2
    assert state["loads"] == 1
    assert _FakeTargetService._processed_fp == "fp-2"

    # Now unchanged again under the new fingerprint: TTL skip applies.
    tasks._refresh_config_if_changed()
    assert state["calls"] == 2
    tasks._reset_fingerprint_cache()


# ── Retention sweep ───────────────────────────────────────────────


def test_retention_sweep_keeps_latest_and_active_runs():
    from sqlalchemy.orm import sessionmaker

    from src.app.services.retention import run_retention_sweep

    engine = create_engine("sqlite:///:memory:")
    for table in ("sync_runs", "audit_log"):
        Base.metadata.tables[table].create(engine)
    factory = sessionmaker(bind=engine)
    old = datetime(2020, 1, 1, tzinfo=UTC)
    with factory() as session:
        session.add_all(
            [
                SyncRun(
                    sync_id=1,
                    target_id="Plex",
                    status="completed",
                    execution_id="old-exec",
                    created_at=old,
                ),
                SyncRun(
                    sync_id=1,
                    target_id="Plex",
                    status="completed",
                    execution_id="new-exec",
                    created_at=old + timedelta(days=1),
                ),
                SyncRun(
                    sync_id=1,
                    target_id="Jellyfin",
                    status="running",
                    execution_id="live-exec",
                    created_at=old,
                ),
                AuditLog(
                    event_type="sync.started",
                    summary="old",
                    created_at=old,
                ),
                AuditLog(
                    event_type="sync.completed",
                    summary="new",
                    created_at=datetime(2026, 1, 1, tzinfo=UTC),
                ),
            ]
        )
        session.commit()

    counts = run_retention_sweep(
        session_factory=factory,
        now=datetime(2026, 6, 1, tzinfo=UTC),
        sync_run_days=365,
        audit_log_days=365,
        batch_size=1,
    )

    assert counts == {"sync_runs": 1, "audit_log": 1}
    with factory() as session:
        remaining = (
            session.execute(text("SELECT execution_id FROM sync_runs ORDER BY id")).scalars().all()
        )
        assert remaining == ["new-exec", "live-exec"]
        remaining_audit = session.execute(text("SELECT summary FROM audit_log")).scalars().all()
        assert remaining_audit == ["new"]
    engine.dispose()


# ── Migration 008 ─────────────────────────────────────────────────


def test_008_latest_index_guard_sqlite(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'm008.db').as_posix()}"
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE sync_runs ("
                    "id INTEGER PRIMARY KEY, sync_id INTEGER NOT NULL, "
                    "target_id VARCHAR(50) NOT NULL, "
                    "created_at DATETIME NOT NULL)"
                )
            )
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES ('007_source_isrc')")
            )
    finally:
        engine.dispose()

    monkeypatch.setattr("src.app.settings.settings", SimpleNamespace(sync_database_url=url))
    from pathlib import Path

    from alembic.config import Config

    root = Path(__file__).resolve().parents[1]
    cfg = Config(str(root / "alembic" / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", url)

    def index_names() -> set[str]:
        eng = create_engine(url)
        try:
            with eng.connect() as conn:
                return {idx["name"] for idx in inspect(conn).get_indexes("sync_runs")}
        finally:
            eng.dispose()

    command.upgrade(cfg, "head")
    assert "ix_sync_runs_sync_target_created" in index_names()

    command.downgrade(cfg, "007_source_isrc")
    assert "ix_sync_runs_sync_target_created" not in index_names()

    command.upgrade(cfg, "head")
    assert "ix_sync_runs_sync_target_created" in index_names()
