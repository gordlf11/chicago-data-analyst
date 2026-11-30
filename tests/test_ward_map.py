"""The ward map renderer (core/ward_map.py) and its seed of ward shapes."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

import pytest

from chicago_data_analyst.core.services import seed_path
from chicago_data_analyst.core.ward_map import (
    NO_DATA_FILL,
    RAMP,
    format_value,
    load_ward_shapes,
    quantile_bins,
    render_ward_map,
)

WARDS = [str(n) for n in range(1, 51)]
SVG_NS = "{http://www.w3.org/2000/svg}"


@pytest.fixture(scope="module")
def shapes():
    return load_ward_shapes()


def _render(shapes, values, title="Permits by ward"):
    return render_ward_map(
        values, shapes, title=title, metric_label="Permits issued",
        window={"start": "2025-11-29", "end": "2026-11-29"}, dataset_id="ydr8-5enu",
        citation="City of Chicago Data Portal, Building Permits (ydr8-5enu).",
    )


def _ward_fills(svg: str) -> dict[str, str]:
    """Each ward's shade: the fill of the `ds-bin` group its path sits in."""
    root = ET.fromstring(svg)
    return {
        p.get("data-ward"): g.get("fill")
        for g in root.iter(f"{SVG_NS}g") if g.get("class") == "ds-bin"
        for p in g.iter(f"{SVG_NS}path")
    }


def _group(root, cls):
    return next(g for g in root.iter(f"{SVG_NS}g") if g.get("class") == cls)


def _ward_paths(root):
    return [p for p in _group(root, "ds-wards").iter(f"{SVG_NS}path") if p.get("data-ward")]


def _rings(d: str) -> list[list[tuple[float, float]]]:
    """The rings of a path made of M/m, L/l, H/h, V/v and Z/z commands, in absolute coordinates."""
    rings: list[list[tuple[float, float]]] = []
    x = y = sx = sy = 0.0
    cmd = ""
    tokens = re.findall(r"[MmLlHhVvZz]|-?\d+(?:\.\d+)?", d)
    i = 0
    while i < len(tokens):
        if tokens[i].isalpha():
            cmd = tokens[i]
            i += 1
            if cmd in "Zz":
                x, y = sx, sy
                continue
        if cmd in "Mm":
            dx, dy = float(tokens[i]), float(tokens[i + 1])
            x, y = (x + dx, y + dy) if cmd == "m" else (dx, dy)
            sx, sy = x, y
            rings.append([(x, y)])
            i += 2
            cmd = "l" if cmd == "m" else "L"
            continue
        if cmd in "Ll":
            dx, dy = float(tokens[i]), float(tokens[i + 1])
            x, y = (x + dx, y + dy) if cmd == "l" else (dx, dy)
            i += 2
        elif cmd in "Hh":
            x = x + float(tokens[i]) if cmd == "h" else float(tokens[i])
            i += 1
        elif cmd in "Vv":
            y = y + float(tokens[i]) if cmd == "v" else float(tokens[i])
            i += 1
        rings[-1].append((x, y))
    return rings


def _area(ring) -> float:
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]))) / 2


def _inside(point, ring) -> bool:
    x, y = point
    hit = False
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            hit = not hit
    return hit


def _crosses(ring) -> bool:
    """Whether two non-adjacent edges of a ring properly cross."""
    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (v > 0) - (v < 0)

    edges = list(zip(ring, ring[1:] + ring[:1]))
    n = len(edges)
    for i in range(n):
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            (a, b), (c, d) = edges[i], edges[j]
            if orient(a, b, c) * orient(a, b, d) < 0 and orient(c, d, a) * orient(c, d, b) < 0:
                return True
    return False


# --- the seed ------------------------------------------------------------------------------------

def test_the_seed_loads_from_the_package_with_fifty_wards_and_three_keys_each():
    raw = json.loads(seed_path("wards.json").read_text())
    assert set(raw) == {"viewBox", "wards"} and raw["viewBox"] == "0 0 800 1000"
    assert [w["ward"] for w in raw["wards"]] == WARDS
    assert all(set(w) == {"ward", "path", "centroid"} for w in raw["wards"])


def test_every_ward_keeps_a_real_shape_inside_the_map(shapes):
    for shape in shapes.wards:
        rings = _rings(shape.path)
        main = max(rings, key=_area)
        assert len(main) >= 4 and _area(main) > 100, shape.ward
        assert not any(_crosses(r) for r in rings), shape.ward
        assert all(0 <= x <= 800 and 0 <= y <= 1000 for r in rings for x, y in r), shape.ward
        xs, ys = [x for x, _ in main], [y for _, y in main]
        cx, cy = shape.centroid
        assert min(xs) - 25 <= cx <= max(xs) + 25 and min(ys) - 25 <= cy <= max(ys) + 25, shape.ward


