import asyncio
import json
import re

import pytest

from chicago_data_analyst.core.clerk import ClerkClient
from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.population import POPULATION_SOURCE, load_ward_population
from chicago_data_analyst.core.services import Services, seed_path
from chicago_data_analyst.core.store import MemoryStore
from chicago_data_analyst.core.taxonomy import load_taxonomy
from chicago_data_analyst.mcp_server import (
    build_mcp_server,
    by_ward_payload,
    chart_figure_payload,
    compare_datasets_payload,
    describe_dataset_payload,
    display_title,
    get_by_ward_payload,
    get_trend_payload,
    list_projects_payload,
    paint_ward_map_payload,
    ward_map_payload,
)


class FakeClient:
    def get_metadata(self, dataset_id):
        return {"rowsUpdatedAt": "2026-01-01T00:00:00"}

    def query(self, dataset_id, params):
        return [{"period": "2025-12-01T00:00:00.000", "value": "10"}]

    def paginate(self, dataset_id, params, page_size=5000):
        return []

    def search(self, query, limit=10):
        return []


def _services() -> Services:
    return Services(
        watchlist=load_watchlist(seed_path("watchlist.yaml")),
        taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
        client=FakeClient(),
        store=MemoryStore(),
        settings=load_public_settings({}),
        clerk=ClerkClient("https://clerk.invalid"),
    )


class _FakeClientWithRows:
    def __init__(self, rows_by_call, latest=None):
        self.rows_by_call = list(rows_by_call)
        self.calls = 0
        self.latest = latest
        self.latest_calls = 0

    def get_metadata(self, dataset_id):
        return {}

    def query(self, dataset_id, params):
        if params.get("$select", "").startswith("max("):  # the newest-record lookup, not a data call
            self.latest_calls += 1
            if isinstance(self.latest, Exception):
                raise self.latest
            return [{"latest": f"{self.latest}T00:00:00.000"}] if self.latest else [{}]
        self.calls += 1
        return self.rows_by_call.pop(0)

    def paginate(self, dataset_id, params, page_size=5000):
        return []

    def search(self, query, limit=10):
        return []


@pytest.fixture
def services_with_fake_client():
    def _make(rows_by_call, latest=None) -> Services:
        return Services(
            watchlist=load_watchlist(seed_path("watchlist.yaml")),
            taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
            client=_FakeClientWithRows(rows_by_call, latest),
            store=MemoryStore(),
            settings=load_public_settings({}),
            clerk=ClerkClient("https://clerk.invalid"),
        )

    return _make


def test_build_services_loads_seed_data():
    services = _services()
    assert len(services.watchlist) == 14
    assert len(services.taxonomy) == 17


def test_build_services_always_builds_a_clerk_client_and_never_a_council_store():
    from chicago_data_analyst.core.services import build_services

    services = build_services(load_public_settings({}), MemoryStore())
    assert isinstance(services.clerk, ClerkClient)
    assert services.council_store is None


def test_mcp_server_exposes_fifteen_tools():
    server = build_mcp_server(_services())
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {
        "list_categories", "list_datasets", "describe_dataset", "search_dataset",
        "get_trend", "compare_datasets", "chart_figure", "list_projects",
        "search_legislation", "get_roll_call", "get_by_ward", "ward_map",
        "paint_ward_map", "get_budget", "get_zip_wards",
    }


def test_mcp_server_carries_instructions():
    server = build_mcp_server(_services())
    assert server.name == "chicago-data-analyst"
    assert "Data is evidence, not advice." in (server.instructions or "")


def test_search_legislation_docstring_tells_the_model_to_pass_a_date():
    server = build_mcp_server(_services())
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "search_legislation")
    assert " ".join((tool.description or "").split()).endswith(
        "Results are newest first, not ranked by relevance — pass `on` (the approval date) or "
        "`since`/`until` whenever you know a date."
    )


def test_council_tool_with_the_clerk_down_returns_an_error_dict_and_others_still_work(monkeypatch):
    from chicago_data_analyst.core.clerk import ClerkError

    services = _services()

    def _down(*args, **kwargs):
        raise ClerkError("down")

    monkeypatch.setattr(services.clerk, "matter_by_record", _down)
    monkeypatch.setattr(services.clerk, "matters_search", _down)
    server = build_mcp_server(services)
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    assert set(tools) >= {"get_roll_call", "search_legislation"}
    roll = asyncio.run(server.call_tool("get_roll_call", {"record": "O2022-883"}))
    search = asyncio.run(server.call_tool("search_legislation", {"query": "x"}))
    categories = asyncio.run(server.call_tool("list_categories", {}))
    for result in (roll, search):
        assert "CLERK_UNAVAILABLE" in repr(result)
    assert "CLERK_UNAVAILABLE" not in repr(categories) and "categories" in repr(categories)


def test_get_trend_payload_returns_expected_shape():
    result = get_trend_payload(_services(), "ijzp-q8t2", None, "citywide", None, "12m", "yoy")
    assert result["dataset_id"] == "ijzp-q8t2"
    assert "budget_context" in result
    assert "citation" in result


def test_describe_dataset_payload_raises_for_unknown_dataset():
    with pytest.raises(ToolError) as exc_info:
        describe_dataset_payload(_services(), "not-real")
    assert exc_info.value.code == "UNKNOWN_DATASET"


def test_compare_datasets_payload_rejects_non_companions():
    with pytest.raises(ToolError) as exc_info:
        compare_datasets_payload(_services(), "ijzp-q8t2", "4ijn-s7e5", "citywide", None, "12m")
    assert exc_info.value.code == "NOT_COMPANIONS"


def test_display_title_drops_the_coverage_suffix_only():
    assert display_title("Crimes - 2001 to Present") == "Crimes"
    assert display_title("Traffic Crashes – 2015 to 2024") == "Traffic Crashes"
    assert display_title("Business Licenses - Current Active") == "Business Licenses"
    assert display_title("Building Permits") == "Building Permits"


def test_by_ward_payload_shape(services_with_fake_client):
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}, {"ward": "1", "value": "10"}]])
    p = by_ward_payload(services, "ijzp-q8t2", None, "12m")
    assert p["dataset_id"] == "ijzp-q8t2" and p["title"] == "Crimes" and p["metric"] == "Incidents"
    assert p["grain"] == "ward" and set(p["window"]) == {"start", "end"}
    assert p["rows"] == [{"ward": "1", "value": 10.0}, {"ward": "27", "value": 3120.0}]
    assert "2" in p["missing"] and "27" not in p["missing"] and len(p["missing"]) == 48
    assert p["citation"] == "City of Chicago Data Portal, Crimes - 2001 to Present (ijzp-q8t2)."


class _RangeAwareFakeClient:
    """A range spanning 2020-03-01..2026-09-23 is > 12 months, so `get_trend` now chunks it into
    calendar years and queries them in parallel — a list-based fake (one canned row per call, in
    call order) can't tell which chunk's row it's handing back once calls interleave across
    threads. This fake instead keys its answer off each query's own `$where` start date, so the
    result is deterministic regardless of thread scheduling: the last chunk of the current window
    (starting 2026-01) gets the 2025-12 sample, the last chunk of the compare window (starting
    2025-01, compare = current shifted back a year) gets the 2024-12 sample, and every other
    chunk gets a throwaway row of its own.
    """

    def get_metadata(self, dataset_id):
        return {}

    def query(self, dataset_id, params):
        start = re.search(r">= '(\d{4}-\d{2})-\d{2}T", params["$where"]).group(1)
        if start == "2026-01":
            return [{"period": "2025-12-01T00:00:00.000", "value": "5"}]
        if start == "2025-01":
            return [{"period": "2024-12-01T00:00:00.000", "value": "4"}]
        return [{"period": f"{start}-01T00:00:00.000", "value": "1"}]

    def paginate(self, dataset_id, params, page_size=5000):
        return []

    def search(self, query, limit=10):
        return []


def test_get_trend_payload_with_range_uses_the_range_and_a_year_earlier_compare():
    services = Services(
        watchlist=load_watchlist(seed_path("watchlist.yaml")),
        taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
        client=_RangeAwareFakeClient(),
        store=MemoryStore(),
        settings=load_public_settings({}),
        clerk=ClerkClient("https://clerk.invalid"),
    )
    p = get_trend_payload(services, "ijzp-q8t2", None, "citywide", None, "12m", "yoy", from_="2020-03-01", to="2026-09-23")
    assert p["window"] == {"start": "2020-03-01", "end": "2026-09-23"}
    assert p["current"] == 5.0 and p["compare_value"] == 4.0


class _RecordingClient(_FakeClientWithRows):
    def __init__(self, rows_by_call):
        super().__init__(rows_by_call)
        self.params = []

    def query(self, dataset_id, params):
        self.params.append((dataset_id, params))
        return super().query(dataset_id, params)


