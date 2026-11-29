from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.services import seed_path

SEED = seed_path("watchlist.yaml")


INCENTIVES = {"rym7-49n8", "j7ew-b73u", "etqr-sz5x", "v7gx-e2v6", "iekz-rtng", "wy5s-xrw5", "syk7-tkvr"}


def test_load_watchlist_has_fourteen_datasets():
    watchlist = load_watchlist(SEED)
    assert len(watchlist) == 14
    assert set(watchlist) == {
        "ijzp-q8t2", "ydr8-5enu", "v6vf-nfxy", "r5kz-chrr", "4ijn-s7e5", "85ca-t3if", "x394-e874",
    } | INCENTIVES


def test_incentive_tables_are_project_level_and_ward_only():
    watchlist = load_watchlist(SEED)
    for dataset_id in INCENTIVES:
        n = watchlist[dataset_id]
        assert n.amount_field is not None and n.date_field is not None
        assert n.geo_fields == ("ward",)
        assert [m.field for m in n.metrics] == [None, n.amount_field]
    assert watchlist["wy5s-xrw5"].amount_field == "estimated_property_tax_savings"
    assert watchlist["iekz-rtng"].date_field == "ordinance_approval_date"
    assert watchlist["ijzp-q8t2"].amount_field is None


def test_crimes_notes_shape():
    n = load_watchlist(SEED)["ijzp-q8t2"]
    assert n.tier == "event"
    assert n.date_field == "date"
    assert "ward" in n.geo_fields
    assert n.metrics[0].agg == "count"
    assert n.companions == ("85ca-t3if",)
    assert n.national_analog == ()


def test_building_permits_has_national_analog():
    n = load_watchlist(SEED)["ydr8-5enu"]
    assert n.national_analog == ("PERMIT", "HOUST")


def test_food_inspections_has_zip_only_geo():
    n = load_watchlist(SEED)["4ijn-s7e5"]
    assert n.geo_fields == ("zip",)
    assert "ward" not in n.geo_fields


def test_budget_is_anchor_tier():
    n = load_watchlist(SEED)["x394-e874"]
    assert n.tier == "anchor"
    assert n.date_field is None
    assert n.metrics[0].field == "ordinance_amount" and n.metrics[0].agg == "sum"
    assert n.anchor_year == 2024
