"""The City's yearly budget: appropriations by department and fund type, across years.

Each year is its own table on the Data Portal (`seed/budgets.yaml`). Closed years are aggregated
into `seed/budget-appropriations.json`; the current year and the mayor's proposal are queried live
and cached for a day. A proposed year is never mixed into the enacted series.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.services import Services, seed_path
from chicago_data_analyst.core.store import Store

LIVE_TTL_SECONDS = 86400
FUND_TYPES = ("LOCAL", "GRANTS", "CDBG")
BREAKDOWNS = ("department", "fund_type")
CAVEATS = (
    "Amounts are appropriations in the budget ordinance as the City published it, not money spent.",
    "Totals are all funds, grants included, unless a fund type is given.",
    (
        "Totals are gross: every appropriation line added up, transfers between funds included. The "
        "total the City quotes for its budget leaves those transfers out and is lower, so do not "
        "present these sums as the City's headline budget figure."
    ),
    (
        "Finance General (department 99) is the largest line each year; these tables do not split it "
        "among departments."
    ),
)
PROPOSED_CAVEAT = "A proposed year is the mayor's budget recommendation, not what City Council passed."

Row = dict[str, Any]


@dataclass(frozen=True)
class BudgetYear:
    year: int
    dataset_id: str
    amount_field: str
    status: str
    vendored: bool


def load_budget_registry(path: Path | None = None) -> list[BudgetYear]:
    raw = yaml.safe_load((path or seed_path("budgets.yaml")).read_text())
    entries = [
        BudgetYear(int(e["year"]), str(e["dataset_id"]), str(e["amount_field"]), str(e["status"]), bool(e["vendored"]))
        for e in raw
    ]
    for e in entries:
        if e.status not in ("enacted", "proposed"):
            raise ValueError(f"budgets.yaml: year {e.year} has status {e.status!r}")
    return sorted(entries, key=lambda e: e.year)


def load_vendored(path: Path | None = None) -> dict[int, list[Row]]:
    raw = json.loads((path or seed_path("budget-appropriations.json")).read_text())
    return {int(year): normalise_rows(obj["rows"]) for year, obj in raw["years"].items()}


def load_vendored_dates(path: Path | None = None) -> dict[int, str | None]:
    """Year -> the day the Data Portal says that year's table was last updated."""
    raw = json.loads((path or seed_path("budget-appropriations.json")).read_text())
    return {int(year): (str(obj.get("rows_updated_at") or "")[:10] or None) for year, obj in raw["years"].items()}


