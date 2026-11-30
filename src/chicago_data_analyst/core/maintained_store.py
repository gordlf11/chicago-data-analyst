"""The store `serve` runs on: any `Store`, with best-effort writes and a cache that sweeps itself.

A long-running server keeps its cache on a disk that may be memory-backed and small. There a full
disk must not fail a call (the result is in hand; only the copy is lost), and expired entries must not
pile up until the process is killed. The sweep runs on the write path, every `sweep_every` cache
writes, not on a timer: a server whose CPU is throttled between requests may never run a timer.
"""

from __future__ import annotations

import threading
from typing import Any

from chicago_data_analyst.core.logging_ import log
from chicago_data_analyst.core.store import Store

DEFAULT_SWEEP_EVERY = 200
DEFAULT_SWEEP_DAYS = 1

# One line per process, however many writes fail: a full disk fails every write after the first.
_write_failure_logged = False
_log_lock = threading.Lock()


def _note_write_failure(exc: BaseException) -> None:
    global _write_failure_logged
    with _log_lock:
        if _write_failure_logged:
            return
        _write_failure_logged = True
    log("WARNING", "cache write failed", error=type(exc).__name__)  # the class only: the text holds a path


class MaintainedStore:
    """Wraps `inner`. Reads pass through. A write that raises `OSError` is dropped (logged once per
    process, class name only); any other exception from a write, `WriteConflict` included,
    propagates. Every `sweep_every`-th `put_cache` then sweeps entries older than `sweep_days` days
    (the inner store's own sweep, which leaves the council person cache alone). A sweep is never
    fatal: the write before it has already landed, so any exception from the sweep is dropped and
    logged the same way."""

    def __init__(
        self, inner: Store, sweep_every: int = DEFAULT_SWEEP_EVERY, sweep_days: int = DEFAULT_SWEEP_DAYS,
    ) -> None:
        if sweep_every < 1:
            raise ValueError("sweep_every must be at least 1")
        self.inner = inner
        self.sweep_every = sweep_every
        self.sweep_days = sweep_days
        self._writes = 0
        self._lock = threading.Lock()  # tools run on worker threads

    # -- reads -----------------------------------------------------------------------------
    def get_index(self) -> tuple[dict[str, Any], int]:
        return self.inner.get_index()

    def get_anchor(self, dataset_id: str, year: int) -> dict[str, Any] | None:
        return self.inner.get_anchor(dataset_id, year)

    def get_cache(self, dataset_id: str, query_hash: str) -> dict[str, Any] | None:
        return self.inner.get_cache(dataset_id, query_hash)

    # -- writes ----------------------------------------------------------------------------
    def put_index(self, index: dict[str, Any], expected_generation: int) -> None:
        try:
            self.inner.put_index(index, expected_generation)
        except OSError as exc:
            _note_write_failure(exc)

    def put_anchor(self, dataset_id: str, year: int, obj: dict[str, Any]) -> None:
        try:
            self.inner.put_anchor(dataset_id, year, obj)
        except OSError as exc:
            _note_write_failure(exc)

    def put_cache(self, dataset_id: str, query_hash: str, obj: dict[str, Any]) -> None:
        try:
            self.inner.put_cache(dataset_id, query_hash, obj)
        except OSError as exc:
            _note_write_failure(exc)
        with self._lock:
            self._writes += 1
            due = self._writes % self.sweep_every == 0
        if due:
            try:
                self.inner.sweep_cache(self.sweep_days)
            except Exception as exc:  # noqa: BLE001 - housekeeping must never fail a tool call
                _note_write_failure(exc)

    def put_log(self, name: str, obj: dict[str, Any]) -> None:
        try:
            self.inner.put_log(name, obj)
        except OSError as exc:
            _note_write_failure(exc)

    def sweep_cache(self, older_than_days: int, now: str | None = None) -> int:
        try:
            return self.inner.sweep_cache(older_than_days, now)
        except OSError as exc:
            _note_write_failure(exc)
            return 0
