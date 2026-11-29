from __future__ import annotations

import functools
import re as _re
from typing import Any

from mcp.server.mcpserver import MCPServer

from chicago_data_analyst.core.budget import budget_context, ensure_budget_totals
from chicago_data_analyst.core.charts import chart_figure as _chart_figure
from chicago_data_analyst.core.council_tools import get_roll_call_payload, search_legislation_payload
from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.logging_ import log
from chicago_data_analyst.core.models import DatasetNotes
from chicago_data_analyst.core.query import get_by_ward, is_current_partial, last_complete, partial_note
from chicago_data_analyst.core.query import get_trend as _get_trend
from chicago_data_analyst.core.services import Services
from chicago_data_analyst.core.soql import build_projects_soql, build_projects_total_soql
from chicago_data_analyst.core.taxonomy import list_categories as _list_categories
from chicago_data_analyst.core.taxonomy import list_datasets as _list_datasets
from chicago_data_analyst.core.wizard import (
    assert_companions,
    parse_date_range,
    parse_single_window,
    parse_window,
    shift_year,
    validate_geo_grain,
    validate_metric,
)

_COVERAGE_SUFFIX = _re.compile(r"\s*[-–—(]\s*\d{4}\s*(?:-|–|—|to)\s*(?:present|\d{4})\)?\s*$", _re.IGNORECASE)
_CURRENT_SUFFIX = _re.compile(r"\s*[-–—]\s*current(?:\s+active)?\s*$", _re.IGNORECASE)


def display_title(title: str) -> str:
    """The portal's title without its coverage suffix — what a reader should see (the same rule a front end would apply)."""
    out = _CURRENT_SUFFIX.sub("", _COVERAGE_SUFFIX.sub("", title)).strip()
    return out or title


def guarded(name: str, fn: Any) -> Any:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            result: dict[str, Any] = fn(*args, **kwargs)
            return result
        except ToolError as e:
            return e.to_dict()
        except Exception as exc:  # noqa: BLE001 — tools never raise to the client
            log("ERROR", "tool crashed", tool=name, error=repr(exc))
            return ToolError("INTERNAL", "internal error").to_dict()

    return wrapper


def _notes_or_raise(services: Services, dataset_id: str) -> DatasetNotes:
    notes = services.watchlist.get(dataset_id)
    if notes is None:
        raise ToolError("UNKNOWN_DATASET", f"unknown dataset: {dataset_id}")
    return notes


def list_categories_payload(services: Services) -> dict[str, Any]:
    return {"categories": _list_categories(services.taxonomy, services.watchlist)}


def list_datasets_payload(
    services: Services, category: str, subcategory: str | None
) -> dict[str, Any]:
    return {"subcategories": _list_datasets(services.taxonomy, services.watchlist, category, subcategory)}


def describe_dataset_payload(services: Services, dataset_id: str) -> dict[str, Any]:
    notes = _notes_or_raise(services, dataset_id)
    return {
        "dataset_id": notes.dataset_id,
        "title": notes.title,
        "tier": notes.tier,
        "metrics": [m.label for m in notes.metrics],
        "geo_fields": list(notes.geo_fields),
        "budget_department": notes.budget_department,
        "companions": list(notes.companions),
        "national_analog": list(notes.national_analog),
        "lists_projects": notes.amount_field is not None,
        "caveats": list(notes.caveats),
        "citation": f"City of Chicago Data Portal, {notes.title} ({notes.dataset_id}).",
    }


def search_dataset_payload(services: Services, query: str, limit: int = 10) -> dict[str, Any]:
    try:
        results = services.client.search(query, limit=limit)
    except Exception as exc:
        raise ToolError("SOCRATA_UNAVAILABLE", str(exc)) from exc
    return {"results": [{**r, "in_watchlist": r.get("id") in services.watchlist} for r in results]}


