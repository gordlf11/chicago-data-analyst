"""Clerk eLMS helpers shared by the public tools and the hosted service's council ingest."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from chicago_data_analyst.core.store import COUNCIL_CACHE_DATASET_ID

PERSON_CACHE_TTL_DAYS = 30

# The wide record-number shape (legacy numbers such as "O2022-883" have fewer digits). Callers
# that need a stricter gate pass their own pattern to `clerk_url`.
RECORD_RE = re.compile(r"^[A-Za-z]{1,3}\d{4}-\d{1,7}$")

_VOTE_TO_TALLY_KEY = {
    "Yea": "yea",
    "Nay": "nay",
    "Not Voting": "notVoting",
    "Absent": "absent",
    "Recused": "recused",
    "Vacant": "vacant",
}
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def sanitize(text: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub("", text or "")).strip()


def ward_key(ward: Any) -> str:
    """A ward as its plain number ("1"…"50"). The Clerk prints single digits zero-padded ("01");
    this strips the padding so every caller compares wards the same way."""
    text = str(ward).strip()
    return str(int(text)) if text.isdigit() else text


def tally(votes: list[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(_VOTE_TO_TALLY_KEY.values(), 0)
    for vote in votes:
        key = _VOTE_TO_TALLY_KEY.get(vote.get("vote") or "")
        if key:
            counts[key] += 1
    return counts


def clerk_url(record_number: str, matter_id: str, pattern: re.Pattern[str] = RECORD_RE) -> str:
    if not pattern.match(record_number or ""):
        return ""
    return f"https://chicityclerkelms.chicago.gov/matter/?matterId={matter_id}"


def resolve_ward(
    clerk: Any, cache_store: Any, person_id: str | None, now: datetime,
) -> tuple[str | None, bool]:
    """Resolve a person id to a ward string, using a 30-day cache. Returns `(ward, had_error)` —
    `had_error` is True both for a failed lookup and for a lookup that succeeds with no ward, so
    the caller counts exactly one error per unresolvable seat while leaving that seat blank.
    """
    if not person_id:
        return None, True

    cached = cache_store.get_cache(COUNCIL_CACHE_DATASET_ID, f"person:{person_id}")
    if cached is not None:
        cached_at = cached.get("cached_at")
        if cached_at and now - datetime.fromisoformat(cached_at) <= timedelta(days=PERSON_CACHE_TTL_DAYS):
            ward = cached.get("ward")
            return (ward_key(ward), False) if ward else (None, True)

    try:
        person = clerk.person(person_id)
    except Exception:  # noqa: BLE001 — one bad person lookup must not fail the whole call
        return None, True

    ward = person.get("ward")
    cache_store.put_cache(
        COUNCIL_CACHE_DATASET_ID, f"person:{person_id}", {"ward": ward, "cached_at": now.isoformat()},
    )
    return (ward_key(ward), False) if ward else (None, True)
