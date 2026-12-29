from __future__ import annotations

import re

from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.models import DatasetNotes, Metric, WindowSpec


def _soql_literal(value: str) -> str:
    return value.replace("'", "''")


def geo_where(geo_grain: str, geo_value: str | None) -> str | None:
    """The geography clause the trend query filters by; None for citywide."""
    if geo_grain == "citywide":
        return None
    if geo_value is None:
        raise ToolError("INVALID_ARGUMENT", f"geo_value is required for geo_grain={geo_grain!r}")
    return f"{geo_grain} = '{_soql_literal(geo_value)}'"


def build_latest_soql(notes: DatasetNotes, geo_grain: str, geo_value: str | None) -> dict[str, str]:
    """The most recent value of the date field, for the same geography a trend query used."""
    if notes.date_field is None:
        raise ToolError("INVALID_ARGUMENT", f"{notes.dataset_id} has no date_field")
    params = {"$select": f"max({notes.date_field}) AS latest"}
    geo = geo_where(geo_grain, geo_value)
    if geo is not None:
        params["$where"] = geo
    return params


def build_soql(
    notes: DatasetNotes,
    metric: Metric,
    geo_grain: str,
    geo_value: str | None,
    window: WindowSpec,
) -> dict[str, str]:
    if notes.date_field is None:
        raise ToolError("INVALID_ARGUMENT", f"{notes.dataset_id} has no date_field; not queryable by window")

    trunc = "date_trunc_ym" if window.grain == "month" else "date_trunc_y"
    period_expr = f"{trunc}({notes.date_field})"
    value_expr = "count(*)" if metric.field is None else f"sum({metric.field})"
    select = f"{period_expr} AS period, {value_expr} AS value"

    where_parts = [
        f"{notes.date_field} >= '{window.start}T00:00:00'",
        f"{notes.date_field} < '{window.end}T00:00:00'",
    ]
    geo = geo_where(geo_grain, geo_value)
    if geo is not None:
        where_parts.append(geo)
    if metric.where:
        where_parts.append(f"({metric.where})")

    return {
        "$select": select,
        "$where": " AND ".join(where_parts),
        "$group": period_expr,
        "$order": period_expr,
        "$limit": "10000",
    }


def build_by_ward_soql(notes: DatasetNotes, metric: Metric, window: WindowSpec) -> dict[str, str]:
    """One grouped query for all wards — the by-ward endpoint's whole cost is this one call."""
    if notes.date_field is None:
        raise ToolError("INVALID_ARGUMENT", f"{notes.dataset_id} has no date_field; not queryable by window")
    if "ward" not in notes.geo_fields:
        raise ToolError(
            "INVALID_GEO_GRAIN", f"{notes.dataset_id} has no 'ward' column",
            detail={"allowed": ["citywide", *notes.geo_fields]},
        )
    value_expr = "count(*)" if metric.field is None else f"sum({metric.field})"
    select = f"ward, {value_expr} AS value"
    if metric.field is not None and metric.detail_fields:
        select += f", max({metric.field}) AS largest"
    return {
        "$select": select,
        "$where": _ward_window_where(notes, metric, window),
        "$group": "ward",
        "$limit": "100",
    }


def _ward_window_where(notes: DatasetNotes, metric: Metric, window: WindowSpec) -> str:
    where = (
        f"{notes.date_field} >= '{window.start}T00:00:00' AND "
        f"{notes.date_field} < '{window.end}T00:00:00' AND ward IS NOT NULL"
    )
    return f"{where} AND ({metric.where})" if metric.where else where


def build_zip_wards_soql(notes: DatasetNotes, metric: Metric, zip_code: str, window: WindowSpec) -> dict[str, str]:
    """One ZIP code's records counted by ward, over the window, filtered as `metric` is."""
    return {
        "$select": "ward, count(*) AS value",
        "$where": f"zip_code = '{_soql_literal(zip_code)}' AND {_ward_window_where(notes, metric, window)}",
        "$group": "ward",
        "$limit": "100",
    }