def _num(value: Any) -> float | None:
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def list_projects_payload(
    services: Services,
    dataset_id: str,
    ward: str | None = None,
    since: str | None = None,
    until: str | None = None,
    applicant: str | None = None,
    order: str = "amount",
    limit: int = 25,
) -> dict[str, Any]:
    notes = _notes_or_raise(services, dataset_id)
    params = build_projects_soql(notes, ward, since, until, applicant, order, limit)
    try:
        rows = services.client.query(dataset_id, params)
        totals = services.client.query(dataset_id, build_projects_total_soql(notes, params.get("$where")))
    except ToolError:
        raise
    except Exception as exc:
        raise ToolError("SOCRATA_UNAVAILABLE", str(exc)) from exc
    total = totals[0] if totals else {}
    amount_label = next((m.label for m in notes.metrics if m.field == notes.amount_field), "Amount")
    return {
        "dataset_id": notes.dataset_id,
        "title": display_title(notes.title),
        "amount_label": amount_label,
        "filters": {"ward": ward, "since": since, "until": until, "applicant": applicant},
        "order": order,
        "total_projects": int(_num(total.get("projects")) or 0),
        "total_amount": _num(total.get("amount")),
        "projects": [
            {
                "project": r.get("project_name"),
                "applicant": r.get("applicant_name"),
                "ward": r.get("ward"),
                "community_area": r.get("community_area"),
                "approved": (r.get("approved") or "")[:10] or None,
                "amount": _num(r.get("amount")),
                "total_project_cost": _num(r.get("total_project_cost")),
                "description": r.get("project_description"),
            }
            for r in rows
        ],
        "caveats": list(notes.caveats),
        "citation": f"City of Chicago Data Portal, {notes.title} ({notes.dataset_id}).",
    }


def get_trend_payload(
    services: Services,
    dataset_id: str,
    metric: str | None,
    geo_grain: str,
    geo_value: str | None,
    window: str,
    compare: str,
    from_: str | None = None,
    to: str | None = None,
) -> dict[str, Any]:
    notes = _notes_or_raise(services, dataset_id)
    resolved_metric = validate_metric(notes, metric)
    resolved_grain = validate_geo_grain(notes, geo_grain)
    if (from_ is None) != (to is None):
        raise ToolError("INVALID_WINDOW", "from and to are required together")
    if from_ is not None and to is not None:
        current = parse_date_range(from_, to)
        compare_window = shift_year(current)
    else:
        current, compare_window = parse_window(window, compare)
    result = _get_trend(
        services.client, services.store, notes, resolved_metric,
        resolved_grain, geo_value, current, compare_window,
        ttl_seconds=services.settings.cache_ttl_seconds,
    )

    partial = is_current_partial(current)
    dollar_value = (result.current or 0.0) if resolved_metric.agg == "sum" else 0.0
    totals = (
        ensure_budget_totals(services.client, services.store, services.watchlist)
        if resolved_metric.agg == "sum" and notes.budget_department
        else None
    )
    complete = last_complete(result.series, result.compare_series, current, compare_window)
    return {
        "dataset_id": result.dataset_id,
        "title": notes.title,
        "metric": result.metric_label,
        "geo_grain": result.geo_grain,
        "geo_value": result.geo_value,
        "window": {"start": current.start, "end": current.end},
        "series": result.series,
        "current": result.current,
        "compare_value": result.compare_value,
        "direction": result.direction,
        "pct_change": result.pct_change,
        "current_partial": partial,
        "last_complete": complete,
        "note": partial_note(partial, complete),
        "budget_context": budget_context(
            notes, resolved_metric, dollar_value, totals,
        ),
        "citation": f"City of Chicago Data Portal, {notes.title} ({notes.dataset_id}), retrieved via chicago-data-analyst.",
    }


