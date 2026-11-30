from __future__ import annotations

from collections.abc import Sequence
from html import escape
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


def chart_figure(
    result: QueryResult,
    kind: str = "auto",
    title: str = "",
    caption: str = "",
) -> dict[str, Any]:
    resolved_kind, kind_rule = _resolve_kind(kind, result)
    label = title or result.metric_label

    if resolved_kind == "reframe":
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
