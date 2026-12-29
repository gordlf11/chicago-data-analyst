from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import date, datetime, timedelta
from typing import Any

import requests

DEFAULT_MIN_INTERVAL_SECONDS = 0.25
DEFAULT_MAX_RETRIES = 3
DEFAULT_TIMEOUT_SECONDS = 30
PAGE_SIZE = 50


class ClerkError(Exception):
    """Raised for any Clerk eLMS API failure: a 4xx (other than 429) or retries exhausted.

    `status` is the Clerk's HTTP status when it answered; `kind` is a fixed word ("http", "network",
    "timeout", "invalid_body") for the log's `upstream error` line. Neither changes the message."""

    def __init__(self, *args: object, status: int | None = None, kind: str | None = None) -> None:
        super().__init__(*args)
        self.status = status
        self.kind = kind


class ClerkNotFound(ClerkError):
    """A 404: the Clerk has no such record. A `ClerkError`, so callers that catch that behave as before."""


class ClerkClient:
    """A rate-limited, retrying client over the City Clerk eLMS API
    (`https://api.chicityclerkelms.chicago.gov`).

    Every call is throttled to at least `min_interval` seconds apart (default 4 requests/second)
    and retries on 429/5xx with backoff, up to `max_retries` times. `sleep` and `clock` are injected
    so tests never actually wait. The spacing holds across threads: a public server runs tools on
    worker threads, and they share one client.
    """

    def __init__(
        self,
        base: str,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._base = base.rstrip("/")
        self._session = session or requests.Session()
        self._sleep = sleep
        self._min_interval = min_interval
        self._max_retries = max_retries
        self._clock = clock
        self._last_call: float | None = None
        self._throttle_lock = threading.Lock()

    def meetings_since(self, start: datetime, body: str | None = None) -> Iterator[dict[str, Any]]:
        filter_str = f"date ge {_iso(start)}"
        if body:
            filter_str += f" and body eq '{body}'"

        skip = 0
        while True:
            data = self._get(
                "/meeting",
                params={"filter": filter_str, "top": str(PAGE_SIZE), "skip": str(skip), "sort": "date asc"},
            )
            rows = data.get("data") or []
            yield from rows

            meta = data.get("meta") or {}
            skip += len(rows)  # not PAGE_SIZE: a short page mid-set must not skip rows
            count = meta.get("count")
            pages = meta.get("pages")
            if not rows:
                return
            if count is not None and skip >= count:
                return
            if pages is not None and (skip // PAGE_SIZE) >= pages:
                return

    def matters_page(self, cursor: datetime, skip: int = 0, top: int = PAGE_SIZE) -> dict[str, Any]:
        """One page of `GET /matter?filter=finalActionDate ge <cursor> and routine eq 'NO'`,
        sorted ascending by `finalActionDate` (meeting agendas can omit voted matters, so this walks
        the matters themselves). The caller drives paging itself (rather than this returning a
        flat iterator) because it must persist its cursor after every page, not just at the end of
        the whole run.
        """
        filter_str = f"finalActionDate ge {_iso(cursor)} and routine eq 'NO'"
        return self._get(
            "/matter",
            params={"filter": filter_str, "top": str(top), "skip": str(skip), "sort": "finalActionDate asc"},
        )

    def matters_search(
        self,
        query: str,
        on: str | None = None,
        since: str | None = None,
        until: str | None = None,
        top: int = 10,
        skip: int = 0,
    ) -> tuple[list[dict[str, Any]], int | None]:
        """One page of a keyword search (`skip` rows in) and the Clerk's count of all matches (None
        when it gives none). Keyword search over matters, optionally bounded by `finalActionDate`.

        `on` is one calendar day; `since` is inclusive; `until` is inclusive of that whole day.
        Dates are `YYYY-MM-DD`; a malformed one raises `ValueError` (the caller validates).
        """
        params = {"search": query, "top": str(top)}
        if skip:
            params["skip"] = str(skip)
        clauses: list[str] = []
        if on:
            clauses.append(f"finalActionDate ge {_day(on)}")
            clauses.append(f"finalActionDate lt {_day(on, plus_days=1)}")
        if since:
            clauses.append(f"finalActionDate ge {_day(since)}")
        if until:
            clauses.append(f"finalActionDate lt {_day(until, plus_days=1)}")
        if clauses:
            params["filter"] = " and ".join(clauses)
        data = self._get("/matter", params=params)
        count = (data.get("meta") or {}).get("count")
        return data.get("data") or [], count if isinstance(count, int) else None

    def matter_by_record(self, record_number: str) -> dict[str, Any] | None:
        """The full matter for a record number such as `O2022-883`, or None if there is none."""
        if "'" in record_number:
            raise ClerkError("invalid record number")
        found = self._get(
            "/matter", params={"filter": f"recordNumber eq '{record_number}'", "top": "1"}
        )
        rows = found.get("data") or []
        if not rows or not rows[0].get("matterId"):
            return None
        return self.matter(str(rows[0]["matterId"]))

    def matter(self, matter_id: str) -> dict[str, Any]:
        return self._get(f"/matter/{matter_id}", params={})

    def meeting(self, meeting_id: str) -> dict[str, Any]:
        return self._get(f"/meeting/{meeting_id}", params={})

    def person(self, person_id: str) -> dict[str, Any]:
        return self._get(f"/person/{person_id}", params={})

    def _throttle(self) -> None:
        """Wait until at least `min_interval` after the previous request's start, then mark this one.

        The lock covers only the arithmetic: each caller reserves its start time (`_last_call`) before
        it sleeps, so a concurrent caller spaces itself after that reservation instead of after a
        stale one, and no thread sleeps holding the lock. After the sleep the mark moves to the actual
        time if that is later (an oversleep), as the single-threaded version always did."""
        with self._throttle_lock:
            now = self._clock()
            wait = 0.0 if self._last_call is None else self._min_interval - (now - self._last_call)
            self._last_call = now + max(wait, 0.0)
        if wait > 0:
            self._sleep(wait)
            with self._throttle_lock:
                self._last_call = max(self._last_call, self._clock())

    def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        url = f"{self._base}{path}"
        attempt = 0
        while True:
            self._throttle()
            try:
                resp = self._session.get(url, params=params, timeout=DEFAULT_TIMEOUT_SECONDS)
            except requests.RequestException as exc:
                attempt += 1
                if attempt > self._max_retries:
                    kind = "timeout" if isinstance(exc, requests.Timeout) else "network"
                    raise ClerkError(f"network error calling Clerk API: {exc}", kind=kind) from exc
                self._sleep(_backoff(attempt))
                continue

            if resp.status_code == 429 or resp.status_code >= 500:
                attempt += 1
                if attempt > self._max_retries:
                    raise ClerkError(
                        f"Clerk API returned {resp.status_code} for {url} after {attempt} attempts",
                        status=resp.status_code, kind="http",
                    )
                self._sleep(_backoff(attempt))
                continue

            if resp.status_code == 404:
                raise ClerkNotFound(f"Clerk API has no such record: {url}", status=404, kind="http")
            if resp.status_code >= 400:
                raise ClerkError(
                    f"Clerk API rejected the request: {resp.status_code} {url}", status=resp.status_code, kind="http",
                )

            try:
                result = resp.json()
            except ValueError as exc:
                # A 200 with a non-JSON body (an HTML error/proxy page) must surface as a
                # ClerkError like any other API failure, not as a raw exception type the caller
                # doesn't know to catch.
                raise ClerkError(
                    f"Clerk API returned a non-JSON body for {url}: {exc}", status=resp.status_code, kind="invalid_body",
                ) from exc
            return result if isinstance(result, dict) else {}


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _day(value: str, plus_days: int = 0) -> str:
    return (date.fromisoformat(value) + timedelta(days=plus_days)).strftime("%Y-%m-%dT00:00:00Z")


def _backoff(attempt: int) -> float:
    return 0.5 * attempt
