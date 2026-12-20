"""Pagination: normalize Ampy3 list responses and iterate with a hard cap.

Ampy3 list endpoints are not uniform: some return a bare array, some an
envelope with a named list field and a total (``logs``/``total`` for the audit
log, ``tracks``/``total_count`` for sync tracks), and some are paginated with
``limit``/``offset`` query parameters. :class:`Page` normalizes all of them:
envelope field names come from the operation metadata (with ``items`` and a
single-list-field fallback), an ``x-total-count`` header wins over a body
total, and :func:`iter_all` never loops forever -- the offset always advances
and a hard row cap bounds the total.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, RootModel

from .errors import ProtocolError
from .executor import OperationResult

__all__ = [
    "DEFAULT_MAX_ROWS",
    "DEFAULT_PAGE_SIZE",
    "Page",
    "aiter_all",
    "iter_all",
]

#: A single logical listing never yields more than this.
DEFAULT_MAX_ROWS = 1000
DEFAULT_PAGE_SIZE = 100


@dataclass(frozen=True, slots=True)
class Page[T]:
    """One normalized page of an Ampy3 list response."""

    items: tuple[T, ...]
    total_count: int | None = None
    has_more: bool = False
    offset: int = 0
    limit: int | None = None
    request_id: str | None = None

    @property
    def next_offset(self) -> int:
        """Offset to request for the following page."""
        return self.offset + len(self.items)

    @classmethod
    def from_result(
        cls,
        result: OperationResult,
        *,
        limit: int | None = None,
        offset: int = 0,
        items_field: str | None = None,
        total_field: str | None = None,
        probed: bool = True,
    ) -> Page[Any]:
        """Normalize one executor result.

        ``items_field``/``total_field`` name the envelope members for this
        operation (see the registry metadata). Without them the helper accepts
        a bare array, an ``items`` envelope or an envelope with exactly one
        list field, and reads ``total_count`` then ``total`` for the total.

        ``limit`` is the page size the caller asked the server for; the
        response is expected to have been requested with ``limit + 1`` rows so
        that ``has_more`` is reliable. When the probe row could not be
        requested (``probed=False``, for a server-capped page size), a full
        page still reports more unless the total says the listing ended. A
        known total count also keeps a short page from ending iteration early.
        """
        items, body_total = _items(result, items_field, total_field)
        total_count = _total_count(result.headers, body_total)
        has_more = False
        if limit is not None:
            has_more = len(items) > limit
            if has_more:
                items = items[:limit]
            if total_count is not None:
                has_more = has_more or offset + len(items) < total_count
            elif not probed and len(items) >= limit:
                has_more = True
        elif total_count is not None:
            has_more = offset + len(items) < total_count
        return cls(
            items=tuple(items),
            total_count=total_count,
            has_more=has_more,
            offset=offset,
            limit=limit,
            request_id=result.request_id,
        )


def iter_all[T](
    fetch: Callable[[int, int], OperationResult],
    *,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_rows: int = DEFAULT_MAX_ROWS,
    items_field: str | None = None,
    total_field: str | None = None,
    page_size_cap: int | None = None,
) -> Iterator[T]:
    """Yield every row of a ``limit``/``offset`` listing, ``limit + 1`` per page.

    ``fetch(offset, request_limit)`` performs the call and returns its result.
    Iteration stops when the server reports no more rows, when a page is
    empty, or when ``max_rows`` rows have been yielded. ``page_size_cap`` is
    the server's maximum ``limit`` for this operation: the probe row is
    clamped to it instead of sending an invalid ``cap + 1`` request.
    """
    _validate(page_size, max_rows, page_size_cap)
    offset = 0
    rows = 0
    while rows < max_rows:
        display_limit, request_limit = _limits(page_size, max_rows - rows, page_size_cap)
        page: Page[Any] = Page.from_result(
            fetch(offset, request_limit),
            limit=display_limit,
            offset=offset,
            items_field=items_field,
            total_field=total_field,
            probed=request_limit > display_limit,
        )
        remaining = max_rows - rows
        yield from page.items[:remaining]
        rows += len(page.items)
        offset = page.next_offset
        if not page.items or not page.has_more:
            return


async def aiter_all[T](
    fetch: Callable[[int, int], Awaitable[OperationResult]],
    *,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_rows: int = DEFAULT_MAX_ROWS,
    items_field: str | None = None,
    total_field: str | None = None,
    page_size_cap: int | None = None,
) -> AsyncIterator[T]:
    """Async variant of :func:`iter_all` for an awaitable ``fetch``."""
    _validate(page_size, max_rows, page_size_cap)
    offset = 0
    rows = 0
    while rows < max_rows:
        display_limit, request_limit = _limits(page_size, max_rows - rows, page_size_cap)
        page: Page[Any] = Page.from_result(
            await fetch(offset, request_limit),
            limit=display_limit,
            offset=offset,
            items_field=items_field,
            total_field=total_field,
            probed=request_limit > display_limit,
        )
        remaining = max_rows - rows
        for item in page.items[:remaining]:
            yield item
        rows += len(page.items)
        offset = page.next_offset
        if not page.items or not page.has_more:
            return


def _limits(page_size: int, remaining: int, cap: int | None) -> tuple[int, int]:
    """The display size and the (possibly capped) probe request size."""
    display_limit = min(page_size, remaining)
    if cap is not None:
        display_limit = min(display_limit, cap)
    request_limit = display_limit + 1
    if cap is not None:
        request_limit = min(request_limit, cap)
    return display_limit, request_limit


def _validate(page_size: int, max_rows: int, page_size_cap: int | None = None) -> None:
    if page_size < 1:
        raise ValueError("page_size must be >= 1")
    if max_rows < 0:
        raise ValueError("max_rows must be >= 0")
    if page_size_cap is not None and page_size_cap < 1:
        raise ValueError("page_size_cap must be >= 1")


def _items(
    result: OperationResult,
    items_field: str | None,
    total_field: str | None,
) -> tuple[list[Any], int | None]:
    data = result.data
    if data is None:
        raise ProtocolError(
            "Ampy3 returned an empty list response.",
            status=result.status,
            request_id=result.request_id,
        )
    if isinstance(data, list):
        return list(data), None
    if isinstance(data, RootModel):
        root = data.root
        if isinstance(root, list):
            return list(root), None
        raise ProtocolError(
            "Ampy3 list response root is not an array.",
            status=result.status,
            request_id=result.request_id,
        )
    if isinstance(data, (BaseModel, Mapping)):
        items = _list_field(data, items_field, result)
        total = _total_field(data, total_field)
        if total is not None and (isinstance(total, bool) or not isinstance(total, int)):
            raise ProtocolError(
                "Ampy3 list response has a non-integer total.",
                status=result.status,
                request_id=result.request_id,
            )
        return list(items), total
    raise ProtocolError(
        "Ampy3 list response is neither an array nor an object.",
        status=result.status,
        request_id=result.request_id,
    )


def _list_field(
    data: BaseModel | Mapping[str, Any], items_field: str | None, result: OperationResult
) -> list[Any]:
    if items_field is not None:
        value = _field(data, items_field)
        if not isinstance(value, list):
            raise ProtocolError(
                f"Ampy3 list response has no list field {items_field!r}.",
                status=result.status,
                request_id=result.request_id,
            )
        return value
    value = _field(data, "items")
    if isinstance(value, list):
        return value
    candidates = [name for name in _field_names(data) if isinstance(_field(data, name), list)]
    if len(candidates) == 1:
        return _field(data, candidates[0])
    if not candidates:
        raise ProtocolError(
            "Ampy3 list response has no list field.",
            status=result.status,
            request_id=result.request_id,
        )
    raise ProtocolError(
        "Ampy3 list response has several list fields"
        f" ({', '.join(sorted(candidates))}); pass items_field.",
        status=result.status,
        request_id=result.request_id,
    )


def _total_field(data: BaseModel | Mapping[str, Any], total_field: str | None) -> Any:
    names = (total_field,) if total_field is not None else ("total_count", "total")
    for name in names:
        value = _field(data, name)
        if value is not None:
            return value
    return None


def _field(data: BaseModel | Mapping[str, Any], name: str) -> Any:
    if isinstance(data, Mapping):
        return data.get(name)
    return getattr(data, name, None)


def _field_names(data: BaseModel | Mapping[str, Any]) -> tuple[str, ...]:
    if isinstance(data, Mapping):
        return tuple(data)
    return tuple(type(data).model_fields)


def _total_count(headers: Mapping[str, str], body_total: int | None) -> int | None:
    raw = _header(headers, "x-total-count")
    if raw is not None:
        try:
            header_total = int(raw.strip())
        except ValueError:
            header_total = None
        if header_total is not None and header_total >= 0:
            return header_total
    return body_total


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return None
