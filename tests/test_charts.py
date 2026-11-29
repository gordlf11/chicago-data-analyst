from chicago_data_analyst.core.charts import chart_figure
from chicago_data_analyst.core.models import QueryResult, WindowSpec

WINDOW = WindowSpec(start="2025-01-01", end="2026-01-01", grain="month")


def _result(series_len):
    series = [{"period": f"2025-{i:02d}", "value": float(i * 10)} for i in range(1, series_len + 1)]
    return QueryResult(
        dataset_id="ijzp-q8t2", metric_label="Incidents", geo_grain="citywide", geo_value=None,
        window=WINDOW, series=series, current=series[-1]["value"] if series else 0.0,
        compare_value=100.0, direction="up", pct_change=5.0,
    )


def test_auto_picks_line_for_full_window():
    fig = chart_figure(_result(12), kind="auto")
    assert fig["spec"]["kind"] == "line"
    assert fig["spec"]["kindRule"]["rule"] != 0
    assert "<svg" in fig["svg"]


def test_auto_picks_reframe_for_single_point():
    fig = chart_figure(_result(1), kind="auto")
    assert fig["spec"]["kind"] == "reframe"


def test_forced_kind_sets_rule_zero():
    fig = chart_figure(_result(12), kind="columns")
    assert fig["spec"]["kind"] == "columns"
    assert fig["spec"]["kindRule"]["rule"] == 0


def test_citation_uses_snake_case_series_id():
    fig = chart_figure(_result(12))
    assert fig["spec"]["citations"][0]["series_id"] == "ijzp-q8t2"


def test_warnings_empty_on_normal_input():
    fig = chart_figure(_result(12))
    assert fig["warnings"] == []
