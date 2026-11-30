from __future__ import annotations

from datetime import datetime
from typing import Any

from chicago_data_analyst.core.logging_ import log
from chicago_data_analyst.core.models import DatasetNotes, Metric
from chicago_data_analyst.core.socrata_api import SocrataApi
from chicago_data_analyst.core.store import Store


def compute_totals_by_department(rows: list[dict[str, Any]]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for row in rows:
        department = row.get("department")
        if not department:
            continue
        amount = float(row.get("ordinance_amount") or 0)
        totals[department] = totals.get(department, 0.0) + amount
    return totals


def budget_context(
    notes: DatasetNotes,
    metric: Metric,
    dollar_value: float,
    totals_by_department: dict[str, float] | None,
) -> dict[str, Any]:
    if notes.budget_department is None:
        return {
            "department": None,
            "share_of_budget_pct": None,
            "note": "No budget department is linked to this dataset.",
        }
    if metric.agg != "sum" or metric.field is None:
        return {
            "department": notes.budget_department,
            "share_of_budget_pct": None,
            "note": f"This dataset counts {metric.label.lower()}, not spending; no direct % of budget applies.",
        }
    total = (totals_by_department or {}).get(notes.budget_department)
    if not total:
        return {
            "department": notes.budget_department,
            "share_of_budget_pct": None,
            "note": "Budget total for this department is not available.",
        }
    return {
        "department": notes.budget_department,
        "share_of_budget_pct": round(dollar_value / total * 100, 2),
        "note": None,
    }


def fetch_anchor(
    client: SocrataApi, notes: DatasetNotes, metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Pull the whole anchor dataset and shape the object stored under `anchor/{id}/{year}.json`.

    A caller that already fetched the dataset's metadata (the refresh job needs it for its
    fingerprint check) passes it in so the portal is not asked twice.
    """
    if metadata is None:
        metadata = client.get_metadata(notes.dataset_id)
    rows = [row for page in client.paginate(notes.dataset_id, {}) for row in page]
    return {
        "fingerprint": metadata.get("rowsUpdatedAt"),
        "row_count": len(rows),
        "total_by_department": compute_totals_by_department(rows),
    }


def ensure_budget_totals(
    client: SocrataApi,
    store: Store,
    watchlist: dict[str, DatasetNotes],
    now: datetime | None = None,
) -> dict[str, float] | None:
    """Department -> appropriation totals from the stored anchor, fetching and storing it on first use.

    Hosted, the daily refresh job has already stored it, so this is a read. Run locally there is no
    job, so the first dollar-sum trend pays for one fetch. Any failure returns None (the caller then
    reports the share as unavailable); the exception's class name (never its text) goes to stderr,
    never stdout. `now` is accepted for call-site symmetry with the refresh job and is not needed here.
    """
    del now
    anchor = next((n for n in watchlist.values() if n.tier == "anchor" and n.anchor_year is not None), None)
    if anchor is None or anchor.anchor_year is None:
        return None
    try:
        stored = store.get_anchor(anchor.dataset_id, anchor.anchor_year)
        if stored is None:
            stored = fetch_anchor(client, anchor)
            store.put_anchor(anchor.dataset_id, anchor.anchor_year, stored)
        totals = stored.get("total_by_department")
        return dict(totals) if totals else None
    except Exception as exc:  # noqa: BLE001 - a missing budget share must never fail a trend
        log(
            "WARNING", "budget totals unavailable",
            dataset_id=anchor.dataset_id, error=type(exc).__name__, to_stderr=True,
        )
        return None
