from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

# Clerk person/meeting lookups cache under this dataset_id and manage their own 30-day freshness
# check (core/clerk_shared.py); the generic cache sweep must not evict them at its much shorter
# default (7 days) or that check can never actually be reached.
COUNCIL_CACHE_DATASET_ID = "council"


class WriteConflict(Exception):
    pass


class Store(Protocol):
    def get_index(self) -> tuple[dict[str, Any], int]: ...
    def put_index(self, index: dict[str, Any], expected_generation: int) -> None: ...
    def get_anchor(self, dataset_id: str, year: int) -> dict[str, Any] | None: ...
    def put_anchor(self, dataset_id: str, year: int, obj: dict[str, Any]) -> None: ...
    def get_cache(self, dataset_id: str, query_hash: str) -> dict[str, Any] | None: ...
    def put_cache(self, dataset_id: str, query_hash: str, obj: dict[str, Any]) -> None: ...
    def sweep_cache(self, older_than_days: int, now: str | None = None) -> int: ...
    def put_log(self, name: str, obj: dict[str, Any]) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._index: dict[str, Any] = {"updated_at": None, "datasets": {}}
        self._generation = 0
        self._anchor: dict[tuple[str, int], dict[str, Any]] = {}
        self._cache: dict[tuple[str, str], dict[str, Any]] = {}
        self.logs: dict[str, dict[str, Any]] = {}

    def get_index(self) -> tuple[dict[str, Any], int]:
        return dict(self._index), self._generation

    def put_index(self, index: dict[str, Any], expected_generation: int) -> None:
        if expected_generation != self._generation:
            raise WriteConflict("index generation mismatch")
        self._index = dict(index)
        self._generation += 1

    def get_anchor(self, dataset_id: str, year: int) -> dict[str, Any] | None:
        return self._anchor.get((dataset_id, year))

    def put_anchor(self, dataset_id: str, year: int, obj: dict[str, Any]) -> None:
        self._anchor[(dataset_id, year)] = obj

    def get_cache(self, dataset_id: str, query_hash: str) -> dict[str, Any] | None:
        return self._cache.get((dataset_id, query_hash))

    def put_cache(self, dataset_id: str, query_hash: str, obj: dict[str, Any]) -> None:
        self._cache[(dataset_id, query_hash)] = obj

    def sweep_cache(self, older_than_days: int, now: str | None = None) -> int:
        cutoff = (
            datetime.fromisoformat(now) if now else datetime.now(UTC)
        ) - timedelta(days=older_than_days)
        stale = [  # over a snapshot: tools on other threads may write while this runs
            k for k, v in list(self._cache.items())
            if k[0] != COUNCIL_CACHE_DATASET_ID and datetime.fromisoformat(v["cached_at"]) < cutoff
        ]
        for k in stale:
            self._cache.pop(k, None)
        return len(stale)

    def put_log(self, name: str, obj: dict[str, Any]) -> None:
        self.logs[name] = obj
