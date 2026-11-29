from chicago_data_analyst.core.models import DatasetNotes, Metric, WindowSpec


def test_metric_defaults():
    m = Metric(field=None, agg="count", label="Incidents")
    assert m.field is None and m.agg == "count"


def test_dataset_notes_tuple_fields_are_hashable():
    n = DatasetNotes(
        dataset_id="ijzp-q8t2", title="Crimes", tier="event", category="Public Safety",
        date_field="date", geo_fields=("ward", "community_area"),
        metrics=(Metric(None, "count", "Incidents"),), budget_department="POLICE",
        companions=("85ca-t3if",), caveats=(),
    )
    assert hash(n) is not None
    assert "ward" in n.geo_fields


def test_window_spec():
    w = WindowSpec(start="2025-01-01", end="2026-01-01", grain="month")
    assert w.grain == "month"
