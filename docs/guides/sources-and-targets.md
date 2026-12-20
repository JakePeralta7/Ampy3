# Sources and targets

Ampy3 is **pluggable at both ends** — any source that can produce a list of tracks can be wired in, and any media server that exposes a "playlist" concept can be a target. Both registries live in `src/app/core/` and share [`TypeRegistry`][app.core.registry.TypeRegistry] — an id-keyed dictionary with per-subclass storage, so the four plugin domains (sources, targets, Explore providers, match-rule nodes) cannot leak into each other.

Each domain is three layers: a **base** contract (an ABC, or for targets a composition of capability protocols), a **registry** mapping id to adapter class, and **modules** — one module or package per adapter that registers itself at import time.

## Source registry

[`SourceRegistry`][app.core.sources.registry.SourceRegistry] is a class-level dictionary. Sources self-register with the [`@register_source`][app.core.sources.registry.register_source] decorator:

```python
from src.app.core.sources.registry import register_source
from src.app.core.models import IPlatformSource, PlaylistMetadata


@register_source("youtube_music")
class YouTubeMusicSource(IPlatformSource):
    source_id = "youtube_music"
    display_name = "YouTube Music"

    async def get_playlist(self, playlist_url: str) -> PlaylistMetadata: ...
    @classmethod
    def supports_url(cls, url: str) -> bool: ...
```

### Built-in sources

| ID | Module | Notes |
|----|--------|-------|
| `youtube_music` | [`app.core.sources.ytmusic`][app.core.sources.ytmusic] | Uses `ytmusicapi`; optional auth via Settings → Sources. |
| `deezer` | [`app.core.sources.deezer`][app.core.sources.deezer] | Public playlists; no auth. |

Look up registered sources at runtime:

```python
from src.app.core.sources.registry import SourceRegistry

SourceRegistry.list_sources()
# [{'id': 'youtube_music', 'name': 'YouTube Music'}, ...]
```

### Adding a new source

1. Subclass [`IPlatformSource`][app.core.models.IPlatformSource] (defined in `app.core.models`).
2. Implement `_fetch_playlist(playlist_url) -> PlaylistMetadata` and `supports_url(url)` (classmethod).
3. Set class attributes `source_id` and `display_name`.
4. Decorate with `@register_source("your_id")`.
5. Drop the module (or a package) into `app/core/sources/` — the package `__init__` auto-imports every submodule, so the decorator fires with no manual wiring.

The new source automatically appears in the **Add sync** dropdown.

Fetching is **cached inside the platform's shared client** (`src/app/core/clients/`) — the same Valkey entries used by the Explore provider. Do the upstream call in `_fetch_playlist` through the shared client (e.g. `get_ytmusic_client().get_playlist(...)`), so syncs and Explore reuse one cache.

## Target registry

[`TargetRegistry`][app.core.targets.registry.TargetRegistry] follows the same pattern but additionally accepts an **async factory** that builds a fully-initialised target from DB config. Factories subclass `TargetFactory`, which owns config loading, decryption, and validation; `@target_factory` registers the target class and its factory in one step. The bundled Plex target, from `app/core/targets/plex/__init__.py`:

```python
from src.app.constants import TARGET_PLEX
from src.app.core.targets.base import BaseTarget
from src.app.core.targets.factory import TargetFactory, target_factory


class PlexTarget(BaseTarget):
    target_id: ClassVar[str] = TARGET_PLEX  # must match the decorator argument
    display_name: ClassVar[str] = TARGET_PLEX

    async def search_library(self, *, title, artist, album) -> list[dict]: ...
    async def get_playlist_details(self, playlist_id: str) -> dict | None: ...
    async def create_playlist(self, name: str, item_ids: list[str]) -> str: ...


@target_factory(TARGET_PLEX, "Plex Media Server")
class PlexTargetFactory(TargetFactory):
    REQUIRED_KEYS = ["plex_host", "plex_token"]
    SENSITIVE_KEYS = {"plex_token"}
    target_class = PlexTarget
```

`TargetFactory.create` reads the declared `REQUIRED_KEYS` from the `config` table, decrypts the `SENSITIVE_KEYS` subset, and passes the result to `target_class.__init__` through `_build_kwargs`. Declaring an id in the class body that differs from the decorator argument raises `ValueError` at import time, so the two can never drift.

[`TargetService`][app.services.target.TargetService] caches the constructed instance per target id; `get_target_async(target_id)` is the entry point.

### Built-in targets

| ID | Module | Notes |
|----|--------|-------|
| `Plex` | [`app.core.targets.plex`][app.core.targets.plex] | Uses `plexapi`. SSO-driven setup via `app.auth.router`. Registered by `@target_factory(TARGET_PLEX, "Plex Media Server")`. |
| `Jellyfin` | [`app.core.targets.jellyfin`][app.core.targets.jellyfin] | Uses Jellyfin's REST API. Registered the same way with `TARGET_JELLYFIN`. |

!!! note "Case-sensitive target IDs"
    Both target IDs are **PascalCase** — `Plex` and `Jellyfin`, defined in `src/app/constants.py` as `TARGET_PLEX` and `TARGET_JELLYFIN`. The matching constants are case-sensitive.

### Adding a new target

1. Subclass [`BaseTarget`][app.core.targets.base.BaseTarget], which composes the four capability protocols: `PlaylistWriter`, `LibrarySearcher`, `PlaylistLookup` and `Lifecycle`.
2. Implement `search_library(...)`, `get_playlist_details(...)`, `create_playlist(...)`, etc., or inherit the capability managers as mixins. See the `plex/` package for a composed target.
3. Subclass `TargetFactory` and declare `REQUIRED_KEYS`, `SENSITIVE_KEYS`, and `target_class`.
4. Decorate the factory with `@target_factory(TARGET_ID, "Your Media Server")` — that registers the target class and its factory together. A target with no factory can use `@register_target(TARGET_ID)` instead; both wrap `TargetRegistry.register(...)`.
5. Put the module (or package) under `app/core/targets/`; it is auto-imported on startup.
6. Add a "Connect" UI flow (or expose a settings API endpoint) that writes the target's config to the `config` table.

The new target shows up in the **Setup wizard** immediately.

## URL detection

Playlist ids are extracted by `source_id_from_url`, which understands both the query shape (`/playlist?list=PLabc`) and the path shape (`/playlist/123456`). Platform detection is explicit: the sync request carries the source id.

## Single source of truth

Every registry is class-level state inherited from [`TypeRegistry`][app.core.registry.TypeRegistry]. That means:

- **Import side effects matter.** A source/target module must be imported somewhere that runs at startup — `autoload()` in each domain package does that, recursing into subpackages so an adapter written as a package (like `targets/plex/`) registers too.
- **Test isolation.** `SourceRegistry.clear()` (and the equivalent on every registry) empties it, and re-registering the same class is silent, so a double import is harmless.
- **Errors are actionable.** `get()` raises `KeyError("Unknown target 'X'. Available: A, B")` instead of a bare lookup failure.

## Where to look next

- [`app.core.registry`][app.core.registry] — shared `TypeRegistry`, `bind_id`, `autoload`
- [`app.core.sources`][app.core.sources] — source base + adapters
- [`app.core.targets`][app.core.targets] — target base + adapters
- [`app.services.target`][app.services.target] — lazy target singleton service
- [Sync pipeline](sync-pipeline.md) — how source + target fit together