def test_list_projects_payload_shapes_rows_and_totals(services_with_fake_client):
    services = services_with_fake_client([])
    client = _RecordingClient([
        [{
            "project_name": "The Kehrein Center for the Arts", "applicant_name": "Ed Siderewicz",
            "ward": "29", "community_area": "Austin", "approved": "2018-12-12T00:00:00.000",
            "amount": "1000000.00", "total_project_cost": "3953689.00", "project_description": "Rehab",
        }],
        [{"projects": "6", "amount": "7370334.00"}],
    ])
    services = Services(
        watchlist=services.watchlist, taxonomy=services.taxonomy, client=client,
        store=services.store, settings=services.settings, clerk=services.clerk,
    )
    out = list_projects_payload(services, "j7ew-b73u", ward="29", since="2018-01-01")
    assert out["total_projects"] == 6 and out["total_amount"] == 7370334.0
    assert out["amount_label"] == "Grant amount"
    assert out["projects"] == [{
        "project": "The Kehrein Center for the Arts", "applicant": "Ed Siderewicz", "ward": "29",
        "community_area": "Austin", "approved": "2018-12-12", "amount": 1000000.0,
        "total_project_cost": 3953689.0, "description": "Rehab",
    }]
    rows_call, totals_call = client.params[:2]  # a third call counts the undated records
    assert "note" in out
    assert rows_call[1]["$where"] == "ward = '29' AND approval_date >= '2018-01-01T00:00:00'"
    assert totals_call[1]["$where"] == rows_call[1]["$where"]
    assert totals_call[1]["$select"] == "count(*) AS projects, sum(incentive_amount) AS amount"


def test_list_projects_refuses_a_trend_only_dataset():
    with pytest.raises(ToolError) as e:
        list_projects_payload(_services(), "ijzp-q8t2")
    assert e.value.code == "INVALID_ARGUMENT"


def test_describe_dataset_flags_project_tables():
    assert describe_dataset_payload(_services(), "rym7-49n8")["lists_projects"] is True
    assert describe_dataset_payload(_services(), "ijzp-q8t2")["lists_projects"] is False


class _BudgetCountingClient(_FakeClientWithRows):
    def __init__(self, rows_by_call, fail_budget=False):
        super().__init__(rows_by_call)
        self.paginate_calls = 0
        self.fail_budget = fail_budget

    def paginate(self, dataset_id, params, page_size=5000):
        self.paginate_calls += 1
        if self.fail_budget:
            raise RuntimeError("portal down")
        return iter([[{"department": "BUILDINGS", "ordinance_amount": "1000"}]])


def _trend_services(client) -> Services:
    return Services(
        watchlist=load_watchlist(seed_path("watchlist.yaml")),
        taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
        client=client,
        store=MemoryStore(),
        settings=load_public_settings({}),
        clerk=ClerkClient("https://clerk.invalid"),
    )


def test_a_count_trend_makes_no_budget_fetch():
    client = _BudgetCountingClient([[{"period": "2025-12-01T00:00:00.000", "value": "10"}]] * 2)
    get_trend_payload(_trend_services(client), "ijzp-q8t2", None, "citywide", None, "12m", "yoy")
    assert client.paginate_calls == 0


def test_a_dollar_trend_fetches_the_budget_once_and_reports_a_share():
    row = [{"period": "2025-12-01T00:00:00.000", "value": "100"}]
    client = _BudgetCountingClient([row] * 8)
    services = _trend_services(client)
    result = get_trend_payload(services, "ydr8-5enu", "Reported construction cost", "citywide", None, "12m", "yoy")
    assert result["budget_context"]["share_of_budget_pct"] is not None
    get_trend_payload(services, "ydr8-5enu", "Reported construction cost", "citywide", None, "12m", "yoy")
    assert client.paginate_calls == 1


def test_a_failing_budget_fetch_still_returns_the_trend():
    row = [{"period": "2025-12-01T00:00:00.000", "value": "100"}]
    client = _BudgetCountingClient([row] * 2, fail_budget=True)
    result = get_trend_payload(_trend_services(client), "ydr8-5enu", "Reported construction cost", "citywide", None, "12m", "yoy")
    assert result["budget_context"]["share_of_budget_pct"] is None
    assert result["series"]


def _rows(*pairs):
    return [{"period": f"{p}-01T00:00:00.000" if len(p) == 7 else f"{p}-01-01T00:00:00.000", "value": str(v)} for p, v in pairs]


_OCT_NOV_CURRENT = _rows(("2026-10", 818), ("2026-11", 564))
_OCT_NOV_COMPARE = _rows(("2025-10", 900), ("2025-11", 802))


def _trend(services_with_fake_client, current, compare, window="12m", latest=None, **kw):
    return get_trend_payload(
        services_with_fake_client([current, compare], latest), "ijzp-q8t2", None, "citywide", None, window, "yoy", **kw
    )


def test_get_trend_flags_a_partial_month_and_reports_the_last_complete_one(services_with_fake_client):
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, _OCT_NOV_COMPARE, from_="2026-10-01", to="2026-11-20")
    assert out["current"] == 564 and out["pct_change"] == -29.7
    assert out["current_partial"] is True
    assert out["last_complete"] == {
        "period": "2026-10", "value": 818, "compare_period": "2025-10",
        "compare_value": 900, "pct_change": -9.1, "direction": "down",
    }
    assert "incomplete" in out["note"]


def test_a_partial_window_with_no_complete_period_does_not_point_at_last_complete(services_with_fake_client):
    out = _trend(services_with_fake_client, _rows(("2026-11", 564)), _rows(("2025-11", 802)),
                 from_="2026-11-01", to="2026-11-20")
    assert out["current_partial"] is True and out["last_complete"] is None
    assert "incomplete" in out["note"] and "last_complete" not in out["note"]
    assert "No complete period is available in this window." in out["note"]


def _freeze_today(monkeypatch, year, month, day):
    from datetime import UTC, datetime

    from chicago_data_analyst.core import wizard

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(year, month, day, tzinfo=UTC)

    monkeypatch.setattr(wizard, "datetime", _Frozen)


def test_a_window_ending_on_the_first_of_a_month_is_not_partial(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 12, 15)
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, _OCT_NOV_COMPARE, from_="2026-10-01", to="2026-12-01")
    assert out["current_partial"] is False and out["note"] is None
    assert out["last_complete"] == {
        "period": "2026-11", "value": 564, "compare_period": "2025-11",
        "compare_value": 802, "pct_change": -29.7, "direction": "down",
    }


def test_an_exclusive_end_on_the_30th_still_misses_the_last_day(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 12, 15)
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, _OCT_NOV_COMPARE, from_="2026-10-01", to="2026-11-30")
    assert out["current_partial"] is True
    assert out["last_complete"]["period"] == "2026-10"


def test_a_missing_compare_month_is_never_paired_by_position(services_with_fake_client):
    compare = _rows(("2025-09", 700), ("2025-11", 802))  # no 2025-10
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, compare, from_="2026-10-01", to="2026-11-20")
    assert out["last_complete"] is None


def test_a_missing_current_month_gives_none(services_with_fake_client):
    out = _trend(services_with_fake_client, _rows(("2026-11", 564)), _OCT_NOV_COMPARE, from_="2026-10-01", to="2026-11-20")
    assert out["last_complete"] is None


def test_portal_lag_at_the_start_of_a_month_compares_november_with_november(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 12, 3)
    current = _rows(("2026-10", 818), ("2026-11", 564))  # no December rows yet
    compare = _rows(("2025-11", 802), ("2025-12", 60))
    out = _trend(services_with_fake_client, current, compare, from_="2026-10-01", to="2026-12-03")
    assert out["current_partial"] is True
    assert out["last_complete"]["period"] == "2026-11"
    assert out["last_complete"]["compare_period"] == "2025-11"
    assert out["last_complete"]["compare_value"] == 802


_LAGGED = {"from_": "2026-10-01", "to": "2026-12-02"}


def test_a_month_the_portal_has_not_finished_publishing_is_not_complete(services_with_fake_client):
    # 2 December: no December rows yet, and November's records stop on the 23rd.
    current = _rows(("2026-10", 818), ("2026-11", 665))
    compare = _rows(("2025-10", 900), ("2025-11", 849), ("2025-12", 17))
    out = _trend(services_with_fake_client, current, compare, latest="2026-11-23", **_LAGGED)
    assert out["data_through"] == "2026-11-23"
    assert out["current_partial"] is True
    assert out["last_complete"]["period"] == "2026-10" and out["last_complete"]["compare_period"] == "2025-10"
    assert out["note"].startswith("The portal's records for this table run through 2026-11-23.")
    assert "Quote last_complete" in out["note"]


