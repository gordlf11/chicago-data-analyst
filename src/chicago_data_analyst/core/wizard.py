from __future__ import annotations

import re
from datetime import UTC, date, datetime

from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.models import DatasetNotes, Metric, WindowSpec

_WINDOW_RE = re.compile(r"^(\d+)(m|y)$")


def validate_metric(notes: DatasetNotes, metric_label: str | None) -> Metric:
    if metric_label is None:
        primary = [m for m in notes.metrics if not m.secondary]
        if len(primary) == 1:
            return primary[0]
        raise ToolError(
            "INVALID_METRIC",
            f"metric is required when a dataset declares more than one; {notes.dataset_id} has {_labels(notes)}",
            detail={"allowed": [m.label for m in notes.metrics]},
        )
    for m in notes.metrics:
        if m.label == metric_label:
            return m
    raise ToolError(
        "INVALID_METRIC", f"unknown metric: {metric_label}; {notes.dataset_id} has {_labels(notes)}",
        detail={"allowed": [m.label for m in notes.metrics]},
    )


def _labels(notes: DatasetNotes) -> str:
    return ", ".join(repr(m.label) for m in notes.metrics)


def validate_geo_grain(notes: DatasetNotes, geo_grain: str) -> str:
    if geo_grain == "citywide" or geo_grain in notes.geo_fields:
        return geo_grain
    raise ToolError(
        "INVALID_GEO_GRAIN", f"{notes.dataset_id} has no {geo_grain!r} column",
        detail={"allowed": ["citywide", *notes.geo_fields]},
    )


def _add_months(d: date, months: int) -> date:
    import calendar

    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    day = min(d.day, calendar.monthrange(y, m)[1])
    return date(y, m, day)


_YEAR_RE = re.compile(r"^\d{4}$")
WINDOW_FORMS = (
    "Nm or Ny back from today (12m, 5y; Nm gives monthly points, Ny yearly ones), ytd, or a calendar "
    "year (2015)"
)


def _unrecognized(window: str) -> ToolError:
    return ToolError("INVALID_WINDOW", f"unrecognized window: {window!r}; use {WINDOW_FORMS}")


def _named_window(window: str, today: date) -> WindowSpec | None:
    """`ytd` (January 1 to today) or a calendar year (`2015`: the whole year, or up to today for the
    year in progress), month by month; None for anything else. A year that has not started is refused."""
    text = window.strip().lower()
    if text == "ytd":
        return WindowSpec(start=date(today.year, 1, 1).isoformat(), end=today.isoformat(), grain="month")
    if not _YEAR_RE.match(text):
        return None
    year = int(text)
    if year < 1 or date(year, 1, 1) >= today:
        raise ToolError("INVALID_WINDOW", f"{window!r} has no days before today; use {WINDOW_FORMS}")
    end = min(date(year + 1, 1, 1), today)
    return WindowSpec(start=date(year, 1, 1).isoformat(), end=end.isoformat(), grain="month")


def parse_window(window: str, compare: str, today: date | None = None) -> tuple[WindowSpec, WindowSpec]:
    today = today or datetime.now(UTC).date()
    if compare != "yoy":
        raise ToolError("INVALID_WINDOW", f"unrecognized compare mode: {compare!r}")
    named = _named_window(window, today)
    if named is not None:
        return named, shift_year(named)
    match = _WINDOW_RE.match(window)
    if not match:
        raise _unrecognized(window)
    n, unit = int(match.group(1)), match.group(2)
    total_months = n * 12 if unit == "y" else n
    grain = "year" if unit == "y" else "month"
    end = today
    start = _add_months(today, -total_months)
    current = WindowSpec(start=start.isoformat(), end=end.isoformat(), grain=grain)
    compare_spec = WindowSpec(
        start=_add_months(start, -12).isoformat(),
        end=_add_months(end, -12).isoformat(),
        grain=grain,
    )
    return current, compare_spec


_SINCE_RE = re.compile(r"^since=(\d{4}-\d{2}-\d{2})$")


