import pytest

from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.models import DatasetNotes, Metric, WindowSpec
from chicago_data_analyst.core.soql import build_by_ward_soql, build_projects_soql, build_soql

CRIMES = DatasetNotes(
    dataset_id="ijzp-q8t2", title="Crimes", tier="event", category="Public Safety",
    date_field="date", geo_fields=("ward", "district"), metrics=(Metric(None, "count", "Incidents"),),
    budget_department="POLICE", companions=("85ca-t3if",), caveats=(),
)
PERMITS = DatasetNotes(
    dataset_id="ydr8-5enu", title="Permits", tier="event", category="Buildings",
    date_field="issue_date", geo_fields=("ward",),
    metrics=(Metric(None, "count", "Permits"), Metric("reported_cost", "sum", "Cost")),
    budget_department="BUILDINGS", companions=(), caveats=(),
)
MONTH_WINDOW = WindowSpec(start="2025-01-01", end="2026-01-01", grain="month")
YEAR_WINDOW = WindowSpec(start="2016-01-01", end="2026-01-01", grain="year")


def test_count_metric_citywide_month():
    params = build_soql(CRIMES, CRIMES.metrics[0], "citywide", None, MONTH_WINDOW)
    assert params["$select"] == "date_trunc_ym(date) AS period, count(*) AS value"
    assert "ward" not in params["$where"]
    assert params["$where"] == "date >= '2025-01-01T00:00:00' AND date < '2026-01-01T00:00:00'"
    assert params["$group"] == "date_trunc_ym(date)"
    assert params["$order"] == "date_trunc_ym(date)"


def test_sum_metric_with_geo_filter():
    params = build_soql(PERMITS, PERMITS.metrics[1], "ward", "27", MONTH_WINDOW)
    assert params["$select"] == "date_trunc_ym(issue_date) AS period, sum(reported_cost) AS value"
    assert "ward = '27'" in params["$where"]


def test_year_grain_uses_date_trunc_y():
    params = build_soql(CRIMES, CRIMES.metrics[0], "citywide", None, YEAR_WINDOW)
    assert "date_trunc_y(date)" in params["$select"]


def test_geo_value_is_escaped():
    params = build_soql(CRIMES, CRIMES.metrics[0], "ward", "27' OR '1'='1", MONTH_WINDOW)
    assert "27'' OR ''1''=''1" in params["$where"]
    assert params["$where"] == (
        "date >= '2025-01-01T00:00:00' AND date < '2026-01-01T00:00:00' AND "
        "ward = '27'' OR ''1''=''1'"
    )


def test_geo_grain_requires_geo_value():
    import pytest

    from chicago_data_analyst.core.errors import ToolError

    with pytest.raises(ToolError):
        build_soql(CRIMES, CRIMES.metrics[0], "ward", None, MONTH_WINDOW)


def test_no_date_field_raises():
    import pytest

    from chicago_data_analyst.core.errors import ToolError

    budget = DatasetNotes(
        dataset_id="x394-e874", title="Budget", tier="anchor", category="Administration & Finance",
        date_field=None, geo_fields=(), metrics=(Metric("ordinance_amount", "sum", "Amount"),),
        budget_department=None, companions=(), caveats=(),
    )
    with pytest.raises(ToolError):
        build_soql(budget, budget.metrics[0], "citywide", None, MONTH_WINDOW)


WARD_NOTES = DatasetNotes(
    dataset_id="ijzp-q8t2", title="Crimes - 2001 to Present", tier="event", category="Public Safety",
    date_field="date", geo_fields=("ward", "community_area"), metrics=(Metric(None, "count", "Incidents"),),
    budget_department="POLICE", companions=(), caveats=(),
)
WIN = WindowSpec(start="2025-09-23", end="2026-09-23", grain="month")


def test_by_ward_soql_groups_by_ward_and_excludes_null_wards():
    p = build_by_ward_soql(WARD_NOTES, WARD_NOTES.metrics[0], WIN)
    assert p == {
        "$select": "ward, count(*) AS value",
        "$where": "date >= '2025-09-23T00:00:00' AND date < '2026-09-23T00:00:00' AND ward IS NOT NULL",
        "$group": "ward",
        "$limit": "100",
    }


def test_by_ward_soql_sums_a_field_metric():
    p = build_by_ward_soql(WARD_NOTES, Metric("reported_cost", "sum", "Reported construction cost"), WIN)
    assert p["$select"] == "ward, sum(reported_cost) AS value"


def test_by_ward_soql_refuses_a_dataset_without_a_ward_column():
    beat_only = DatasetNotes(**{**WARD_NOTES.__dict__, "dataset_id": "85ca-t3if", "geo_fields": ("beat_of_occurrence",)})
    with pytest.raises(ToolError) as e:
        build_by_ward_soql(beat_only, beat_only.metrics[0], WIN)
    assert e.value.code == "INVALID_GEO_GRAIN"


def test_by_ward_soql_refuses_a_dataset_without_a_date_field():
    anchor = DatasetNotes(**{**WARD_NOTES.__dict__, "date_field": None})
    with pytest.raises(ToolError) as e:
        build_by_ward_soql(anchor, anchor.metrics[0], WIN)
    assert e.value.code == "INVALID_ARGUMENT"


NOF = DatasetNotes(
    dataset_id="rym7-49n8", title="NOF Small", tier="event", category="Community & Economic Development",
    date_field="approval_date", geo_fields=("ward",),
    metrics=(Metric(None, "count", "Projects approved"), Metric("incentive_amount", "sum", "Grant amount")),
    budget_department=None, companions=(), caveats=(), amount_field="incentive_amount",
)


def test_projects_soql_defaults_to_largest_first_without_a_where():
    params = build_projects_soql(NOF)
    assert "$where" not in params
    assert params["$order"] == "incentive_amount DESC NULL LAST"
    assert params["$limit"] == "25"
    assert "approval_date AS approved, incentive_amount AS amount" in params["$select"]


def test_projects_soql_filters_and_caps_the_limit():
    params = build_projects_soql(
        NOF, ward="29", since="2020-01-01", until="2021-01-01", applicant="O'Brien 100%", order="recent",
        limit=5000,
    )
    assert params["$where"] == (
        "ward = '29' AND approval_date >= '2020-01-01T00:00:00' AND approval_date < '2021-01-01T00:00:00' "
        "AND (upper(applicant_name) like '%O''BRIEN 100%' OR upper(project_name) like '%O''BRIEN 100%')"
    )
    assert params["$order"] == "approval_date DESC NULL LAST"
    assert params["$limit"] == "100"


@pytest.mark.parametrize("kwargs,code", [
    ({"ward": "29 OR 1=1"}, "INVALID_ARGUMENT"),
    ({"since": "last year"}, "INVALID_WINDOW"),
    ({"order": "name"}, "INVALID_ARGUMENT"),
])
def test_projects_soql_rejects_bad_arguments(kwargs, code):
    with pytest.raises(ToolError) as e:
        build_projects_soql(NOF, **kwargs)
    assert e.value.code == code


def test_projects_soql_refuses_a_table_without_an_amount_field():
    with pytest.raises(ToolError):
        build_projects_soql(CRIMES)