def test_the_headline_compares_the_newest_period_with_the_same_period_a_year_before(services_with_fake_client):
    # Before: November 2026 (665) against the first day of December 2025 (17), +3,811.8 %.
    current = _rows(("2026-10", 818), ("2026-11", 665))
    compare = _rows(("2025-10", 900), ("2025-11", 849), ("2025-12", 17))
    out = _trend(services_with_fake_client, current, compare, latest="2026-11-23", **_LAGGED)
    assert out["current"] == 665 and out["compare_value"] == 849
    assert out["pct_change"] == -21.7 and out["direction"] == "down"


def test_the_headline_has_no_comparison_when_the_matching_period_is_missing(services_with_fake_client):
    out = _trend(services_with_fake_client, _rows(("2026-11", 665)), _rows(("2025-12", 17)), **_LAGGED)
    assert out["compare_value"] is None and out["pct_change"] is None and out["direction"] == "flat"


def test_records_through_the_last_day_of_a_month_leave_that_month_complete(services_with_fake_client):
    current, compare = _rows(("2026-10", 818), ("2026-11", 665)), _rows(("2025-10", 900), ("2025-11", 849))
    out = _trend(services_with_fake_client, current, compare, latest="2026-11-30", **_LAGGED)
    assert out["last_complete"]["period"] == "2026-11" and out["current_partial"] is True


def test_a_window_that_looked_complete_is_partial_when_the_records_stop_short(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 12, 15)
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, _OCT_NOV_COMPARE, latest="2026-11-23",
                 from_="2026-10-01", to="2026-12-01")
    assert out["current_partial"] is True and out["last_complete"]["period"] == "2026-10"
    assert "2026-11-23" in out["note"]


def test_a_table_whose_newest_record_is_long_past_keeps_its_calendar_months(services_with_fake_client):
    # More than 45 days behind the window's end: a sparse or stopped table, not publication lag.
    current, compare = _rows(("2026-10", 818), ("2026-11", 665)), _rows(("2025-10", 900), ("2025-11", 849))
    out = _trend(services_with_fake_client, current, compare, latest="2026-08-01", **_LAGGED)
    assert out["data_through"] == "2026-08-01" and out["last_complete"]["period"] == "2026-11"
    assert "run through" not in out["note"]


def test_records_newer_than_the_window_change_nothing(services_with_fake_client):
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, _OCT_NOV_COMPARE, latest="2026-12-20",
                 from_="2026-10-01", to="2026-11-20")
    assert out["last_complete"]["period"] == "2026-10" and "run through" not in out["note"]


def test_a_failed_newest_record_lookup_leaves_the_trend_as_it_was(services_with_fake_client):
    current, compare = _rows(("2026-10", 818), ("2026-11", 665)), _rows(("2025-10", 900), ("2025-11", 849))
    out = _trend(services_with_fake_client, current, compare, latest=RuntimeError("portal down"), **_LAGGED)
    assert out["data_through"] is None and out["last_complete"]["period"] == "2026-11"


def test_a_project_table_makes_no_newest_record_lookup_for_completeness(services_with_fake_client):
    services = services_with_fake_client([_rows(("2026-10", 5)), _rows(("2025-10", 4))], latest="2026-11-23")
    out = get_trend_payload(services, "etqr-sz5x", "Projects approved", "citywide", None, "12m", "yoy", **_LAGGED)
    assert out["data_through"] is None and services.client.latest_calls == 0


def test_a_window_starting_mid_month_does_not_report_its_stub_month(services_with_fake_client):
    current = _rows(("2026-10", 300), ("2026-11", 564))
    compare = _rows(("2025-10", 900), ("2025-11", 802))
    out = _trend(services_with_fake_client, current, compare, from_="2026-10-15", to="2026-11-20")
    assert out["current_partial"] is True and out["last_complete"] is None


def test_the_default_one_year_window_stub_is_not_a_complete_year(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 11, 29)
    current, compare = _rows(("2025", 100), ("2026", 40)), _rows(("2024", 80), ("2025", 100))
    out = _trend(services_with_fake_client, current, compare, window="1y")
    assert out["current_partial"] is True and out["last_complete"] is None


def test_a_year_grain_window_ending_on_jan_1_reports_the_full_year(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2027, 1, 1)
    current, compare = _rows(("2026", 120)), _rows(("2025", 100))
    out = _trend(services_with_fake_client, current, compare, window="1y")
    assert out["current_partial"] is False
    assert out["last_complete"] == {
        "period": "2026", "value": 120, "compare_period": "2025",
        "compare_value": 100, "pct_change": 20.0, "direction": "up",
    }


def test_a_comparator_of_zero_gives_no_pct_change(services_with_fake_client):
    compare = _rows(("2025-10", 0), ("2025-11", 802))
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, compare, from_="2026-10-01", to="2026-11-20")
    assert out["last_complete"]["pct_change"] is None
    assert out["last_complete"]["direction"] == "up"


def test_a_series_too_short_for_a_complete_period_gives_none(services_with_fake_client):
    out = _trend(services_with_fake_client, _rows(("2026-11", 564)), _OCT_NOV_COMPARE, from_="2026-11-01", to="2026-11-20")
    assert out["current_partial"] is True and out["last_complete"] is None
    short_compare = _trend(services_with_fake_client, _OCT_NOV_CURRENT, _rows(("2025-11", 802)), from_="2026-10-01", to="2026-11-20")
    assert short_compare["last_complete"] is None


def test_the_default_window_ends_today_so_a_mid_month_today_is_partial(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 11, 29)
    out = _trend(services_with_fake_client, _OCT_NOV_CURRENT, _OCT_NOV_COMPARE)
    assert out["window"]["end"] == "2026-11-29"
    assert out["current_partial"] is True and out["last_complete"]["period"] == "2026-10"


def test_a_cache_entry_written_before_compare_series_still_loads(services_with_fake_client):
    # The cache holds raw rows only (never a QueryResult), so entries from before this change
    # keep their format and yield a normal payload.
    services = services_with_fake_client([_OCT_NOV_CURRENT, _OCT_NOV_COMPARE])
    first = get_trend_payload(services, "ijzp-q8t2", None, "citywide", None, "12m", "yoy", from_="2026-10-01", to="2026-11-20")
    again = get_trend_payload(services, "ijzp-q8t2", None, "citywide", None, "12m", "yoy", from_="2026-10-01", to="2026-11-20")
    assert services.client.calls == 2  # second call served wholly from cache
    assert again["last_complete"] == first["last_complete"]


def test_get_roll_call_tool_accepts_an_integer_ward(monkeypatch):
    services = _services()
    matter = {
        "recordNumber": "O2022-883", "matterId": "AFC1", "title": "t",
        "actions": [{"actionDate": "2022-03-23T10:00:00+00:00", "actionName": "Passed",
                     "actionByName": "City Council",
                     "votes": [{"voterName": "Doe, Jane", "vote": "Yea", "personId": "p27"},
                               {"voterName": "Roe, Sam", "vote": "Nay", "personId": "p3"}]}],
    }
    monkeypatch.setattr(services.clerk, "matter_by_record", lambda record: matter)
    monkeypatch.setattr(services.clerk, "person", lambda pid: {"ward": pid[1:]})
    server = build_mcp_server(services)
    result = asyncio.run(server.call_tool("get_roll_call", {"record": "O2022-883", "ward": 27}))
    text = repr(result)
    assert "Doe, Jane" in text and "Roe, Sam" not in text and "INVALID_ARGUMENT" not in text


# --- get_by_ward and ward_map ----------------------------------------------------------------------

BY_WARD_KEYS = {"view_url", 
    "dataset_id", "title", "metric", "grain", "window", "rows", "missing", "citation", "caveats", "warnings",
    "top", "bottom", "concentration", "data_through",
}
ERA_WARNING = "Ward numbers on records before May 2023 follow the previous ward map; this range mixes the two."


def _all_wards_rows():
    return [{"ward": str(n), "value": str(n * 10)} for n in range(1, 51)]


def test_get_by_ward_payload_keys_caveats_and_citation(services_with_fake_client):
    services = services_with_fake_client([_all_wards_rows()])
    # 311 is asked for one calendar month at a time; a one-month window keeps this to one reply.
    p = get_by_ward_payload(services, "v6vf-nfxy", since="2026-03-01", until="2026-04-01")
    assert set(p) == BY_WARD_KEYS
    assert p["caveats"][0] == "Counts requests opened; time to close is not measured yet."
    assert "311 INFORMATION ONLY CALL" in p["caveats"][1] and "Aircraft Noise Complaint" in p["caveats"][1]
    assert p["concentration"] == []
    assert p["citation"] == "City of Chicago Data Portal, 311 Service Requests (v6vf-nfxy)."
    assert len(p["rows"]) == 50 and p["missing"] == []
    # No metric named: the result says which one it used and that the no-duplicates one exists.
    assert p["warnings"] == [
        ("No metric was given, so this shows 'Requests'. This dataset also has "
        "'Requests, duplicates included': pass `metric` to choose.")
    ]
    assert "marked as a duplicate" in p["caveats"][2] and "leaves out" in p["caveats"][2]


