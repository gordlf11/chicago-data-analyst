from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Metric:
    field: str | None
    agg: str
    label: str
    # An extra SoQL condition every query for this metric carries (record types the metric leaves
    # out, or the one it is about). The dataset's caveats say what it does.
    where: str | None = None
    # Columns that name one record (an address, a permit type). Set on a dollar metric whose ward
    # totals a few records can dominate: by-ward results then carry each ward's largest record.
    detail_fields: tuple[str, ...] = ()
    # (result key, column) pairs carried beside a ward's largest record so it can be recognised.
    record_columns: tuple[tuple[str, str], ...] = ()
    # Never the metric used when a caller names none.
    secondary: bool = False


@dataclass(frozen=True)
class DatasetNotes:
    dataset_id: str
    title: str
    tier: str
    category: str
    date_field: str | None
    geo_fields: tuple[str, ...]
    metrics: tuple[Metric, ...]
    budget_department: str | None
    companions: tuple[str, ...]
    caveats: tuple[str, ...]
    national_analog: tuple[str, ...] = ()
    anchor_year: int | None = None
    # The dollar column of a project-level table (grants, incentives); enables `list_projects`.
    amount_field: str | None = None
    # "month": the by-ward query is sent one calendar month at a time and summed, for a table too
    # large for the portal to group a whole window by ward in one call.
    by_ward_split: str | None = None


@dataclass(frozen=True)
class Subcategory:
    name: str
    datasets: tuple[str, ...]
    example_questions: tuple[str, ...]
    report_type: str


@dataclass(frozen=True)
class WindowSpec:
    start: str
    end: str
    grain: str


@dataclass(frozen=True)
class QueryResult:
    dataset_id: str
    metric_label: str
    geo_grain: str
    geo_value: str | None
    window: WindowSpec
    series: tuple[dict[str, Any], ...]
    current: float | None
    compare_value: float | None
    direction: str
    pct_change: float | None
    compare_series: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class ByWardResult:
    dataset_id: str
    metric_label: str
    window: WindowSpec
    rows: tuple[dict[str, Any], ...]
    missing: tuple[str, ...]
    # (ward, largest single record) pairs, for a metric with `detail_fields`; empty otherwise.
    largest: tuple[tuple[str, float], ...] = ()
