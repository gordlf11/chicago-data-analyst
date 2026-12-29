from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any

from chicago_data_analyst.core.models import ByWardResult, DatasetNotes, Metric, QueryResult, WindowSpec
from chicago_data_analyst.core.soql import (
    build_by_ward_soql,
    build_largest_records_soql,
    build_latest_soql,
    build_soql,
    build_undated_soql,
    build_zip_wards_soql,
)
from chicago_data_analyst.core.store import Store
from chicago_data_analyst.core.wizard import _add_months, month_chunks, year_chunks


def _cache_key(dataset_id: str, params: dict[str, str]) -> str:
    blob = json.dumps({"dataset_id": dataset_id, **params}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


def _period_label(raw: str, grain: str) -> str:
    return raw[:7] if grain == "month" else raw[:4]


def _run(
    client: Any,
    store: Store,
    notes: DatasetNotes,
    metric: Metric,
    geo_grain: str,
    geo_value: str | None,
    window: WindowSpec,
    ttl_seconds: int,
    now: datetime,
) -> list[dict[str, Any]]:
    params = build_soql(notes, metric, geo_grain, geo_value, window)
    key = _cache_key(notes.dataset_id, params)
    cached = store.get_cache(notes.dataset_id, key)
    if cached is not None:
        cached_at = datetime.fromisoformat(cached["cached_at"])
        if (now - cached_at).total_seconds() < ttl_seconds:
            return list(cached["rows"])
    rows = client.query(notes.dataset_id, params)
    store.put_cache(notes.dataset_id, key, {"rows": rows, "cached_at": now.isoformat()})
    return list(rows)


COMPLETED_YEAR_TTL_SECONDS = 30 * 86400


def _chunk_ttl_seconds(chunk: WindowSpec, ttl_seconds: int, now: datetime) -> int:
    """A completed calendar-year chunk (its `end` on or before Jan 1 of `now`'s year) never
    changes again, so it is cached for at least 30 days. The chunk containing today is still
    accumulating rows and keeps the caller's own TTL.
    """
    year_start = date(now.year, 1, 1)
    if date.fromisoformat(chunk.end) <= year_start:
        return max(ttl_seconds, COMPLETED_YEAR_TTL_SECONDS)
    return ttl_seconds


def _run_chunked(
    client: Any,
    store: Store,
    notes: DatasetNotes,
    metric: Metric,
    geo_grain: str,
    geo_value: str | None,
    window: WindowSpec,
    ttl_seconds: int,
    now: datetime,
) -> list[dict[str, Any]]:
    """`_run`, but a window spanning more than a year is split into calendar-year chunks and
    queried in parallel (each chunk hits `_run`'s own cache, so a warm chunk costs nothing).

    A window of 12 months or less degenerates to a single `_run` call — unchanged behaviour.
    """
    chunks = year_chunks(window)
    if len(chunks) == 1:
        return _run(client, store, notes, metric, geo_grain, geo_value, chunks[0], ttl_seconds, now)

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [
            executor.submit(
                _run, client, store, notes, metric, geo_grain, geo_value, chunk,
                _chunk_ttl_seconds(chunk, ttl_seconds, now), now,
            )
            for chunk in chunks
        ]
        chunk_results = [f.result() for f in futures]

    # Chunks are half-open and consecutive, so a period should never repeat across chunks — but
    # if one ever does (a boundary quirk), keep the later chunk's row: later chunks are folded in
    # after earlier ones, so a plain overwrite by period does that while preserving row order.
    merged: dict[Any, dict[str, Any]] = {}
    for rows in chunk_results:
        for row in rows:
            merged[row.get("period")] = row
    return list(merged.values())


def get_trend(
    client: Any,
    store: Store,
    notes: DatasetNotes,
    metric: Metric,
    geo_grain: str,
    geo_value: str | None,
    current: WindowSpec,
    compare: WindowSpec,
    ttl_seconds: int = 3600,
    now: datetime | None = None,
) -> QueryResult:
    now = now if now is not None else datetime.now(UTC)
    current_rows = _run_chunked(client, store, notes, metric, geo_grain, geo_value, current, ttl_seconds, now)
    compare_rows = _run_chunked(client, store, notes, metric, geo_grain, geo_value, compare, ttl_seconds, now)

    series: tuple[dict[str, Any], ...] = tuple(
        {"period": _period_label(r["period"], current.grain), "value": float(r["value"])}
        for r in current_rows
    )
    compare_series: tuple[dict[str, Any], ...] = tuple(
        {"period": _period_label(r["period"], compare.grain), "value": float(r["value"])}
        for r in compare_rows
    )
    current_value = series[-1]["value"] if series else 0.0
    compare_value: float | None
    if series:
        # The same period one comparison-step earlier, matched by label: when the newest period has
        # no rows yet (portal lag), the two series end on different periods and pairing their last
        # rows compares one month with another.
        by_compare = {pt["period"]: pt["value"] for pt in compare_series}
        compare_value = by_compare.get(_shift_label(series[-1]["period"], current, compare))
    else:
        compare_value = float(compare_rows[-1]["value"]) if compare_rows else None

    direction = "flat"
    pct_change: float | None = None
    if compare_value is not None:
        if compare_value != 0:
            pct_change = round((current_value - compare_value) / compare_value * 100, 1)
        if current_value > compare_value:
            direction = "up"
        elif current_value < compare_value:
            direction = "down"

    return QueryResult(
        dataset_id=notes.dataset_id,
        metric_label=metric.label,
        geo_grain=geo_grain,
        geo_value=geo_value,
        window=current,
        series=series,
        current=current_value,
        compare_value=compare_value,
        direction=direction,
        pct_change=pct_change,
        compare_series=compare_series,
    )


def latest_date(
    client: Any,
    store: Store,
    notes: DatasetNotes,
    geo_grain: str = "citywide",
    geo_value: str | None = None,
    ttl_seconds: int = 3600,
    now: datetime | None = None,
) -> str | None:
    """The most recent value of the table's date field (YYYY-MM-DD) within the geography a trend
    query used, cached like the trend queries (the cache key carries the geography). None when the
    table has no date field or that geography has no dated rows. Portal errors propagate."""
    if notes.date_field is None:
        return None
    now = now if now is not None else datetime.now(UTC)
    params = build_latest_soql(notes, geo_grain, geo_value)
    key = _cache_key(notes.dataset_id, params)
    cached = store.get_cache(notes.dataset_id, key)
    if cached is not None and (now - datetime.fromisoformat(cached["cached_at"])).total_seconds() < ttl_seconds:
        rows = list(cached["rows"])
    else:
        rows = client.query(notes.dataset_id, params)
        store.put_cache(notes.dataset_id, key, {"rows": rows, "cached_at": now.isoformat()})
    latest = rows[0].get("latest") if rows else None
    return str(latest)[:10] if latest else None


THROUGH_NOTE = "The portal's records for this table run through {latest}."
PARTIAL_NOTE = "The current period is incomplete, and the portal can lag by several days. Quote last_complete."
PARTIAL_NO_COMPLETE_NOTE = (
    "The current period is incomplete, and the portal can lag by several days. "
    "No complete period is available in this window."
)


def partial_note(current_partial: bool, last_complete_period: dict[str, Any] | None) -> str | None:
    """The trend note: none for a complete window; never points at `last_complete` when it is null."""
    if not current_partial:
        return None
    return PARTIAL_NOTE if last_complete_period is not None else PARTIAL_NO_COMPLETE_NOTE


def is_current_partial(window: WindowSpec) -> bool:
    """True when `window.end` (exclusive) is not the first day of a period, so the period holding
    the window's last day is only partly covered. Depends on dates alone, never on which labels
    have rows."""
    end = date.fromisoformat(window.end)
    if window.grain == "month":
        return end.day != 1
    return (end.month, end.day) != (1, 1)


def _label(d: date, grain: str) -> str:
    return f"{d.year:04d}-{d.month:02d}" if grain == "month" else f"{d.year:04d}"


def _window_offset_months(window: WindowSpec, compare_window: WindowSpec) -> int:
    start, c_start = date.fromisoformat(window.start), date.fromisoformat(compare_window.start)
    return (start.year - c_start.year) * 12 + (start.month - c_start.month)


def _shift_label(label: str, window: WindowSpec, compare_window: WindowSpec) -> str | None:
    """The compare window's label for the period `label` names in the current window; None when
    `label` is not a period label, so nothing is paired with it."""
    try:
        period = date(int(label[:4]), int(label[5:7]) if window.grain == "month" else 1, 1)
    except ValueError:
        return None
    return _label(_add_months(period, -_window_offset_months(window, compare_window)), window.grain)


# A gap this long between a table's newest record and the window's end is publication lag; a longer
# one means the table is sparse or has stopped, and its empty months are real.
MAX_LAG_DAYS = 45


def covered_window(window: WindowSpec, latest: str | None) -> WindowSpec:
    """`window` cut back to end the day after the table's newest record, when that record falls
    inside the window's last `MAX_LAG_DAYS` days; otherwise `window` itself. The months after the
    newest record are not yet published, so they are not complete."""
    if latest is None:
        return window
    try:
        through = date.fromisoformat(latest) + timedelta(days=1)
    except ValueError:
        return window
    end = date.fromisoformat(window.end)
    if through >= end or (end - through).days > MAX_LAG_DAYS or through <= date.fromisoformat(window.start):
        return window
    return WindowSpec(start=window.start, end=through.isoformat(), grain=window.grain)


def last_complete(
    series: tuple[dict[str, Any], ...],
    compare_series: tuple[dict[str, Any], ...],
    window: WindowSpec,
    compare_window: WindowSpec,
) -> dict[str, Any] | None:
    """The latest calendar period the window fully covers, against the same period in the compare
    window. Periods are matched by label, never by position; anything missing gives None."""
    start = date.fromisoformat(window.start)
    last_day = date.fromisoformat(window.end) - timedelta(days=1)
    grain = window.grain
    if grain == "month":
        p_start = date(last_day.year, last_day.month, 1)
        if is_current_partial(window):
            p_start = _add_months(p_start, -1)
    else:
        p_start = date(last_day.year - (1 if is_current_partial(window) else 0), 1, 1)
    if start > p_start:
        return None

    cp_start = _add_months(p_start, -_window_offset_months(window, compare_window))
    if grain == "year" and (cp_start.month, cp_start.day) != (1, 1):
        return None

    by_label = {pt["period"]: pt["value"] for pt in series}
    by_compare = {pt["period"]: pt["value"] for pt in compare_series}
    label, compare_label = _label(p_start, grain), _label(cp_start, grain)
    if label not in by_label or compare_label not in by_compare:
        return None
    value, compare_value = by_label[label], by_compare[compare_label]
    pct = round((value - compare_value) / compare_value * 100, 1) if compare_value != 0 else None
    direction = "up" if value > compare_value else "down" if value < compare_value else "flat"
    return {
        "period": label, "value": value,
        "compare_period": compare_label, "compare_value": compare_value,
        "pct_change": pct, "direction": direction,
    }


def _period_starts(window: WindowSpec) -> list[date]:
    """The first day of every calendar period the window covers whole, oldest first."""
    start, end = date.fromisoformat(window.start), date.fromisoformat(window.end)
    step = 1 if window.grain == "month" else 12
    if window.grain == "month":
        p = start if start.day == 1 else _add_months(date(start.year, start.month, 1), 1)
    else:
        p = start if (start.month, start.day) == (1, 1) else date(start.year + 1, 1, 1)
    out: list[date] = []
    while _add_months(p, step) <= end:
        out.append(p)
        p = _add_months(p, step)
    return out


def complete_periods(
    series: tuple[dict[str, Any], ...],
    compare_series: tuple[dict[str, Any], ...],
    window: WindowSpec,
    compare_window: WindowSpec,
) -> dict[str, Any] | None:
    """The sum over every calendar period the window covers whole, against the same periods in the
    compare window, matched by label. A whole period with no rows counts as zero. None when the
    window covers no whole period, or its periods cannot be paired with the compare window's."""
    starts = _period_starts(window)
    offset = _window_offset_months(window, compare_window)
    if not starts or (window.grain == "year" and offset % 12 != 0):
        return None
    grain = window.grain
    by_label = {pt["period"]: pt["value"] for pt in series}
    by_compare = {pt["period"]: pt["value"] for pt in compare_series}
    labels = [_label(p, grain) for p in starts]
    compare_labels = [_label(_add_months(p, -offset), grain) for p in starts]
    total = sum(by_label.get(label, 0.0) for label in labels)
    compare_total = sum(by_compare.get(label, 0.0) for label in compare_labels)
    pct = round((total - compare_total) / compare_total * 100, 1) if compare_total != 0 else None
    direction = "up" if total > compare_total else "down" if total < compare_total else "flat"
    return {
        "first": labels[0], "last": labels[-1], "periods": len(labels), "total": total,
        "compare_first": compare_labels[0], "compare_last": compare_labels[-1],
        "compare_total": compare_total, "pct_change": pct, "direction": direction,
    }


def partial_periods(window: WindowSpec) -> list[dict[str, Any]]:
    """The periods at the window's two ends that it covers only in part, each with the days it does
    cover. A point for one of these in the series is not a whole month or year."""
    start, end = date.fromisoformat(window.start), date.fromisoformat(window.end)
    step = 1 if window.grain == "month" else 12
    month = window.grain == "month"
    last_day = end - timedelta(days=1)
    first = date(start.year, start.month if month else 1, 1)
    last = date(last_day.year, last_day.month if month else 1, 1)

    def label(d: date) -> str:
        return _label(d, window.grain)

    if first == last:
        whole = start == first and _add_months(first, step) == end
        return [] if whole else [
            {"period": label(first), "from": start.isoformat(), "through": last_day.isoformat()},
        ]
    out: list[dict[str, Any]] = []
    if start != first:
        through = _add_months(first, step) - timedelta(days=1)
        out.append({"period": label(first), "from": start.isoformat(), "through": through.isoformat()})
    if _add_months(last, step) != end:
        out.append({"period": label(last), "from": last.isoformat(), "through": last_day.isoformat()})
    return out


WARDS = tuple(str(n) for n in range(1, 51))


def _ward_key(raw: Any) -> str | None:
    """'07' → '7'; anything not an integer 1–50 → None (dropped)."""
    try:
        n = int(str(raw).strip())
    except ValueError:
        return None
    return str(n) if 1 <= n <= 50 else None


BY_WARD_SPLIT_WORKERS = 6


def _by_ward_raw(
    client: Any, store: Store, notes: DatasetNotes, metric: Metric, window: WindowSpec,
    ttl_seconds: int, now: datetime,
) -> list[dict[str, Any]]:
    params = build_by_ward_soql(notes, metric, window)
    key = _cache_key(notes.dataset_id, params)
    cached = store.get_cache(notes.dataset_id, key)
    if cached is not None and (now - datetime.fromisoformat(cached["cached_at"])).total_seconds() < ttl_seconds:
        return list(cached["rows"])
    raw = client.query(notes.dataset_id, params)
    store.put_cache(notes.dataset_id, key, {"rows": raw, "cached_at": now.isoformat()})
    return list(raw)


def _settled_ttl_seconds(chunk: WindowSpec, ttl_seconds: int, now: datetime) -> int:
    """A month that ended more than `MAX_LAG_DAYS` ago is past the portal's publication lag and is
    cached for at least 30 days; a later one keeps the caller's own TTL."""
    if date.fromisoformat(chunk.end) <= now.date() - timedelta(days=MAX_LAG_DAYS):
        return max(ttl_seconds, COMPLETED_YEAR_TTL_SECONDS)
    return ttl_seconds


def _ward_values(raw: list[dict[str, Any]]) -> dict[str, float]:
    by_ward: dict[str, float] = {}
    for row in raw:
        ward = _ward_key(row.get("ward"))
        if ward is None:
            continue
        try:
            by_ward[ward] = float(row["value"])
        except (KeyError, TypeError, ValueError):
            continue
    return by_ward


def _ward_largest(raw: list[dict[str, Any]]) -> dict[str, float]:
    largest: dict[str, float] = {}
    for row in raw:
        ward = _ward_key(row.get("ward"))
        if ward is None:
            continue
        try:
            largest[ward] = float(row["largest"])
        except (KeyError, TypeError, ValueError):
            continue
    return largest


def _cached_query(
    client: Any, store: Store, dataset_id: str, params: dict[str, str], ttl_seconds: int, now: datetime,
) -> list[dict[str, Any]]:
    key = _cache_key(dataset_id, params)
    cached = store.get_cache(dataset_id, key)
    if cached is not None and (now - datetime.fromisoformat(cached["cached_at"])).total_seconds() < ttl_seconds:
        return list(cached["rows"])
    rows = client.query(dataset_id, params)
    store.put_cache(dataset_id, key, {"rows": rows, "cached_at": now.isoformat()})
    return list(rows)


def largest_records(
    client: Any, store: Store, notes: DatasetNotes, metric: Metric, window: WindowSpec,
    largest: tuple[tuple[str, float], ...], ttl_seconds: int = 3600, now: datetime | None = None,
) -> list[dict[str, Any]]:
    """The records behind each (ward, largest amount) pair, as the portal returns them."""
    now = now if now is not None else datetime.now(UTC)
    params = build_largest_records_soql(notes, metric, window, largest)
    return _cached_query(client, store, notes.dataset_id, params, ttl_seconds, now)


def undated_totals(
    client: Any, store: Store, notes: DatasetNotes, ttl_seconds: int = 3600, now: datetime | None = None,
) -> tuple[int, float]:
    """(records, dollars) of a project table's rows that carry no date, so sit outside any range."""
    now = now if now is not None else datetime.now(UTC)
    rows = _cached_query(client, store, notes.dataset_id, build_undated_soql(notes), ttl_seconds, now)
    row = rows[0] if rows else {}
    return int(float(row.get("records") or 0)), float(row.get("amount") or 0.0)


def zip_ward_counts(
    client: Any, store: Store, notes: DatasetNotes, metric: Metric, zip_code: str, window: WindowSpec,
    ttl_seconds: int = 3600, now: datetime | None = None,
) -> dict[str, int]:
    """Ward -> how many of the ZIP code's records fall in it over the window, cached like a trend."""
    now = now if now is not None else datetime.now(UTC)
    params = build_zip_wards_soql(notes, metric, zip_code, window)
    rows = _cached_query(client, store, notes.dataset_id, params, ttl_seconds, now)
    return {ward: int(value) for ward, value in _ward_values(rows).items()}


def get_by_ward(
    client: Any,
    store: Store,
    notes: DatasetNotes,
    metric: Metric,
    window: WindowSpec,
    ttl_seconds: int = 3600,
    now: datetime | None = None,
) -> ByWardResult:
    """Every ward's total over the window. One grouped query, unless the table is marked
    `by_ward_split: month`: then one query per calendar month, in parallel, summed by ward. Any
    month failing fails the call, so a total never silently leaves a month out; the months that
    did answer stay cached for the retry."""
    now = now if now is not None else datetime.now(UTC)
    if notes.by_ward_split == "month":
        chunks = month_chunks(window)
        with ThreadPoolExecutor(max_workers=BY_WARD_SPLIT_WORKERS) as executor:
            futures = [
                executor.submit(
                    _by_ward_raw, client, store, notes, metric, chunk,
                    _settled_ttl_seconds(chunk, ttl_seconds, now), now,
                )
                for chunk in chunks
            ]
            raws = [f.result() for f in futures]
        by_ward: dict[str, float] = {}
        largest: dict[str, float] = {}
        for raw in raws:
            for ward, value in _ward_values(raw).items():
                by_ward[ward] = by_ward.get(ward, 0.0) + value
            for ward, value in _ward_largest(raw).items():
                largest[ward] = max(largest.get(ward, value), value)
    else:
        raw = _by_ward_raw(client, store, notes, metric, window, ttl_seconds, now)
        by_ward, largest = _ward_values(raw), _ward_largest(raw)
    rows = tuple({"ward": w, "value": by_ward[w]} for w in WARDS if w in by_ward)
    missing = tuple(w for w in WARDS if w not in by_ward)
    return ByWardResult(
        notes.dataset_id, metric.label, window, rows, missing,
        largest=tuple((w, largest[w]) for w in WARDS if w in largest and w in by_ward),
    )