def test_get_by_ward_payload_adds_to_by_ward_payload_without_changing_it(services_with_fake_client):
    rows = [{"ward": "27", "value": "3120"}]
    new = get_by_ward_payload(services_with_fake_client([rows]), "ijzp-q8t2", since="2025-01-01", until="2025-07-01")
    old = by_ward_payload(services_with_fake_client([rows]), "ijzp-q8t2", None, "12m", "2025-01-01", "2025-07-01")
    assert {k: v for k, v in new.items() if k not in {"warnings", "top", "bottom", "view_url", "data_through"}} == old


def test_get_by_ward_defaults_to_the_last_twelve_months(services_with_fake_client):
    from chicago_data_analyst.core.wizard import parse_single_window

    p = get_by_ward_payload(services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2")
    expected = parse_single_window("12m")
    assert p["window"] == {"start": expected.start, "end": expected.end}


def test_get_by_ward_warns_on_a_range_starting_before_the_2023_map(services_with_fake_client):
    before = get_by_ward_payload(services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2",
                                 since="2023-04-30", until="2023-06-01")
    after = get_by_ward_payload(services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2",
                                since="2023-05-01", until="2023-06-01")
    assert before["warnings"] == [ERA_WARNING]
    assert after["warnings"] == []


def test_get_by_ward_names_missing_wards_in_a_warning(services_with_fake_client):
    rows = [r for r in _all_wards_rows() if r["ward"] not in {"4", "40"}]
    p = get_by_ward_payload(services_with_fake_client([rows]), "ijzp-q8t2")
    assert p["missing"] == ["4", "40"]
    assert len(p["warnings"]) == 1 and "4, 40" in p["warnings"][0]


def test_get_by_ward_refuses_a_dataset_without_a_ward_column(services_with_fake_client):
    services = services_with_fake_client([])
    for tool in (get_by_ward_payload, ward_map_payload):
        with pytest.raises(ToolError) as exc_info:
            tool(services, "4ijn-s7e5")  # Food Inspections: ZIP only
        assert exc_info.value.code == "INVALID_GEO_GRAIN" and "ward" in exc_info.value.message
    assert services.client.calls == 0


def test_get_by_ward_wants_since_and_until_together(services_with_fake_client):
    services = services_with_fake_client([])
    for tool in (get_by_ward_payload, ward_map_payload):
        with pytest.raises(ToolError) as exc_info:
            tool(services, "ijzp-q8t2", since="2025-01-01")
        assert exc_info.value.code == "INVALID_WINDOW"
    with pytest.raises(ToolError) as exc_info:
        get_by_ward_payload(services, "ijzp-q8t2", since="2025-13-01", until="2025-14-01")
    assert exc_info.value.code == "INVALID_WINDOW"


def test_ward_map_payload_envelope_and_warnings(services_with_fake_client):
    rows = [r for r in _all_wards_rows() if r["ward"] != "9"]
    out = ward_map_payload(services_with_fake_client([rows]), "ijzp-q8t2", since="2023-01-01", until="2024-01-01")
    assert list(out) == ["display_hint", "spec", "warnings", "svg"]  # the hosted shape: no file keys
    assert out["display_hint"] == MAP_HINT
    assert out["svg"].startswith("<svg") and out["spec"]["kind"] == "ward_map"
    assert out["spec"]["title"] == "Crimes: Incidents by ward"
    assert out["spec"]["window"] == {"start": "2023-01-01", "end": "2024-01-01"}
    assert out["spec"]["citations"][0]["citation"] == "City of Chicago Data Portal, Crimes - 2001 to Present (ijzp-q8t2)."
    assert out["warnings"][0] == ERA_WARNING and "ward 9" in out["warnings"][1] and len(out["warnings"]) == 2


def test_ward_map_payload_with_no_rows_draws_every_ward_as_no_data(services_with_fake_client):
    out = ward_map_payload(services_with_fake_client([[]]), "ijzp-q8t2", title="Mine")
    assert out["spec"]["title"] == "Mine" and len(out["spec"]["missing"]) == 50
    assert len(out["warnings"]) == 1 and out["warnings"][0].startswith("No ward had a value for this range")
    assert "since/until" in out["warnings"][0]


def test_both_ward_tools_run_through_call_tool(services_with_fake_client):
    services = services_with_fake_client([_all_wards_rows(), _all_wards_rows()])
    server = build_mcp_server(services)
    by_ward = asyncio.run(server.call_tool("get_by_ward", {"dataset_id": "ydr8-5enu", "metric": "Permits issued"}))
    figure = asyncio.run(server.call_tool("ward_map", {"dataset_id": "ydr8-5enu", "metric": "Permits issued"}))
    refused = asyncio.run(server.call_tool("ward_map", {"dataset_id": "4ijn-s7e5"}))
    assert "'grain': 'ward'" in repr(by_ward) and "caveats" in repr(by_ward)
    assert "ds-ward-map" in repr(figure) and "INVALID_GEO_GRAIN" in repr(refused)
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    for name in ("get_by_ward", "ward_map"):
        description = " ".join((tools[name].description or "").split())
        assert "per_capita" in description and "not included" in description
        assert "today at the latest" in description


# --- numeric arguments, schema descriptions, see_also, last-approval note, top and bottom ----------

class _AnyQueryClient:
    """Records every query; answers trend queries with one period row, totals with a count."""

    def __init__(self):
        self.params = []
        self.searches = []

    def get_metadata(self, dataset_id):
        return {}

    def query(self, dataset_id, params):
        self.params.append((dataset_id, params))
        if "count(*) AS projects" in params.get("$select", ""):
            return [{"projects": "3", "amount": "19719828"}]
        if "project_name" in params.get("$select", ""):
            return []
        return [{"period": "2025-12-01T00:00:00.000", "value": "10"}]

    def paginate(self, dataset_id, params, page_size=5000):
        return iter([])

    def search(self, query, limit=10):
        self.searches.append(limit)
        return []


def _server_with(client):
    return build_mcp_server(_trend_services(client))


def _structured(result):
    out = result.structured_content
    assert isinstance(out, dict), result
    return out


def _wheres(client):
    """The `$where` of every data query (the citywide newest-record lookup has none by design)."""
    return [p.get("$where", "") for _, p in client.params if not p.get("$select", "").startswith("max(")]


def test_list_projects_accepts_an_integer_ward():
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "list_projects", {"dataset_id": "iekz-rtng", "ward": 27})))
    assert "error" not in out
    assert out["total_projects"] == 3 and out["filters"]["ward"] == "27"
    assert all(w == "ward = '27'" for w in _wheres(client))


@pytest.mark.parametrize("ward", [27, "27", " 27 ", "027", 27.0])
def test_list_projects_ward_forms_all_mean_ward_27(ward):
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "list_projects", {"dataset_id": "iekz-rtng", "ward": ward})))
    assert "error" not in out
    assert _wheres(client) == ["ward = '27'", "ward = '27'"]


@pytest.mark.parametrize("ward", [27.5, True, [27]])
def test_list_projects_refuses_a_ward_that_is_not_a_whole_number(ward):
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "list_projects", {"dataset_id": "iekz-rtng", "ward": ward})))
    assert out["code"] == "INVALID_ARGUMENT"
    assert client.params == []


def test_list_projects_accepts_a_numeric_string_limit():
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "list_projects", {"dataset_id": "iekz-rtng", "limit": "10"})))
    assert "error" not in out and client.params[0][1]["$limit"] == "10"


@pytest.mark.parametrize("limit", ["ten", True, 2.5])
def test_a_limit_that_is_not_a_whole_number_is_refused(limit):
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "search_dataset", {"query": "permits", "limit": limit})))
    assert out["code"] == "INVALID_ARGUMENT" and client.searches == []


def test_search_dataset_accepts_a_numeric_string_limit():
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "search_dataset", {"query": "permits", "limit": "5"})))
    assert "error" not in out and client.searches == [5]


def test_search_legislation_accepts_a_numeric_string_limit(monkeypatch):
    services = _services()
    seen = {}

    def _search(text, on=None, since=None, until=None, top=10, skip=0):
        seen["top"], seen["skip"] = top, skip
        return [], 0

    monkeypatch.setattr(services.clerk, "matters_search", _search)
    out = _structured(asyncio.run(build_mcp_server(services).call_tool(
        "search_legislation", {"query": "tif", "limit": "3", "offset": "6"})))
    assert "error" not in out and seen == {"top": 3, "skip": 6}