def parse_single_window(window: str, today: date | None = None) -> WindowSpec:
    """One window with no compare period: `Nm`/`Ny`, `ytd` or a calendar year (all as
    `parse_window`), or `since=YYYY-MM-DD`.

    Used by the by-ward endpoint, where a comparison period has no meaning.
    """
    today = today or datetime.now(UTC).date()
    named = _named_window(window, today)
    if named is not None:
        return named
    since = _SINCE_RE.match(window)
    if since:
        try:
            start = date.fromisoformat(since.group(1))
        except ValueError as exc:
            raise ToolError("INVALID_WINDOW", f"unrecognized window: {window!r}") from exc
        if start > today:
            raise ToolError("INVALID_WINDOW", f"since date is in the future: {window!r}")
        return WindowSpec(start=start.isoformat(), end=today.isoformat(), grain="month")
    match = _WINDOW_RE.match(window)
    if not match:
        raise _unrecognized(window)
    n, unit = int(match.group(1)), match.group(2)
    total_months = n * 12 if unit == "y" else n
    grain = "year" if unit == "y" else "month"
    return WindowSpec(start=_add_months(today, -total_months).isoformat(), end=today.isoformat(), grain=grain)


def parse_date_range(from_: str, to: str, today: date | None = None) -> WindowSpec:
    """An explicit `from`/`to` range, month-grained, for the by-ward endpoint.

    Both must be ISO dates with `from_ < to <= today`; anything else is `INVALID_WINDOW`.
    """
    today = today or datetime.now(UTC).date()
    try:
        start = date.fromisoformat(from_)
        end = date.fromisoformat(to)
    except ValueError as exc:
        raise ToolError("INVALID_WINDOW", f"unrecognized date range: {from_!r}, {to!r}") from exc
    if start >= end:
        raise ToolError("INVALID_WINDOW", f"from must be before to: {from_!r}, {to!r}")
    if end > today:
        raise ToolError("INVALID_WINDOW", f"to is in the future: {to!r}")
    return WindowSpec(start=start.isoformat(), end=end.isoformat(), grain="month")


def shift_year(spec: WindowSpec) -> WindowSpec:
    """The same window shifted back one year, grain unchanged."""
    return WindowSpec(
        start=_add_months(date.fromisoformat(spec.start), -12).isoformat(),
        end=_add_months(date.fromisoformat(spec.end), -12).isoformat(),
        grain=spec.grain,
    )


def year_chunks(spec: WindowSpec) -> list[WindowSpec]:
    """Split `[start, end)` into consecutive calendar-year slices, same grain.

    The first chunk starts at `start`, the last ends at `end`, and interior boundaries fall on
    Jan 1. A span of 12 months or less is returned unchanged as `[spec]` — chunking only kicks in
    once a single query would otherwise cover more than a year of a dataset.
    """
    start = date.fromisoformat(spec.start)
    end = date.fromisoformat(spec.end)
    if _add_months(start, 12) >= end:
        return [spec]
    chunks: list[WindowSpec] = []
    cursor = start
    while cursor < end:
        boundary = date(cursor.year + 1, 1, 1)
        chunk_end = min(boundary, end)
        chunks.append(WindowSpec(start=cursor.isoformat(), end=chunk_end.isoformat(), grain=spec.grain))
        cursor = chunk_end
    return chunks


def month_chunks(spec: WindowSpec) -> list[WindowSpec]:
    """Split `[start, end)` into consecutive calendar-month slices, same grain: the first starts at
    `start`, the last ends at `end`, and interior boundaries fall on the 1st."""
    start = date.fromisoformat(spec.start)
    end = date.fromisoformat(spec.end)
    chunks: list[WindowSpec] = []
    cursor = start
    while cursor < end:
        chunk_end = min(_add_months(date(cursor.year, cursor.month, 1), 1), end)
        chunks.append(WindowSpec(start=cursor.isoformat(), end=chunk_end.isoformat(), grain=spec.grain))
        cursor = chunk_end
    return chunks or [spec]


def assert_companions(a: DatasetNotes, b: DatasetNotes) -> None:
    if b.dataset_id not in a.companions or a.dataset_id not in b.companions:
        raise ToolError(
            "NOT_COMPANIONS", f"{a.dataset_id} and {b.dataset_id} are not a curated companion pair",
        )
