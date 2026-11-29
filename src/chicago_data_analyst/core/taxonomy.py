from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.models import DatasetNotes, Subcategory


def load_taxonomy(path: Path) -> dict[str, list[Subcategory]]:
    raw = yaml.safe_load(path.read_text())
    out: dict[str, list[Subcategory]] = {}
    for cat in raw["categories"]:
        subs = [
            Subcategory(
                name=s["name"],
                datasets=tuple(s["datasets"]),
                example_questions=tuple(s.get("example_questions") or ()),
                report_type=s.get("report_type", ""),
            )
            for s in cat.get("subcategories") or []
        ]
        out[cat["category"]] = subs
    return out


def list_categories(
    taxonomy: dict[str, list[Subcategory]], watchlist: dict[str, DatasetNotes],
) -> list[dict[str, Any]]:
    result = []
    for category, subs in taxonomy.items():
        count = sum(1 for s in subs for d in s.datasets if d in watchlist)
        result.append({"category": category, "dataset_count": count})
    return result


def list_datasets(
    taxonomy: dict[str, list[Subcategory]],
    watchlist: dict[str, DatasetNotes],
    category: str,
    subcategory: str | None = None,
) -> list[dict[str, Any]]:
    if category not in taxonomy:
        raise ToolError("UNKNOWN_CATEGORY", f"unknown category: {category}")
    subs = taxonomy[category]
    if subcategory is not None:
        subs = [s for s in subs if s.name == subcategory]
    return [
        {
            "name": s.name,
            "report_type": s.report_type,
            "example_questions": list(s.example_questions),
            "datasets": [
                {"dataset_id": d, "title": watchlist[d].title}
                for d in s.datasets
                if d in watchlist
            ],
        }
        for s in subs
    ]
