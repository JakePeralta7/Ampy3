"""Plex artist search must not pre-filter candidates at the old 0.75 gate.

Acceptance belongs to the active match rule. The search stage used to score
the title alone against the artist's whole catalogue and return nothing when
the best title score missed 0.75, so a containment title (0.85 * 0.85 = 0.72)
never reached the rule that would have scored it 0.91 with artist support.
"""

from src.app.core.targets.plex.search import PlexSearchManager

SEARCH_XML = (
    '<MediaContainer size="1">'
    '<Directory type="artist" title="Metallica" key="/library/artists/1/children"/>'
    "</MediaContainer>"
)

LEAVES_XML = (
    '<MediaContainer size="2">'
    '<Track key="/library/metadata/10" title="Enter Sandman" grandparentTitle="Metallica"'
    ' parentTitle="Metallica" duration="331000" index="1"/>'
    '<Track key="/library/metadata/11" title="Nothing Else Matters" grandparentTitle="Metallica"'
    ' parentTitle="Metallica" duration="388000" index="2"/>'
    "</MediaContainer>"
)


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _FakeHttp:
    def __init__(self, search_xml: str = SEARCH_XML, leaves_xml: str = LEAVES_XML) -> None:
        self._search_xml = search_xml
        self._leaves_xml = leaves_xml
        self.urls: list[str] = []

    async def get(self, url: str, params=None):  # noqa: ANN001
        self.urls.append(url)
        return _FakeResponse(self._search_xml if url == "/search" else self._leaves_xml)


class _FakePlexClient:
    def __init__(self, http: _FakeHttp) -> None:
        self.client = http

    def _log_plex_error(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        return None


async def test_artist_expansion_returns_a_candidate_for_the_rule_to_score():
    http = _FakeHttp()
    manager = PlexSearchManager(_FakePlexClient(http))

    results = await manager._search_by_title_artist_album(
        title="Enter Sandman (Live with the SFSO)",
        artist="Metallica",
    )

    assert [r["title"] for r in results] == ["Enter Sandman"]
    assert results[0]["item_id"] == "/library/metadata/10"


async def test_search_defers_acceptance_to_the_match_rule():
    http = _FakeHttp()
    manager = PlexSearchManager(_FakePlexClient(http))

    results = await manager._search_by_title_artist_album(
        title="Completely Unrelated",
        artist="Metallica",
    )

    # One weak candidate is returned instead of nothing; the rule rejects it.
    assert len(results) == 1


async def test_search_keeps_the_exact_match_when_one_exists():
    http = _FakeHttp()
    manager = PlexSearchManager(_FakePlexClient(http))

    results = await manager._search_by_title_artist_album(
        title="Nothing Else Matters",
        artist="Metallica",
    )

    assert [r["title"] for r in results] == ["Nothing Else Matters"]