@pytest.mark.parametrize("geo_value", [27, "27", "027", 27.0])
def test_get_trend_accepts_an_integer_ward_geo_value(geo_value):
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "get_trend", {"dataset_id": "ijzp-q8t2", "geo_grain": "ward", "geo_value": geo_value})))
    assert "error" not in out and out["geo_value"] == "27"
    assert all(w.endswith(" AND ward = '27'") for w in _wheres(client))


def test_get_trend_other_geographies_keep_their_string_and_take_an_int():
    client = _AnyQueryClient()
    server = _server_with(client)
    asyncio.run(server.call_tool(
        "get_trend", {"dataset_id": "ijzp-q8t2", "geo_grain": "beat", "geo_value": "0111"}))
    asyncio.run(server.call_tool(
        "get_trend", {"dataset_id": "ijzp-q8t2", "geo_grain": "community_area", "geo_value": 8}))
    wheres = _wheres(client)
    assert all(w.endswith(" AND beat = '0111'") for w in wheres[:2])
    assert all(w.endswith(" AND community_area = '8'") for w in wheres[2:])


@pytest.mark.parametrize("geo_value", [27.5, True])
def test_get_trend_refuses_a_fractional_or_boolean_geo_value(geo_value):
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "get_trend", {"dataset_id": "ijzp-q8t2", "geo_grain": "ward", "geo_value": geo_value})))
    assert out["code"] == "INVALID_ARGUMENT" and client.params == []


def test_compare_datasets_takes_a_ward_and_a_metric_per_side():
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "compare_datasets",
        {"dataset_a": "rym7-49n8", "dataset_b": "j7ew-b73u", "geo_grain": "ward", "geo_value": 27,
         "metric_a": "Projects approved", "metric_b": "Grant amount"})))
    assert "error" not in out, out
    assert out["a"]["metric"] == "Projects approved" and out["b"]["metric"] == "Grant amount"
    assert out["a"]["geo_value"] == "27" and out["joined"][0]["period"] == "2025-12"
    trend_wheres = [w for w in _wheres(client) if "approval_date >=" in w]
    assert trend_wheres and all(w.endswith(" AND ward = '27'") for w in trend_wheres)
    selects = [p["$select"] for _, p in client.params if "approval_date >=" in p.get("$where", "")]
    assert any("count(*)" in sel for sel in selects) and any("sum(incentive_amount)" in sel for sel in selects)


def test_compare_datasets_without_metrics_still_needs_single_metric_datasets():
    with pytest.raises(ToolError) as exc_info:
        compare_datasets_payload(_services(), "ydr8-5enu", "v6vf-nfxy", "citywide", None, "12m")
    assert exc_info.value.code == "INVALID_METRIC"


def test_chart_figure_accepts_an_integer_ward_geo_value():
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool(
        "chart_figure", {"dataset_id": "ijzp-q8t2", "geo_grain": "ward", "geo_value": 27})))
    assert "error" not in out and "svg" in out
    assert all(w.endswith(" AND ward = '27'") for w in _wheres(client))


def test_get_roll_call_accepts_an_integral_float_ward(monkeypatch):
    services = _services()
    matter = {
        "recordNumber": "O2022-883", "matterId": "AFC1", "title": "t",
        "actions": [{"actionDate": "2022-03-23T10:00:00+00:00", "actionName": "Passed",
                     "actionByName": "City Council",
                     "votes": [{"voterName": "Doe, Jane", "vote": "Yea", "personId": "p27"},
                               {"voterName": "Roe, Sam", "vote": "Nay", "personId": "p3"}]}],
    }
    monkeypatch.setattr(services.clerk, "matter_by_record", lambda record: matter)
    monkeypatch.setattr(services.clerk, "person", lambda pid: {"ward": pid[1:]})
    server = build_mcp_server(services)
    text = repr(asyncio.run(server.call_tool("get_roll_call", {"record": "O2022-883", "ward": 27.0})))
    assert "Doe, Jane" in text and "Roe, Sam" not in text and "INVALID_ARGUMENT" not in text


NUMERIC_PARAMS = {
    ("list_projects", "ward"), ("list_projects", "limit"), ("get_trend", "geo_value"),
    ("compare_datasets", "geo_value"), ("chart_figure", "geo_value"), ("get_roll_call", "ward"),
    ("search_dataset", "limit"), ("search_legislation", "limit"),
}
DATE_PARAMS = {"since", "until", "on"}


def _types(prop):
    if "type" in prop:
        return {prop["type"]}
    return {alt.get("type") for alt in prop.get("anyOf", [])}


def test_the_emitted_schema_describes_every_parameter_and_types_numbers_and_dates():
    tools = asyncio.run(build_mcp_server(_services()).list_tools())
    seen_numeric = set()
    for tool in tools:
        for name, prop in tool.input_schema.get("properties", {}).items():
            assert prop.get("description"), f"{tool.name}.{name} has no description"
            if (tool.name, name) in NUMERIC_PARAMS:
                seen_numeric.add((tool.name, name))
                assert {"integer", "string"} <= _types(prop), (tool.name, name, prop)
            if name in DATE_PARAMS:
                assert _types(prop) <= {"string", "null"} and "string" in _types(prop), (tool.name, name)
                assert "YYYY-MM-DD" in prop["description"], (tool.name, name)
    assert seen_numeric == NUMERIC_PARAMS


def test_get_trend_and_list_projects_docstrings_point_at_each_other():
    tools = {t.name: " ".join((t.description or "").split()) for t in asyncio.run(build_mcp_server(_services()).list_tools())}
    assert "list_projects" in tools["get_trend"]
    assert "get_trend" in tools["list_projects"]


SEE_ALSO = "For the recipients, amounts and totals, call list_projects with this dataset_id."


def test_see_also_points_project_tables_at_list_projects():
    assert describe_dataset_payload(_services(), "iekz-rtng")["see_also"] == SEE_ALSO
    assert describe_dataset_payload(_services(), "ijzp-q8t2")["see_also"] is None
    project = get_trend_payload(_services(), "iekz-rtng", "Projects approved", "citywide", None, "12m", "yoy")
    other = get_trend_payload(_services(), "ijzp-q8t2", None, "citywide", None, "12m", "yoy")
    assert project["see_also"] == SEE_ALSO and other["see_also"] is None


class _EmptyProjectClient(_AnyQueryClient):
    def __init__(self, latest="2023-03-15T00:00:00.000", fail_latest=False):
        super().__init__()
        self.latest = latest
        self.fail_latest = fail_latest

    def query(self, dataset_id, params):
        self.params.append((dataset_id, params))
        if params.get("$select", "").startswith("max("):
            if self.fail_latest:
                raise RuntimeError("portal down")
            return [{"latest": self.latest}]
        return []


def _latest_calls(client):
    return [p for _, p in client.params if p.get("$select", "").startswith("max(")]


def test_an_empty_project_window_names_the_last_approval_on_file(monkeypatch):
    import chicago_data_analyst.mcp_server as mod

    monkeypatch.setattr(mod, "is_current_partial", lambda window: False)
    client = _EmptyProjectClient()
    services = _trend_services(client)
    out = get_trend_payload(services, "iekz-rtng", "Projects approved", "ward", "27", "12m", "yoy")
    assert out["note"] == (
        "No projects in this window. The most recent approval on file for ward 27 in this table is "
        "2023-03-15; pass an earlier range, or use list_projects."
    )
    assert _latest_calls(client) == [
        {"$select": "max(ordinance_approval_date) AS latest", "$where": "ward = '27'"},
    ]
    get_trend_payload(services, "iekz-rtng", "Projects approved", "ward", "27", "12m", "yoy")
    assert len(_latest_calls(client)) == 1  # cached
    get_trend_payload(services, "iekz-rtng", "Projects approved", "ward", "3", "12m", "yoy")
    assert len(_latest_calls(client)) == 2  # another ward is another cache entry


def test_the_last_approval_lookup_uses_the_trend_querys_geography(monkeypatch):
    import chicago_data_analyst.mcp_server as mod

    monkeypatch.setattr(mod, "is_current_partial", lambda window: False)
    client = _EmptyProjectClient()
    get_trend_payload(_trend_services(client), "iekz-rtng", "Projects approved", "ward", "27", "12m", "yoy")
    trend_where = next(p["$where"] for _, p in client.params if "ordinance_approval_date >=" in p.get("$where", ""))
    (latest,) = _latest_calls(client)
    assert trend_where.endswith(" AND " + latest["$where"])


def test_the_citywide_empty_window_note_names_the_table(monkeypatch):
    import chicago_data_analyst.mcp_server as mod

    monkeypatch.setattr(mod, "is_current_partial", lambda window: False)
    client = _EmptyProjectClient()
    out = get_trend_payload(_trend_services(client), "iekz-rtng", "Projects approved", "citywide", None, "12m", "yoy")
    assert out["note"] == (
        "No projects in this window. The most recent approval on file for this table is 2023-03-15; "
        "pass an earlier range, or use list_projects."
    )
    assert _latest_calls(client) == [{"$select": "max(ordinance_approval_date) AS latest"}]


