"""The two City Council tools: `search_legislation` and `get_roll_call`.

Both read the Office of the City Clerk's eLMS API live and return the Clerk's record as published.
Every payload is built field by field from named Clerk keys — a Clerk dict is never copied — so
nothing the Clerk (or anything else) adds to a record can pass through. Every Clerk-sourced string
goes through `sanitize`.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

from chicago_data_analyst.core.clerk import ClerkError, ClerkNotFound
from chicago_data_analyst.core.clerk_shared import (
    RECORD_RE,
    clerk_url,
    resolve_ward,
    sanitize,
    tally,
    ward_key,
)
from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.services import Services

SEARCH_CITATION = "Office of the City Clerk, City of Chicago — eLMS."
NO_ROLL_CALL_NOTE = "The Clerk's record shows no recorded roll call for this matter."
CLERK_DOWN_MESSAGE = "The City Clerk's system did not answer. Try again in a minute."

MAX_QUERY_LENGTH = 200
MAX_RECORD_LENGTH = 40
MIN_LIMIT, MAX_LIMIT = 1, 25
MIN_YEAR, MAX_YEAR = 1900, 2100
WARD_COUNT = 50
# Wall-clock budget for one call's ward lookups. The shared ClerkClient keeps its own retry and
# timeout defaults (the ingest uses them); this caps how long a single roll call can spend on them.
WARD_LOOKUP_BUDGET_SECONDS = 40.0
WARDS_CUT_SHORT_NOTE = (
    "Some members' wards could not be looked up and are shown as null; ask again to fill "
    "them in (wards already found are remembered, so the next call continues where this one stopped)."
)

WARDS_MISSING_NOTE = (
    "Some voters carry no ward in the Clerk's record and are shown as null, so the list for ward "
    "{ward} may be incomplete."
)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_NIL_GUID_RE = re.compile(r"^[0-]+$")
_GUID_RE = re.compile(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$")


def _citation(record: str) -> str:
    return f"Office of the City Clerk, City of Chicago — eLMS, {record}."


def _text(value: Any) -> str:
    return sanitize(value) if isinstance(value, str) else ""


def _text_or_none(value: Any) -> str | None:
    return _text(value) or None


def _day_or_none(value: Any) -> str | None:
    text = _text(value)[:10]
    return text if _DATE_RE.match(text) else None


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


# --- validation (all of it runs before any network call) -----------------------------------------

def _validate_query(query: Any) -> str:
    if not isinstance(query, str) or not query.strip():
        raise ToolError("INVALID_QUERY", "Give a search phrase, e.g. \"Morton Salt\" or \"bike lanes\".")
    text = query.strip()
    if len(text) > MAX_QUERY_LENGTH:
        raise ToolError("INVALID_QUERY", f"The search phrase is too long (at most {MAX_QUERY_LENGTH} characters).")
    return text


def _validate_date(name: str, value: Any) -> date | None:
    if value is None:
        return None
    bad = ToolError("INVALID_DATE", f"`{name}` must be a calendar date written YYYY-MM-DD, e.g. 2022-03-23.")
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise bad
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise bad from None
    if not MIN_YEAR <= day.year <= MAX_YEAR:
        raise ToolError("INVALID_DATE", f"`{name}` must fall between {MIN_YEAR} and {MAX_YEAR}.")
    return day


def _clamp_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ToolError("INVALID_ARGUMENT", f"`limit` must be a whole number from {MIN_LIMIT} to {MAX_LIMIT}.")
    return max(MIN_LIMIT, min(MAX_LIMIT, limit))


def _parse_record(record: Any) -> tuple[str, str]:
    """`("record", "O2022-883")` or `("matter_id", "<guid>")`; anything else is refused."""
    refuse = ToolError(
        "INVALID_RECORD",
        "Give a Clerk record number such as O2022-883 (or the matter's id from its Clerk page).",
    )
    if not isinstance(record, str):
        raise refuse
    text = record.strip()
    if not text or len(text) > MAX_RECORD_LENGTH:
        raise refuse
    if RECORD_RE.match(text):
        return "record", text.upper()
    if _GUID_RE.match(text):
        return "matter_id", text.upper()  # the Clerk's ids are upper case and its lookup is case-sensitive
    raise refuse


def _validate_ward(ward: Any) -> str | None:
    if ward is None:
        return None
    if isinstance(ward, int) and not isinstance(ward, bool):
        ward = str(ward)
    text = ward.strip() if isinstance(ward, str) else ""
    if not text.isdigit() or not 1 <= int(text) <= WARD_COUNT:
        raise ToolError("INVALID_ARGUMENT", f"`ward` must be a ward number from 1 to {WARD_COUNT}.")
    return ward_key(text)


# --- search_legislation --------------------------------------------------------------------------

def _validate_offset(offset: Any) -> int:
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ToolError("INVALID_ARGUMENT", "`offset` must be a whole number, 0 or more.")
    return offset


def _page_note(offset: int, shown: int, total: int | None, truncated: bool) -> str | None:
    if truncated:
        of = "" if total is None else f" of {total}"
        return (
            f"Showing matters {offset + 1} to {offset + shown}{of}; there are more. "
            f"Call again with offset={offset + shown} for the next page."
        )
    if not shown and total:
        return f"`offset` {offset} is past the end: the search has {total} matters."
    return None

def _matter_row(row: dict[str, Any]) -> dict[str, Any]:
    record = _text(row.get("recordNumber"))
    matter_id = _text(row.get("matterId"))
    return {
        "record": record,
        "title": _text(row.get("title")) or _text(row.get("shortTitle")),
        # `subStatus` is the readable one ("Passed"); `status` is a code ("90-Final").
        "status": _text_or_none(row.get("subStatus")) or _text_or_none(row.get("status")),
        "sponsor": _text_or_none(row.get("filingSponsor")),
        "introduced": _day_or_none(row.get("introductionDate")),
        "final_action": _day_or_none(row.get("finalActionDate")),
        "clerk_url": clerk_url(record, matter_id) if matter_id else "",
    }


_SEARCH_OPERATORS = frozenset('"+|-*()')


def all_words(text: str) -> str:
    """The query as sent to the Clerk. The Clerk's search matches a matter holding ANY word of a
    plain query and lists the newest first, so several words return unrelated recent matters. A
    plain query of several words is sent with `+` between them, which the Clerk reads as "all of
    these". A query that already uses the Clerk's operators (quotes, `+`, `|`, `-`, `*`,
    brackets) is sent as written."""
    words = text.split()
    if len(words) < 2 or _SEARCH_OPERATORS & set(text):
        return text
    return " + ".join(words)


def search_legislation_payload(
    services: Services,
    query: str,
    on: str | None,
    since: str | None,
    until: str | None,
    limit: int,
    offset: int = 0,
) -> dict[str, Any]:
    text = _validate_query(query)
    _validate_date("on", on)
    since_day = _validate_date("since", since)
    until_day = _validate_date("until", until)
    if since_day and until_day and since_day > until_day:
        raise ToolError("INVALID_DATE", "`since` must not be later than `until`.")
    top = _clamp_limit(limit)
    skip = _validate_offset(offset)

    try:
        rows, total = services.clerk.matters_search(
            all_words(text), on=on, since=since, until=until, top=top, skip=skip,
        )
    except ClerkError:
        raise ToolError("CLERK_UNAVAILABLE", CLERK_DOWN_MESSAGE) from None

    page = rows[:top]
    matters = [_matter_row(row) for row in _dicts(page)]
    # Counted in the Clerk's rows, not the matters kept, so the next page starts where this one ended.
    truncated = skip + len(page) < total if total is not None else len(page) == top
    truncated = truncated and bool(page)
    return {
        "query": text,
        "match": "all_words" if all_words(text) != text else "as_written",
        "filters": {"on": on, "since": since, "until": until},
        "count": len(matters),
        "total": total,
        "offset": skip,
        "truncated": truncated,
        "next_offset": skip + len(page) if truncated else None,
        "note": _page_note(skip, len(page), total, truncated),
        "matters": matters,
        "citation": SEARCH_CITATION,
    }


# --- get_roll_call -------------------------------------------------------------------------------

def _ward_sort_key(vote: dict[str, Any]) -> tuple[int, int, str]:
    ward = vote["ward"]
    if isinstance(ward, str) and ward.isdigit():
        return 0, int(ward), vote["name"]
    return 1, 0, vote["name"]


class _NoLookups:
    """Stands in for the Clerk once the lookup budget is spent: `resolve_ward` still answers from
    the cache, but makes no network call (a failed lookup is not cached, so nothing is lost)."""

    def __init__(self) -> None:
        self.skipped = False

    def person(self, person_id: str) -> dict[str, Any]:
        self.skipped = True
        raise ClerkError("ward lookup budget spent")


class _WatchedLookups:
    """Passes person lookups to the Clerk and notes whether any of them failed in a way that asking
    again could fix. `resolve_ward` swallows the failure (leaving the ward null and uncached); this
    keeps the fact for the note. A 404 means the Clerk has no such person: the ward stays null, but
    that is the Clerk's record, not a failed lookup."""

    def __init__(self, clerk: Any) -> None:
        self._clerk = clerk
        self.failed = False

    def person(self, person_id: str) -> dict[str, Any]:
        try:
            person: dict[str, Any] = self._clerk.person(person_id)
        except ClerkNotFound:
            raise
        except Exception:
            self.failed = True
            raise
        return person