def test_every_label_point_is_inside_its_own_ward_and_no_other(shapes):
    rings = {s.ward: _rings(s.path) for s in shapes.wards}
    for shape in shapes.wards:
        assert _inside(shape.centroid, max(rings[shape.ward], key=_area)), shape.ward
        others = [w for w, rs in rings.items() if w != shape.ward and any(_inside(shape.centroid, r) for r in rs)]
        assert others == [], (shape.ward, others)


def test_the_seed_paths_are_compact_relative_whole_unit_commands():
    raw = seed_path("wards.json").read_text()
    assert len(raw.encode()) <= 12_000
    for ward in json.loads(raw)["wards"]:
        assert re.fullmatch(r"M[-\d ]+([lhvmz][-\d ]*)+", ward["path"]), ward["ward"]
        assert all(isinstance(c, int) for c in ward["centroid"])


def test_load_ward_shapes_validates(shapes, tmp_path):
    assert [w.ward for w in shapes.wards] == WARDS
    assert all(w.path.startswith("M") and len(w.centroid) == 2 for w in shapes.wards)
    raw = json.loads(seed_path("wards.json").read_text())
    for broken in (
        {**raw, "wards": raw["wards"][:49]},
        {**raw, "wards": [{**raw["wards"][0], "path": ""}, *raw["wards"][1:]]},
        {**raw, "wards": [{**raw["wards"][0], "centroid": [1.0]}, *raw["wards"][1:]]},
        {**raw, "wards": [{**raw["wards"][0], "ward": "51"}, *raw["wards"][1:]]},
    ):
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps(broken))
        with pytest.raises(ValueError):
            load_ward_shapes(bad)


# --- bins ----------------------------------------------------------------------------------------

def test_fifty_distinct_values_make_five_quantile_bins_of_ten():
    values = {w: float(n) for n, w in enumerate(WARDS, start=1)}
    bins = quantile_bins(values)
    assert [(b["lo"], b["hi"]) for b in bins] == [(1, 10), (11, 20), (21, 30), (31, 40), (41, 50)]
    assert [len(b["wards"]) for b in bins] == [10] * 5
    assert [b["fill"] for b in bins] == list(RAMP)


def test_fewer_than_five_distinct_values_give_one_bin_each_and_no_duplicates():
    values = {w: float(int(w) % 3) for w in WARDS}  # 0, 1, 2
    bins = quantile_bins(values)
    assert [(b["lo"], b["hi"]) for b in bins] == [(0, 0), (1, 1), (2, 2)]
    assert len({b["fill"] for b in bins}) == 3 and all(b["wards"] for b in bins)


def test_all_wards_equal_give_one_bin():
    bins = quantile_bins(dict.fromkeys(WARDS, 7.0))
    assert len(bins) == 1 and bins[0]["lo"] == bins[0]["hi"] == 7.0 and len(bins[0]["wards"]) == 50


def test_heavy_ties_never_give_an_empty_or_repeated_bin():
    values = {w: (0.0 if int(w) <= 45 else float(w)) for w in WARDS}
    bins = quantile_bins(values)
    ranges = [(b["lo"], b["hi"]) for b in bins]
    assert len(ranges) == len(set(ranges)) and all(b["wards"] for b in bins)
    assert sum(len(b["wards"]) for b in bins) == 50
    assert all(bins[i]["hi"] < bins[i + 1]["lo"] for i in range(len(bins) - 1))


def test_no_values_give_no_bins():
    assert quantile_bins({}) == []


def test_format_value_is_readable_for_counts_and_dollar_sums():
    assert format_value(3120.0) == "3,120"
    assert format_value(12.5) == "12.5"
    assert format_value(149_374.6) == "149,375"
    assert format_value(1_234_567.89) == "1.23M"
    assert format_value(2_500_000_000.0) == "2.50B"
    assert format_value(0.0) == "0"
    assert format_value(999.95) == "1,000"
    assert format_value(999_999_999.0) == "1.00B"


# --- the SVG -------------------------------------------------------------------------------------

def test_all_fifty_wards_drawn_and_labelled_and_the_svg_parses(shapes):
    out = _render(shapes, {w: float(n) for n, w in enumerate(WARDS, start=1)})
    assert set(out) == {"svg", "spec", "warnings"} and out["warnings"] == []
    root = ET.fromstring(out["svg"])
    assert root.tag == f"{SVG_NS}svg"
    assert sorted((p.get("data-ward") for p in _ward_paths(root)), key=int) == WARDS
    labels = [t.text for t in _group(root, "ds-ward-labels").iter(f"{SVG_NS}text")]
    assert labels == WARDS
    assert set(_ward_fills(out["svg"]).values()) == set(RAMP)


