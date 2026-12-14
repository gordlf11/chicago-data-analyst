"""v1.4.0: record types left out of 311, each ward's largest permit, new licenses, undated project
rows, the per-capita warning, and all-words legislation search."""
import pytest

from chicago_data_analyst.core.clerk import ClerkClient
from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.council_tools import all_words
from chicago_data_analyst.core.models import WindowSpec
from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.services import Services, seed_path
from chicago_data_analyst.core.soql import build_by_ward_soql, build_soql
from chicago_data_analyst.core.store import MemoryStore
from chicago_data_analyst.core.taxonomy import load_taxonomy
from chicago_data_analyst.core.wizard import validate_metric
from chicago_data_analyst.mcp_server import (
    PER_CAPITA_WARNING,
    by_ward_payload,
    get_by_ward_payload,
    get_trend_payload,
    ward_map_payload,
)

WATCHLIST = load_watchlist(seed_path("watchlist.yaml"))
WINDOW = WindowSpec(start="2026-01-01", end="2026-02-01", grain="month")
EXCLUSION = "(sr_type NOT IN ('311 INFORMATION ONLY CALL', 'Aircraft Noise Complaint'))"


class RoutedClient:
    """Answers by the shape of the query and records every query sent."""

    def __init__(self, by_ward=(), records=(), undated=(), fail_records=False):
        self.by_ward, self.records, self.undated = list(by_ward), list(records), list(undated)
        self.fail_records = fail_records
        self.sent: list[dict[str, str]] = []

    def query(self, dataset_id, params):
        self.sent.append(params)
        select, where = params.get("$select", ""), params.get("$where", "")
        if "max(" in select and "AS latest" in select:
            return [{}]
        if "AS records" in select:
            return self.undated
        if "AS amount" in select:
            if self.fail_records:
                raise RuntimeError("portal down")
            return self.records
        if params.get("$group") == "ward":
            return self.by_ward
        return [{"period": "2026-01-01T00:00:00.000", "value": "5"}] if "IS NULL" not in where else []


def _services(client) -> Services:
    return Services(
        watchlist=WATCHLIST, taxonomy=load_taxonomy(seed_path("taxonomy.yaml")), client=client,
        store=MemoryStore(), settings=load_public_settings({}), clerk=ClerkClient("https://clerk.invalid"),
    )


# --- 311 ------------------------------------------------------------------------------------------

def test_311_leaves_the_two_record_types_out_of_trend_and_by_ward_queries():
    notes = WATCHLIST["v6vf-nfxy"]
    metric = notes.metrics[0]
    assert build_soql(notes, metric, "citywide", None, WINDOW)["$where"].endswith(f" AND {EXCLUSION}")
    assert build_soql(notes, metric, "ward", "28", WINDOW)["$where"].endswith(f"ward = '28' AND {EXCLUSION}")
    assert build_by_ward_soql(notes, metric, WINDOW)["$where"].endswith(f"ward IS NOT NULL AND {EXCLUSION}")


def test_no_other_count_metric_filters_rows():
    filtered = {(d, m.label) for d, n in WATCHLIST.items() for m in n.metrics if m.where}
    assert filtered == {("v6vf-nfxy", "Requests"), ("r5kz-chrr", "New licenses issued")}


def test_a_trend_carries_the_dataset_caveats():
    out = get_trend_payload(_services(RoutedClient()), "v6vf-nfxy", None, "citywide", None, "12m", "yoy")
    assert any("311 INFORMATION ONLY CALL" in c for c in out["caveats"])


# --- business licenses ----------------------------------------------------------------------------

def test_new_licenses_is_a_second_metric_and_never_the_default():
    notes = WATCHLIST["r5kz-chrr"]
    assert [m.label for m in notes.metrics] == ["Licenses issued", "New licenses issued"]
    assert validate_metric(notes, None).label == "Licenses issued"
    new = validate_metric(notes, "New licenses issued")
    assert build_soql(notes, new, "citywide", None, WINDOW)["$where"].endswith("AND (application_type = 'ISSUE')")
    assert "application_type" not in build_soql(notes, notes.metrics[0], "citywide", None, WINDOW)["$where"]
    assert any("renewals" in c for c in notes.caveats) and any("no ward" in c for c in notes.caveats)


def test_a_dataset_with_two_primary_metrics_still_requires_one():
    from chicago_data_analyst.core.errors import ToolError

    with pytest.raises(ToolError) as e:
        validate_metric(WATCHLIST["ydr8-5enu"], None)
    assert e.value.code == "INVALID_METRIC"


# --- largest permit -------------------------------------------------------------------------------

COST = "Reported construction cost"
BY_WARD = [
    {"ward": "42", "value": "2000", "largest": "600"},
    {"ward": "41", "value": "1000", "largest": "700"},
    {"ward": "7", "value": "1000", "largest": "100"},
]
RECORDS = [
    {"ward": "41", "amount": "700", "street_number": "10000", "street_direction": "W",
     "street_name": "OHARE ST", "permit_type": "PERMIT - NEW CONSTRUCTION"},
    {"ward": "42", "amount": "600", "street_number": "307", "street_direction": "N",
     "street_name": "MICHIGAN AVE", "permit_type": "PERMIT - EXPRESS"},
    {"ward": "42", "amount": "600", "street_number": "1", "street_name": "LATER ST"},
]


