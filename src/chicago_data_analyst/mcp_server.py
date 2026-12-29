from __future__ import annotations

import functools
import math
import re as _re
import time
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError as SdkToolError
from mcp.server.mcpserver.exceptions import UnexpectedToolError
from mcp.types import CallToolResult, InputRequiredResult, ToolAnnotations
from pydantic import Field, WithJsonSchema

from chicago_data_analyst.core.arguments import count_arg, geo_arg, ward_arg
from chicago_data_analyst.core.budget import budget_context, ensure_budget_totals
from chicago_data_analyst.core.budgets import get_budget_payload
from chicago_data_analyst.core.charts import chart_figure as _chart_figure
from chicago_data_analyst.core.clerk import ClerkError, ClerkNotFound
from chicago_data_analyst.core.council_tools import get_roll_call_payload, search_legislation_payload
from chicago_data_analyst.core.errors import SocrataUnavailable, ToolError
from chicago_data_analyst.core.logging_ import log
from chicago_data_analyst.core.map_page import map_file_name, map_page, open_in_browser, save_map_page
from chicago_data_analyst.core.models import ByWardResult, DatasetNotes, Metric, WindowSpec
from chicago_data_analyst.core.population import (
    PER_CAPITA,
    PER_CAPITA_SUFFIX,
    POPULATION_CITATION,
    WARD_IDS,
    load_ward_population,
    parse_scale,
    scale_values,
)
from chicago_data_analyst.core.query import (
    THROUGH_NOTE,
    complete_periods,
    covered_window,
    get_by_ward,
    is_current_partial,
    largest_records,
    last_complete,
    latest_date,
    partial_note,
    partial_periods,
    undated_totals,
    zip_ward_counts,
)
from chicago_data_analyst.core.query import get_trend as _get_trend
from chicago_data_analyst.core.services import Services
from chicago_data_analyst.core.soql import build_projects_soql, build_projects_total_soql
from chicago_data_analyst.core.taxonomy import list_categories as _list_categories
from chicago_data_analyst.core.taxonomy import list_datasets as _list_datasets
from chicago_data_analyst.core.view_link import ward_view_url
from chicago_data_analyst.core.ward_map import (
    HEIGHT,
    WIDTH,
    WardShapes,
    load_ward_shapes,
    map_era_warning,
    missing_wards_warning,
    render_ward_map,
)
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