# The budget a model can re-emit whole into an artifact: every ward drawn, five bins, a no-data
# ward, long legend labels, a long title and a long citation.
SVG_BUDGET = 15_000


def test_a_full_map_fits_the_size_budget(shapes):
    values = {w: 1_234_567.0 * n for n, w in enumerate(WARDS, start=1) if w != "3"}
    out = render_ward_map(
        values, shapes,
        title="Financial Incentive Projects - Neighborhood Opportunity Fund (NOF) Small: Grant amount by ward",
        metric_label="Grant amount", window={"start": "2023-05-01", "end": "2026-11-29"},
        dataset_id="ydr8-5enu",
        citation="City of Chicago Data Portal, Financial Incentive Projects - Neighborhood Opportunity Fund "
                 "(NOF) Small (ydr8-5enu).",
    )
    assert len(out["svg"].encode()) <= SVG_BUDGET
    assert len(_ward_paths(ET.fromstring(out["svg"]))) == 50


def test_the_svg_has_no_stylesheet_and_no_needless_whitespace(shapes):
    svg = _render(shapes, {w: float(n) for n, w in enumerate(WARDS, start=1)})["svg"]
    assert "<style" not in svg and "\n" not in svg and "  " not in svg and " />" not in svg


def test_missing_wards_are_hatched_not_a_sixth_shade_and_named(shapes):
    values = {w: float(n) for n, w in enumerate(WARDS, start=1) if w not in {"3", "17"}}
    out = _render(shapes, values)
    fills = _ward_fills(out["svg"])
    assert fills["3"] == fills["17"] == NO_DATA_FILL and NO_DATA_FILL.startswith("url(#")
    assert set(fills.values()) - {NO_DATA_FILL} == set(RAMP)
    assert "<pattern" in out["svg"]
    assert out["spec"]["missing"] == ["3", "17"]
    assert len(out["warnings"]) == 1 and "3, 17" in out["warnings"][0]


def test_every_ward_missing_draws_fifty_hatched_wards_with_a_warning(shapes):
    out = _render(shapes, {})
    fills = _ward_fills(out["svg"])
    assert len(fills) == 50 and set(fills.values()) == {NO_DATA_FILL}
    assert out["spec"]["bins"] == [] and out["spec"]["missing"] == WARDS
    assert len(out["warnings"]) == 1 and "No ward" in out["warnings"][0] and "since/until" in out["warnings"][0]
    ET.fromstring(out["svg"])


def test_the_legend_matches_the_bins_plus_no_data(shapes):
    values = {w: float(n) * 1_000_000.5 for n, w in enumerate(WARDS, start=1)}
    out = _render(shapes, values)
    root = ET.fromstring(out["svg"])
    legend = [t.text for t in _group(root, "ds-legend-labels").iter(f"{SVG_NS}text")]
    assert legend == [b["label"] for b in out["spec"]["bins"]] + ["No data"]
    assert out["spec"]["bins"][0]["label"] == "1.00M–10.00M"
    swatches = [r.get("fill") for r in _group(root, "ds-legend-swatches").iter(f"{SVG_NS}rect")]
    assert swatches == [*RAMP, NO_DATA_FILL]


def test_the_spec_carries_bins_missing_range_and_citation(shapes):
    out = _render(shapes, {"1": 5.0, "2": 9.0})
    spec = out["spec"]
    assert spec["kind"] == "ward_map" and spec["title"] == "Permits by ward"
    assert spec["kindRule"] == {"rule": 0, "reason": "ward map: one value per ward"}
    assert spec["window"] == {"start": "2025-11-29", "end": "2026-11-29"}
    assert spec["citations"] == [{
        "series_id": "ydr8-5enu", "label": "Permits issued",
        "citation": "City of Chicago Data Portal, Building Permits (ydr8-5enu).",
    }]
    assert spec["series"] == [{"id": "ydr8-5enu", "label": "Permits issued",
                               "points": [{"ward": "1", "value": 5.0}, {"ward": "2", "value": 9.0}]}]
    assert "2025-11-29" in spec["caption"] and "ydr8-5enu" in spec["caption"]
    assert [b["wards"] for b in spec["bins"]] == [["1"], ["2"]] and len(spec["missing"]) == 48
    assert "ydr8-5enu" in out["svg"] and "2025-11-29" in out["svg"]


