"""A choropleth of Chicago's 50 wards, drawn as a plain SVG string.

Pure: values by ward + the packaged ward shapes in, `{svg, spec, warnings}` out (the `chart_figure`
envelope). No network, no store, no geo library. The same input always gives byte-identical output.

Styling is presentation attributes, not a stylesheet: the figure must render on its own in a chat
client or as a file, and a `<style>` inside an inline SVG would leak onto the host page. To keep the
figure small (a model has to re-emit it whole to show it), shared styling sits on groups: one group
per shade, one for the ward labels, one for the legend swatches and one for its labels; a ward path
carries only `data-ward` and its outline (no per-ward tooltip: the values are in `spec`). The groups
and text carry the shared `ds-figure` / `ds-*` class names, so a page that has the stylesheet can
restyle it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from html import escape
from pathlib import Path
from typing import Any

from chicago_data_analyst.core.services import seed_path

WARD_IDS = tuple(str(n) for n in range(1, 51))

# A sequential blue ramp, lightest to darkest (ColorBrewer "Blues"). The lightest step is one darker
# than the 5-class scheme's own, so the lowest bin never reads as blank page.
RAMP = ("#deebf7", "#9ecae1", "#6baed6", "#3182bd", "#08519c")
# Ward borders are mid-grey, not white, so the city's outer edge stays visible next to the page.
BORDER = "#8b95a5"
NO_DATA_ID = "wm-nd"
NO_DATA_FILL = f"url(#{NO_DATA_ID})"
INK = "#1f2937"
HATCH = "#9ca3af"
FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"

# The map's own shapes sit in a 800x1000 box; the figure adds a title band above it and the caption
# below it. The legend is a vertical list in the empty lower-left corner of the 2023 map (west of
# wards 18 and 19, south of ward 13), so long range labels never collide.
WIDTH = 800
MAP_TOP = 56
LEGEND_LEFT = 24
LEGEND_TOP = 840
LEGEND_ROW = 26
CAPTION_TOP = 1050
HEIGHT = 1084

MAP_ERA_START = "2023-05-01"
MAP_ERA_WARNING = (
    "Ward numbers on records before May 2023 follow the previous ward map; this range mixes the two."
)


@dataclass(frozen=True)
class WardShape:
    ward: str
    path: str
    centroid: tuple[float, float]


@dataclass(frozen=True)
class WardShapes:
    view_box: str
    wards: tuple[WardShape, ...]


def load_ward_shapes(path: Path | None = None) -> WardShapes:
    """The packaged 2023 ward shapes (`seed/wards.json`), validated: exactly wards "1".."50", each with
    a non-empty path and a two-number centroid."""
    raw = json.loads((path or seed_path("wards.json")).read_text())
    view_box = raw.get("viewBox")
    if not isinstance(view_box, str) or len(view_box.split()) != 4:
        raise ValueError("wards.json: viewBox must be four numbers")
    wards: list[WardShape] = []
    for entry in raw.get("wards", []):
        ward, d, centroid = entry.get("ward"), entry.get("path"), entry.get("centroid")
        if not isinstance(d, str) or not d.strip():
            raise ValueError(f"wards.json: ward {ward!r} has no path")
        if (
            not isinstance(centroid, list) or len(centroid) != 2
            or not all(isinstance(c, int | float) for c in centroid)
        ):
            raise ValueError(f"wards.json: ward {ward!r} needs a two-number centroid")
        wards.append(WardShape(str(ward), d, (float(centroid[0]), float(centroid[1]))))
    if [w.ward for w in wards] != list(WARD_IDS):
        raise ValueError('wards.json: wards must be exactly "1".."50", in order')
    return WardShapes(view_box, tuple(wards))


def format_value(value: float, extra: int = 0) -> str:
    """A legend number a reader can take in at a glance: 3,120 · 12.5 · 1.23M · 2.50B.

    `extra` adds that many decimals (whole numbers stay whole). The scale is picked after rounding,
    so 999.95 is "1,000", not "1,000.0", and 999,999,999 is "1.00B".
    """
    magnitude = abs(value)
    places = 2 + extra
    for divisor, suffix in ((1e9, "B"), (1e6, "M")):
        if round(magnitude / divisor, places) >= 1:
            return f"{value / divisor:.{places}f}{suffix}"
    if value == int(value):
        return f"{value:,.0f}"
    if round(magnitude, 1 + extra) >= 1000:
        return f"{value:,.{extra}f}"
    return f"{value:,.{1 + extra}f}"


def _full_value(value: float) -> str:
    return f"{value:,.0f}" if value == int(value) else f"{value:,}"


LEGEND_EXTRA_DECIMALS = 3


def _legend_formatter(boundaries: list[float]) -> Callable[[float], str]:
    """One precision for the whole legend: the fewest extra decimals (up to three) that print every
    distinct bin boundary differently, else the full values."""
    distinct = sorted(set(boundaries))
    for extra in range(LEGEND_EXTRA_DECIMALS + 1):
        if len({format_value(v, extra) for v in distinct}) == len(distinct):
            return partial(format_value, extra=extra)
    return _full_value


def _label(lo: float, hi: float, fmt: Callable[[float], str]) -> str:
    if lo == hi:
        return fmt(lo)
    separator = " to " if lo < 0 or hi < 0 else "–"
    return f"{fmt(lo)}{separator}{fmt(hi)}"


def _ramp_for(n_bins: int) -> list[str]:
    if n_bins == 1:
        return [RAMP[2]]
    return [RAMP[round(i * (len(RAMP) - 1) / (n_bins - 1))] for i in range(n_bins)]


def quantile_bins(values: Mapping[str, float], n_bins: int = 5) -> list[dict[str, Any]]:
    """Up to five quantile bins: `[{lo, hi, fill, label, wards}]`, lowest first.

    Five or fewer distinct values get one bin each. Otherwise each bin starts at the value found at
    the 0, 1/5, ... 4/5 rank of the sorted values; ties that land two starts on one value merge those
    bins. Every bin holds at least one ward, and no two bins share a range.
    """
    if not values:
        return []
    ordered = sorted(values.values())
    distinct = sorted(set(ordered))
    if len(distinct) <= n_bins:
        starts = distinct
    else:
        starts = sorted({ordered[k * len(ordered) // n_bins] for k in range(n_bins)})
    fills = _ramp_for(len(starts))
    bins: list[dict[str, Any]] = []
    for i, start in enumerate(starts):
        upper = starts[i + 1] if i + 1 < len(starts) else None
        members = [w for w in WARD_IDS if w in values and values[w] >= start and (upper is None or values[w] < upper)]
        hi = max(values[w] for w in members)
        bins.append({"lo": start, "hi": hi, "fill": fills[i], "label": "", "wards": members})
    fmt = _legend_formatter([b[k] for b in bins for k in ("lo", "hi")])
    for b in bins:
        b["label"] = _label(b["lo"], b["hi"], fmt)
    return bins


def _num(v: float) -> str:
    """A coordinate with at most one decimal and no trailing ".0"."""
    text = f"{v:.1f}"
    return text.removesuffix(".0")


TEXT_WIDTH = WIDTH - 48
AVG_GLYPH = 0.56  # average glyph width as a share of the font size, for a sans-serif


def _fit(text: str, size: int, smallest: int) -> str:
    """Font attributes that keep one line of text inside the figure: shrink the font for a long
    line, and past `smallest` squeeze it with textLength. An estimate, but a deterministic one."""
    fitted = size
    while fitted > smallest and len(text) * AVG_GLYPH * fitted > TEXT_WIDTH:
        fitted -= 1
    attrs = f'font-size="{fitted}"'
    if len(text) * AVG_GLYPH * fitted > TEXT_WIDTH:
        attrs += f' textLength="{TEXT_WIDTH}" lengthAdjust="spacingAndGlyphs"'
    return attrs


def missing_wards_warning(missing: list[str]) -> str | None:
    if not missing:
        return None
    if len(missing) == len(WARD_IDS):
        return (
            "No ward had a value for this range; every ward is drawn as no data. Some tables are not "
            "updated often: pass since/until for a range the table covers."
        )
    noun = "ward" if len(missing) == 1 else "wards"
    return f"No value for {noun} {', '.join(missing)}; drawn hatched as no data."


def map_era_warning(start: str) -> str | None:
    return MAP_ERA_WARNING if start < MAP_ERA_START else None


def render_ward_map(
    values: Mapping[str, float],
    shapes: WardShapes,
    *,
    title: str,
    metric_label: str,
    window: Mapping[str, str],
    dataset_id: str,
    citation: str,
    note: str | None = None,
) -> dict[str, Any]:
    """`note` is one more caption line, drawn above the range line and included in `spec.caption`
    (for example, that the values are totals and not rates); None draws the figure without it."""
    present = {w: float(values[w]) for w in WARD_IDS if w in values}
    missing = [w for w in WARD_IDS if w not in present]
    bins = quantile_bins(present)
    if window.get("start") and window.get("end"):
        range_text = f"{metric_label} by ward, {window['start']} to {window['end']} (end date not included)."
    else:
        range_text = f"{metric_label} by ward."
    caption = " ".join(part for part in (range_text, note, citation) if part)

    out: list[str] = [
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {WIDTH} {HEIGHT}" '
            f'class="ds-figure ds-ward-map" role="img" aria-label="{escape(title)}" '
            f'font-family="{escape(FONT)}" fill="{INK}">'
        ),
        (
            f'<defs><pattern id="{NO_DATA_ID}" patternUnits="userSpaceOnUse" width="8" height="8" '
            'patternTransform="rotate(45)"><rect width="8" height="8" fill="#fff"/>'
            f'<path d="M0 0v8" stroke="{HATCH}" stroke-width="3"/></pattern></defs>'
        ),
        f'<rect class="ds-background" width="{WIDTH}" height="{HEIGHT}" fill="#fff"/>',
        f'<text class="ds-title" x="24" y="38" {_fit(title, 24, 16)} font-weight="700">{escape(title)}</text>',
        f'<g class="ds-wards" transform="translate(0,{MAP_TOP})" stroke="{BORDER}" stroke-width="1">',
    ]
    # One group per shade (lowest first, then no data), so each ward path carries only its number
    # and its outline; the shade, the border and the stroke come from the groups.
    groups = [(b["fill"], b["wards"]) for b in bins] + [(NO_DATA_FILL, missing)]
    by_ward = {s.ward: s for s in shapes.wards}
    for fill, members in groups:
        if not members:
            continue
        out.append(f'<g class="ds-bin" fill="{fill}">')
        out += [f'<path data-ward="{ward}" d="{by_ward[ward].path}"/>' for ward in members]
        out.append("</g>")
    out.append(
        '<g class="ds-ward-labels" font-size="12" font-weight="600" text-anchor="middle" '
        'dominant-baseline="central" stroke="#fff" stroke-width="3" stroke-linejoin="round" '
        'paint-order="stroke">'
    )
    for shape in shapes.wards:
        x, y = shape.centroid
        out.append(f'<text x="{_num(x)}" y="{_num(y)}">{shape.ward}</text>')
    out.append("</g></g>")

    entries = [(b["fill"], b["label"]) for b in bins] + [(NO_DATA_FILL, "No data")]
    out.append(f'<g class="ds-legend" transform="translate({LEGEND_LEFT},{LEGEND_TOP})" font-size="13">')
    out.append(f'<text class="ds-legend-title" font-size="14" font-weight="600">{escape(metric_label)}</text>')
    out.append(f'<g class="ds-legend-swatches" stroke="{HATCH}" stroke-width="1">')
    out += [
        f'<rect y="{12 + i * LEGEND_ROW}" width="18" height="18" fill="{fill}"/>'
        for i, (fill, _) in enumerate(entries)
    ]
    out.append('</g><g class="ds-legend-labels">')
    out += [
        f'<text x="26" y="{26 + i * LEGEND_ROW}">{escape(label)}</text>' for i, (_, label) in enumerate(entries)
    ]
    out.append("</g></g>")
    if note:
        out.append(
            f'<text class="ds-caption ds-note" x="24" y="{CAPTION_TOP - 18}" {_fit(note, 12, 10)}>'
            f"{escape(note)}</text>"
        )
    out.append(
        f'<text class="ds-caption" x="24" y="{CAPTION_TOP}" {_fit(range_text, 12, 10)}>{escape(range_text)}</text>'
    )
    out.append(
        f'<text class="ds-caption" x="24" y="{CAPTION_TOP + 18}" {_fit(citation, 12, 10)}>{escape(citation)}</text>'
    )
    out.append("</svg>")

    warning = missing_wards_warning(missing)
    spec: dict[str, Any] = {
        "kind": "ward_map",
        "kindRule": {"rule": 0, "reason": "ward map: one value per ward"},
        "title": title,
        "caption": caption,
        "window": {"start": window["start"], "end": window["end"]},
        "series": [{
            "id": dataset_id, "label": metric_label,
            "points": [{"ward": w, "value": v} for w, v in present.items()],
        }],
        "bins": bins,
        "missing": missing,
        "citations": [{"series_id": dataset_id, "label": metric_label, "citation": citation}],
    }
    return {"svg": "".join(out), "spec": spec, "warnings": [warning] if warning else []}
