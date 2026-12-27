"""get_budget (core/budgets.py): the City's yearly appropriations, enacted years in a series, the
mayor's proposal kept apart, one year broken down by department or fund type."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from chicago_data_analyst.core.budgets import (
    get_budget_payload,
    load_budget_registry,
    load_vendored,
    resolve_department,
)
from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.errors import SocrataUnavailable, ToolError
from chicago_data_analyst.core.services import build_services
from chicago_data_analyst.core.store import MemoryStore

NOW = datetime(2026, 12, 27, tzinfo=UTC)
LIVE = {
    "6694-f78c": [
        {"department_number": "57", "department_description": "Chicago Police Department", "fund_type": "LOCAL", "amount": "2000000000.00"},
        {"department_number": "057", "department_description": "Chicago Police Department", "fund_type": "GRANTS", "amount": "100000000"},
        {"department_number": "99", "department_description": "Finance General", "fund_type": "LOCAL", "amount": "8000000000"},
        {"department_number": "21", "department_description": "Department of Housing", "amount": "500000000"},
    ],
    "pptx-hhw3": [
        {"department_number": "57", "department_description": "Chicago Police Department", "fund_type": "LOCAL", "amount": "2200000000"},
        {"department_number": "99", "department_description": "Finance General", "fund_type": "LOCAL", "amount": "9000000000"},
    ],
}


class _Client:
    def __init__(self, tables=LIVE, fail=()):
        self.tables, self.fail, self.calls = tables, set(fail), []

    def query(self, dataset_id, params):
        self.calls.append(dataset_id)
        if dataset_id in self.fail:
            raise SocrataUnavailable("The Data Portal did not answer.", kind="timeout")
        return self.tables[dataset_id]


def _services(client=None):
    import dataclasses

    base = build_services(load_public_settings({}), MemoryStore())
    return dataclasses.replace(base, client=client or _Client())


def test_the_registry_runs_from_2011_and_only_the_last_year_is_proposed():
    reg = load_budget_registry()
    assert [e.year for e in reg] == list(range(2011, 2028))
    assert [e.year for e in reg if e.status == "proposed"] == [2027]
    assert {e.year for e in reg if e.vendored} == set(range(2011, 2026))


@pytest.mark.parametrize(("year", "billions"), [(2011, 8.70), (2022, 18.12), (2025, 18.84)])
def test_the_vendored_years_total_what_the_portal_reported(year, billions):
    total = sum(r["amount"] for r in load_vendored()[year])
    assert round(total / 1e9, 2) == billions


def test_the_series_lists_enacted_years_and_keeps_the_proposal_apart():
    out = get_budget_payload(_services(), now=NOW)
    years = [r["year"] for r in out["series"]]
    assert years == list(range(2011, 2027)) and 2027 not in years
    assert out["series"][0]["change"] is None and out["series"][0]["pct_change"] is None
    y2012 = out["series"][1]
    assert y2012["change"] == pytest.approx(y2012["amount"] - out["series"][0]["amount"])
    assert out["series"][-1]["amount"] == 10_600_000_000
    assert out["proposed"]["year"] == 2027 and out["proposed"]["status"] == "proposed"
    assert out["proposed"]["change_from_latest_enacted"] == 600_000_000
    assert out["proposed"]["pct_change"] == 5.7
    assert out["missing_years"] == [] and "2027 proposed (pptx-hhw3)" in out["citation"]
    assert any("not what City Council passed" in c for c in out["caveats"])


def test_a_year_is_broken_down_by_department_with_share_and_change():
    out = get_budget_payload(_services(), year=2026, now=NOW)
    assert out["status"] == "enacted" and out["total"] == 10_600_000_000 and out["previous_year"] == 2025
    first = out["rows"][0]
    assert first["department_number"] == "99" and first["department"] == "Finance General"
    assert first["share_pct"] == 75.5 and first["previous_amount"] > 0
    police = next(r for r in out["rows"] if r["department_number"] == "57")
    assert police["amount"] == 2_100_000_000  # "57" and "057" are one department
    assert {f["fund_type"] for f in out["by_fund_type"]} == {"LOCAL", "GRANTS", "UNSPECIFIED"}


def test_a_year_can_be_split_by_fund_type_and_filtered():
    out = get_budget_payload(_services(), year="2026", breakdown="fund_type", now=NOW)
    assert out["rows"][0]["fund_type"] == "LOCAL"
    only = get_budget_payload(_services(), year=2026.0, fund_type="grants", now=NOW)
    assert only["total"] == 100_000_000 and only["scope"]["fund_type"] == "GRANTS"


def test_a_proposed_year_is_labelled_and_compared_with_the_latest_enacted_year():
    out = get_budget_payload(_services(), year=2027, now=NOW)
    assert out["status"] == "proposed" and out["previous_year"] == 2026
    assert out["change"] == 600_000_000


def test_a_department_is_found_by_number_or_name_and_followed_across_years():
    by_name = get_budget_payload(_services(), department="police department", now=NOW)
    by_number = get_budget_payload(_services(), department=57, now=NOW)
    assert by_name["series"] == by_number["series"]
    assert by_name["scope"]["department_number"] == "57"
    assert by_name["scope"]["department"] == "Chicago Police Department"
    assert len(by_name["series"]) == 16 and by_name["series"][-1]["amount"] == 2_100_000_000
    with pytest.raises(ToolError) as exc:  # the Police Board and COPA also carry the word
        get_budget_payload(_services(), department="police", now=NOW)
    assert "57 Chicago Police Department" in exc.value.message and "Give the number" in exc.value.message


def test_an_unknown_or_ambiguous_department_is_refused_with_the_choices():
    names = {"57": "Chicago Police Department", "59": "Chicago Fire Department", "99": "Finance General"}
    with pytest.raises(ToolError) as none:
        resolve_department("parks", names)
    assert none.value.code == "INVALID_ARGUMENT" and "57 Chicago Police Department" in none.value.message
    with pytest.raises(ToolError) as many:
        resolve_department("chicago", names)
    assert "more than one" in many.value.message and "59 Chicago Fire Department" in many.value.message
    with pytest.raises(ToolError):
        resolve_department(12345, names)
    assert resolve_department("  ", names) is None and resolve_department("057", names) == "57"


@pytest.mark.parametrize("year", [2010, 2028, "next", 2026.5, True])
def test_a_year_outside_the_registry_is_refused_with_the_range(year):
    with pytest.raises(ToolError) as exc:
        get_budget_payload(_services(), year=year, now=NOW)
    assert exc.value.code == "INVALID_ARGUMENT" and "2011 to 2027" in exc.value.message


def test_a_bad_fund_type_or_breakdown_is_refused():
    for kwargs in ({"fund_type": "federal"}, {"breakdown": "ward", "year": 2026}):
        with pytest.raises(ToolError) as exc:
            get_budget_payload(_services(), now=NOW, **kwargs)
        assert exc.value.code == "INVALID_ARGUMENT"


def test_the_portal_failing_leaves_the_year_out_and_never_counts_it_as_zero():
    out = get_budget_payload(_services(_Client(fail={"6694-f78c", "pptx-hhw3"})), now=NOW)
    assert out["missing_years"] == [2026, 2027] and out["proposed"] is None
    assert [r["year"] for r in out["series"]] == list(range(2011, 2026))
    assert "left out, not counted as zero" in out["warnings"][0]
    with pytest.raises(ToolError) as exc:
        get_budget_payload(_services(_Client(fail={"6694-f78c"})), year=2026, now=NOW)
    assert exc.value.code == "SOCRATA_UNAVAILABLE"


def test_an_empty_live_table_is_missing_not_zero():
    out = get_budget_payload(_services(_Client(tables={**LIVE, "pptx-hhw3": []})), now=NOW)
    assert out["missing_years"] == [2027] and out["proposed"] is None


def test_live_years_are_cached_for_a_day():
    services = _services()
    get_budget_payload(services, now=NOW)
    get_budget_payload(services, year=2026, now=NOW)
    assert sorted(services.client.calls) == ["6694-f78c", "pptx-hhw3"]


def test_a_department_absent_from_some_years_is_said_so():
    out = get_budget_payload(_services(), department="housing", now=NOW)
    assert out["scope"]["department_number"] == "21"
    listed = {r["year"] for r in out["series"]}
    absent = set(range(2011, 2027)) - listed
    assert 2026 in listed
    if absent:
        assert any("has no lines in the budget" in w for w in out["warnings"])
