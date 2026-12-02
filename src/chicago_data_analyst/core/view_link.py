"""A link to a hosted page that shows the same by-ward values a tool just returned.

Off unless the server is given a page address (`CHI_VIEW_LINK_BASE`): a local install has none and
returns no link. The page is expected to read `metric`, `from`, `to` and `scale` from its query
string, with `to` INCLUDED in the range (the tools' own end date is not included, so the link
carries the day before it). Pure: builds text, calls nothing.
"""

from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import urlencode

# (dataset id, metric label) -> the page's metric key. Only these have a hosted view.
VIEW_METRICS: dict[tuple[str, str], str] = {
    ("ijzp-q8t2", "Incidents"): "crime",
    ("ydr8-5enu", "Permits issued"): "permits",
    ("ydr8-5enu", "Reported construction cost"): "construction",
    ("v6vf-nfxy", "Requests"): "requests",
    ("r5kz-chrr", "Licenses issued"): "licenses",
}
# The page draws the ward map in force since May 2023 and shows nothing earlier.
EARLIEST_START = date(2023, 5, 1)
LINK_SOURCE = "chicago-mcp"
LINK_MEDIUM = "connector"


def view_link_base(value: str | None) -> str | None:
    """The configured page address, or None when it is blank or not an https address."""
    text = (value or "").strip()
    return text if text.startswith("https://") and "?" not in text and "#" not in text else None


def ward_view_url(
    base: str | None, dataset_id: str, metric_label: str, start: str, end: str, scale: str, tool: str,
) -> str | None:
    """The page address for these values, or None when there is no page for them: no base, a metric
    the page does not carry, a range that starts before the page's first day, or one too short to
    express once the end date is moved back a day."""
    key = VIEW_METRICS.get((dataset_id, metric_label))
    if base is None or key is None:
        return None
    first, last = date.fromisoformat(start), date.fromisoformat(end) - timedelta(days=1)
    if first < EARLIEST_START or first >= last:
        return None
    query = {"metric": key, "from": first.isoformat(), "to": last.isoformat()}
    if scale == "per_capita":
        query["scale"] = "per_capita"
    query |= {"utm_source": LINK_SOURCE, "utm_medium": LINK_MEDIUM, "utm_campaign": tool}
    return f"{base}?{urlencode(query)}"
