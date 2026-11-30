"""Tool arguments a model naturally sends as numbers: a ward, a geography value, a count.

Models send `27` as often as `"27"`; these turn either into what the payload functions already take
(strings for wards and geographies, ints for counts). The MCP adapter calls them; the hosted `/v1`
routes pass query-string text straight to the payload functions and never come through here.
"""

from __future__ import annotations

from typing import Any

from chicago_data_analyst.core.errors import ToolError


def _whole(name: str, value: Any) -> int | str:
    """An int (bool excluded, an integral float allowed) as an int; a string unchanged; else refused."""
    if isinstance(value, bool):
        raise ToolError("INVALID_ARGUMENT", f"`{name}` must be a whole number, not true/false.")
    if isinstance(value, float):
        if not value.is_integer():
            raise ToolError("INVALID_ARGUMENT", f"`{name}` must be a whole number, not {value}.")
        return int(value)
    if isinstance(value, int | str):
        return value
    raise ToolError("INVALID_ARGUMENT", f"`{name}` must be a number or a string.")


def ward_arg(value: Any, name: str = "ward") -> str | None:
    """A ward as its plain number: 27, "27", " 27 ", "027" and 27.0 all give "27". A string that is not
    digits is passed on unchanged, so the tool's own check reports it as before."""
    if value is None:
        return None
    whole = _whole(name, value)
    if isinstance(whole, int):
        return str(whole)
    text = whole.strip()
    return str(int(text)) if text.isdigit() else whole


def geo_arg(geo_grain: str, value: Any) -> str | None:
    """A geography value: a ward by `ward_arg`; any other geography (community area, beat, ZIP,
    district) keeps its string exactly as given, and a number becomes its plain string form."""
    if geo_grain == "ward":
        return ward_arg(value, "geo_value")
    if value is None:
        return None
    return str(_whole("geo_value", value))


def count_arg(value: Any, name: str = "limit") -> int:
    """A count: 10, "10", " 10 " and 10.0 all give 10."""
    whole = _whole(name, value)
    if isinstance(whole, int):
        return whole
    text = whole.strip()
    if not text.isdigit():
        raise ToolError("INVALID_ARGUMENT", f"`{name}` must be a whole number, not {whole!r}.")
    return int(text)
