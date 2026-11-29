import asyncio
import re

import pytest

from chicago_data_analyst.core.clerk import ClerkClient
from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.services import Services, seed_path
from chicago_data_analyst.core.store import MemoryStore
from chicago_data_analyst.core.taxonomy import load_taxonomy
from chicago_data_analyst.mcp_server import (
    build_mcp_server,
    by_ward_payload,
    compare_datasets_payload,
    describe_dataset_payload,
    display_title,
    get_trend_payload,
    list_projects_payload,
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
    def __init__(self, rows_by_call):
        self.rows_by_call = list(rows_by_call)
        self.calls = 0

    def get_metadata(self, dataset_id):
        return {}

    def query(self, dataset_id, params):
        self.calls += 1
        return self.rows_by_call.pop(0)

    def paginate(self, dataset_id, params, page_size=5000):
        return []

    def search(self, query, limit=10):
        return []


@pytest.fixture
def services_with_fake_client():
    def _make(rows_by_call) -> Services:
        return Services(
            watchlist=load_watchlist(seed_path("watchlist.yaml")),
            taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
            client=_FakeClientWithRows(rows_by_call),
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


def test_mcp_server_exposes_ten_tools():
    server = build_mcp_server(_services())
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {
        "list_categories", "list_datasets", "describe_dataset", "search_dataset",
        "get_trend", "compare_datasets", "chart_figure", "list_projects",
        "search_legislation", "get_roll_call",
    }


def test_mcp_server_carries_instructions():
    server = build_mcp_server(_services())
    assert server.name == "chicago-data-analyst"
    assert "Data is evidence, not advice." in (server.instructions or "")


def test_search_legislation_docstring_tells_the_model_to_pass_a_date():
    server = build_mcp_server(_services())
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "search_legislation")
    assert " ".join((tool.description or "").split()).endswith(
        "The Clerk's search matches any word, newest first — pass `on` (the approval date) or "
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
    rows_call, totals_call = client.params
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


def _trend(services_with_fake_client, current, compare, window="12m", **kw):
    return get_trend_payload(
        services_with_fake_client([current, compare]), "ijzp-q8t2", None, "citywide", None, window, "yoy", **kw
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
