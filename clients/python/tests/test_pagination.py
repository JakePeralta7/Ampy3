"""List-envelope normalization and capped iteration."""

from __future__ import annotations

import pytest
from pydantic import BaseModel, RootModel

from ampy3_client.errors import ProtocolError
from ampy3_client.executor import OperationResult
from ampy3_client.pagination import Page, aiter_all, iter_all


class Envelope(BaseModel):
    items: list[int]
    total_count: int | None = None


def _result(
    data, *, status: int = 200, headers=None, request_id: str | None = "rid"
) -> OperationResult:
    return OperationResult(
        operation_id="test.list",
        status=status,
        data=data,
        headers=headers or {},
        request_id=request_id,
        attempts=1,
    )


def test_bare_list_payload_normalizes() -> None:
    page = Page.from_result(_result([1, 2, 3]))
    assert page.items == (1, 2, 3)
    assert page.total_count is None
    assert not page.has_more


def test_root_model_list_payload_normalizes() -> None:
    page = Page.from_result(_result(RootModel[list[int]](root=[4, 5])))
    assert page.items == (4, 5)


def test_items_envelope_with_body_total() -> None:
    page = Page.from_result(_result(Envelope(items=[1, 2], total_count=5)), offset=0)
    assert page.items == (1, 2)
    assert page.total_count == 5
    assert page.has_more


def test_header_total_wins_over_body_total() -> None:
    page = Page.from_result(
        _result(Envelope(items=[1], total_count=1), headers={"X-Total-Count": "9"})
    )
    assert page.total_count == 9
    assert page.has_more


def test_limit_trims_the_probe_row_and_sets_has_more() -> None:
    page = Page.from_result(_result([1, 2, 3]), limit=2, offset=4)
    assert page.items == (1, 2)
    assert page.has_more
    assert page.next_offset == 6


def test_mapping_envelope_normalizes() -> None:
    page = Page.from_result(_result({"items": [1], "total_count": 2}))
    assert page.items == (1,)
    assert page.total_count == 2
    assert page.has_more


@pytest.mark.parametrize(
    "data", [None, "scalar", {"nope": "not-a-list"}, Envelope(items=[], total_count=None)]
)
def test_non_list_payloads_are_protocol_errors(data) -> None:
    if isinstance(data, Envelope):
        # An Items envelope with an empty list is valid, not an error.
        assert Page.from_result(_result(data)).items == ()
        return
    with pytest.raises(ProtocolError):
        Page.from_result(_result(data))


def test_iter_all_walks_pages_and_stops_on_short_page() -> None:
    # The first page carries the limit + 1 probe row, so Page trims it to 3
    # and reports has_more; the second page is short and ends the iteration.
    pages = {0: [1, 2, 3, 4], 3: [5]}

    def fetch(offset: int, limit: int) -> OperationResult:
        return _result(pages[offset])

    assert list(iter_all(fetch, page_size=3, max_rows=10)) == [1, 2, 3, 5]


def test_iter_all_honours_max_rows_and_never_loops_forever() -> None:
    def fetch(offset: int, limit: int) -> OperationResult:
        # A misbehaving server that always returns the full probe page.
        return _result([1, 2, 3])

    assert list(iter_all(fetch, page_size=2, max_rows=5)) == [1, 2, 1, 2, 1]


def test_iter_all_stops_on_an_empty_page() -> None:
    def fetch(offset: int, limit: int) -> OperationResult:
        return _result([])

    assert list(iter_all(fetch)) == []


async def test_aiter_all_mirrors_iter_all() -> None:
    pages = {0: [1, 2, 3, 4], 3: [5]}

    async def fetch(offset: int, limit: int) -> OperationResult:
        return _result(pages[offset])

    assert [item async for item in aiter_all(fetch, page_size=3, max_rows=10)] == [1, 2, 3, 5]


def test_invalid_iteration_arguments() -> None:
    with pytest.raises(ValueError):
        list(iter_all(lambda offset, limit: _result([]), page_size=0))
    with pytest.raises(ValueError):
        list(iter_all(lambda offset, limit: _result([]), max_rows=-1))


class LogsEnvelope(BaseModel):
    logs: list[int]
    total: int


class AmbiguousEnvelope(BaseModel):
    first: list[int]
    second: list[int]


class TracksEnvelope(BaseModel):
    tracks: list[int]
    matched: list[int]
    total_count: int


def test_a_single_list_field_and_total_are_auto_detected() -> None:
    page = Page.from_result(_result(LogsEnvelope(logs=[1, 2], total=5)))
    assert page.items == (1, 2)
    assert page.total_count == 5
    assert page.has_more


def test_an_ambiguous_envelope_needs_the_items_field() -> None:
    with pytest.raises(ProtocolError, match="several list fields"):
        Page.from_result(_result(AmbiguousEnvelope(first=[1], second=[2])))
    page = Page.from_result(_result(AmbiguousEnvelope(first=[1], second=[2])), items_field="second")
    assert page.items == (2,)


def test_explicit_envelope_metadata_selects_the_list_and_total() -> None:
    page = Page.from_result(
        _result(TracksEnvelope(tracks=[7], matched=[1, 2], total_count=9)),
        items_field="tracks",
        total_field="total_count",
        limit=1,
    )
    assert page.items == (7,)
    assert page.total_count == 9
    # The known total (9) is larger than offset + len(items), so a short page
    # does not end the listing.
    assert page.has_more


def test_a_missing_named_field_is_a_protocol_error() -> None:
    with pytest.raises(ProtocolError, match="no list field 'nope'"):
        Page.from_result(_result(LogsEnvelope(logs=[], total=0)), items_field="nope")


def test_a_short_page_with_a_total_keeps_iterating() -> None:
    pages = {0: ([1, 2], 5), 2: ([3, 4, 5], 5)}

    def fetch(offset: int, limit: int) -> OperationResult:
        items, total = pages[offset]
        return _result({"items": items, "total_count": total})

    assert list(iter_all(fetch, page_size=3, max_rows=10)) == [1, 2, 3, 4, 5]


def test_iter_all_clamps_the_probe_to_the_server_cap() -> None:
    requested: list[int] = []

    def fetch(offset: int, limit: int) -> OperationResult:
        requested.append(limit)
        assert limit <= 2
        items = [offset, offset + 1] if offset < 4 else [4]
        return _result({"items": items, "total_count": 5})

    assert list(iter_all(fetch, page_size=2, max_rows=10, page_size_cap=2)) == [0, 1, 2, 3, 4]
    assert requested == [2, 2, 2]


def test_a_capped_full_page_without_a_total_continues() -> None:
    requested: list[int] = []

    def fetch(offset: int, limit: int) -> OperationResult:
        requested.append(limit)
        return _result([offset, offset + 1] if offset < 4 else [4])

    assert list(iter_all(fetch, page_size=2, max_rows=10, page_size_cap=2)) == [0, 1, 2, 3, 4]
    assert requested == [2, 2, 2]


def test_an_invalid_page_size_cap_is_rejected() -> None:
    with pytest.raises(ValueError):
        list(iter_all(lambda offset, limit: _result([]), page_size_cap=0))