def test_cost_by_ward_carries_each_wards_largest_permit_and_names_the_dominant_ones():
    client = RoutedClient(by_ward=BY_WARD, records=RECORDS)
    out = by_ward_payload(_services(client), "ydr8-5enu", COST, "12m", "2026-01-01", "2026-07-01")
    assert out["rows"] == [
        {"ward": "7", "value": 1000.0, "largest": 100.0, "largest_share": 0.1},
        {"ward": "41", "value": 1000.0, "largest": 700.0, "largest_share": 0.7},
        {"ward": "42", "value": 2000.0, "largest": 600.0, "largest_share": 0.3},
    ]
    assert out["concentration"] == [
        {"ward": "41", "amount": 700.0, "share": 0.7, "record": "10000 W OHARE ST, PERMIT - NEW CONSTRUCTION"},
        {"ward": "42", "amount": 600.0, "share": 0.3, "record": "307 N MICHIGAN AVE, PERMIT - EXPRESS"},
    ]
    lookup = next(p for p in client.sent if "AS amount" in p["$select"])
    assert lookup["$where"].endswith("AND reported_cost >= 600.0") and lookup["$order"] == "reported_cost DESC"
    assert sum(r["value"] for r in out["rows"]) == 4000.0  # nothing removed or capped


def test_the_ward_tool_warns_about_dominant_permits_and_the_map_spec_carries_them():
    out = get_by_ward_payload(
        _services(RoutedClient(by_ward=BY_WARD, records=RECORDS)), "ydr8-5enu", COST, "2026-01-01", "2026-07-01",
    )
    assert any(w.startswith("In wards 41, 42 a single record") for w in out["warnings"])
    figure = ward_map_payload(
        _services(RoutedClient(by_ward=BY_WARD, records=RECORDS)), "ydr8-5enu", COST, "2026-01-01", "2026-07-01",
    )
    assert [c["ward"] for c in figure["spec"]["concentration"]] == ["41", "42"]


def test_a_failed_name_lookup_keeps_the_figures_and_gives_a_null_record():
    client = RoutedClient(by_ward=BY_WARD, fail_records=True)
    out = by_ward_payload(_services(client), "ydr8-5enu", COST, "12m", "2026-01-01", "2026-07-01")
    assert [(c["ward"], c["amount"], c["record"]) for c in out["concentration"]] == [
        ("41", 700.0, None), ("42", 600.0, None),
    ]


def test_per_capita_rows_keep_the_share_but_not_the_dollar_amount():
    client = RoutedClient(by_ward=BY_WARD, records=RECORDS)
    out = get_by_ward_payload(_services(client), "ydr8-5enu", COST, "2026-01-01", "2026-07-01", "per_capita")
    row = next(r for r in out["rows"] if r["ward"] == "41")
    assert row["largest_share"] == 0.7 and "largest" not in row
    assert PER_CAPITA_WARNING in out["warnings"]


def test_counts_and_other_datasets_ask_for_no_largest_record():
    client = RoutedClient(by_ward=[{"ward": "1", "value": "9"}])
    out = get_by_ward_payload(_services(client), "ydr8-5enu", "Permits issued", "2026-01-01", "2026-07-01")
    assert out["rows"] == [{"ward": "1", "value": 9.0}] and out["concentration"] == []
    assert all("largest" not in p.get("$select", "") and "AS amount" not in p.get("$select", "") for p in client.sent)
    assert PER_CAPITA_WARNING not in out["warnings"]


# --- undated project rows -------------------------------------------------------------------------

UNDATED = "312 records in this table ($15,530,823) carry no date, so a dated range leaves them out."


def test_a_project_table_says_how_much_of_it_has_no_date():
    client = RoutedClient(by_ward=[{"ward": "27", "value": "3"}], undated=[{"records": "312", "amount": "15530823.12"}])
    by_ward = get_by_ward_payload(_services(client), "v7gx-e2v6", "Grant amount", "2023-06-01", "2024-06-01")
    assert UNDATED in by_ward["warnings"]
    trend = get_trend_payload(_services(client), "v7gx-e2v6", "Grant amount", "citywide", None, "12m", "yoy")
    assert trend["note"].endswith(UNDATED)


def test_no_undated_note_when_every_row_is_dated_or_the_table_is_not_a_project_table():
    client = RoutedClient(by_ward=[{"ward": "27", "value": "3"}], undated=[{"records": "0"}])
    out = get_by_ward_payload(_services(client), "v7gx-e2v6", "Grant amount", "2023-06-01", "2024-06-01")
    assert not any("carry no date" in w for w in out["warnings"])
    crimes = RoutedClient(by_ward=[{"ward": "27", "value": "3"}])
    get_by_ward_payload(_services(crimes), "ijzp-q8t2", None, "2026-01-01", "2026-07-01")
    assert all("AS records" not in p.get("$select", "") for p in crimes.sent)


# --- legislation search ---------------------------------------------------------------------------

@pytest.mark.parametrize(("typed", "sent"), [
    ("annual appropriation ordinance 2026", "annual + appropriation + ordinance + 2026"),
    ("budget", "budget"),
    ('"annual appropriation" 2026', '"annual appropriation" 2026'),
    ("bike + lanes", "bike + lanes"),
    ("parking | meters", "parking | meters"),
    ("O2022-883", "O2022-883"),
])
def test_all_words(typed, sent):
    assert all_words(typed) == sent
