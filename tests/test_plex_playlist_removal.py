"""Plex playlist removals must target the playlist entry, not wipe the list.

``DELETE /playlists/{id}/items?uri=...`` empties the whole playlist: a sync
that had to drop one track erased all of them. Plex addresses entries by
``playlistItemID``, which is what we now delete.
"""

from src.app.core.targets.plex.playlist import PlexPlaylistManager

ITEMS_XML = (
    '<MediaContainer size="2" leafCount="2">'
    '<Track ratingKey="100" key="/library/metadata/100" playlistItemID="11"'
    ' title="One" grandparentTitle="Artist" parentTitle="Album" duration="200000"/>'
    '<Track ratingKey="200" key="/library/metadata/200" playlistItemID="12"'
    ' title="Two" grandparentTitle="Artist" parentTitle="Album" duration="210000"/>'
    "</MediaContainer>"
)


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text
        self.status_code = 200

    def raise_for_status(self) -> None:
        return None


class _FakeHttp:
    def __init__(self, items_xml: str = ITEMS_XML) -> None:
        self.items_xml = items_xml
        self.gets: list[str] = []
        self.deletes: list[str] = []

    async def get(self, url: str, params=None):  # noqa: ANN001
        self.gets.append(url)
        return _FakeResponse(self.items_xml)

    async def delete(self, url: str, params=None):  # noqa: ANN001
        self.deletes.append(url)
        return _FakeResponse("<MediaContainer/>")


class _FakeClient:
    def __init__(self, http: _FakeHttp) -> None:
        self.client = http

    def _rating_key(self, item_id: str) -> str:
        return item_id.rsplit("/", 1)[-1]

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


async def test_remove_uses_the_playlist_item_id():
    http = _FakeHttp()
    manager = PlexPlaylistManager(_FakeClient(http))

    removed = await manager.remove_items_from_playlist("55", ["/library/metadata/200"])

    assert removed == 1
    assert http.deletes == ["/playlists/55/items/12"]


async def test_remove_skips_items_that_are_not_in_the_playlist():
    http = _FakeHttp()
    manager = PlexPlaylistManager(_FakeClient(http))

    removed = await manager.remove_items_from_playlist("55", ["/library/metadata/999"])

    assert removed == 0
    assert http.deletes == []


async def test_get_items_exposes_the_playlist_item_id():
    http = _FakeHttp()
    manager = PlexPlaylistManager(_FakeClient(http))

    items = await manager.get_items_in_playlist("55")

    assert [item["playlist_item_id"] for item in items] == ["11", "12"]
    assert [item["item_id"] for item in items] == [
        "/library/metadata/100",
        "/library/metadata/200",
    ]