def compare_datasets_payload(
    services: Services,
    dataset_a: str,
    dataset_b: str,
    geo_grain: str,
    geo_value: str | None,
    window: str,
) -> dict[str, Any]:
    notes_a = _notes_or_raise(services, dataset_a)
    notes_b = _notes_or_raise(services, dataset_b)
    assert_companions(notes_a, notes_b)

    result_a = get_trend_payload(services, dataset_a, None, geo_grain, geo_value, window, "yoy")
    result_b = get_trend_payload(services, dataset_b, None, geo_grain, geo_value, window, "yoy")

    by_period_a = {p["period"]: p["value"] for p in result_a["series"]}
    by_period_b = {p["period"]: p["value"] for p in result_b["series"]}
    joined = [
        {"period": p, "a": by_period_a.get(p), "b": by_period_b.get(p)}
        for p in sorted(set(by_period_a) | set(by_period_b))
    ]
    return {"a": result_a, "b": result_b, "joined": joined}


def chart_figure_payload(
    services: Services,
    dataset_id: str | None,
    dataset_a: str | None,
    dataset_b: str | None,
    metric: str | None,
    geo_grain: str,
    geo_value: str | None,
    window: str,
    kind: str,
    title: str,
    caption: str,
) -> dict[str, Any]:
    if dataset_id is None:
        raise ToolError(
            "INVALID_ARGUMENT",
            "chart_figure requires dataset_id (dataset_a/dataset_b comparison figures ship after "
            "the single-series path is verified)",
        )
    trend = get_trend_payload(services, dataset_id, metric, geo_grain, geo_value, window, "yoy")

    from chicago_data_analyst.core.models import QueryResult, WindowSpec

    result = QueryResult(
        dataset_id=trend["dataset_id"], metric_label=trend["metric"],
        geo_grain=trend["geo_grain"], geo_value=trend["geo_value"],
        window=WindowSpec(**trend["window"], grain="month"), series=trend["series"],
        current=trend["current"], compare_value=trend["compare_value"],
        direction=trend["direction"], pct_change=trend["pct_change"],
    )
    return _chart_figure(result, kind=kind, title=title, caption=caption)


def by_ward_payload(
    services: Services,
    dataset_id: str,
    metric: str | None,
    window: str,
    from_: str | None = None,
    to: str | None = None,
) -> dict[str, Any]:
    notes = _notes_or_raise(services, dataset_id)
    resolved_metric = validate_metric(notes, metric)
    if (from_ is None) != (to is None):
        raise ToolError("INVALID_WINDOW", "from and to must be given together")
    spec = parse_date_range(from_, to) if from_ is not None and to is not None else parse_single_window(window)
    result = get_by_ward(
        services.client, services.store, notes, resolved_metric, spec,
        ttl_seconds=services.settings.cache_ttl_seconds,
    )
    return {
        "dataset_id": result.dataset_id,
        "title": display_title(notes.title),
        "metric": result.metric_label,
        "grain": "ward",
        "window": {"start": spec.start, "end": spec.end},
        "rows": list(result.rows),
        "missing": list(result.missing),
        "citation": f"City of Chicago Data Portal, {notes.title} ({notes.dataset_id}).",
    }


INSTRUCTIONS = (
    "Chicago open data and City Council roll calls, straight from the sources: the City of Chicago Data "
    "Portal and the Office of the City Clerk's eLMS. Repeat a result's citation, and its caveats when it "
    "carries them; `describe_dataset` has a dataset's caveats. For trends, quote `last_complete` when `current_partial` is true. Council tools return the "
    "Clerk's record as published; they do not say what a vote meant or whose side it was on. Data is "
    "evidence, not advice."
)


