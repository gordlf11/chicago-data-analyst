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


# The SVG for an ordinary title is byte-for-byte what /v1 has always served.
BASELINE = {
    "line": '<svg viewBox="0 0 640 360" class="ds-figure" role="img" aria-label="Crimes: Incidents"><polyline '
            'class="ds-line" points="20.0,340.0 320.0,180.0 620.0,20.0" fill="none" stroke="currentColor" /></svg>',
    "columns": '<svg viewBox="0 0 640 360" class="ds-figure" role="img" aria-label="Crimes: Incidents"><rect '
               'class="ds-bar" x="20.0" y="233.3" width="196.0" height="106.7" /><rect class="ds-bar" x="220.0" '
               'y="126.7" width="196.0" height="213.3" /><rect class="ds-bar" x="420.0" y="20.0" width="196.0" '
               'height="320.0" /></svg>',
    "reframe": '<svg viewBox="0 0 640 360" class="ds-figure ds-reframe" role="img" aria-label="Crimes: Incidents">'
               '<text class="ds-reframe-value" x="320" y="180" text-anchor="middle">30</text></svg>',
}


def test_an_ordinary_title_gives_the_same_svg_as_before():
    for kind, svg in BASELINE.items():
        assert chart_figure(_result(3), kind=kind, title="Crimes: Incidents")["svg"] == svg


def test_a_title_with_markup_is_escaped_and_round_trips():
    import xml.etree.ElementTree as ET

    title = 'Crimes <b> & "quoted" \'too\''
    for kind in BASELINE:
        fig = chart_figure(_result(3), kind=kind, title=title)
        assert ET.fromstring(fig["svg"]).get("aria-label") == title
        assert "<b>" not in fig["svg"] and fig["spec"]["title"] == title