def _elapsed_ms(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


def log_tool_call(tool: str, status: str, start: float) -> None:
    """The one line a tool call leaves: which tool, how it ended, how long it took. Never an
    argument value, nor anything else derived from the request."""
    log("INFO", "tool call", tool=tool, status=status, duration_ms=_elapsed_ms(start))


# Set by `_Server.call_tool` around a call: `guarded` records the tool's status there and the server
# logs the call once it has finished (output conversion included). Called any other way, `guarded`
# logs the call itself.
_CALL_STATUS: ContextVar[dict[str, str] | None] = ContextVar("tool_call_status", default=None)
_UNAVAILABLE = frozenset({"SOCRATA_UNAVAILABLE", "CLERK_UNAVAILABLE"})
_NON_WORD = _re.compile(r"\W")  # "<lambda>" -> "_lambda_": a crash site stays module:function:line


def _crash_site(exc: BaseException) -> str:
    """`module:function:line` of the innermost traceback frame in this package: where a crash
    happened, without its text, its file contents or its locals."""
    site = "unknown"
    tb = exc.__traceback__
    while tb is not None:
        module = tb.tb_frame.f_globals.get("__name__")
        if isinstance(module, str) and (module == __package__ or module.startswith(f"{__package__}.")):
            site = f"{module}:{_NON_WORD.sub('_', tb.tb_frame.f_code.co_name)}:{tb.tb_lineno}"
        tb = tb.tb_next
    return site


def _log_upstream_failure(error: ToolError) -> None:
    """For a tool error the portal or the Clerk caused, one line with the upstream's HTTP status and
    a fixed failure kind: no URL, no parameters, no upstream text."""
    if error.code not in _UNAVAILABLE:
        return
    seen: BaseException | None = error
    while seen is not None:
        if isinstance(seen, SocrataUnavailable):
            source = "portal"
            break
        if isinstance(seen, ClerkError) and not isinstance(seen, ClerkNotFound):
            source = "clerk"
            break
        seen = seen.__cause__ or seen.__context__
    else:
        return
    status = seen.status if isinstance(seen.status, int) else None
    kind = seen.kind if isinstance(seen.kind, str) and seen.kind.isidentifier() else None
    log("WARNING", "upstream error", source=source, status=status, kind=kind)


def guarded(name: str, fn: Any) -> Any:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            result: dict[str, Any] = fn(*args, **kwargs)
            status = "ok"
        except ToolError as e:
            _log_upstream_failure(e)
            result, status = e.to_dict(), e.code
        except Exception as exc:  # noqa: BLE001 — tools never raise to the client
            # The class name and place only: an exception's text can carry a URL, parameters or the
            # user's words.
            log("ERROR", "tool crashed", tool=name, error=type(exc).__name__, where=_crash_site(exc))
            result, status = ToolError("INTERNAL", "internal error").to_dict(), "INTERNAL"
        holder = _CALL_STATUS.get()
        if holder is None:
            log_tool_call(name, status, start)
        else:
            holder["status"] = status
        return result

    return wrapper


UNKNOWN_TOOL = "(unknown)"


class _Server(MCPServer):
    """`MCPServer` that logs each call once it has finished: the status `guarded` recorded, or
    `INVALID_ARGUMENT` when the arguments fail validation, `UNKNOWN_TOOL` (as tool `UNKNOWN_TOOL`,
    since that name is the caller's text) for a name it does not have, and `INTERNAL` when the
    tool's result fails the SDK's output conversion."""

    tool_names: frozenset[str] = frozenset()

    async def call_tool(
        self, name: str, arguments: dict[str, Any], context: Context[Any, Any] | None = None,
    ) -> CallToolResult | InputRequiredResult:
        start = time.perf_counter()
        holder: dict[str, str] = {}
        token = _CALL_STATUS.set(holder)
        known = name in self.tool_names
        status = "INTERNAL"
        try:
            result = await super().call_tool(name, arguments, context)
            status = holder.get("status", "ok")
            return result
        except UnexpectedToolError:
            raise
        except SdkToolError:
            status = "INVALID_ARGUMENT" if known else "UNKNOWN_TOOL"
            raise
        finally:
            _CALL_STATUS.reset(token)
            log_tool_call(name if known else UNKNOWN_TOOL, status, start)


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


SEE_ALSO_PROJECTS = "For the recipients, amounts and totals, call list_projects with this dataset_id."
NO_ROWS_NOTE = "No rows in this window."


def _see_also(notes: DatasetNotes) -> str | None:
    """Points a project table (one with `amount_field`) at list_projects; None for any other table."""
    return SEE_ALSO_PROJECTS if notes.amount_field is not None else None


def _empty_projects_note(
    services: Services, notes: DatasetNotes, geo_grain: str, geo_value: str | None, window_start: str,
) -> str:
    """Why a project table's trend window is empty, from the latest approval on file for the same
    geography. One cheap, cached portal query, made only for an empty window; any failure falls back
    to a plain note."""
    try:
        latest = latest_date(
            services.client, services.store, notes, geo_grain, geo_value,
            ttl_seconds=services.settings.cache_ttl_seconds,
        )
    except Exception as exc:  # noqa: BLE001 — the note is a courtesy; the trend itself stands
        log("WARNING", "latest approval lookup failed", error=type(exc).__name__)
        return NO_ROWS_NOTE
    citywide = geo_grain == "citywide"
    place = "this table" if citywide else f"{geo_grain.replace('_', ' ')} {geo_value} in this table"
    if latest is None:
        if citywide:
            return "No projects on file in this table."
        return (
            f"No projects on file for {place}. Call list_projects without a "
            f"{geo_grain.replace('_', ' ')} to see the table's projects."
        )
    if latest < window_start:
        return (
            f"No projects in this window. The most recent approval on file for {place} is {latest}; "
            "pass an earlier range, or use list_projects."
        )
    return (
        f"No projects matched this window (the most recent approval on file for {place} is {latest}). "
        "Use list_projects for the recipients and dates."
    )


FIRST_PARTIAL_NOTE = (
    "The first point ({period}) covers only {from} to {through}, not a whole period; "
    "`partial_periods` lists every clipped point. For the change over the window, quote `complete_periods`."
)
UNDATED_NOTE = (
    "{records} records in this table (${amount:,.0f}) carry no date, so a dated range leaves them out."
)


def _undated_note(services: Services, notes: DatasetNotes) -> str | None:
    """For a project table: how much of it has no date and so falls outside every window. A
    courtesy: a portal failure here gives no note and never fails the result."""
    if notes.amount_field is None or notes.date_field is None:
        return None
    try:
        records, amount = undated_totals(
            services.client, services.store, notes, ttl_seconds=services.settings.cache_ttl_seconds,
        )
    except Exception as exc:  # noqa: BLE001 — the note is a courtesy; the result itself stands
        log("WARNING", "undated count failed", dataset_id=notes.dataset_id, error=type(exc).__name__)
        return None
    return UNDATED_NOTE.format(records=records, amount=amount) if records > 0 else None


# One record at or above this share of a ward's total is named in `concentration`.
CONCENTRATION_SHARE = 0.25
CONCENTRATION_WARNING = (
    "In ward{s} {wards} a single record is a quarter or more of the ward's total; `concentration` "
    "names each one. Totals are as the City reported them: nothing is removed or capped."
)
PER_CAPITA_WARNING = (
    "Per-resident rates divide by the people who live in a ward. Wards with few residents and many "
    "workers or visitors (downtown, and the O'Hare ward) read high for that reason."
)


def _record_name(row: dict[str, Any], fields: tuple[str, ...]) -> str:
    """`street_number street_direction street_name` run together, other columns after a comma."""
    street = " ".join(str(row[f]).strip() for f in fields if f.startswith("street_") and row.get(f))
    rest = [str(row[f]).strip() for f in fields if not f.startswith("street_") and row.get(f)]
    return ", ".join([street, *rest] if street else rest)


WORK_DESCRIPTION_LIMIT = 200


def _clip(text: str, limit: int = WORK_DESCRIPTION_LIMIT) -> str:
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _largest_record_details(
    services: Services, notes: DatasetNotes, metric: Metric, spec: WindowSpec, result: ByWardResult,
) -> dict[str, dict[str, Any]]:
    """Ward -> the record behind its largest amount: `record` (its name) and one key per
    `record_columns`. A courtesy: if the portal does not answer, it is empty and the amounts stand."""
    if not result.largest:
        return {}
    largest = dict(result.largest)
    details: dict[str, dict[str, Any]] = {}
    try:
        records = largest_records(
            services.client, services.store, notes, metric, spec, result.largest,
            ttl_seconds=services.settings.cache_ttl_seconds,
        )
        for row in records:
            try:
                ward, amount = str(int(str(row.get("ward")).strip())), float(row["amount"])
            except (KeyError, TypeError, ValueError):
                continue
            if largest.get(ward) != amount or ward in details:
                continue
            details[ward] = {
                "record": _record_name(row, metric.detail_fields) or None,
                **{
                    key: _clip(str(row[column]).strip()) if row.get(column) else None
                    for key, column in metric.record_columns
                },
            }
    except Exception as exc:  # noqa: BLE001 — the name is a courtesy; the figures stand without it
        log("WARNING", "largest-record lookup failed", dataset_id=notes.dataset_id, error=type(exc).__name__)
    return details


def _concentration(
    metric: Metric, result: ByWardResult, details: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Wards where one record is `CONCENTRATION_SHARE` or more of the total, largest share first,
    each with that record's amount, share, name and `record_columns` (null when not looked up)."""
    totals = {r["ward"]: r["value"] for r in result.rows}
    flagged = [
        (ward, amount, amount / totals[ward])
        for ward, amount in result.largest
        if totals.get(ward, 0) > 0 and amount / totals[ward] >= CONCENTRATION_SHARE
    ]
    flagged.sort(key=lambda f: (-f[2], int(f[0])))
    unknown = dict.fromkeys(("record", *(key for key, _ in metric.record_columns)))
    return [
        {"ward": ward, "amount": amount, "share": round(share, 3), **details.get(ward, unknown)}
        for ward, amount, share in flagged
    ]


def _data_through(services: Services, notes: DatasetNotes) -> str | None:
    """The date of the table's newest record, citywide (one cheap portal query, cached like a trend).
    None for a project table, whose empty months are real, and when the lookup fails: the trend
    itself stands either way."""
    if notes.amount_field is not None or notes.date_field is None:
        return None
    try:
        return latest_date(
            services.client, services.store, notes, ttl_seconds=services.settings.cache_ttl_seconds,
        )
    except Exception as exc:  # noqa: BLE001 — a courtesy lookup; never fails the trend
        log("WARNING", "latest record lookup failed", error=type(exc).__name__)
        return None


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
        "see_also": _see_also(notes),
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
        "note": _undated_note(services, notes) if since or until else None,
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

    # Months after the table's newest record are not published yet, so they are not complete.
    data_through = _data_through(services, notes)
    covered = covered_window(current, data_through)
    lagging = covered is not current
    partial = is_current_partial(current) or is_current_partial(covered)
    dollar_value = (result.current or 0.0) if resolved_metric.agg == "sum" else 0.0
    totals = (
        ensure_budget_totals(services.client, services.store, services.watchlist)
        if resolved_metric.agg == "sum" and notes.budget_department
        else None
    )
    complete = last_complete(result.series, result.compare_series, covered, compare_window)
    note = partial_note(partial, complete)
    if lagging and note is not None:
        note = f"{THROUGH_NOTE.format(latest=data_through)} {note}"
    if notes.amount_field is not None and not result.series:
        empty = _empty_projects_note(services, notes, resolved_grain, geo_value, current.start)
        note = empty if note is None else f"{empty} {note}"
    undated = _undated_note(services, notes)
    if undated is not None:
        note = undated if note is None else f"{note} {undated}"
    clipped = partial_periods(covered)
    if clipped and len(result.series) > 1 and result.series[0]["period"] == clipped[0]["period"]:
        first = FIRST_PARTIAL_NOTE.format(**clipped[0])
        note = first if note is None else f"{first} {note}"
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
        "complete_periods": complete_periods(result.series, result.compare_series, covered, compare_window),
        "partial_periods": clipped,
        "data_through": data_through,
        "note": note,
        "budget_context": budget_context(
            notes, resolved_metric, dollar_value, totals,
        ),
        "citation": f"City of Chicago Data Portal, {notes.title} ({notes.dataset_id}), retrieved via chicago-data-analyst.",
        "see_also": _see_also(notes),
        "caveats": list(notes.caveats),
    }


def compare_datasets_payload(
    services: Services,
    dataset_a: str,
    dataset_b: str,
    geo_grain: str,
    geo_value: str | None,
    window: str,
    metric_a: str | None = None,
    metric_b: str | None = None,
) -> dict[str, Any]:
    notes_a = _notes_or_raise(services, dataset_a)
    notes_b = _notes_or_raise(services, dataset_b)
    assert_companions(notes_a, notes_b)

    validate_geo_grain(notes_a, geo_grain)
    validate_geo_grain(notes_b, geo_grain)
    for name, notes, metric in (("metric_a", notes_a, metric_a), ("metric_b", notes_b, metric_b)):
        try:
            validate_metric(notes, metric)
        except ToolError as exc:
            # The same refusal, said in this tool's own parameter names.
            raise ToolError(exc.code, f"`{name}`: {exc.message}", detail=exc.detail) from exc

    result_a = get_trend_payload(services, dataset_a, metric_a, geo_grain, geo_value, window, "yoy")
    result_b = get_trend_payload(services, dataset_b, metric_b, geo_grain, geo_value, window, "yoy")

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
    labelled: bool = False,
) -> dict[str, Any]:
    if dataset_id is None:
        raise ToolError(
            "INVALID_ARGUMENT",
            "chart_figure requires dataset_id (dataset_a/dataset_b comparison figures ship after "
            "the single-series path is verified)",
        )
    trend = get_trend_payload(services, dataset_id, metric, geo_grain, geo_value, window, "yoy")

    from chicago_data_analyst.core.models import QueryResult

    result = QueryResult(
        dataset_id=trend["dataset_id"], metric_label=trend["metric"],
        geo_grain=trend["geo_grain"], geo_value=trend["geo_value"],
        window=WindowSpec(**trend["window"], grain="month"), series=trend["series"],
        current=trend["current"], compare_value=trend["compare_value"],
        direction=trend["direction"], pct_change=trend["pct_change"],
    )
    if not labelled:
        return _chart_figure(result, kind=kind, title=title, caption=caption)
    place = "" if geo_grain == "citywide" else f" ({geo_grain.replace('_', ' ')} {geo_value})"
    heading = title or f"{display_title(trend['title'])}: {trend['metric']}{place}"
    return _chart_figure(
        result, kind=kind, title=title, caption=caption, heading=heading, partial=trend["partial_periods"],
    )