def test_output_is_deterministic(shapes):
    values = {w: float(n) ** 1.5 for n, w in enumerate(WARDS, start=1)}
    assert _render(shapes, values) == _render(shapes, dict(reversed(list(values.items()))))


def test_a_title_with_markup_is_escaped(shapes):
    title = 'Permits <b>& "quotes" \'too\''
    out = _render(shapes, {"1": 1.0}, title=title)
    root = ET.fromstring(out["svg"])
    assert root.get("aria-label") == title
    assert any(t.text == title for t in root.iter(f"{SVG_NS}text"))
    assert "<b>" not in out["svg"]
    assert out["spec"]["title"] == title


def test_a_long_title_and_citation_are_fitted_inside_the_figure(shapes):
    title = "Financial Incentive Projects - Neighborhood Opportunity Fund (NOF) Small: Grant amount by ward"
    out = _render(shapes, {"1": 1.0}, title=title)
    root = ET.fromstring(out["svg"])
    head = next(t for t in root.iter(f"{SVG_NS}text") if t.get("class") == "ds-title")
    assert int(head.get("font-size")) < 24 or head.get("textLength") == "752"
    short = ET.fromstring(_render(shapes, {"1": 1.0}, title="Short")["svg"])
    head = next(t for t in short.iter(f"{SVG_NS}text") if t.get("class") == "ds-title")
    assert head.get("font-size") == "24" and head.get("textLength") is None


def _assert_legend_distinct(bins):
    labels = [b["label"] for b in bins]
    assert len(labels) == len(set(labels)), labels
    for i in range(len(bins) - 1):
        top = labels[i].split("–")[-1].split(" to ")[-1]
        bottom = labels[i + 1].split("–")[0].split(" to ")[0]
        assert top != bottom, labels


@pytest.mark.parametrize("values", [
    {w: 1_000_000.0 + n for n, w in enumerate(WARDS, start=1)},          # all near one million
    {w: round(0.013 * n, 3) for n, w in enumerate(WARDS, start=1)},       # 0.013 .. 0.65
    {w: 50_000_000.0 + 5_000.0 * n for n, w in enumerate(WARDS, start=1)},  # $5k steps at the M scale
    {w: float(n) for n, w in enumerate(WARDS, start=1)},
    {w: float(n) * 1_000_000.5 for n, w in enumerate(WARDS, start=1)},
    {w: float(int(w) % 3) for w in WARDS},
    {w: (0.0 if int(w) <= 45 else float(w)) for w in WARDS},
    {w: float(n) - 30.0 for n, w in enumerate(WARDS, start=1)},
])
def test_legend_labels_are_always_distinct(values):
    _assert_legend_distinct(quantile_bins(values))


def test_legend_precision_is_shared_and_ordinary_labels_are_unchanged():
    near_million = quantile_bins({w: 1_000_000.0 + n for n, w in enumerate(WARDS, start=1)})
    assert near_million[0]["label"] == "1,000,001–1,000,010"  # past three extra decimals: full values
    small = quantile_bins({w: round(0.013 * n, 3) for n, w in enumerate(WARDS, start=1)})
    assert [b["label"] for b in small][:2] == ["0.01–0.13", "0.14–0.26"]
    dollars = quantile_bins({w: 50_000_000.0 + 5_000.0 * n for n, w in enumerate(WARDS, start=1)})
    assert dollars[0]["label"] == "50.005M–50.050M"
    counts = quantile_bins({w: float(n * 10) for n, w in enumerate(WARDS, start=1)})
    assert counts[0]["label"] == "10–100"
    spread = quantile_bins({w: float(n * n) * 12_345.6 for n, w in enumerate(WARDS, start=1)})
    assert spread[-1]["label"] == "20.75M–30.86M"


def test_a_negative_range_reads_with_to():
    bins = quantile_bins({w: float(n) - 30.0 for n, w in enumerate(WARDS, start=1)})
    assert bins[0]["label"] == "-29 to -20"
    assert bins[-1]["label"] == "11–20"


def test_the_lightest_shade_is_not_blank_and_ward_borders_are_grey(shapes):
    from chicago_data_analyst.core.ward_map import BORDER

    assert RAMP[0].lower() not in {"#ffffff", "#eff3ff"} and len(set(RAMP)) == 5
    out = _render(shapes, {w: float(n) for n, w in enumerate(WARDS, start=1)})
    root = ET.fromstring(out["svg"])
    assert _group(root, "ds-wards").get("stroke") == BORDER and BORDER.lower() not in {"#fff", "#ffffff"}
    assert all(p.get("stroke") is None for p in _ward_paths(root))
