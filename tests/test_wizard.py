from datetime import date

import pytest

from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.models import DatasetNotes, Metric, WindowSpec
from chicago_data_analyst.core.wizard import (
    assert_companions,
    parse_date_range,
    parse_single_window,
    parse_window,
    validate_geo_grain,
    validate_metric,
    year_chunks,
)

CRIMES = DatasetNotes(
    dataset_id="ijzp-q8t2", title="Crimes", tier="event", category="Public Safety",
    date_field="date", geo_fields=("ward", "community_area"),
    metrics=(Metric(None, "count", "Incidents"),), budget_department="POLICE",
    companions=("85ca-t3if",), caveats=(),
)
CRASHES = DatasetNotes(
    dataset_id="85ca-t3if", title="Crashes", tier="event", category="Transportation",
    date_field="crash_date", geo_fields=("beat_of_occurrence",),
    metrics=(Metric(None, "count", "Crashes"), Metric("injuries_total", "sum", "Total injuries")),
    budget_department="TRANSPORTATION", companions=("ijzp-q8t2",), caveats=(),
)
FOOD = DatasetNotes(
    dataset_id="4ijn-s7e5", title="Food", tier="event", category="Health & Human Services",
    date_field="inspection_date", geo_fields=("zip",),
    metrics=(Metric(None, "count", "Inspections"),), budget_department="PUBLIC HEALTH",
    companions=(), caveats=(),
)


def test_validate_metric_defaults_to_only_metric():
    assert validate_metric(CRIMES, None) == CRIMES.metrics[0]


def test_validate_metric_by_label():
    m = validate_metric(CRASHES, "Total injuries")
    assert m.field == "injuries_total"


def test_validate_metric_unknown_raises():
    with pytest.raises(ToolError) as exc:
        validate_metric(CRIMES, "Not A Metric")
    assert exc.value.code == "INVALID_METRIC"


def test_validate_geo_grain_citywide_always_allowed():
    assert validate_geo_grain(FOOD, "citywide") == "citywide"


def test_validate_geo_grain_allowed_field():
    assert validate_geo_grain(CRIMES, "ward") == "ward"


def test_validate_geo_grain_rejects_unsupported_field():
    with pytest.raises(ToolError) as exc:
        validate_geo_grain(FOOD, "ward")
    assert exc.value.code == "INVALID_GEO_GRAIN"
    assert "zip" in exc.value.detail["allowed"]


def test_parse_window_12m_yoy():
    window, compare = parse_window("12m", "yoy", today=date(2026, 9, 21))
    assert window.start == "2025-09-21" and window.end == "2026-09-21"
    assert compare.start == "2024-09-21" and compare.end == "2025-09-21"


def test_parse_window_invalid_raises():
    with pytest.raises(ToolError) as exc:
        parse_window("13x", "yoy", today=date(2026, 9, 21))
    assert exc.value.code == "INVALID_WINDOW"


def test_assert_companions_ok_both_directions():
    assert_companions(CRIMES, CRASHES)
    assert_companions(CRASHES, CRIMES)


def test_assert_companions_rejects_uncurated_pair():
    with pytest.raises(ToolError) as exc:
        assert_companions(CRIMES, FOOD)
    assert exc.value.code == "NOT_COMPANIONS"


def test_single_window_nm_ny_match_parse_window_arithmetic():
    today = date(2026, 9, 23)
    w = parse_single_window("12m", today)
    assert (w.start, w.end, w.grain) == ("2025-09-23", "2026-09-23", "month")
    y = parse_single_window("2y", today)
    assert (y.start, y.end, y.grain) == ("2024-09-23", "2026-09-23", "year")


def test_single_window_ytd_starts_on_january_first():
    w = parse_single_window("ytd", date(2026, 9, 23))
    assert (w.start, w.end, w.grain) == ("2026-01-01", "2026-09-23", "month")


def test_single_window_since_takes_an_iso_date():
    w = parse_single_window("since=2023-05-01", date(2026, 9, 23))
    assert (w.start, w.end, w.grain) == ("2023-05-01", "2026-09-23", "month")


@pytest.mark.parametrize("bad", ["", "12", "12w", "since=", "since=2023-13-01", "since=2027-01-01", "YTD "])
def test_single_window_refuses_everything_else(bad):
    with pytest.raises(ToolError) as e:
        parse_single_window(bad, date(2026, 9, 23))
    assert e.value.code == "INVALID_WINDOW"


def test_parse_date_range_accepts_a_valid_pair():
    w = parse_date_range("2024-01-01", "2026-09-23", date(2026, 9, 23))
    assert (w.start, w.end, w.grain) == ("2024-01-01", "2026-09-23", "month")


@pytest.mark.parametrize("a,b", [("2026-09-23", "2024-01-01"), ("nope", "2026-01-01"), ("2024-01-01", "2027-01-01"), ("2024-01-01", "2024-01-01")])
def test_parse_date_range_refuses_reversed_malformed_future_or_empty(a, b):
    with pytest.raises(ToolError) as e:
        parse_date_range(a, b, date(2026, 9, 23))
    assert e.value.code == "INVALID_WINDOW"


def test_year_chunks_splits_a_79_month_span_into_7_calendar_year_slices():
    spec = WindowSpec(start="2020-03-01", end="2026-09-23", grain="month")
    chunks = year_chunks(spec)
    assert [(c.start, c.end) for c in chunks] == [
        ("2020-03-01", "2021-01-01"),
        ("2021-01-01", "2022-01-01"),
        ("2022-01-01", "2023-01-01"),
        ("2023-01-01", "2024-01-01"),
        ("2024-01-01", "2025-01-01"),
        ("2025-01-01", "2026-01-01"),
        ("2026-01-01", "2026-09-23"),
    ]
    assert all(c.grain == "month" for c in chunks)


def test_year_chunks_leaves_a_12_month_span_unchunked():
    spec = WindowSpec(start="2025-01-01", end="2026-01-01", grain="month")
    assert year_chunks(spec) == [spec]


def test_year_chunks_handles_a_span_starting_mid_year():
    spec = WindowSpec(start="2024-06-15", end="2026-03-01", grain="month")
    chunks = year_chunks(spec)
    assert [(c.start, c.end) for c in chunks] == [
        ("2024-06-15", "2025-01-01"),
        ("2025-01-01", "2026-01-01"),
        ("2026-01-01", "2026-03-01"),
    ]
