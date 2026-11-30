import re
import threading
from datetime import UTC, datetime, timedelta

from chicago_data_analyst.core.models import DatasetNotes, Metric, WindowSpec
from chicago_data_analyst.core.query import _run_chunked, get_by_ward, get_trend, latest_date
from chicago_data_analyst.core.store import MemoryStore

NOTES = DatasetNotes(
    dataset_id="ijzp-q8t2", title="Crimes", tier="event", category="Public Safety",
    date_field="date", geo_fields=("ward",), metrics=(Metric(None, "count", "Incidents"),),
    budget_department="POLICE", companions=(), caveats=(),
)
CURRENT = WindowSpec(start="2025-01-01", end="2026-01-01", grain="month")
COMPARE = WindowSpec(start="2024-01-01", end="2025-01-01", grain="month")

_WHERE_START_RE = re.compile(r">= '(\d{4}-\d{2})-\d{2}T")


class ParamAwareFakeClient:
    """Returns one row per call, its period derived from the query's own `$where` start date —
    deterministic under `_run_chunked`'s parallel execution, where chunks may run out of
    submission order and a plain call-index-based fake would pair the wrong row with a window.
    """

    def __init__(self):
        self.calls = 0
        self._lock = threading.Lock()

    def query(self, dataset_id, params):
        with self._lock:
            self.calls += 1
        start = _WHERE_START_RE.search(params["$where"]).group(1)
        return [{"period": f"{start}-01T00:00:00.000", "value": "1"}]


class FakeClient:
    def __init__(self, rows_by_call):
        self.rows_by_call = list(rows_by_call)
        self.calls = 0
        self._lock = threading.Lock()

    def query(self, dataset_id, params):
        with self._lock:
            self.calls += 1
            return self.rows_by_call.pop(0)


def test_get_trend_shapes_result_and_computes_direction():
    client = FakeClient([
        [{"period": "2025-12-01T00:00:00.000", "value": "375"}],
        [{"period": "2024-12-01T00:00:00.000", "value": "401"}],
    ])
    store = MemoryStore()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    result = get_trend(client, store, NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE, now=now)
    assert result.current == 375.0
    assert result.compare_value == 401.0
    assert result.direction == "down"
    assert result.pct_change == -6.5


def test_cache_hit_within_ttl_skips_second_call():
    rows = [{"period": "2025-12-01T00:00:00.000", "value": "10"}]
    client = FakeClient([rows, rows])
    store = MemoryStore()
    t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    get_trend(client, store, NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE, ttl_seconds=3600, now=t0)
    calls_after_first = client.calls
    get_trend(
        client, store, NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE,
        ttl_seconds=3600, now=t0 + timedelta(minutes=10),
    )
    assert client.calls == calls_after_first


def test_cache_expires_after_ttl():
    rows = [{"period": "2025-12-01T00:00:00.000", "value": "10"}]
    client = FakeClient([rows, rows, rows, rows])
    store = MemoryStore()
    t0 = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
    get_trend(client, store, NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE, ttl_seconds=3600, now=t0)
    calls_after_first = client.calls
    get_trend(
        client, store, NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE,
        ttl_seconds=3600, now=t0 + timedelta(hours=2),
    )
    assert client.calls > calls_after_first


def test_cache_key_stable_across_param_dict_ordering():
    from chicago_data_analyst.core.query import _cache_key
    a = _cache_key("ijzp-q8t2", {"$select": "x", "$where": "y"})
    b = _cache_key("ijzp-q8t2", {"$where": "y", "$select": "x"})
    assert a == b


def test_empty_series_defaults_to_zero_and_up_direction():
    client = FakeClient([[], []])
    store = MemoryStore()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    result = get_trend(client, store, NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE, now=now)
    assert result.current == 0.0
    assert result.compare_value is None
    assert result.direction == "flat"


def test_get_by_ward_sorts_numerically_drops_out_of_range_and_lists_missing():
    client = FakeClient([[
        {"ward": "10", "value": "5"}, {"ward": "2", "value": "7.5"}, {"ward": "1", "value": "3"},
        {"ward": "0", "value": "9"}, {"ward": "51", "value": "9"}, {"ward": "abc", "value": "1"},
    ]])
    store = MemoryStore()
    now = datetime(2026, 9, 23, tzinfo=UTC)
    r = get_by_ward(client, store, NOTES, NOTES.metrics[0], CURRENT, now=now)
    assert [x["ward"] for x in r.rows] == ["1", "2", "10"]
    assert [x["value"] for x in r.rows] == [3.0, 7.5, 5.0]
    assert r.missing[:3] == ("3", "4", "5") and len(r.missing) == 47
    assert r.metric_label == "Incidents" and r.window == CURRENT


def test_get_by_ward_uses_the_query_cache():
    rows = [{"ward": "1", "value": "3"}]
    client = FakeClient([rows, rows])
    store = MemoryStore()
    t0 = datetime(2026, 9, 23, tzinfo=UTC)
    get_by_ward(client, store, NOTES, NOTES.metrics[0], CURRENT, ttl_seconds=3600, now=t0)
    get_by_ward(client, store, NOTES, NOTES.metrics[0], CURRENT, ttl_seconds=3600, now=t0 + timedelta(minutes=5))
    assert client.calls == 1