def test_a_ward_with_no_projects_at_all_says_so(monkeypatch):
    import chicago_data_analyst.mcp_server as mod

    monkeypatch.setattr(mod, "is_current_partial", lambda window: False)
    client = _EmptyProjectClient(latest=None)
    out = get_trend_payload(_trend_services(client), "iekz-rtng", "Projects approved", "ward", "27", "12m", "yoy")
    assert out["note"] == (
        "No projects on file for ward 27 in this table. Call list_projects without a ward to see the "
        "table's projects."
    )
    assert "earlier range" not in out["note"]


def test_a_latest_approval_inside_the_window_never_advises_an_earlier_range(monkeypatch):
    import chicago_data_analyst.mcp_server as mod
    from chicago_data_analyst.core.wizard import parse_window

    monkeypatch.setattr(mod, "is_current_partial", lambda window: False)
    inside = parse_window("12m", "yoy")[0].end
    client = _EmptyProjectClient(latest=f"{inside}T00:00:00.000")
    out = get_trend_payload(_trend_services(client), "iekz-rtng", "Projects approved", "ward", "27", "12m", "yoy")
    assert out["note"] == (
        f"No projects matched this window (the most recent approval on file for ward 27 in this table "
        f"is {inside}). Use list_projects for the recipients and dates."
    )


def test_the_empty_window_note_keeps_the_partial_period_message(monkeypatch):
    _freeze_today(monkeypatch, 2026, 11, 29)  # mid-month: on the 1st the current period has not begun
    client = _EmptyProjectClient()
    out = get_trend_payload(_trend_services(client), "iekz-rtng", "Projects approved", "citywide", None, "12m", "yoy")
    assert out["current_partial"] is True
    assert out["note"].startswith("No projects in this window. The most recent approval on file")
    assert out["note"].endswith(
        "The current period is incomplete, and the portal can lag by several days. "
        "No complete period is available in this window."
    )


def test_the_last_approval_lookup_fails_soft(monkeypatch):
    import chicago_data_analyst.mcp_server as mod

    monkeypatch.setattr(mod, "is_current_partial", lambda window: False)
    client = _EmptyProjectClient(fail_latest=True)
    out = get_trend_payload(_trend_services(client), "iekz-rtng", "Projects approved", "citywide", None, "12m", "yoy")
    assert out["note"] == "No rows in this window."


def test_no_last_approval_lookup_when_rows_exist_or_the_table_is_not_a_project_table():
    client = _AnyQueryClient()
    get_trend_payload(_trend_services(client), "iekz-rtng", "Projects approved", "citywide", None, "12m", "yoy")
    empty = _EmptyProjectClient()
    out = get_trend_payload(_trend_services(empty), "ijzp-q8t2", None, "citywide", None, "12m", "yoy")
    # The project table makes no lookup at all; the crimes table makes only the citywide
    # newest-record lookup that decides which months are complete, never the last-approval one.
    assert _latest_calls(client) == [] and _latest_calls(empty) == [{"$select": "max(date) AS latest"}]
    assert "No projects" not in (out["note"] or "")


def test_get_by_ward_ranks_the_top_and_bottom_five_with_ward_number_tie_breaks(services_with_fake_client):
    values = {"1": 5, "2": 9, "3": 9, "10": 1, "11": 1, "12": 7, "20": 3, "30": 8, "40": 2}
    rows = [{"ward": w, "value": str(v)} for w, v in values.items()]
    p = get_by_ward_payload(services_with_fake_client([rows]), "ijzp-q8t2")
    assert p["top"] == [
        {"ward": "2", "value": 9.0}, {"ward": "3", "value": 9.0}, {"ward": "30", "value": 8.0},
        {"ward": "12", "value": 7.0}, {"ward": "1", "value": 5.0},
    ]
    assert p["bottom"] == [
        {"ward": "10", "value": 1.0}, {"ward": "11", "value": 1.0}, {"ward": "40", "value": 2.0},
        {"ward": "20", "value": 3.0}, {"ward": "1", "value": 5.0},
    ]


def test_top_and_bottom_with_fewer_than_five_wards(services_with_fake_client):
    rows = [{"ward": "4", "value": "2"}, {"ward": "9", "value": "6"}]
    p = get_by_ward_payload(services_with_fake_client([rows]), "ijzp-q8t2")
    assert p["top"] == [{"ward": "9", "value": 6.0}, {"ward": "4", "value": 2.0}]
    assert p["bottom"] == [{"ward": "4", "value": 2.0}, {"ward": "9", "value": 6.0}]
    empty = get_by_ward_payload(services_with_fake_client([[]]), "ijzp-q8t2")
    assert empty["top"] == [] and empty["bottom"] == []


