from __future__ import annotations

from collections.abc import Sequence
from html import escape
from math import ceil
from typing import Any

from chicago_data_analyst.core.models import QueryResult

VIEWBOX = "0 0 640 360"


def _resolve_kind(kind: str, result: QueryResult) -> tuple[str, dict[str, Any]]:
    if kind != "auto":
        return kind, {"rule": 0, "reason": "caller forced kind"}
    if len(result.series) <= 1:
        return "reframe", {"rule": 1, "reason": "single latest-value ask"}
    return "line", {"rule": 2, "reason": "full window series"}


def _points_to_polyline(series: Sequence[dict[str, Any]]) -> str:
    if not series:
        return ""
    values = [p["value"] for p in series]
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1.0
    width, height, pad = 600.0, 320.0, 20.0
    step = width / max(len(series) - 1, 1)
    coords = []
    for i, p in enumerate(series):
        x = pad + i * step
        y = pad + height * (1 - (p["value"] - lo) / span)
        coords.append(f"{x:.1f},{y:.1f}")
    return " ".join(coords)


def _render_line(result: QueryResult, title: str) -> str:
    points = _points_to_polyline(result.series)
    return (
        f'<svg viewBox="{VIEWBOX}" class="ds-figure" role="img" aria-label="{escape(title)}">'
        f'<polyline class="ds-line" points="{points}" fill="none" stroke="currentColor" />'
        f"</svg>"
    )


def _render_columns(result: QueryResult, title: str) -> str:
    values = [p["value"] for p in result.series] or [0.0]
    hi = max(values) or 1.0
    width, height, pad, gap = 600.0, 320.0, 20.0, 4.0
    bar_w = (width / max(len(values), 1)) - gap
    bars = []
    for i, v in enumerate(values):
        h = height * (v / hi)
        x = pad + i * (bar_w + gap)
        y = pad + (height - h)
        bars.append(f'<rect class="ds-bar" x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{h:.1f}" />')
    return f'<svg viewBox="{VIEWBOX}" class="ds-figure" role="img" aria-label="{escape(title)}">' + "".join(bars) + "</svg>"


def _render_reframe(result: QueryResult, title: str) -> str:
    value = result.current
    return (
        f'<svg viewBox="{VIEWBOX}" class="ds-figure ds-reframe" role="img" aria-label="{escape(title)}">'
        f'<text class="ds-reframe-value" x="320" y="180" text-anchor="middle">{value:g}</text>'
        f"</svg>"
    )


# The labelled figure's plot area, inside VIEWBOX.
_LEFT, _RIGHT, _TOP, _BOTTOM = 70.0, 620.0, 48.0, 296.0
_MAX_PERIOD_LABELS = 7


def _text(cls: str, x: float, y: float, size: int, body: str, anchor: str = "start") -> str:
    return (
        f'<text class="{cls}" x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" '
        f'fill="currentColor">{escape(body)}</text>'
    )


def _tick(value: float) -> str:
    for size, suffix in ((1e9, "B"), (1e6, "M"), (1e4, "K")):
        if abs(value) >= size:
            return f"{value / (1e3 if suffix == 'K' else size):,.4g}{suffix}"
    return f"{value:,.0f}" if abs(value) >= 10 else f"{value:g}"


def _title(heading: str) -> str:
    # One line: a long heading is squeezed to the figure's width.
    fit = ' textLength="616" lengthAdjust="spacingAndGlyphs"' if len(heading) > 72 else ""
    return (
        f'<text class="ds-title" x="12" y="26" font-size="15" font-weight="700" fill="currentColor"{fit}>'
        f"{escape(heading)}</text>"
    )


def _partial_note(partial: Sequence[dict[str, Any]]) -> str:
    if not partial:
        return ""
    spans = "; ".join(f"{p['period']} covers {p['from']} to {p['through']}" for p in partial)
    return _text("ds-note", 12, 346, 11, f"* Partial period: {spans}.")


def _period_label(period: str, partial: set[str]) -> str:
    return f"{period}*" if period in partial else period


