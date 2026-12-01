"""Ward population, vendored from the City's ACS 5-Year table, and per-capita scaling.

Pure: no network, no store. `scale_values` turns per-ward totals into a per-1,000-residents rate so
wards of different sizes compare fairly. A ward whose population is unknown or zero is dropped (it
renders as no data), never divided by zero.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

from chicago_data_analyst.core.services import seed_path

WARD_IDS = tuple(str(n) for n in range(1, 51))

PER_CAPITA = "per_capita"
TOTAL = "total"
PER_CAPITA_SUFFIX = "per 1,000 residents"


def parse_scale(value: str | None) -> str:
    """`"per_capita"` only for that exact literal; anything else (including None or a typo) is
    `"total"`. Never raises — a bad scale falls back, it does not 400."""
    return PER_CAPITA if value == PER_CAPITA else TOTAL


def load_ward_population(path: Path | None = None) -> dict[str, int]:
    """The packaged ACS population by ward (`seed/ward-population.json`): keys "1".."50", positive ints."""
    raw = json.loads((path or seed_path("ward-population.json")).read_text())
    wards = raw.get("wards")
    if not isinstance(wards, dict) or not wards:
        raise ValueError("ward-population.json: missing or empty 'wards' object")
    pop: dict[str, int] = {}
    for ward, value in wards.items():
        key = str(ward)
        if key not in WARD_IDS or not isinstance(value, int) or value <= 0:
            continue
        pop[key] = value
    if sorted(pop, key=int) != list(WARD_IDS):
        raise ValueError('ward-population.json: wards must be exactly "1".."50" with positive population')
    return pop


def _load_meta() -> tuple[str, int]:
    raw = json.loads(seed_path("ward-population.json").read_text())
    return str(raw.get("source", "")), int(raw.get("acsYear", 0))


POPULATION_SOURCE, POPULATION_YEAR = _load_meta()
POPULATION_CITATION = (
    f"Population: ACS 5-Year {POPULATION_YEAR} by ward (City of Chicago Data Portal, {POPULATION_SOURCE})."
)


def scale_values(
    values: Mapping[str, float], scale: str, population: Mapping[str, int]
) -> dict[str, float]:
    """`scale != "per_capita"` → a plain copy of `values`. `per_capita` → each value divided by its
    ward's population and multiplied by 1,000; wards with no known or non-positive population are
    dropped (so they fall through to no-data)."""
    if scale != PER_CAPITA:
        return dict(values)
    out: dict[str, float] = {}
    for ward, value in values.items():
        pop = population.get(ward)
        if isinstance(pop, int) and pop > 0:
            out[ward] = value / pop * 1000
    return out