def test_by_ward_payload_carries_no_rankings(services_with_fake_client):
    p = by_ward_payload(services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2", None, "12m")
    assert "top" not in p and "bottom" not in p


def test_ward_map_spec_carries_top_and_bottom(services_with_fake_client):
    out = ward_map_payload(services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2")
    assert out["spec"]["top"][0] == {"ward": "50", "value": 500.0}
    assert [r["ward"] for r in out["spec"]["bottom"]] == ["1", "2", "3", "4", "5"]


# --- display hints, saved map pages, open --------------------------------------------------------

MAP_HINT = "Show this map to the user: put the `svg` value, unchanged, in an SVG artifact."
MAP_HINT_WITH_FILE = (
    "Show this map to the user: put the `svg` value, unchanged, in an SVG artifact. If you cannot, give "
    "them the `file_url`, or call again with open=true to open it in their browser."
)
CHART_HINT = "Show this chart to the user: put the `svg` value, unchanged, in an SVG artifact."


def _local(services, maps_dir):
    import dataclasses

    return dataclasses.replace(services, maps_dir=maps_dir)


def test_ward_map_spec_bins_partition_the_wards_with_a_value(services_with_fake_client):
    rows = [r for r in _all_wards_rows() if r["ward"] not in {"7", "33"}]
    spec = ward_map_payload(services_with_fake_client([rows]), "ijzp-q8t2")["spec"]
    listed = [w for b in spec["bins"] for w in b["wards"]]
    assert sorted(listed, key=int) == [r["ward"] for r in rows] and len(listed) == len(set(listed))
    assert spec["missing"] == ["7", "33"]
    assert all({"label", "lo", "hi", "wards"} <= set(b) for b in spec["bins"])


def test_ward_map_saves_a_page_locally_and_says_where(services_with_fake_client, tmp_path):
    from pathlib import Path

    services = _local(services_with_fake_client([_all_wards_rows()]), tmp_path / "maps")
    out = ward_map_payload(services, "ydr8-5enu", "Permits issued", since="2025-11-30", until="2026-11-30")
    assert list(out) == ["display_hint", "spec", "warnings", "saved_to", "file_url", "opened", "svg"]
    assert out["display_hint"] == MAP_HINT_WITH_FILE and out["opened"] is False
    saved = Path(out["saved_to"])
    assert saved.is_absolute() and saved.parent == tmp_path / "maps"
    assert saved.name == "ydr8-5enu_permits-issued_2025-11-30_2026-11-30.html"
    assert out["file_url"] == saved.as_uri() and out["file_url"].startswith("file:///")
    page = saved.read_text(encoding="utf-8")
    assert page.startswith("<!doctype html>") and page.rstrip().endswith("</html>")
    assert out["svg"] in page and "<title>Building Permits: Permits issued by ward</title>" in page
    assert [p.name for p in (tmp_path / "maps").iterdir()] == [saved.name]  # no temp file left


def test_a_hostile_metric_or_dataset_string_cannot_leave_the_maps_folder(tmp_path):
    from chicago_data_analyst.core.map_page import map_file_name

    window = {"start": "../../x", "end": "/etc/passwd"}
    for dataset_id, metric in (("../../evil", "a/b\\c"), ("..", ".."), ("", "\x00\n<>"), ("x" * 500, "Ü" * 300)):
        name = map_file_name(dataset_id, metric, window)
        assert re.fullmatch(r"[a-z0-9._-]+\.html", name) and not name.startswith(".")
        assert "/" not in name and "\\" not in name and ".." not in name.split("_") and len(name) <= 220
        assert (tmp_path / name).resolve().parent == tmp_path.resolve()


def test_no_file_keys_when_the_maps_folder_cannot_be_written(services_with_fake_client, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    services = _local(services_with_fake_client([_all_wards_rows()]), blocker / "maps")
    out = ward_map_payload(services, "ijzp-q8t2", open_=True, opener=lambda url: pytest.fail("opened"))
    assert list(out) == ["display_hint", "spec", "warnings", "svg"] and out["display_hint"] == MAP_HINT
    assert any("could not be saved" in w for w in out["warnings"])
    assert not any("local install" in w for w in out["warnings"])  # it is the local install


def test_open_calls_the_opener_once_with_the_file_url(services_with_fake_client, tmp_path):
    calls = []
    services = _local(services_with_fake_client([_all_wards_rows()]), tmp_path / "maps")
    out = ward_map_payload(services, "ijzp-q8t2", open_=True, opener=lambda url: calls.append(url) or True)
    assert calls == [out["file_url"]] and out["opened"] is True
    assert not any("opened" in w for w in out["warnings"])


def test_open_survives_an_opener_that_raises_or_fails(services_with_fake_client, tmp_path):
    def boom(url):
        raise RuntimeError("no browser")

    for opener in (boom, lambda url: False):
        services = _local(services_with_fake_client([_all_wards_rows()]), tmp_path / "maps")
        out = ward_map_payload(services, "ijzp-q8t2", open_=True, opener=opener)
        assert out["opened"] is False and "file_url" in out
        assert any("could not be opened" in w for w in out["warnings"])


def test_hosted_open_opens_nothing_and_says_so(services_with_fake_client):
    out = ward_map_payload(
        services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2", open_=True,
        opener=lambda url: pytest.fail("opened"),
    )
    assert "opened" not in out and "saved_to" not in out and "file_url" not in out
    assert any("local install" in w for w in out["warnings"])


def test_the_ward_map_tool_takes_open_and_its_description_says_how_to_show_it(services_with_fake_client, tmp_path):
    services = _local(services_with_fake_client([_all_wards_rows()]), tmp_path / "maps")
    server = build_mcp_server(services)
    out = _structured(asyncio.run(server.call_tool("ward_map", {"dataset_id": "ijzp-q8t2", "open": False})))
    assert out["opened"] is False and next(iter(out)) == "display_hint" and list(out)[-1] == "svg"
    tool = {t.name: t for t in asyncio.run(server.list_tools())}["ward_map"]
    description = " ".join((tool.description or "").split())
    assert "SVG artifact" in description and "open=true" in description
    assert tool.input_schema["properties"]["open"]["type"] == "boolean"


def test_the_chart_figure_tool_carries_a_display_hint_first_and_labels_only_its_own_svg():
    client = _AnyQueryClient()
    out = _structured(asyncio.run(_server_with(client).call_tool("chart_figure", {"dataset_id": "ijzp-q8t2"})))
    assert next(iter(out)) == "display_hint" and out["display_hint"] == CHART_HINT and list(out)[-1] == "svg"
    plain = chart_figure_payload(
        _trend_services(_AnyQueryClient()), "ijzp-q8t2", None, None, None, "citywide", None, "12m", "auto", "", "",
    )
    assert "display_hint" not in plain and not plain["svg"].startswith("<svg xmlns")  # what /v1 serves
    assert {k: v for k, v in out.items() if k not in {"display_hint", "svg"}} == {
        k: v for k, v in json.loads(json.dumps(plain)).items() if k != "svg"
    }
    # The tool's figure is labelled; what /v1 serves stays a bare line.
    assert "ds-title" not in plain["svg"] and "ds-tick" not in plain["svg"]
    assert out["svg"].startswith('<svg xmlns="http://www.w3.org/2000/svg" ')
    assert 'class="ds-title"' in out["svg"] and "Crimes: Incidents" in out["svg"]
    assert 'class="ds-tick"' in out["svg"]


def test_the_chart_figure_tool_svg_is_standalone_svg_with_an_escaped_title():
    import xml.etree.ElementTree as ET

    title = 'Crimes <b> & "quoted" \'too\''
    out = _structured(asyncio.run(_server_with(_AnyQueryClient()).call_tool(
        "chart_figure", {"dataset_id": "ijzp-q8t2", "title": title})))
    root = ET.fromstring(out["svg"])
    assert root.tag == "{http://www.w3.org/2000/svg}svg" and root.get("aria-label") == title
    assert out["svg"].count("xmlns=") == 1


# --- v1.1.1: places that do not exist, a default metric for the ward tools, the totals note ----------

PERMITS = "ydr8-5enu"  # two metrics: "Permits issued" (first) and "Reported construction cost"


def _tool(server, name, args):
    return repr(asyncio.run(server.call_tool(name, args)))


@pytest.mark.parametrize("tool, args", [
    ("get_trend", {"dataset_id": "ijzp-q8t2", "geo_grain": "ward", "geo_value": 51}),
    ("get_trend", {"dataset_id": "ijzp-q8t2", "geo_grain": "community_area", "geo_value": "99"}),
    ("chart_figure", {"dataset_id": "ijzp-q8t2", "geo_grain": "ward", "geo_value": 0}),
    ("compare_datasets", {"dataset_a": "ijzp-q8t2", "dataset_b": "v6vf-nfxy", "geo_grain": "ward", "geo_value": 51}),
    ("list_projects", {"dataset_id": "rym7-49n8", "ward": 51}),
])
def test_a_ward_or_community_area_that_does_not_exist_is_an_error_not_an_empty_series(
    services_with_fake_client, tool, args,
):
    services = services_with_fake_client([])
    text = _tool(build_mcp_server(services), tool, args)
    assert "INVALID_ARGUMENT" in text and "Chicago has no" in text
    assert services.client.calls == 0  # refused before anything is asked of the portal


def test_ward_tools_use_the_first_metric_when_none_is_given_and_say_so(services_with_fake_client):
    by_ward = get_by_ward_payload(services_with_fake_client([_all_wards_rows()]), PERMITS)
    assert by_ward["metric"] == "Permits issued"
    assert len(by_ward["warnings"]) == 1
    assert "'Permits issued'" in by_ward["warnings"][0] and "'Reported construction cost'" in by_ward["warnings"][0]
    assert "metric" in by_ward["warnings"][0]

    drawn = ward_map_payload(services_with_fake_client([_all_wards_rows()]), PERMITS)
    assert drawn["spec"]["series"][0]["label"] == "Permits issued"
    assert drawn["warnings"] == by_ward["warnings"]


def test_ward_tools_do_not_warn_when_the_metric_is_given_or_there_is_only_one(services_with_fake_client):
    named = get_by_ward_payload(
        services_with_fake_client([_all_wards_rows()]), PERMITS, metric="Reported construction cost",
    )
    assert named["metric"] == "Reported construction cost" and named["warnings"] == []
    single = ward_map_payload(services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2")
    assert single["warnings"] == []


def test_ward_tools_still_refuse_a_metric_that_does_not_exist(services_with_fake_client):
    for tool in (get_by_ward_payload, ward_map_payload):
        with pytest.raises(ToolError) as exc_info:
            tool(services_with_fake_client([]), PERMITS, metric="Permits")
        assert exc_info.value.code == "INVALID_METRIC"
        assert "Permits issued" in exc_info.value.message


def test_the_hosted_by_ward_route_still_requires_a_metric(services_with_fake_client):
    with pytest.raises(ToolError) as exc_info:
        by_ward_payload(services_with_fake_client([]), PERMITS, None, "12m")
    assert exc_info.value.code == "INVALID_METRIC"


def test_a_ward_map_caption_says_the_values_are_totals(services_with_fake_client):
    out = ward_map_payload(services_with_fake_client([_all_wards_rows()]), "ijzp-q8t2")
    note = "Totals for each ward, not per-resident rates."
    assert note in out["spec"]["caption"] and note in out["svg"]
    assert out["spec"]["caption"].endswith("City of Chicago Data Portal, Crimes - 2001 to Present (ijzp-q8t2).")


def test_compare_datasets_names_the_metric_parameter_that_is_missing(services_with_fake_client):
    services = services_with_fake_client([])
    with pytest.raises(ToolError) as exc_info:
        compare_datasets_payload(services, "v6vf-nfxy", PERMITS, "citywide", None, "12m")
    err = exc_info.value
    assert err.code == "INVALID_METRIC" and err.message.startswith("`metric_b`")
    assert "Permits issued" in err.message and err.detail == {
        "allowed": ["Permits issued", "Reported construction cost"],
    }
    assert services.client.calls == 0  # refused before dataset_a is fetched


def test_get_trend_accepts_ytd_and_a_calendar_year(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 9, 21)
    ytd = get_trend_payload(services_with_fake_client([[], []]), "ijzp-q8t2", None, "citywide", None, "ytd", "yoy")
    assert ytd["window"] == {"start": "2026-01-01", "end": "2026-09-21"}
    year = get_trend_payload(services_with_fake_client([[], [], [], []]), "ijzp-q8t2", None, "citywide", None, "2015", "yoy")
    assert year["window"] == {"start": "2015-01-01", "end": "2016-01-01"}
    assert year["current_partial"] is False


# --- per-capita scale (scale=total|per_capita) -----------------------------------------------

_WARD_DS = "ijzp-q8t2"  # Crimes — has a ward column
_POP = load_ward_population()


def _value_for(payload, ward):
    return next(r["value"] for r in payload["rows"] if r["ward"] == ward)


def test_get_by_ward_per_capita_divides_by_population(services_with_fake_client):
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}, {"ward": "1", "value": "10"}]])
    pc = get_by_ward_payload(services, _WARD_DS, scale="per_capita")
    assert _value_for(pc, "27") == pytest.approx(3120 / _POP["27"] * 1000)
    assert _value_for(pc, "1") == pytest.approx(10 / _POP["1"] * 1000)
    assert "per 1,000 residents" in pc["metric"]
    assert POPULATION_SOURCE in pc["citation"]


