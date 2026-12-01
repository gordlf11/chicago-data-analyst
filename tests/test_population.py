from __future__ import annotations

from chicago_data_analyst.core.population import (
    POPULATION_CITATION,
    POPULATION_SOURCE,
    POPULATION_YEAR,
    load_ward_population,
    scale_values,
)


def test_loads_all_fifty_wards() -> None:
    pop = load_ward_population()
    assert sorted(pop, key=int) == [str(n) for n in range(1, 51)]
    assert all(isinstance(v, int) and v > 0 for v in pop.values())


def test_scale_total_is_passthrough() -> None:
    assert scale_values({"1": 10.0}, "total", {"1": 1000}) == {"1": 10.0}


def test_per_capita_is_per_thousand() -> None:
    assert scale_values({"1": 100.0}, "per_capita", {"1": 50000}) == {"1": 2.0}


def test_per_capita_drops_unknown_or_zero_population() -> None:
    out = scale_values({"1": 100.0, "2": 5.0, "3": 9.0}, "per_capita", {"1": 50000, "2": 0})
    assert out == {"1": 2.0}  # ward 2 has zero pop, ward 3 unknown -> both dropped


def test_citation_names_source_and_year() -> None:
    assert POPULATION_SOURCE in POPULATION_CITATION
    assert str(POPULATION_YEAR) in POPULATION_CITATION


def test_scale_values_does_not_mutate_input() -> None:
    values = {"1": 100.0}
    scale_values(values, "per_capita", {"1": 50000})
    assert values == {"1": 100.0}