# Room for several records tied at a ward's largest amount.
LARGEST_RECORDS_LIMIT = 1000


def build_largest_records_soql(
    notes: DatasetNotes, metric: Metric, window: WindowSpec, largest: tuple[tuple[str, float], ...],
) -> dict[str, str]:
    """The records behind each (ward, largest amount) pair, with the columns that name them."""
    if metric.field is None or not metric.detail_fields or notes.date_field is None or not largest:
        raise ToolError("INVALID_ARGUMENT", f"{metric.label!r} has no record detail")
    columns = dict.fromkeys((*metric.detail_fields, *(column for _, column in metric.record_columns)))
    pairs = " OR ".join(
        f"(ward = '{_soql_literal(ward)}' AND {metric.field} = {amount!r})" for ward, amount in largest
    )
    return {
        "$select": f"ward, {metric.field} AS amount, {', '.join(columns)}",
        "$where": f"{_ward_window_where(notes, metric, window)} AND ({pairs})",
        "$order": f"{metric.field} DESC",
        "$limit": str(LARGEST_RECORDS_LIMIT),
    }


def build_undated_soql(notes: DatasetNotes) -> dict[str, str]:
    """How many of a project table's records carry no date, and their dollars."""
    if notes.amount_field is None or notes.date_field is None:
        raise ToolError("INVALID_ARGUMENT", f"{notes.dataset_id} is not a project-level table")
    return {
        "$select": f"count(*) AS records, sum({notes.amount_field}) AS amount",
        "$where": f"{notes.date_field} IS NULL",
    }


_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
PROJECT_ORDERS = ("amount", "recent")
MAX_PROJECTS = 100


def build_projects_soql(
    notes: DatasetNotes,
    ward: str | None = None,
    since: str | None = None,
    until: str | None = None,
    applicant: str | None = None,
    order: str = "amount",
    limit: int = 25,
) -> dict[str, str]:
    """Row-level recipients of a project table (one with `amount_field`), largest or newest first."""
    if notes.amount_field is None or notes.date_field is None:
        raise ToolError(
            "INVALID_ARGUMENT", f"{notes.dataset_id} is not a project-level table; use get_trend",
        )
    if order not in PROJECT_ORDERS:
        raise ToolError("INVALID_ARGUMENT", f"order must be one of {list(PROJECT_ORDERS)}")
    where_parts: list[str] = []
    if ward is not None:
        if not ward.isdigit():
            raise ToolError("INVALID_ARGUMENT", "ward must be a number")
        where_parts.append(f"ward = '{ward}'")
    for name, value, op in (("since", since, ">="), ("until", until, "<")):
        if value is None:
            continue
        if not _ISO_DATE.match(value):
            raise ToolError("INVALID_WINDOW", f"{name} must be YYYY-MM-DD")
        where_parts.append(f"{notes.date_field} {op} '{value}T00:00:00'")
    if applicant:
        needle = _soql_literal(applicant.strip().upper()).replace("%", "").replace("_", " ")
        where_parts.append(
            f"(upper(applicant_name) like '%{needle}%' OR upper(project_name) like '%{needle}%')"
        )
    params = {
        "$select": (
            "project_name, applicant_name, ward, community_area, "
            f"{notes.date_field} AS approved, {notes.amount_field} AS amount, "
            "total_project_cost, project_description"
        ),
        "$order": (
            f"{notes.amount_field} DESC NULL LAST" if order == "amount"
            else f"{notes.date_field} DESC NULL LAST"
        ),
        "$limit": str(max(1, min(int(limit), MAX_PROJECTS))),
    }
    if where_parts:
        params["$where"] = " AND ".join(where_parts)
    return params


def build_projects_total_soql(notes: DatasetNotes, where: str | None) -> dict[str, str]:
    params = {"$select": f"count(*) AS projects, sum({notes.amount_field}) AS amount"}
    if where:
        params["$where"] = where
    return params