@pytest.mark.parametrize("scale", ["percapita", "per_resident", "rate", "1000"])
def test_a_scale_that_is_neither_is_refused_not_answered_with_totals(services_with_fake_client, scale):
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}]])
    for payload in (get_by_ward_payload, ward_map_payload):
        with pytest.raises(ToolError) as exc:
            payload(services, _WARD_DS, scale=scale)
        assert exc.value.code == "INVALID_ARGUMENT"
        assert "per_capita" in exc.value.message and "total" in exc.value.message


@pytest.mark.parametrize("scale", ["per-capita", "Per Capita", " PER_CAPITA "])
def test_per_capita_is_recognised_however_it_is_spelt(services_with_fake_client, scale):
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}]])
    assert "per 1,000 residents" in get_by_ward_payload(services, _WARD_DS, scale=scale)["metric"]


def test_total_scale_is_the_default_and_says_so(services_with_fake_client):
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}]])
    total = get_by_ward_payload(services, _WARD_DS, scale="total")
    assert total == get_by_ward_payload(services, _WARD_DS)
    assert "per 1,000 residents" not in total["metric"]


def test_paint_ward_map_refuses_a_blank_title_a_repeated_ward_and_true_false():
    for values, title in (({"5": 1.0}, "  "), ({"27": 1.0, "027": 2.0}, "x"), ({"5": True}, "x")):
        with pytest.raises(ToolError) as exc:
            paint_ward_map_payload(values, title=title)
        assert exc.value.code == "INVALID_ARGUMENT"


def test_ward_map_per_capita_labels_and_cites_population(services_with_fake_client):
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}, {"ward": "1", "value": "10"}]])
    fig = ward_map_payload(services, _WARD_DS, scale="per_capita")
    assert "per 1,000 residents" in fig["spec"]["series"][0]["label"]
    assert POPULATION_SOURCE in fig["spec"]["citations"][0]["citation"]


def test_ward_map_total_unchanged(services_with_fake_client):
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}, {"ward": "1", "value": "10"}]])
    assert ward_map_payload(services, _WARD_DS) == ward_map_payload(services, _WARD_DS, scale="total")


# --- paint_ward_map: caller-supplied / funding values ----------------------------------------

def test_paint_ward_map_renders_supplied_values():
    out = paint_ward_map_payload(
        {"27": 1_000_000.0, "28": 400_000.0}, title="Grant $ by ward", metric_label="Grant dollars"
    )
    assert out["svg"].startswith("<svg")
    assert out["spec"]["kind"] == "ward_map"
    assert {p["ward"] for p in out["spec"]["series"][0]["points"]} == {"27", "28"}
    assert len(out["spec"]["missing"]) == 48
    assert out["spec"]["series"][0]["label"] == "Grant dollars"


def test_paint_ward_map_defaults_label_to_title():
    out = paint_ward_map_payload({"5": 3.0}, title="My map")
    assert out["spec"]["series"][0]["label"] == "My map"


def test_paint_ward_map_rejects_bad_ward():
    with pytest.raises(ToolError):
        paint_ward_map_payload({"51": 1.0}, title="x")
    with pytest.raises(ToolError):
        paint_ward_map_payload({"loop": 1.0}, title="x")


def test_paint_ward_map_rejects_non_finite():
    with pytest.raises(ToolError):
        paint_ward_map_payload({"5": float("inf")}, title="x")
    with pytest.raises(ToolError):
        paint_ward_map_payload({"5": float("nan")}, title="x")


def test_paint_ward_map_rejects_empty():
    with pytest.raises(ToolError):
        paint_ward_map_payload({}, title="x")


def test_paint_ward_map_runs_through_call_tool():
    server = build_mcp_server(_services())
    out = asyncio.run(server.call_tool("paint_ward_map", {"values": {"27": 5.0}, "title": "T"}))
    assert "ds-ward-map" in repr(out)


# --- view_url: a link to a hosted page for the same by-ward values (v1.3.0) -------------------

def _with_page(services, base="https://example.org/chicago"):
    from dataclasses import replace

    return replace(services, settings=replace(services.settings, view_link_base=base))


def test_no_page_configured_means_no_link(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 11, 29)
    services = services_with_fake_client([[{"ward": "27", "value": "3120"}]])
    assert get_by_ward_payload(services, _WARD_DS)["view_url"] is None
    fig = ward_map_payload(services, _WARD_DS)
    assert "view_url" not in fig and "view_url" not in fig["display_hint"]


def test_ward_tools_link_to_the_page_with_the_end_date_moved_back_a_day(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 11, 29)
    services = _with_page(services_with_fake_client([[{"ward": "27", "value": "3120"}]]))
    out = get_by_ward_payload(services, _WARD_DS, since="2025-01-01", until="2026-01-01")
    assert out["view_url"] == (
        "https://example.org/chicago?metric=crime&from=2025-01-01&to=2025-12-31"
        "&utm_source=chicago-mcp&utm_medium=connector&utm_campaign=get_by_ward"
    )
    fig = ward_map_payload(services, _WARD_DS, since="2025-01-01", until="2026-01-01", scale="per-capita")
    assert "metric=crime&from=2025-01-01&to=2025-12-31&scale=per_capita&" in fig["view_url"]
    assert fig["view_url"].endswith("utm_campaign=ward_map")
    assert fig["display_hint"].startswith("Give the user the `view_url` link")
    assert next(iter(fig)) == "display_hint" and list(fig)[-1] == "svg"


def test_the_default_window_links_through_yesterday(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 11, 29)
    services = _with_page(services_with_fake_client([[{"ward": "27", "value": "3120"}]]))
    assert "from=2025-11-29&to=2026-11-28&" in get_by_ward_payload(services, _WARD_DS)["view_url"]


def test_no_link_before_the_current_ward_map_or_for_a_table_the_page_does_not_carry(
    services_with_fake_client, monkeypatch,
):
    _freeze_today(monkeypatch, 2026, 11, 29)
    services = _with_page(services_with_fake_client([[{"ward": "27", "value": "3120"}]] * 3))
    assert get_by_ward_payload(services, _WARD_DS, since="2023-04-30", until="2024-01-01")["view_url"] is None
    assert get_by_ward_payload(services, _WARD_DS, since="2024-01-01", until="2024-01-02")["view_url"] is None
    assert get_by_ward_payload(services, "iekz-rtng", since="2024-01-01", until="2025-01-01")["view_url"] is None


def test_the_second_metric_of_a_dataset_gets_its_own_page_key(services_with_fake_client, monkeypatch):
    _freeze_today(monkeypatch, 2026, 11, 29)
    services = _with_page(services_with_fake_client([[{"ward": "27", "value": "3120"}]]))
    out = get_by_ward_payload(services, PERMITS, metric="Reported construction cost")
    assert "metric=construction&" in out["view_url"]


def test_every_tool_has_a_title_and_is_marked_read_only_on_the_hosted_server():
    tools = asyncio.run(build_mcp_server(_services()).list_tools())
    assert len(tools) == 15
    for tool in tools:
        assert tool.title and len(tool.title) <= 40, tool.name
        assert len(tool.name) <= 64
        assert tool.annotations is not None, tool.name
        assert tool.annotations.read_only_hint is True, tool.name
        assert tool.annotations.open_world_hint is not None, tool.name
    assert len({t.title for t in tools}) == 15
    closed = {t.name for t in tools if t.annotations.open_world_hint is False}
    assert closed == {"list_categories", "list_datasets", "paint_ward_map"}


def test_ward_map_is_not_marked_read_only_where_it_saves_a_file(tmp_path):
    tools = {t.name: t for t in asyncio.run(build_mcp_server(_local(_services(), tmp_path)).list_tools())}
    hints = tools["ward_map"].annotations
    assert hints.read_only_hint is False and hints.destructive_hint is False
    assert all(t.annotations.read_only_hint is True for name, t in tools.items() if name != "ward_map")
