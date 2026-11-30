"""`MaintainedStore`: the store `serve` runs on. Writes are best-effort and the cache sweeps itself
on the write path, so an always-on instance on a memory-backed disk neither fails a call nor grows
without bound."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from chicago_data_analyst.core import maintained_store
from chicago_data_analyst.core.file_store import FileStore
from chicago_data_analyst.core.maintained_store import MaintainedStore
from chicago_data_analyst.core.store import COUNCIL_CACHE_DATASET_ID, MemoryStore, Store, WriteConflict


@pytest.fixture(autouse=True)
def _fresh_warning(monkeypatch):
    monkeypatch.setattr(maintained_store, "_write_failure_logged", False)


class _FullDisk(MemoryStore):
    def __init__(self) -> None:
        super().__init__()
        self.sweeps: list[int] = []

    def put_cache(self, dataset_id: str, query_hash: str, obj: dict[str, Any]) -> None:
        raise OSError(28, "No space left on device: /tmp/chi/cache/zq-secret-path")

    def put_anchor(self, dataset_id: str, year: int, obj: dict[str, Any]) -> None:
        raise OSError(28, "No space left on device")

    def put_index(self, index: dict[str, Any], expected_generation: int) -> None:
        raise OSError(28, "No space left on device")

    def put_log(self, name: str, obj: dict[str, Any]) -> None:
        raise OSError(28, "No space left on device")


def _lines(text: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def test_a_failed_write_is_swallowed_and_logged_once_with_the_class_only(capsys):
    store = MaintainedStore(_FullDisk())
    store.put_cache("ijzp-q8t2", "k1", {"rows": [], "cached_at": "2026-11-29T00:00:00+00:00"})
    store.put_cache("ijzp-q8t2", "k2", {"rows": [], "cached_at": "2026-11-29T00:00:00+00:00"})
    store.put_anchor("x394-e874", 2026, {})
    store.put_index({}, 0)
    store.put_log("run", {})
    out = capsys.readouterr()
    assert _lines(out.out) == [{"severity": "WARNING", "message": "cache write failed", "error": "OSError"}]
    assert "zq-secret-path" not in out.out + out.err


def test_a_write_conflict_is_not_swallowed():
    store = MaintainedStore(MemoryStore())
    with pytest.raises(WriteConflict):
        store.put_index({}, 5)


def test_reads_pass_through():
    inner = MemoryStore()
    inner.put_cache("d", "k", {"rows": [1], "cached_at": "2026-11-29T00:00:00+00:00"})
    inner.put_anchor("a", 2026, {"x": 1})
    store = MaintainedStore(inner)
    assert store.get_cache("d", "k") == {"rows": [1], "cached_at": "2026-11-29T00:00:00+00:00"}
    assert store.get_cache("d", "missing") is None
    assert store.get_anchor("a", 2026) == {"x": 1}
    assert store.get_index() == inner.get_index()
    store.put_cache("d", "k2", {"rows": [2], "cached_at": "2026-11-29T00:00:00+00:00"})
    assert inner.get_cache("d", "k2") is not None


def test_it_satisfies_the_store_protocol():
    store: Store = MaintainedStore(MemoryStore())  # mypy checks this line under --strict
    assert store.sweep_cache(1) == 0


def _entry(age: timedelta) -> dict[str, Any]:
    return {"rows": [], "cached_at": (datetime.now(UTC) - age).isoformat()}


@pytest.mark.parametrize("kind", ["memory", "file"])
def test_the_sweep_fires_on_the_200th_write_and_removes_only_old_non_council_entries(kind, tmp_path):
    inner = MemoryStore() if kind == "memory" else FileStore(tmp_path)
    inner.put_cache("old", "a", _entry(timedelta(days=2)))
    inner.put_cache(COUNCIL_CACHE_DATASET_ID, "person:1", {"ward": "1", **_entry(timedelta(days=20))})
    store = MaintainedStore(inner, sweep_every=200, sweep_days=1)
    for n in range(199):
        store.put_cache("new", f"k{n}", _entry(timedelta(hours=1)))
    assert inner.get_cache("old", "a") is not None  # 199 writes: no sweep yet
    store.put_cache("new", "k199", _entry(timedelta(hours=1)))
    assert inner.get_cache("old", "a") is None
    assert inner.get_cache(COUNCIL_CACHE_DATASET_ID, "person:1") is not None
    assert all(inner.get_cache("new", f"k{n}") is not None for n in range(200))


def test_the_sweep_repeats_every_n_writes_and_a_failing_sweep_is_swallowed(capsys):
    class _Counting(MemoryStore):
        def __init__(self) -> None:
            super().__init__()
            self.sweeps = 0

        def sweep_cache(self, older_than_days: int, now: str | None = None) -> int:
            self.sweeps += 1
            raise OSError("cannot list")

    inner = _Counting()
    store = MaintainedStore(inner, sweep_every=3, sweep_days=1)
    for n in range(7):
        store.put_cache("d", f"k{n}", _entry(timedelta(0)))
    assert inner.sweeps == 2
    assert _lines(capsys.readouterr().out) == [
        {"severity": "WARNING", "message": "cache write failed", "error": "OSError"},
    ]


def test_anchor_index_and_log_writes_do_not_count_toward_the_sweep():
    class _Counting(MemoryStore):
        sweeps = 0

        def sweep_cache(self, older_than_days: int, now: str | None = None) -> int:
            type(self).sweeps += 1
            return 0

    store = MaintainedStore(_Counting(), sweep_every=2, sweep_days=1)
    store.put_anchor("a", 2026, {})
    store.put_log("x", {})
    store.put_index({}, 0)
    assert _Counting.sweeps == 0


def test_a_sweep_that_raises_anything_is_not_fatal(capsys):
    class _Broken(MemoryStore):
        def sweep_cache(self, older_than_days: int, now: str | None = None) -> int:
            raise RuntimeError("dictionary changed size during iteration zq-secret")

    inner = _Broken()
    store = MaintainedStore(inner, sweep_every=1, sweep_days=1)
    store.put_cache("d", "k", _entry(timedelta(0)))  # the write landed; the sweep's failure is dropped
    assert inner.get_cache("d", "k") is not None
    out = capsys.readouterr()
    assert _lines(out.out) == [{"severity": "WARNING", "message": "cache write failed", "error": "RuntimeError"}]
    assert "zq-secret" not in out.out + out.err


def test_concurrent_writes_with_a_sweep_on_every_write_never_fail():
    import threading

    store = MaintainedStore(MemoryStore(), sweep_every=1, sweep_days=1)
    errors: list[BaseException] = []
    old = _entry(timedelta(days=2))

    def worker(n: int) -> None:
        for i in range(3000):
            try:
                store.put_cache("d", f"{n}-{i}", old if i % 2 else _entry(timedelta(0)))
            except BaseException as exc:  # noqa: BLE001 - counted, not raised
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert errors == []


def test_the_memory_store_sweep_is_safe_when_a_write_lands_mid_sweep():
    """Deterministic stand-in for another thread's write: reading an entry's `cached_at` during the
    sweep adds an entry, as a concurrent `put_cache` would."""
    inner = MemoryStore()

    class _WritesWhileRead(dict):  # type: ignore[type-arg]
        def __getitem__(self, key: str) -> Any:
            inner.put_cache("d", f"late-{len(inner._cache)}", _entry(timedelta(0)))
            return super().__getitem__(key)

    for n in range(3):
        inner.put_cache("d", f"old{n}", _WritesWhileRead(_entry(timedelta(days=2))))
    assert inner.sweep_cache(1) == 3
    assert inner.get_cache("d", "old0") is None