def _dept_key(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    return text.lstrip("0") or text


def normalise_rows(raw: list[dict[str, Any]]) -> list[Row]:
    """Rows as the tool uses them, from either the vendored file or a live grouped query."""
    rows: list[Row] = []
    for r in raw:
        name = r.get("department_description") or r.get("department")
        rows.append({
            "department_number": _dept_key(r.get("department_number")),
            "department": str(name or "").strip(),
            "fund_type": str(r.get("fund_type") or "").strip().upper() or "UNSPECIFIED",
            "amount": float(r.get("amount") or 0),
        })
    return rows


def live_params(entry: BudgetYear) -> dict[str, str]:
    return {
        "$select": f"department_number, department_description, fund_type, sum({entry.amount_field}) AS amount",
        "$group": "department_number, department_description, fund_type",
        "$limit": "5000",
    }


def _table_updated(client: Any, dataset_id: str) -> str | None:
    """The day the portal says the table's rows last changed; None when it will not say."""
    try:
        stamp = client.get_metadata(dataset_id).get("rowsUpdatedAt")
        return datetime.fromtimestamp(int(stamp), UTC).date().isoformat()
    except (ToolError, AttributeError, TypeError, ValueError, OverflowError, OSError):
        return None


def live_table(client: Any, store: Store, entry: BudgetYear, now: datetime) -> tuple[list[Row], str | None]:
    """A live year's rows and the day its table was last updated, cached together for a day."""
    params = live_params(entry)
    blob = json.dumps({"dataset_id": entry.dataset_id, "budget": True, **params}, sort_keys=True)
    key = hashlib.sha256(blob.encode()).hexdigest()[:24]
    cached = store.get_cache(entry.dataset_id, key)
    if cached is not None and "table_updated" in cached:
        age = (now - datetime.fromisoformat(cached["cached_at"])).total_seconds()
        if age < LIVE_TTL_SECONDS:
            return normalise_rows(list(cached["rows"])), cached["table_updated"]
    raw = client.query(entry.dataset_id, params)
    updated = _table_updated(client, entry.dataset_id) if raw else None
    store.put_cache(
        entry.dataset_id, key, {"rows": raw, "table_updated": updated, "cached_at": now.isoformat()},
    )
    return normalise_rows(list(raw)), updated


def live_rows(client: Any, store: Store, entry: BudgetYear, now: datetime) -> list[Row]:
    return live_table(client, store, entry, now)[0]


def year_arg(value: Any, registry: list[BudgetYear]) -> int | None:
    if value is None or value == "":
        return None
    years = [e.year for e in registry]
    try:
        number = float(str(value).strip())
        whole = not isinstance(value, bool) and number == int(number)
    except (ValueError, OverflowError):
        number, whole = 0.0, False
    if not whole or int(number) not in years:
        raise ToolError(
            "INVALID_ARGUMENT",
            f"`year` must be a budget year from {years[0]} to {years[-1]}, not {value!r}.",
        )
    return int(number)


def _pct(change: float, base: float) -> float | None:
    return round(change / base * 100, 1) if base else None


def _names(rows_by_year: dict[int, list[Row]], enacted_years: list[int]) -> dict[str, str]:
    """Department number -> its name in the most recent year that has it."""
    names: dict[str, str] = {}
    for year in sorted(rows_by_year, key=lambda y: (y in enacted_years, y)):
        for r in rows_by_year[year]:
            if r["department"]:
                names[r["department_number"]] = r["department"]
    return names


def _is_the_department(name: str, needle: str) -> bool:
    words = name.replace(",", " ").split()
    if words[:1] == ["chicago"]:
        words = words[1:]
    rest = " ".join(words)
    return rest in (f"{needle} department", f"department of {needle}", f"department of the {needle}")


def resolve_department(value: Any, names: dict[str, str]) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    text = str(value).strip()
    as_number = text.removesuffix(".0")
    if as_number.isdigit():
        key = _dept_key(as_number)
        if key in names:
            return key
    else:
        needle = text.casefold()
        hits = sorted(k for k, name in names.items() if needle in name.casefold())
        exact = [k for k in hits if names[k].casefold() == needle]
        if len(exact) == 1 or len(hits) == 1:
            return (exact or hits)[0]
        # "police" means the Police Department, not the Police Board or an office with police in
        # its name: a single match that is the word plus "department" wins.
        named = [k for k in hits if _is_the_department(names[k].casefold(), needle)]
        if len(named) == 1:
            return named[0]
        if hits:
            listed = "; ".join(f"{k} {names[k]}" for k in hits)
            raise ToolError("INVALID_ARGUMENT", f"`department` {text!r} matches more than one: {listed}. Give the number.")
    listed = "; ".join(f"{k} {names[k]}" for k in sorted(names, key=lambda k: (len(k), k)))
    raise ToolError("INVALID_ARGUMENT", f"No department matches {text!r}. Departments: {listed}.")


def _total(rows: list[Row], department: str | None, fund_type: str | None) -> float:
    return sum(
        float(r["amount"]) for r in rows
        if (department is None or r["department_number"] == department)
        and (fund_type is None or r["fund_type"] == fund_type)
    )


def _has(rows: list[Row], department: str | None) -> bool:
    return department is None or any(r["department_number"] == department for r in rows)


def get_budget_payload(
    services: Services,
    year: Any = None,
    department: Any = None,
    fund_type: str | None = None,
    breakdown: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    registry = load_budget_registry()
    by_year = {e.year: e for e in registry}
    wanted = year_arg(year, registry)
    fund = str(fund_type).strip().upper() if fund_type not in (None, "") else None
    if fund is not None and fund not in FUND_TYPES:
        raise ToolError("INVALID_ARGUMENT", f"`fund_type` must be one of {', '.join(FUND_TYPES)}, not {fund_type!r}.")
    split = breakdown or "department"
    if split not in BREAKDOWNS:
        raise ToolError("INVALID_ARGUMENT", f"`breakdown` must be department or fund_type, not {breakdown!r}.")

    moment = now or datetime.now(UTC)
    vendored = load_vendored()
    updated_by_year: dict[int, str | None] = dict(load_vendored_dates())
    rows_by_year: dict[int, list[Row]] = {}
    missing: list[int] = []
    warnings: list[str] = []
    for entry in registry:
        if entry.vendored and entry.year in vendored:
            rows_by_year[entry.year] = vendored[entry.year]
            continue
        try:
            rows, updated = live_table(services.client, services.store, entry, moment)
        except ToolError:
            rows, updated = [], None
        if rows:
            rows_by_year[entry.year] = rows
            updated_by_year[entry.year] = updated
        else:
            missing.append(entry.year)
    if missing:
        warnings.append(
            "No figures could be read from the Data Portal for "
            + ", ".join(str(y) for y in missing)
            + "; they are left out, not counted as zero. Try again later."
        )

    enacted = [e.year for e in registry if e.status == "enacted" and e.year in rows_by_year]
    proposed = [e.year for e in registry if e.status == "proposed" and e.year in rows_by_year]
    names = _names(rows_by_year, enacted)
    dept = resolve_department(department, names)
    scope = {
        "department_number": dept,
        "department": names.get(dept) if dept else "All departments",
        "fund_type": fund or "All funds",
    }
    caveats = [*CAVEATS, *([PROPOSED_CAVEAT] if proposed else [])]
    for y in proposed:
        day = updated_by_year.get(y)
        caveats.append(
            f"The {y} proposal is the Data Portal table as last updated on {day}; changes filed with the "
            "City Clerk after that day are not in it."
            if day else
            f"The Data Portal did not say when the {y} proposal table was last updated; later changes "
            "filed with the City Clerk may not be in it."
        )

    def share(amount: float, y: int) -> float | None:
        """This scope's amount as a share of the whole budget that year: all departments, all funds."""
        return _pct(amount, _total(rows_by_year[y], None, None))
    base = {"scope": scope, "missing_years": missing, "warnings": warnings, "caveats": caveats}

    if wanted is None:
        series: list[dict[str, Any]] = []
        absent: list[int] = []
        previous: float | None = None
        for y in enacted:
            if not _has(rows_by_year[y], dept):
                absent.append(y)
                continue
            amount = _total(rows_by_year[y], dept, fund)
            change = None if previous is None else amount - previous
            series.append({
                "year": y, "amount": amount, "change": change,
                "pct_change": None if change is None or previous is None else _pct(change, previous),
                "share_of_budget_pct": share(amount, y),
                "dataset_id": by_year[y].dataset_id,
            })
            previous = amount
        if absent:
            warnings.append(
                f"{scope['department']} has no lines in the budget for " + ", ".join(str(y) for y in absent) + "."
            )
        proposal: dict[str, Any] | None = None
        for y in proposed:
            if _has(rows_by_year[y], dept):
                amount = _total(rows_by_year[y], dept, fund)
                change = None if previous is None else amount - previous
                proposal = {
                    "year": y, "status": "proposed", "amount": amount, "change_from_latest_enacted": change,
                    "pct_change": None if change is None or previous is None else _pct(change, previous),
                    "share_of_budget_pct": share(amount, y),
                    "table_updated": updated_by_year.get(y),
                    "dataset_id": by_year[y].dataset_id,
                }
        shown = [int(r["year"]) for r in series] + ([int(proposal["year"])] if proposal else [])
        warnings.extend(_fund_type_gaps(rows_by_year, shown, dept, fund))
        warnings.extend(_share_base_gaps(rows_by_year, shown, dept))
        return {
            **base, "series": series, "proposed": proposal,
            "citation": _citation(
                [by_year[int(r["year"])] for r in series] + ([by_year[int(proposal["year"])]] if proposal else []),
            ),
        }

    if wanted not in rows_by_year:
        raise ToolError(
            "SOCRATA_UNAVAILABLE",
            f"The {wanted} budget table could not be read from the Data Portal just now. Try again later.",
        )
    entry = by_year[wanted]
    earlier = [y for y in enacted if y < wanted]
    prev_year = earlier[-1] if earlier else None
    rows = rows_by_year[wanted]
    prev_rows = rows_by_year[prev_year] if prev_year is not None else []
    total = _total(rows, dept, fund)
    prev_total = _total(prev_rows, dept, fund) if prev_year is not None else None
    change = None if prev_total is None else total - prev_total

    def grouped(source: list[Row], field: str) -> dict[str, float]:
        out: dict[str, float] = {}
        for r in source:
            if (dept is None or r["department_number"] == dept) and (fund is None or r["fund_type"] == fund):
                out[r[field]] = out.get(r[field], 0.0) + r["amount"]
        return out

    field = "department_number" if split == "department" else "fund_type"
    now_groups, prev_groups = grouped(rows, field), grouped(prev_rows, field)
    out_rows: list[dict[str, Any]] = []
    for key, amount in sorted(now_groups.items(), key=lambda kv: -kv[1]):
        before = prev_groups.get(key) if prev_year is not None else None
        delta = None if before is None else amount - before
        label = {"department_number": key, "department": names.get(key, "")} if split == "department" else {"fund_type": key}
        out_rows.append({
            **label, "amount": amount, "share_pct": _pct(amount, total),
            "share_of_budget_pct": share(amount, wanted),
            "previous_amount": before, "change": delta,
            "pct_change": None if delta is None or before is None else _pct(delta, before),
        })
    fund_groups = grouped(rows, "fund_type")
    compared = [*([prev_year] if prev_year is not None else []), wanted]
    warnings.extend(_fund_type_gaps(rows_by_year, compared, dept, fund))
    warnings.extend(_share_base_gaps(rows_by_year, compared, dept))
    return {
        **base, "year": wanted, "status": entry.status, "dataset_id": entry.dataset_id,
        "table_updated": updated_by_year.get(wanted),
        "total": total, "budget_total": _total(rows, None, None), "share_of_budget_pct": share(total, wanted),
        "previous_year": prev_year, "previous_year_total": prev_total,
        "change": change, "pct_change": None if change is None or prev_total is None else _pct(change, prev_total),
        "breakdown": split, "rows": out_rows,
        "by_fund_type": [
            {"fund_type": k, "amount": v, "share_pct": _pct(v, total)}
            for k, v in sorted(fund_groups.items(), key=lambda kv: -kv[1])
        ],
        "citation": _citation([entry] + ([by_year[prev_year]] if prev_year is not None else [])),
    }


def _vanished(
    rows_by_year: dict[int, list[Row]], years: list[int], department: str | None, fund: str | None,
) -> list[tuple[str, list[int], int, float]]:
    """(fund type, years whose whole table has none of it, the last year that did, this scope's
    amount then), for each type the scope had in that last table."""
    out: list[tuple[str, list[int], int, float]] = []
    for kind in FUND_TYPES:
        if fund not in (None, kind):
            continue
        carried = [y for y in sorted(years) if any(r["fund_type"] == kind for r in rows_by_year[y])]
        without = [y for y in sorted(years) if y not in carried]
        if not carried or not without:
            continue
        amount = _total(rows_by_year[carried[-1]], department, kind)
        if amount:
            out.append((kind, without, carried[-1], amount))
    return out


def _no_lines(kind: str, without: list[int]) -> str:
    many = len(without) > 1
    return (
        f"The {', '.join(str(y) for y in without)} table{'s' if many else ''} "
        f"{'have' if many else 'has'} no {kind} lines at all"
    )


def _fund_type_gaps(
    rows_by_year: dict[int, list[Row]], years: list[int], department: str | None, fund: str | None,
) -> list[str]:
    """Say so when a whole table carries no lines of a fund type that this scope had in the last
    table that did, so a drop to nothing is not read as a cut: the tables do not say where that
    money went."""
    return [
        f"{_no_lines(kind, without)}; {last} had ${amount / 1e6:,.0f} million here. The tables do not "
        "say whether that money moved to another fund type or is not in the table, so do not read it "
        "as a cut."
        for kind, without, last, amount in _vanished(rows_by_year, years, department, fund)
    ]


def _share_base_gaps(
    rows_by_year: dict[int, list[Row]], years: list[int], department: str | None,
) -> list[str]:
    """For one department: the same gap in the whole budget, which `share_of_budget_pct` divides
    by, whether or not the department had any of that money."""
    if department is None:
        return []
    return [
        f"{_no_lines(kind, without)}; the whole budget for {last} had ${amount / 1e6:,.0f} million "
        "of it. `share_of_budget_pct` divides by the whole budget, so shares for years with and "
        "without these lines are not on the same base."
        for kind, without, last, amount in _vanished(rows_by_year, years, None, None)
    ]


def _citation(entries: list[BudgetYear]) -> str:
    ids = ", ".join(f"{e.year}{' proposed' if e.status == 'proposed' else ''} ({e.dataset_id})" for e in entries)
    return (
        "City of Chicago Data Portal, Budget Ordinance - Appropriations and Budget Recommendations - "
        f"Appropriations, one table per year: {ids}; retrieved via chicago-data-analyst."
    )
