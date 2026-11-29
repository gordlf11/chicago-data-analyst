import pytest

from chicago_data_analyst.core.file_store import FileStore
from chicago_data_analyst.core.store import MemoryStore, WriteConflict


@pytest.fixture(params=["memory", "file"])
def store(request, tmp_path):
    return MemoryStore() if request.param == "memory" else FileStore(tmp_path)


def test_index_roundtrip(store):
    s = store
    idx, gen = s.get_index()
    assert idx == {"updated_at": None, "datasets": {}}
    s.put_index({"updated_at": "t", "datasets": {"x": {}}}, expected_generation=gen)
    idx2, gen2 = s.get_index()
    assert idx2["datasets"] == {"x": {}}
    assert gen2 != gen


def test_index_write_conflict_then_retry(store):
    s = store
    _, gen = s.get_index()
    s.put_index({"updated_at": "t1", "datasets": {}}, expected_generation=gen)
    with pytest.raises(WriteConflict):
        s.put_index({"updated_at": "t2", "datasets": {}}, expected_generation=gen)


def test_anchor_roundtrip(store):
    s = store
    assert s.get_anchor("x394-e874", 2024) is None
    s.put_anchor("x394-e874", 2024, {"meta": {"year": 2024}, "rows": []})
    assert s.get_anchor("x394-e874", 2024) == {"meta": {"year": 2024}, "rows": []}


def test_cache_roundtrip_and_sweep(store):
    s = store
    s.put_cache("ijzp-q8t2", "abc123", {"cached_at": "2026-01-01T00:00:00Z", "rows": []})
    assert s.get_cache("ijzp-q8t2", "abc123") is not None
    swept = s.sweep_cache(older_than_days=7, now="2026-01-10T00:00:00Z")
    assert swept == 1
    assert s.get_cache("ijzp-q8t2", "abc123") is None


def test_put_log(store):
    s = store
    s.put_log("2026-09-21T09-05", {"run_at": "…"})
    s.put_log("2026-09-21T09-05", {"run_at": "…"})  # overwriting the same name is fine
    if isinstance(s, MemoryStore):
        assert s.logs["2026-09-21T09-05"] == {"run_at": "…"}


def test_sweep_cache_exempts_the_council_dataset(store):
    # M3: the council step's person/meeting cache runs its own 30-day freshness check
    # (core/clerk_shared.py) and must survive the generic 7-day sweep other datasets get.
    s = store
    s.put_cache("ijzp-q8t2", "abc123", {"cached_at": "2026-01-01T00:00:00Z", "rows": []})
    s.put_cache("council", "person:P1", {"cached_at": "2026-01-01T00:00:00Z", "ward": "1"})
    swept = s.sweep_cache(older_than_days=7, now="2026-01-10T00:00:00Z")
    assert swept == 1
    assert s.get_cache("ijzp-q8t2", "abc123") is None
    assert s.get_cache("council", "person:P1") == {"cached_at": "2026-01-01T00:00:00Z", "ward": "1"}