def _newest_first(action: dict[str, Any]) -> str:
    return _day_or_none(action.get("actionDate")) or ""


def get_roll_call_payload(
    services: Services,
    record: str,
    ward: str | int | None,
    now: datetime | None = None,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    kind, key = _parse_record(record)
    only_ward = _validate_ward(ward)
    now = now or datetime.now(UTC)

    try:
        matter = services.clerk.matter_by_record(key) if kind == "record" else services.clerk.matter(key)
    except ClerkNotFound:
        raise ToolError("UNKNOWN_RECORD", f"The Clerk has no matter {key}.") from None
    except ClerkError:
        raise ToolError("CLERK_UNAVAILABLE", CLERK_DOWN_MESSAGE) from None
    if not isinstance(matter, dict) or not matter:
        raise ToolError("UNKNOWN_RECORD", f"The Clerk has no matter {key}.")

    # The Clerk's own number, case and all (about one matter in seven is "Or…"); the typed value
    # only when the matter carries no usable number.
    own_number = _text(matter.get("recordNumber"))
    record_number = own_number if RECORD_RE.match(own_number) else key
    matter_id = _text(matter.get("matterId"))

    wards: dict[str, str | None] = {}  # person id -> ward, for this call (the store caches across calls)
    deadline = clock() + WARD_LOOKUP_BUDGET_SECONDS
    no_lookups = _NoLookups()
    watched = _WatchedLookups(services.clerk)

    def _ward_of(person_id: Any) -> str | None:
        pid = person_id.strip() if isinstance(person_id, str) else ""
        if not pid or _NIL_GUID_RE.match(pid):  # no person (a vacant seat carries the nil GUID)
            return None
        if pid not in wards:
            clerk: Any = watched if not no_lookups.skipped and clock() < deadline else no_lookups
            wards[pid] = resolve_ward(clerk, services.store, pid, now)[0]
        return wards[pid]

    # Roll calls are returned newest first (the Clerk sends actions that way; sorted here so the
    # order holds whatever arrives). The sort is stable, so same-day actions keep the Clerk's order.
    roll_calls: list[dict[str, Any]] = []
    unresolved = False  # some voter's ward is null, so a ward filter cannot prove an absence
    for action in sorted(_dicts(matter.get("actions")), key=_newest_first, reverse=True):
        raw_votes = _dicts(action.get("votes"))
        if not raw_votes:
            continue
        votes = [
            {"name": _text(v.get("voterName")), "ward": _ward_of(v.get("personId")), "vote": _text(v.get("vote"))}
            for v in raw_votes
        ]
        unresolved = unresolved or any(v["ward"] is None for v in votes)
        if only_ward is not None:
            votes = [v for v in votes if v["ward"] == only_ward]
        roll_calls.append({
            "date": _day_or_none(action.get("actionDate")),
            "body": _text(action.get("actionByName")),
            "action": _text(action.get("actionName")),
            "tally": tally(raw_votes),
            "votes": sorted(votes, key=_ward_sort_key),
        })

    note: str | None = None
    if not roll_calls:
        note = NO_ROLL_CALL_NOTE
    elif no_lookups.skipped or watched.failed:
        note = WARDS_CUT_SHORT_NOTE
        if only_ward is not None:
            note += f" The list for ward {only_ward} may be incomplete for the same reason."
    elif only_ward is not None and unresolved:
        note = WARDS_MISSING_NOTE.format(ward=only_ward)
    elif only_ward is not None and not any(rc["votes"] for rc in roll_calls):
        note = f"No vote from ward {only_ward} appears in the Clerk's roll calls for this matter."

    return {
        "record": record_number,
        "title": _text(matter.get("title")) or _text(matter.get("shortTitle")),
        "clerk_url": clerk_url(record_number, matter_id) if matter_id else "",
        "roll_calls": roll_calls,
        "note": note,
        "citation": _citation(record_number),
    }
