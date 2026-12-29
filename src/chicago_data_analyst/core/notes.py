from __future__ import annotations

from pathlib import Path

import yaml

from chicago_data_analyst.core.models import DatasetNotes, Metric


def load_watchlist(path: Path) -> dict[str, DatasetNotes]:
    raw = yaml.safe_load(path.read_text()) or []
    out: dict[str, DatasetNotes] = {}
    for entry in raw:
        metrics = tuple(
            Metric(
                field=m.get("field"), agg=m["agg"], label=m["label"], where=m.get("where"),
                detail_fields=tuple(m.get("detail_fields") or ()), secondary=bool(m.get("secondary")),
                record_columns=tuple((m.get("record_columns") or {}).items()),
            )
            for m in entry["metrics"]
        )
        out[entry["dataset_id"]] = DatasetNotes(
            dataset_id=entry["dataset_id"],
            title=entry["title"],
            tier=entry["tier"],
            category=entry["category"],
            date_field=entry.get("date_field"),
            geo_fields=tuple(entry.get("geo_fields") or ()),
            metrics=metrics,
            budget_department=entry.get("budget_department"),
            companions=tuple(entry.get("companions") or ()),
            caveats=tuple(entry.get("caveats") or ()),
            national_analog=tuple(entry.get("national_analog") or ()),
            anchor_year=entry.get("anchor_year"),
            amount_field=entry.get("amount_field"),
            by_ward_split=entry.get("by_ward_split"),
        )
    return out