def _record_columns_of(metric: Metric, detail: dict[str, Any] | None) -> dict[str, Any] | None:
    """A row's `largest_record`: the `record_columns` values alone; None when not looked up."""
    return None if detail is None else {key: detail[key] for key, _ in metric.record_columns}


def by_ward_payload(
    services: Services,
    dataset_id: str,
    metric: str | None,
    window: str,
    from_: str | None = None,
    to: str | None = None,
    scale: str = "total",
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
    citation = f"City of Chicago Data Portal, {notes.title} ({notes.dataset_id})."
    scale = parse_scale(scale)
    totals = {r["ward"]: r["value"] for r in result.rows}
    shares = {w: round(a / totals[w], 3) for w, a in result.largest if totals.get(w, 0) > 0}
    details = _largest_record_details(services, notes, resolved_metric, spec, result)
    if scale == PER_CAPITA:
        scaled = scale_values(totals, scale, _ward_population())
        rows = [
            {"ward": w, "value": scaled[w], **({"largest_share": shares[w]} if w in shares else {})}
            for w in WARD_IDS if w in scaled
        ]
        missing = [w for w in WARD_IDS if w not in scaled]
        metric_label = f"{result.metric_label} {PER_CAPITA_SUFFIX}"
        citation = f"{citation} {POPULATION_CITATION}"
    else:
        largest = dict(result.largest)
        rows = [
            {**r, **({
                "largest": largest[r["ward"]], "largest_share": shares[r["ward"]],
                "largest_record": _record_columns_of(resolved_metric, details.get(r["ward"])),
            } if r["ward"] in shares else {})}
            for r in result.rows
        ]
        missing = list(result.missing)
        metric_label = result.metric_label
    return {
        "dataset_id": result.dataset_id,
        "title": display_title(notes.title),
        "metric": metric_label,
        "grain": "ward",
        "window": {"start": spec.start, "end": spec.end},
        "rows": rows,
        "missing": missing,
        "citation": citation,
        "caveats": list(notes.caveats),
        "concentration": _concentration(resolved_metric, result, details),
    }


# 311 records carry both a ZIP code and a ward, so they give the split.
ZIP_DATASET_ID = "v6vf-nfxy"
_ZIP_RE = _re.compile(r"[0-9]{5}")
ZIP_NOTE = (
    "Shares are shares of 311 requests (duplicates and information-only calls left out) that carry "
    "both this ZIP code and a ward, not of area or residents. A ward under 1% may be boundary noise: "
    "a mistyped ZIP code or an address on the edge."
)
ZIP_EMPTY_NOTE = "No 311 requests carry this ZIP code and a ward in the window; check that it is a Chicago ZIP code."


def get_zip_wards_payload(services: Services, zip_code: Any) -> dict[str, Any]:
    """Which wards a ZIP code falls in, by each ward's share of its 311 requests over 12 months."""
    text = str(zip_code).strip() if isinstance(zip_code, int | str) and not isinstance(zip_code, bool) else ""
    if not _ZIP_RE.fullmatch(text):
        raise ToolError("INVALID_ARGUMENT", "`zip` must be a five-digit ZIP code, e.g. 60608.")
    notes = _notes_or_raise(services, ZIP_DATASET_ID)
    window = parse_single_window("12m")
    counts = zip_ward_counts(
        services.client, services.store, notes, validate_metric(notes, None), text, window,
        ttl_seconds=services.settings.cache_ttl_seconds,
    )
    total = sum(counts.values())
    return {
        "zip_code": text,
        "window": {"start": window.start, "end": window.end},
        "total_requests": total,
        "wards": [
            {"ward": ward, "requests": n, "share": round(n / total, 3), "under_1_percent": n / total < 0.01}
            for ward, n in sorted(counts.items(), key=lambda kv: (-kv[1], int(kv[0])))
        ],
        "note": ZIP_NOTE if total else f"{ZIP_EMPTY_NOTE} {ZIP_NOTE}",
        "data_through": _data_through(services, notes),
        "citation": f"City of Chicago Data Portal, {notes.title} ({notes.dataset_id}).",
    }


TOTALS_NOTE = "Totals for each ward, not per-resident rates."
PER_CAPITA_NOTE = "Per 1,000 residents, not ward totals."


def scale_arg(value: Any) -> str:
    """`scale` as a tool caller sends it: "per-capita" and "Per Capita" mean "per_capita"; anything
    that is neither scale is refused, because answering a misspelt per-capita request with totals
    reads as an answer to the question asked."""
    text = str(value).strip().lower().replace("-", "_").replace(" ", "_") if value is not None else "total"
    if text in ("", "total", "totals"):
        return "total"
    if text == PER_CAPITA:
        return PER_CAPITA
    raise ToolError("INVALID_ARGUMENT", f'`scale` must be "total" or "per_capita", not {value!r}.')


def default_metric_warning(notes: DatasetNotes) -> str:
    first, *others = (m.label for m in notes.metrics)
    return (
        f"No metric was given, so this shows {first!r}. This dataset also has "
        f"{', '.join(repr(o) for o in others)}: pass `metric` to choose."
    )


def _ward_values(
    services: Services, dataset_id: str, metric: str | None, since: str | None, until: str | None,
    scale: str = "total",
) -> tuple[DatasetNotes, dict[str, Any], list[str]]:
    """The by-ward payload for the ward tools, and any warning about how it was chosen: ward datasets
    only, `since`/`until` together or neither (neither = the last 12 months, the hosted by-ward
    route's default). With no `metric` on a dataset that has several, the first one declared is used
    and a warning says so (the hosted route still refuses, as it always has). `scale="per_capita"`
    returns values per 1,000 residents."""
    notes = _notes_or_raise(services, dataset_id)
    if "ward" not in notes.geo_fields:
        raise ToolError(
            "INVALID_GEO_GRAIN",
            f"{dataset_id} has no ward column, so it has no values by ward (its geographies: "
            f"{', '.join(notes.geo_fields) or 'none'})",
            detail={"allowed": ["citywide", *notes.geo_fields]},
        )
    if (since is None) != (until is None):
        raise ToolError("INVALID_WINDOW", "since and until must be given together")
    scale = scale_arg(scale)
    chosen: list[str] = []
    if metric is None and len(notes.metrics) > 1:
        metric = notes.metrics[0].label
        chosen = [default_metric_warning(notes)]
    return notes, by_ward_payload(services, dataset_id, metric, "12m", since, until, scale), chosen


RANKED = 5


def ward_rankings(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The five highest and five lowest wards by value, already sorted; ties go to the lower ward
    number. Only wards with a value are ranked, so a missing ward is never in `bottom`."""
    def by(sign: int) -> list[dict[str, Any]]:
        ordered = sorted(rows, key=lambda r: (sign * r["value"], int(r["ward"])))
        return [{"ward": r["ward"], "value": r["value"]} for r in ordered[:RANKED]]

    return {"top": by(-1), "bottom": by(1)}


def _concentration_warning(concentration: list[dict[str, Any]]) -> str | None:
    if not concentration:
        return None
    wards = sorted((c["ward"] for c in concentration), key=int)
    return CONCENTRATION_WARNING.format(s="" if len(wards) == 1 else "s", wards=", ".join(wards))


def get_by_ward_payload(
    services: Services,
    dataset_id: str,
    metric: str | None = None,
    since: str | None = None,
    until: str | None = None,
    scale: str = "total",
) -> dict[str, Any]:
    notes, payload, chosen = _ward_values(services, dataset_id, metric, since, until, scale)
    warnings = chosen + [
        w for w in (
            map_era_warning(payload["window"]["start"]), missing_wards_warning(payload["missing"]),
            _concentration_warning(payload["concentration"]),
            PER_CAPITA_WARNING if scale_arg(scale) == PER_CAPITA else None,
            _undated_note(services, notes),
        )
        if w is not None
    ]
    return {
        **payload, "caveats": list(notes.caveats), "warnings": warnings, **ward_rankings(payload["rows"]),
        "data_through": _data_through(services, notes),
        "view_url": _view_url(services, payload, scale, "get_by_ward"),
    }


def _view_url(services: Services, payload: dict[str, Any], scale: str, tool: str) -> str | None:
    """A link to the hosted page showing these by-ward values, when this server has one for them."""
    return ward_view_url(
        services.settings.view_link_base, payload["dataset_id"],
        payload["metric"].removesuffix(f" {PER_CAPITA_SUFFIX}"),
        payload["window"]["start"], payload["window"]["end"], scale_arg(scale), tool,
    )


@functools.cache
def _ward_shapes() -> WardShapes:
    return load_ward_shapes()


MAP_HINT = "Show this map to the user: put the `svg` value, unchanged, in an SVG artifact."
MAP_HINT_WITH_FILE = (
    f"{MAP_HINT} If you cannot, give them the `file_url`, or call again with open=true to open it in "
    "their browser."
)
MAP_HINT_WITH_LINK = (
    "Give the user the `view_url` link: it opens this map as an interactive page. To show it in the "
    "chat as well, put the `svg` value, unchanged, in an SVG artifact."
)
SVG_NS = "http://www.w3.org/2000/svg"


def standalone_svg(svg: str) -> str:
    """The SVG with the SVG namespace on its root element, so it renders as a file or an artifact on
    its own (a page that inlines it does not need it, which is why /v1's figure omits it)."""
    root_tag = svg[: svg.find(">") + 1]
    if not svg.startswith("<svg") or "xmlns=" in root_tag:
        return svg
    return f'<svg xmlns="{SVG_NS}"{svg[len("<svg"):]}'


CHART_HINT = "Show this chart to the user: put the `svg` value, unchanged, in an SVG artifact."


@functools.cache
def _ward_population() -> dict[str, int]:
    return load_ward_population()


def ward_map_payload(
    services: Services,
    dataset_id: str,
    metric: str | None = None,
    since: str | None = None,
    until: str | None = None,
    title: str = "",
    scale: str = "total",
    open_: bool = False,
    opener: Callable[[str], bool] = open_in_browser,
) -> dict[str, Any]:
    """The map, `display_hint` first and `svg` last. In the local install (`services.maps_dir` set)
    the map is also saved as a page (`saved_to`, `file_url`) and, with `open_`, opened in the user's
    browser (`opened`); a failure there only adds a warning."""
    map_notes, payload, chosen = _ward_values(services, dataset_id, metric, since, until, scale)
    scale = scale_arg(scale)
    caption_note = PER_CAPITA_NOTE if scale == PER_CAPITA else TOTALS_NOTE
    shown_title = title or f"{payload['title']}: {payload['metric']} by ward"
    figure = render_ward_map(
        {r["ward"]: r["value"] for r in payload["rows"]},
        _ward_shapes(),
        title=shown_title,
        metric_label=payload["metric"],
        window=payload["window"],
        dataset_id=payload["dataset_id"],
        citation=payload["citation"],
        note=caption_note,
    )
    era = map_era_warning(payload["window"]["start"])
    warnings = chosen + ([era] if era else []) + figure["warnings"] + [
        w for w in (
            _concentration_warning(payload["concentration"]),
            PER_CAPITA_WARNING if scale == PER_CAPITA else None,
        )
        if w is not None
    ]
    spec = {
        **figure["spec"], **ward_rankings(payload["rows"]), "data_through": _data_through(services, map_notes),
    }
    if payload["concentration"]:
        spec["concentration"] = payload["concentration"]

    saved: dict[str, Any] = {}
    if services.maps_dir is not None:
        name = map_file_name(payload["dataset_id"], payload["metric"], payload["window"])
        try:
            path = save_map_page(services.maps_dir, name, map_page(figure["svg"], shown_title, WIDTH, HEIGHT))
        except (OSError, ValueError) as exc:
            log("WARNING", "ward map not saved", error=type(exc).__name__)
            warnings.append("The map could not be saved as a file; show it from `svg`.")
        else:
            saved = {"saved_to": str(path), "file_url": path.as_uri(), "opened": False}
            if open_:
                try:
                    saved["opened"] = bool(opener(saved["file_url"]))
                except Exception as exc:  # noqa: BLE001 — opening is a convenience; never fail the map
                    log("WARNING", "ward map not opened", error=type(exc).__name__)
                if not saved["opened"]:
                    warnings.append("The map could not be opened in a browser; give the user `file_url`.")
    if open_ and services.maps_dir is None:
        warnings.append("No file was saved, so nothing was opened; open=true works only in the local install.")
    view_url = _view_url(services, payload, scale, "ward_map")
    return {
        "display_hint": MAP_HINT_WITH_LINK if view_url else MAP_HINT_WITH_FILE if saved else MAP_HINT,
        **({"view_url": view_url} if view_url else {}),
        "spec": spec,
        "warnings": warnings,
        **saved,
        "svg": figure["svg"],
    }


def paint_ward_map_payload(
    values: Mapping[str, Any],
    title: str,
    metric_label: str = "",
    caption: str = "",
) -> dict[str, Any]:
    """Paint the 50-ward choropleth from caller-supplied `{ward: value}` — the path for numbers you
    filtered through the MCP yourself (grant dollars by ward, a custom blend). Validates wards 1-50
    and finite values, then renders the same figure as `ward_map` ({svg, spec, warnings})."""
    if not values:
        raise ToolError("INVALID_ARGUMENT", "values is empty: pass at least one ward's value")
    if not title.strip():
        raise ToolError("INVALID_ARGUMENT", "`title` is empty: say what the map shows")
    cleaned: dict[str, float] = {}
    for ward, raw in values.items():
        key = ward_arg(ward)  # normalises 27, "027", 27.0 -> "27" and refuses wards past 50
        if key not in WARD_IDS:
            raise ToolError("INVALID_ARGUMENT", f"not a Chicago ward (expected '1'..'50'): {ward!r}")
        try:
            num = float(raw)
        except (TypeError, ValueError) as exc:
            raise ToolError("INVALID_ARGUMENT", f"ward {key}: value is not a number: {raw!r}") from exc
        if isinstance(raw, bool) or not math.isfinite(num):
            raise ToolError("INVALID_ARGUMENT", f"ward {key}: value must be a finite number")
        if key in cleaned:
            raise ToolError("INVALID_ARGUMENT", f"ward {key} is given more than once")
        cleaned[key] = num
    return render_ward_map(
        cleaned,
        _ward_shapes(),
        title=title,
        metric_label=metric_label or title,
        window={"start": "", "end": ""},
        dataset_id="custom",
        citation=caption,
    )


INSTRUCTIONS = (
    "Chicago open data and City Council roll calls, straight from the sources: the City of Chicago Data "
    "Portal and the Office of the City Clerk's eLMS. Repeat a result's citation, and its caveats when it "
    "carries them; `describe_dataset` has a dataset's caveats. For trends, quote `complete_periods` for the change over the window and `last_complete` for the latest whole period; `current` is usually a partial period. Council tools return the "
    "Clerk's record as published; they do not say what a vote meant or whose side it was on. Data is "
    "evidence, not advice."
)


# Parameters a model may send as a number or as text. The emitted schema says integer or string (or
# null); the value arrives as sent and the tool normalises it with `core/arguments.py`.
_NUMBER = WithJsonSchema({"anyOf": [{"type": "integer"}, {"type": "string"}]})
_NUMBER_OR_NULL = WithJsonSchema({"anyOf": [{"type": "integer"}, {"type": "string"}, {"type": "null"}]})


def _text(description: str) -> Any:
    return Field(description=description)


Ward = Annotated[Any, _NUMBER_OR_NULL, _text("Ward number, 1-50 (27 or \"27\").")]
GeoValue = Annotated[
    Any,
    _NUMBER_OR_NULL,
    _text(
        "The place to filter to, for geo_grain: a ward number 1-50, a community area number 1-77, or a police district, "
        "beat or ZIP code. Required unless geo_grain is citywide. Other than a ward, the value must match "
        "how the dataset records it: police beats are four-digit strings such as \"0111\" (an integer "
        "cannot carry the leading zero)."
    ),
]
SearchLimit = Annotated[Any, _NUMBER, _text("How many results, a whole number (default 10).")]
ProjectsLimit = Annotated[Any, _NUMBER, _text("How many projects to list, 1-100 (default 25).")]
MattersLimit = Annotated[Any, _NUMBER, _text("How many matters, 1-25 (default 10).")]
MattersOffset = Annotated[
    Any, _NUMBER, _text("How many matters to skip, to page past the limit (a result's next_offset); default 0."),
]
DatasetId = Annotated[str, _text("A watchlist dataset id, e.g. ijzp-q8t2 (list_datasets has them).")]
MetricArg = Annotated[
    str | None,
    _text(
        "A metric label from describe_dataset; required when the dataset has more than one (the ward "
        "tools use the first one if it is left out, and say so in `warnings`)."
    ),
]
GeoGrain = Annotated[
    str, _text("citywide, or one of the dataset's geo_fields (describe_dataset), e.g. ward."),
]
Window = Annotated[
    str,
    _text(
        "The period: Nm or Ny back from today (12m, 5y), ytd (January 1 to today), or a calendar year "
        "(2015). In a time series the unit sets the size of each point: Nm gives one point a month, "
        "Ny one a year. For monthly figures over three years use 36m, not 3y."
    ),
]
SinceExclusive = Annotated[
    str | None, _text("Start date, YYYY-MM-DD, included. Give since and until together, or neither."),
]
UntilExclusive = Annotated[
    str | None,
    _text("End date, YYYY-MM-DD, not included (since <= date < until); today at the latest."),
]
MapTitle = Annotated[str, _text("A title for the figure; empty for the default.")]
Scale = Annotated[
    str,
    _text(
        '"total" (the default) or "per_capita" — per-capita is each ward per 1,000 ACS residents, so '
        "wards of different sizes compare fairly."
    ),
]


# What a client shows for each tool, and the hints it reads before calling one.
TOOL_TITLES: dict[str, str] = {
    "list_categories": "List data categories",
    "list_datasets": "List datasets in a category",
    "describe_dataset": "Describe a dataset",
    "search_dataset": "Search the Chicago Data Portal",
    "get_trend": "Get a trend",
    "compare_datasets": "Compare two datasets",
    "chart_figure": "Chart a trend",
    "list_projects": "List grant and incentive projects",
    "search_legislation": "Search City Council legislation",
    "get_roll_call": "Get a council roll call",
    "get_by_ward": "Get a metric by ward",
    "ward_map": "Map a metric by ward",
    "paint_ward_map": "Map your own ward values",
    "get_budget": "Get the City budget by year",
    "get_zip_wards": "Find the wards in a ZIP code",
}
# Answered from the packaged seed files or the caller's own numbers: these reach no outside system.
_CLOSED_WORLD = frozenset({"list_categories", "list_datasets", "paint_ward_map"})


def tool_annotations(name: str, *, saves_maps: bool) -> ToolAnnotations:
    """Every tool only reads, with one exception: where the server saves maps (the local install),
    `ward_map` writes a page to the user's disk and can open a browser, so it is not marked read-only
    there. It adds or replaces its own file and removes nothing."""
    open_world = name not in _CLOSED_WORLD
    if name == "ward_map" and saves_maps:
        return ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=open_world
        )
    return ToolAnnotations(read_only_hint=True, open_world_hint=open_world)


def build_mcp_server(services: Services) -> MCPServer:
    server = _Server(name="chicago-data-analyst", instructions=INSTRUCTIONS)

    def list_categories() -> dict[str, Any]:
        """List every category/subcategory in the taxonomy, with watchlist dataset counts."""
        return list_categories_payload(services)

    def list_datasets(
        category: Annotated[str, _text("A category name from list_categories.")],
        subcategory: Annotated[str | None, _text("A subcategory name within the category, or omit for all.")] = None,
    ) -> dict[str, Any]:
        """List watchlist datasets under a category, optionally narrowed to one subcategory."""
        return list_datasets_payload(services, category, subcategory)

    def describe_dataset(dataset_id: DatasetId) -> dict[str, Any]:
        """Describe a watchlist dataset: metrics, geo fields, companions, caveats, citation."""
        return describe_dataset_payload(services, dataset_id)

    def search_dataset(
        query: Annotated[str, _text("Keywords to search the portal's catalogue for.")],
        limit: SearchLimit = 10,
    ) -> dict[str, Any]:
        """Search the full Chicago Open Data portal (not just the watchlist) by keyword."""
        return search_dataset_payload(services, query, count_arg(limit))

    def get_trend(
        dataset_id: DatasetId,
        metric: MetricArg = None,
        geo_grain: GeoGrain = "citywide",
        geo_value: GeoValue = None,
        window: Window = "12m",
        compare: Annotated[str, _text("The comparison period; only yoy (the same window a year earlier).")] = "yoy",
    ) -> dict[str, Any]:
        """Get a time series for one watchlist dataset with a period-over-period comparison.
        One call returns the whole series: monthly points for a window in months (24m, 36m), yearly
        points for one in years (5y). `current`, `compare_value` and `pct_change` describe the latest
        period alone, which is usually incomplete. For the change over the window quote
        `complete_periods`: the total of every whole period against the same periods a year earlier.
        For the latest whole period quote `last_complete`. `partial_periods` lists the clipped points
        at either end of the series; do not present those as whole months or years. `data_through`
        is the date of the table's newest record. For the grant and incentive tables this
        counts or sums projects; for who received them and how much, use list_projects."""
        return get_trend_payload(
            services, dataset_id, metric, geo_grain, geo_arg(geo_grain, geo_value), window, compare,
        )

    def compare_datasets(
        dataset_a: Annotated[str, _text("The first watchlist dataset id.")],
        dataset_b: Annotated[str, _text("A companion of dataset_a (describe_dataset lists them).")],
        geo_grain: GeoGrain = "citywide",
        geo_value: GeoValue = None,
        window: Window = "12m",
        metric_a: Annotated[
            str | None,
            _text("A metric label of dataset_a (describe_dataset); required when it has more than one."),
        ] = None,
        metric_b: Annotated[
            str | None,
            _text("A metric label of dataset_b (describe_dataset); required when it has more than one."),
        ] = None,
    ) -> dict[str, Any]:
        """Compare two companion watchlist datasets' trends over the same window. Pass metric_a and
        metric_b for a dataset that declares more than one metric."""
        return compare_datasets_payload(
            services, dataset_a, dataset_b, geo_grain, geo_arg(geo_grain, geo_value), window,
            metric_a=metric_a, metric_b=metric_b,
        )

    def chart_figure(
        dataset_id: Annotated[str | None, _text("The watchlist dataset id to chart (required).")] = None,
        dataset_a: Annotated[str | None, _text("Reserved for two-dataset figures; not yet supported.")] = None,
        dataset_b: Annotated[str | None, _text("Reserved for two-dataset figures; not yet supported.")] = None,
        metric: MetricArg = None,
        geo_grain: GeoGrain = "citywide",
        geo_value: GeoValue = None,
        window: Window = "12m",
        kind: Annotated[str, _text("Chart kind: auto (chosen from the data), columns or reframe.")] = "auto",
        title: Annotated[str, _text("A title for the figure; empty for none.")] = "",
        caption: Annotated[str, _text("A caption for the figure; empty for none.")] = "",
    ) -> dict[str, Any]:
        """Render a chart figure ({svg, spec, warnings}) for one watchlist dataset's trend. To show it,
        put the `svg` value, unchanged, in an SVG artifact (`display_hint` says the same)."""
        figure = chart_figure_payload(
            services, dataset_id, dataset_a, dataset_b, metric, geo_grain, geo_arg(geo_grain, geo_value),
            window, kind, title, caption, labelled=True,
        )
        # The labels, hint and namespace are the MCP tool's alone: /v1 serves the bare figure.
        rest = {k: v for k, v in figure.items() if k != "svg"}
        return {"display_hint": CHART_HINT, **rest, "svg": standalone_svg(figure["svg"])}

    def list_projects(
        dataset_id: Annotated[str, _text("A grant or incentive table's dataset id (describe_dataset says lists_projects).")],
        ward: Ward = None,
        since: Annotated[str | None, _text("Approved on or after this date, YYYY-MM-DD (included).")] = None,
        until: Annotated[str | None, _text("Approved before this date, YYYY-MM-DD (not included).")] = None,
        applicant: Annotated[str | None, _text("A fragment of the applicant's or the project's name.")] = None,
        order: Annotated[str, _text("amount (largest first) or recent (newest first).")] = "amount",
        limit: ProjectsLimit = 25,
    ) -> dict[str, Any]:
        """List the recipients of a grant or incentive table (the Grants & Incentives datasets): project,
        applicant, ward, approval date, amount and total project cost, with the filtered count and dollar
        total. Filter by ward, by approval date (since/until, YYYY-MM-DD; until not included) or by a
        name fragment; order by "amount" (largest first) or "recent". For counts or dollar totals over
        time, month by month, use get_trend on the same dataset_id."""
        return list_projects_payload(
            services, dataset_id, ward_arg(ward), since, until, applicant, order, count_arg(limit),
        )

    def search_legislation(
        query: Annotated[str, _text("Keywords, or a record number such as O2022-883.")],
        on: Annotated[str | None, _text("One day, YYYY-MM-DD: matters whose final action was that day.")] = None,
        since: Annotated[str | None, _text("Final action on or after this date, YYYY-MM-DD.")] = None,
        until: Annotated[str | None, _text("Final action on or before this date, YYYY-MM-DD.")] = None,
        limit: MattersLimit = 10,
        offset: MattersOffset = 0,
    ) -> dict[str, Any]:
        """Search City Council legislation in the City Clerk's eLMS by keyword: record number, title,
        status, sponsor, introduction and final-action dates, and a link to the Clerk's page for each
        matter (up to 25 a call; `total` counts every match, and when `truncated` is true call again
        with `offset` set to `next_offset`). Dates are YYYY-MM-DD and filter on the final-action date, not the date a
        matter was introduced; `on` is one day, `since`/`until` are inclusive. A matter with no final
        action yet is left out of a dated search. This finds matters in the Clerk's record; a motion
        made from the floor or a referral back to committee may not be a matter here, so a meeting
        can include votes this search does not return.
        Pass a record number to get_roll_call for the votes. Several plain words must all appear in
        a matter (`match` is "all_words"); a query using the Clerk's own operators (quotes for a
        phrase, `|` for either word) is sent as written. Results are newest first, not ranked by
        relevance — pass `on` (the approval date) or `since`/`until` whenever you know a date."""
        return search_legislation_payload(
            services, query, on, since, until, count_arg(limit), count_arg(offset, "offset"),
        )

    def get_roll_call(
        record: Annotated[str, _text("A Clerk record number (e.g. O2022-883) or a matter id.")],
        ward: Ward = None,
    ) -> dict[str, Any]:
        """Get every recorded roll call on one City Council matter, by Clerk record number (e.g.
        O2022-883) or matter id: date, body, action, the full tally and each member's vote with ward.
        Roll calls are listed newest first. Pass `ward` (1-50) to list only that ward's member; the
        tally stays whole. If `note` says some wards could not be looked up, ask again to
        fill them in. This is the Clerk's record as published — it does not say what a vote meant."""
        return get_roll_call_payload(services, record, ward_arg(ward))

    def get_by_ward(
        dataset_id: DatasetId,
        metric: MetricArg = None,
        since: SinceExclusive = None,
        until: UntilExclusive = None,
        scale: Scale = "total",
    ) -> dict[str, Any]:
        """Get one value per ward (all 50) for a watchlist dataset that has a ward column, with its
        caveats and a citation. `since` and `until` are YYYY-MM-DD and go together; `until` is not
        included (since <= date < until) and is today at the latest. Without them, the last 12 months.
        `scale` is "total" (the default) or "per_capita": per-capita divides each ward's value by its
        ACS population and reports it per 1,000 residents, so wards of different sizes compare fairly,
        and a ward with no known population is listed in `missing`. Wards with no records are listed in
        `missing` too; `warnings` flags a range that starts before the May 2023 ward map. `top` and
        `bottom` are the five highest and lowest wards, already ranked: quote them rather than re-sorting.
        `view_url`, when not null, is a page showing these same values on a map: give the user the link.
        For construction cost, each row also has `largest` (the ward's biggest single permit) and
        `largest_share`, and `concentration` names the permit wherever one is a quarter or more of a
        ward's total: say so when you quote such a ward. Both carry that permit's number, type and work
        description; a cost far out of line with the work described is likely an entry error, so say so."""
        return get_by_ward_payload(services, dataset_id, metric, since, until, scale)

    def ward_map(
        dataset_id: DatasetId,
        metric: MetricArg = None,
        since: SinceExclusive = None,
        until: UntilExclusive = None,
        title: MapTitle = "",
        scale: Scale = "total",
        open: Annotated[  # the tool's public parameter name (shadows the builtin only in here)
            bool,
            _text("Local install only: also open the saved map in the user's default browser."),
        ] = False,
    ) -> dict[str, Any]:
        """Draw a map of Chicago's 50 wards shaded by one watchlist dataset's values by ward
        ({svg, spec, warnings}, like chart_figure): five quantile bins, wards with no data hatched,
        each ward labelled with its number, a legend and a caption with the range, a note on the
        scale, and the citation.
        Show it to the user by putting the `svg` value, unchanged, in an SVG artifact. In the local
        install the map is also saved as a page (`file_url`); pass open=true to open it in the user's
        browser. Same range rules as get_by_ward: `since`/`until` YYYY-MM-DD together, `until` not
        included and today at the latest; without them, the last 12 months. `scale` is "total" (the
        default) or "per_capita" (per 1,000 residents, using ACS ward population) — per-capita shades
        the map by rate so a small ward and a large one compare fairly. To map your own numbers (grant
        dollars, a custom blend), aggregate them by ward and pass them to `paint_ward_map`. `spec.bins`
        lists each shade's range and wards; `spec.top` and `spec.bottom` rank the five highest and lowest wards.
        When the result has a `view_url` it is a page showing this same map, interactive: give the user that link first."""
        return ward_map_payload(services, dataset_id, metric, since, until, title, scale, open_=open)

    def paint_ward_map(
        values: Annotated[
            dict[str, float],
            _text('A map of ward number to value, e.g. {"27": 1200000, "28": 900000}; wards "1".."50".'),
        ],
        title: Annotated[str, _text("A title for the figure.")],
        metric_label: Annotated[
            str, _text("What the numbers are (the legend and caption label); empty uses the title."),
        ] = "",
        caption: Annotated[
            str, _text("A caption line under the map, e.g. where your numbers come from; optional."),
        ] = "",
    ) -> dict[str, Any]:
        """Draw the 50-ward choropleth from your own numbers: `values` is a map of ward number to
        value, e.g. {"27": 1200000, "28": 900000}. Use this to map anything you have by ward that
        isn't a single watchlist metric — grant or incentive dollars (sum `list_projects` amounts by
        ward first), or a blend you computed. Returns {svg, spec, warnings} like `ward_map`: five
        quantile bins, wards you omit drawn hatched as no data, a legend and your `title`/`caption`.
        Wards must be "1".."50" and values finite. For a single dataset's values, use `ward_map`."""
        return paint_ward_map_payload(values, title, metric_label, caption)

    def get_budget(
        year: Annotated[
            Any, _NUMBER_OR_NULL,
            _text("A budget year, 2011 onward. Leave out for every enacted year in one series."),
        ] = None,
        department: Annotated[
            Any, _NUMBER_OR_NULL,
            _text("A department number (57) or part of its name (police). Leave out for all departments."),
        ] = None,
        fund_type: Annotated[
            str | None, _text("LOCAL, GRANTS or CDBG. Leave out for all funds."),
        ] = None,
        breakdown: Annotated[
            str, _text("With a year: split it by department (default) or by fund_type."),
        ] = "department",
    ) -> dict[str, Any]:
        """The City of Chicago's annual budget as passed: dollars appropriated, by year, department and
        fund type, from 2011. Without `year` it returns one row per enacted year with the change from
        the year before, and the mayor's proposal for the coming year under `proposed` (never in the
        series). With `year` it returns that year's total, its split by fund type, and a row per
        department with its share and its change from the previous year. `department` narrows either
        view to one department, followed across years by its number. `share_of_budget_pct` is always
        the share of that year's whole budget (all departments, all funds); `share_pct` is the share
        within the filters given. `table_updated` is the day the Data Portal last changed that table.
        Totals are gross sums of every line, so they run higher than the budget total the City
        quotes. These are appropriations, not money spent; repeat the `caveats` and `warnings`."""
        return get_budget_payload(services, year, department, fund_type, breakdown)

    def get_zip_wards(
        zip: Annotated[  # the tool's public parameter name (shadows the builtin only in here)
            Any, _NUMBER, _text("A five-digit ZIP code, e.g. 60608."),
        ],
    ) -> dict[str, Any]:
        """Find which wards a Chicago ZIP code falls in and each ward's share, from the 311 requests of
        the last 12 months, which carry both. Use it before answering a question put by ZIP code with
        ward data or a ward's alderperson: a ZIP code often spans several wards. Shares are shares of
        311 requests, not of area or residents, and a ward under 1% may be boundary noise."""
        return get_zip_wards_payload(services, zip)

    tools = (
        list_categories, list_datasets, describe_dataset, search_dataset,
        get_trend, compare_datasets, chart_figure, list_projects,
        search_legislation, get_roll_call, get_by_ward, ward_map, paint_ward_map, get_budget,
        get_zip_wards,
    )
    for fn in tools:
        server.add_tool(
            guarded(fn.__name__, fn),
            name=fn.__name__,
            title=TOOL_TITLES[fn.__name__],
            description=fn.__doc__,
            annotations=tool_annotations(fn.__name__, saves_maps=services.maps_dir is not None),
        )
    server.tool_names = frozenset(fn.__name__ for fn in tools)

    return server
