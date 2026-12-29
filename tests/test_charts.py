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


SVG = "{http://www.w3.org/2000/svg}"
PARTIAL = [{"period": "2025-03", "from": "2025-03-01", "through": "2025-03-14"}]


def _labelled(kind, partial=PARTIAL, heading="Crimes: Incidents (ward 27)", n=3):
    import xml.etree.ElementTree as ET

    svg = chart_figure(_result(n), kind=kind, heading=heading, partial=partial)["svg"]
    return ET.fromstring(svg.replace("<svg ", '<svg xmlns="http://www.w3.org/2000/svg" ', 1))


def _texts(root, cls):
    return ["".join(t.itertext()) for t in root.iter("text") if cls in t.get("class", "").split()] or [
        "".join(t.itertext()) for t in root.iter(f"{SVG}text") if cls in t.get("class", "").split()
    ]


def _with(root, cls):
    return [e for e in root.iter() if cls in e.get("class", "").split()]


def test_a_labelled_chart_has_a_title_period_labels_values_and_marks_partial_periods():
    for kind in ("line", "columns"):
        root = _labelled(kind)
        assert "ds-figure" in root.get("class")
        assert _texts(root, "ds-title") == ["Crimes: Incidents (ward 27)"]
        ticks = _texts(root, "ds-tick")
        assert {"2025-01", "2025-02", "2025-03*", "0", "30"} <= set(ticks), kind
        assert _with(root, "ds-partial"), kind
        (note,) = _texts(root, "ds-note")
        assert "2025-03" in note and "2025-03-14" in note


def test_a_labelled_chart_with_whole_periods_has_no_partial_mark():
    root = _labelled("line", partial=[])
    assert not _with(root, "ds-partial") and not _texts(root, "ds-note")
    assert "2025-03" in _texts(root, "ds-tick")


def test_a_labelled_chart_thins_a_long_axis_and_keeps_the_newest_label():
    ticks = [t for t in _texts(_labelled("line", partial=[], n=12), "ds-tick") if t.startswith("2025-")]
    assert 2 <= len(ticks) <= 7 and "2025-12" in ticks


def test_a_labelled_single_value_names_its_period():
    root = _labelled("reframe", n=1, partial=[{"period": "2025-01", "from": "2025-01-01", "through": "2025-01-09"}])
    assert _texts(root, "ds-reframe-value") == ["10"]
    assert _texts(root, "ds-title") and "2025-01*" in _texts(root, "ds-tick")