def build_mcp_server(services: Services) -> MCPServer:
    server = MCPServer(name="chicago-data-analyst", instructions=INSTRUCTIONS)

    def list_categories() -> dict[str, Any]:
        """List every category/subcategory in the taxonomy, with watchlist dataset counts."""
        return list_categories_payload(services)

    def list_datasets(category: str, subcategory: str | None = None) -> dict[str, Any]:
        """List watchlist datasets under a category, optionally narrowed to one subcategory."""
        return list_datasets_payload(services, category, subcategory)

    def describe_dataset(dataset_id: str) -> dict[str, Any]:
        """Describe a watchlist dataset: metrics, geo fields, companions, caveats, citation."""
        return describe_dataset_payload(services, dataset_id)

    def search_dataset(query: str, limit: int = 10) -> dict[str, Any]:
        """Search the full Chicago Open Data portal (not just the watchlist) by keyword."""
        return search_dataset_payload(services, query, limit)

    def get_trend(
        dataset_id: str,
        metric: str | None = None,
        geo_grain: str = "citywide",
        geo_value: str | None = None,
        window: str = "12m",
        compare: str = "yoy",
    ) -> dict[str, Any]:
        """Get a time series for one watchlist dataset with a period-over-period comparison.
        When `current_partial` is true, quote `last_complete`."""
        return get_trend_payload(services, dataset_id, metric, geo_grain, geo_value, window, compare)

    def compare_datasets(
        dataset_a: str,
        dataset_b: str,
        geo_grain: str = "citywide",
        geo_value: str | None = None,
        window: str = "12m",
    ) -> dict[str, Any]:
        """Compare two companion watchlist datasets' trends over the same window."""
        return compare_datasets_payload(services, dataset_a, dataset_b, geo_grain, geo_value, window)

    def chart_figure(
        dataset_id: str | None = None,
        dataset_a: str | None = None,
        dataset_b: str | None = None,
        metric: str | None = None,
        geo_grain: str = "citywide",
        geo_value: str | None = None,
        window: str = "12m",
        kind: str = "auto",
        title: str = "",
        caption: str = "",
    ) -> dict[str, Any]:
        """Render a chart figure ({svg, spec, warnings}) for one watchlist dataset's trend."""
        return chart_figure_payload(
            services, dataset_id, dataset_a, dataset_b, metric, geo_grain, geo_value,
            window, kind, title, caption,
        )

    def list_projects(
        dataset_id: str,
        ward: str | None = None,
        since: str | None = None,
        until: str | None = None,
        applicant: str | None = None,
        order: str = "amount",
        limit: int = 25,
    ) -> dict[str, Any]:
        """List the recipients of a grant or incentive table (the Grants & Incentives datasets): project,
        applicant, ward, approval date, amount and total project cost, with the filtered count and dollar
        total. Filter by ward, by approval date (since/until, YYYY-MM-DD) or by a name fragment;
        order by "amount" (largest first) or "recent"."""
        return list_projects_payload(services, dataset_id, ward, since, until, applicant, order, limit)

    def search_legislation(
        query: str,
        on: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        """Search City Council legislation in the City Clerk's eLMS by keyword: record number, title,
        status, sponsor, introduction and final-action dates, and a link to the Clerk's page for each
        matter (up to 25). Dates are YYYY-MM-DD; `on` is one day, `since`/`until` are inclusive.
        Pass a record number to get_roll_call for the votes. The Clerk's search matches any word,
        newest first — pass `on` (the approval date) or `since`/`until` whenever you know a date."""
        return search_legislation_payload(services, query, on, since, until, limit)

    def get_roll_call(record: str, ward: int | str | None = None) -> dict[str, Any]:
        """Get every recorded roll call on one City Council matter, by Clerk record number (e.g.
        O2022-883) or matter id: date, body, action, the full tally and each member's vote with ward.
        Roll calls are listed newest first. Pass `ward` (1-50) to list only that ward's member; the
        tally stays whole. If `note` says some wards could not be looked up, ask again to
        fill them in. This is the Clerk's record as published — it does not say what a vote meant."""
        return get_roll_call_payload(services, record, ward)

    for fn in (
        list_categories, list_datasets, describe_dataset, search_dataset,
        get_trend, compare_datasets, chart_figure, list_projects,
        search_legislation, get_roll_call,
    ):
        server.add_tool(guarded(fn.__name__, fn), name=fn.__name__, description=fn.__doc__)

    return server
