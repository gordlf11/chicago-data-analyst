from chicago_data_analyst.core.budget import budget_context, compute_totals_by_department
from chicago_data_analyst.core.models import DatasetNotes, Metric

CRIMES = DatasetNotes(
    dataset_id="ijzp-q8t2", title="Crimes", tier="event", category="Public Safety",
    date_field="date", geo_fields=("ward",), metrics=(Metric(None, "count", "Incidents"),),
    budget_department="POLICE", companions=(), caveats=(),
)
PERMITS = DatasetNotes(
    dataset_id="ydr8-5enu", title="Permits", tier="event", category="Buildings",
    date_field="issue_date", geo_fields=("ward",),
    metrics=(Metric("reported_cost", "sum", "Reported construction cost"),),
    budget_department="BUILDINGS", companions=(), caveats=(),
)
REQUESTS_311 = DatasetNotes(
    dataset_id="v6vf-nfxy", title="311", tier="event", category="Service Requests",
    date_field="created_date", geo_fields=("ward",), metrics=(Metric(None, "count", "Requests"),),
    budget_department=None, companions=(), caveats=(),
)


def test_count_metric_gets_null_pct_with_note():
    ctx = budget_context(CRIMES, CRIMES.metrics[0], 375.0, {"POLICE": 2_000_000_000.0})
    assert ctx["department"] == "POLICE"
    assert ctx["share_of_budget_pct"] is None
    assert "not spending" in ctx["note"]


def test_no_department_linked():
    ctx = budget_context(REQUESTS_311, REQUESTS_311.metrics[0], 100.0, {})
    assert ctx["department"] is None
    assert ctx["share_of_budget_pct"] is None


def test_dollar_sum_metric_computes_real_pct():
    ctx = budget_context(PERMITS, PERMITS.metrics[0], 5_000_000.0, {"BUILDINGS": 100_000_000.0})
    assert ctx["department"] == "BUILDINGS"
    assert ctx["share_of_budget_pct"] == 5.0
    assert ctx["note"] is None


def test_dollar_sum_metric_missing_department_total():
    ctx = budget_context(PERMITS, PERMITS.metrics[0], 5_000_000.0, {})
    assert ctx["share_of_budget_pct"] is None
    assert "not available" in ctx["note"]


def test_compute_totals_by_department_sums_amounts():
    rows = [
        {"department": "POLICE", "ordinance_amount": "1000000"},
        {"department": "POLICE", "ordinance_amount": "500000"},
        {"department": "BUILDINGS", "ordinance_amount": "250000"},
        {"department": None, "ordinance_amount": "999"},
    ]
    totals = compute_totals_by_department(rows)
    assert totals == {"POLICE": 1_500_000.0, "BUILDINGS": 250_000.0}


# --- first-use fetch of the Budget Appropriations anchor ---

from chicago_data_analyst.core.budget import ensure_budget_totals, fetch_anchor
from chicago_data_analyst.core.store import MemoryStore

ANCHOR = DatasetNotes(
    dataset_id="x394-e874", title="Budget", tier="anchor", category="Budget",
    date_field=None, geo_fields=(), metrics=(Metric("ordinance_amount", "sum", "Appropriation"),),
    budget_department=None, companions=(), caveats=(), anchor_year=2024,
)


class _PortalClient:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.paginate_calls = 0

    def get_metadata(self, dataset_id):
        return {"rowsUpdatedAt": "2026-01-01"}

    def paginate(self, dataset_id, params, page_size=5000):
        self.paginate_calls += 1
        if self.fail:
            raise RuntimeError("portal down")
        yield [
            {"department": "POLICE", "ordinance_amount": "100"},
            {"department": "POLICE", "ordinance_amount": "50"},
            {"department": "BUILDINGS", "ordinance_amount": "7"},
        ]


def test_totals_are_fetched_once_then_read_from_the_store():
    client, store = _PortalClient(), MemoryStore()
    watchlist = {ANCHOR.dataset_id: ANCHOR}
    first = ensure_budget_totals(client, store, watchlist)
    second = ensure_budget_totals(client, store, watchlist)
    assert first == second == {"POLICE": 150.0, "BUILDINGS": 7.0}
    assert client.paginate_calls == 1
    assert store.get_anchor("x394-e874", 2024) == {
        "fingerprint": "2026-01-01", "row_count": 3,
        "total_by_department": {"POLICE": 150.0, "BUILDINGS": 7.0},
    }


def test_a_stored_anchor_is_read_without_touching_the_portal():
    client, store = _PortalClient(), MemoryStore()
    store.put_anchor("x394-e874", 2024, {"total_by_department": {"POLICE": 9.0}})
    assert ensure_budget_totals(client, store, {ANCHOR.dataset_id: ANCHOR}) == {"POLICE": 9.0}
    assert client.paginate_calls == 0


def test_a_portal_failure_returns_none_logs_to_stderr_and_stores_nothing(capsys):
    store = MemoryStore()
    assert ensure_budget_totals(_PortalClient(fail=True), store, {ANCHOR.dataset_id: ANCHOR}) is None
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "budget totals unavailable" in captured.err and "RuntimeError" in captured.err
    assert "portal down" not in captured.err  # the class name only: exception text can carry a URL
    assert store.get_anchor("x394-e874", 2024) is None


def test_no_anchor_dataset_on_the_watchlist_returns_none():
    assert ensure_budget_totals(_PortalClient(), MemoryStore(), {CRIMES.dataset_id: CRIMES}) is None


def test_fetch_anchor_reuses_supplied_metadata():
    class NoMetadata(_PortalClient):
        def get_metadata(self, dataset_id):
            raise AssertionError("must not be called")

    out = fetch_anchor(NoMetadata(), ANCHOR, {"rowsUpdatedAt": "x"})
    assert out["fingerprint"] == "x"