def _render_labelled(
    result: QueryResult, kind: str, label: str, heading: str, partial: Sequence[dict[str, Any]],
) -> str:
    """The figure with a title, period labels, value labels and partial periods marked (dashed line,
    hollow point or faded column, and an asterisk on the period)."""
    series = list(result.series)
    clipped = {p["period"] for p in partial}
    shown = [p for p in partial if p["period"] in {pt["period"] for pt in series}]
    css = "ds-figure ds-reframe" if kind == "reframe" else "ds-figure"
    out = [f'<svg viewBox="{VIEWBOX}" class="{css}" role="img" aria-label="{escape(label)}">', _title(heading)]
    if kind == "reframe":
        out.append(
            f'<text class="ds-reframe-value" x="320" y="185" font-size="56" text-anchor="middle" '
            f'fill="currentColor">{result.current:,.10g}</text>'
        )
        if series:
            out.append(_text("ds-tick", 320, 225, 14, _period_label(series[-1]["period"], clipped), "middle"))
            shown = [p for p in shown if p["period"] == series[-1]["period"]]
        out.append(_partial_note(shown))
        return "".join(out) + "</svg>"

    values: list[float] = [float(p["value"]) for p in series] or [0.0]
    lo, hi = min(0.0, *values), max(0.0, *values)
    span = (hi - lo) or 1.0

    def y_of(value: float) -> float:
        return _BOTTOM - (_BOTTOM - _TOP) * (value - lo) / span

    for value in sorted({lo, (lo + hi) / 2, hi}):
        out.append(
            f'<line class="ds-grid" x1="{_LEFT}" x2="{_RIGHT}" y1="{y_of(value):.1f}" y2="{y_of(value):.1f}" '
            'stroke="currentColor" stroke-opacity="0.2" />'
        )
        out.append(_text("ds-tick", _LEFT - 8, y_of(value) + 4, 11, _tick(value), "end"))

    n = len(series)
    if kind == "columns":
        slot = (_RIGHT - _LEFT) / max(n, 1)
        xs = [_LEFT + slot * (i + 0.5) for i in range(n)]
        for x, point in zip(xs, series, strict=True):
            faded = point["period"] in clipped
            top, base = sorted((y_of(point["value"]), y_of(0.0)))
            out.append(
                f'<rect class="ds-bar{" ds-partial" if faded else ""}" x="{x - slot * 0.4:.1f}" y="{top:.1f}" '
                f'width="{slot * 0.8:.1f}" height="{base - top:.1f}" fill="currentColor"'
                f'{" fill-opacity=" + chr(34) + "0.4" + chr(34) if faded else ""} />'
            )
    else:
        # Inset from the axis so the first label and point stay clear of the value labels.
        first, last = _LEFT + 24, _RIGHT - 24
        xs = [first + (last - first) * i / (n - 1) for i in range(n)] if n > 1 else [(first + last) / 2] * n
        run: list[str] = []

        def flush() -> None:
            if len(run) > 1:
                out.append(f'<polyline class="ds-line" points="{" ".join(run)}" fill="none" stroke="currentColor" />')
            run.clear()

        for i, point in enumerate(series):
            y = y_of(point["value"])
            faded = point["period"] in clipped
            if i and (faded or series[i - 1]["period"] in clipped):
                flush()
                out.append(
                    f'<line class="ds-line ds-partial" x1="{xs[i - 1]:.1f}" y1="{y_of(series[i - 1]["value"]):.1f}" '
                    f'x2="{xs[i]:.1f}" y2="{y:.1f}" stroke="currentColor" stroke-dasharray="4 4" />'
                )
            if not faded:
                run.append(f"{xs[i]:.1f},{y:.1f}")
        flush()
        for x, point in zip(xs, series, strict=True):
            faded = point["period"] in clipped
            paint = 'r="4" fill="none" stroke="currentColor"' if faded else 'r="2.5" fill="currentColor"'
            out.append(
                f'<circle class="ds-point{" ds-partial" if faded else ""}" cx="{x:.1f}" '
                f'cy="{y_of(point["value"]):.1f}" {paint} />'
            )

    step = max(1, ceil(n / _MAX_PERIOD_LABELS))
    for i in range(n - 1, -1, -step):
        out.append(_text("ds-tick", xs[i], _BOTTOM + 20, 11, _period_label(series[i]["period"], clipped), "middle"))
    out.append(_partial_note(shown))
    return "".join(out) + "</svg>"


def chart_figure(
    result: QueryResult,
    kind: str = "auto",
    title: str = "",
    caption: str = "",
    heading: str | None = None,
    partial: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """With a `heading`, the labelled figure (`partial` lists the clipped periods); without one, the
    bare figure the site styles and draws its own labels around."""
    resolved_kind, kind_rule = _resolve_kind(kind, result)
    label = title or result.metric_label

    if heading is not None:
        svg = _render_labelled(result, resolved_kind, label, heading, partial)
    elif resolved_kind == "reframe":
        svg = _render_reframe(result, label)
    elif resolved_kind == "columns":
        svg = _render_columns(result, label)
    else:
        svg = _render_line(result, label)

    spec: dict[str, Any] = {
        "kind": resolved_kind,
        "kindRule": kind_rule,
        "title": label,
        "caption": caption,
        "series": [{"id": result.dataset_id, "label": result.metric_label, "points": result.series}],
        "citations": [{"series_id": result.dataset_id, "label": result.metric_label}],
    }
    return {"svg": svg, "spec": spec, "warnings": []}