def test_get_trend_chunks_a_multi_year_range_into_calendar_years_and_queries_in_parallel():
    # Seven calendar-year chunks each for the current and compare windows (2020-03-01..2026-09-23
    # shifted back a year). Compare is current shifted back exactly 12 months, so four of its
    # chunks land on full calendar years (2021, 2022, 2023, 2024) that current already queried
    # and cached — those four are cache hits, not new client.query calls. 7 (current, all cold)
    # + 3 (compare's non-overlapping chunks: 2019-2020, 2020-2021, and the 2025 partial) = 10.
    current = WindowSpec(start="2020-03-01", end="2026-09-23", grain="month")
    compare = WindowSpec(start="2019-03-01", end="2025-09-23", grain="month")
    rows = [[{"period": f"call-{i}", "value": str(i)}] for i in range(14)]
    client = FakeClient(rows)
    store = MemoryStore()
    now = datetime(2026, 9, 23, tzinfo=UTC)
    result = get_trend(client, store, NOTES, NOTES.metrics[0], "ward", "42", current, compare, now=now)
    assert client.calls == 10
    assert len(result.series) == 7


def test_get_trend_over_a_12_month_window_makes_exactly_one_call_per_window():
    client = FakeClient([
        [{"period": "2025-12-01T00:00:00.000", "value": "10"}],
        [{"period": "2024-12-01T00:00:00.000", "value": "9"}],
    ])
    store = MemoryStore()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    get_trend(client, store, NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE, now=now)
    assert client.calls == 2


def test_get_trend_chunked_series_is_concatenated_in_chunk_order():
    # 3 chunks for current (2024-06 start, 2025, 2026-partial), 3 for compare — 6 calls total.
    # ParamAwareFakeClient ties each row's period to its own chunk's window, so the assertion
    # holds regardless of which order the thread pool actually executes the chunks in.
    current = WindowSpec(start="2024-06-01", end="2026-09-23", grain="month")
    compare = WindowSpec(start="2023-06-01", end="2025-09-23", grain="month")
    client = ParamAwareFakeClient()
    store = MemoryStore()
    now = datetime(2026, 9, 23, tzinfo=UTC)
    result = get_trend(client, store, NOTES, NOTES.metrics[0], "citywide", None, current, compare, now=now)
    assert client.calls == 6
    assert [p["period"] for p in result.series] == ["2024-06", "2025-01", "2026-01"]


def test_get_by_ward_on_an_empty_window_returns_no_rows_and_all_wards_missing():
    # `ytd` on January 1st resolves to start == end: an unsatisfiable $where, not an error.
    client = FakeClient([[]])
    empty = WindowSpec(start="2026-01-01", end="2026-01-01", grain="month")
    r = get_by_ward(client, MemoryStore(), NOTES, NOTES.metrics[0], empty, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert r.rows == ()
    assert len(r.missing) == 50 and r.missing[0] == "1" and r.missing[-1] == "50"


def test_completed_year_chunks_are_cached_for_30_days_current_year_chunk_is_not():
    # 2021-2025 are five completed calendar-year chunks plus a partial 2026 chunk (six chunks
    # total). Seed the cache 10 days before `now`: 10 days is well past the caller's 3600s TTL
    # but well within the 30-day floor completed-year chunks get, so a second run at `now` should
    # re-query only the still-open 2026 chunk.
    window = WindowSpec(start="2021-01-01", end="2026-09-23", grain="month")
    client = ParamAwareFakeClient()
    store = MemoryStore()
    seeded_at = datetime(2026, 9, 13, tzinfo=UTC)
    now = datetime(2026, 9, 23, tzinfo=UTC)

    _run_chunked(client, store, NOTES, NOTES.metrics[0], "citywide", None, window, 3600, seeded_at)
    calls_after_seed = client.calls
    assert calls_after_seed == 6  # five completed years + the 2026-partial chunk, all cold

    _run_chunked(client, store, NOTES, NOTES.metrics[0], "citywide", None, window, 3600, now)
    assert client.calls == calls_after_seed + 1  # only the 2026 chunk was stale under its own TTL


def test_get_trend_keeps_the_compare_series_with_period_labels():
    client = FakeClient([
        [{"period": "2025-11-01T00:00:00.000", "value": "5"}, {"period": "2025-12-01T00:00:00.000", "value": "375"}],
        [{"period": "2024-11-01T00:00:00.000", "value": "4"}, {"period": "2024-12-01T00:00:00.000", "value": "401"}],
    ])
    now = datetime(2026, 1, 1, tzinfo=UTC)
    result = get_trend(client, MemoryStore(), NOTES, NOTES.metrics[0], "citywide", None, CURRENT, COMPARE, now=now)
    assert result.compare_series == ({"period": "2024-11", "value": 4.0}, {"period": "2024-12", "value": 401.0})


def test_is_current_partial_depends_only_on_the_exclusive_end_date():
    from chicago_data_analyst.core.query import is_current_partial

    assert is_current_partial(WindowSpec("2026-01-01", "2026-11-30", "month")) is True
    assert is_current_partial(WindowSpec("2026-01-01", "2026-12-01", "month")) is False
    assert is_current_partial(WindowSpec("2025-01-01", "2026-12-31", "year")) is True
    assert is_current_partial(WindowSpec("2025-01-01", "2027-01-01", "year")) is False


class _RecordingLatestClient:
    def __init__(self, latest):
        self.latest = latest
        self.params = []

    def query(self, dataset_id, params):
        self.params.append(params)
        return [{"latest": self.latest}]


def test_latest_date_filters_by_the_geography_and_caches_per_geography():
    client, store = _RecordingLatestClient("2022-05-23T00:00:00.000"), MemoryStore()
    assert latest_date(client, store, NOTES, "ward", "27") == "2022-05-23"
    assert latest_date(client, store, NOTES, "ward", "27") == "2022-05-23"
    assert latest_date(client, store, NOTES) == "2022-05-23"
    assert client.params == [
        {"$select": "max(date) AS latest", "$where": "ward = '27'"},
        {"$select": "max(date) AS latest"},
    ]


def test_latest_date_is_none_when_the_geography_has_no_dated_rows():
    assert latest_date(_RecordingLatestClient(None), MemoryStore(), NOTES, "ward", "9") is None
