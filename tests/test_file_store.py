import os

import pytest

from chicago_data_analyst.core.file_store import FileStore
from chicago_data_analyst.core.store import WriteConflict

FRESH = "2026-11-29T00:00:00+00:00"


def test_data_survives_a_new_instance(tmp_path):
    FileStore(tmp_path).put_cache("ijzp-q8t2", "abc", {"rows": [1], "cached_at": FRESH})
    assert FileStore(tmp_path).get_cache("ijzp-q8t2", "abc")["rows"] == [1]


def test_index_and_anchor_survive_a_new_instance(tmp_path):
    a = FileStore(tmp_path)
    a.put_anchor("x394-e874", 2024, {"rows": [1]})
    _, gen = a.get_index()
    a.put_index({"updated_at": "t", "datasets": {"x": {}}}, gen)
    b = FileStore(tmp_path)
    assert b.get_anchor("x394-e874", 2024) == {"rows": [1]}
    idx, gen2 = b.get_index()
    assert idx["datasets"] == {"x": {}} and gen2 == gen + 1
    with pytest.raises(WriteConflict):
        b.put_index(idx, gen)


def test_a_corrupt_cache_file_is_a_miss_not_a_crash(tmp_path):
    s = FileStore(tmp_path)
    s.put_cache("ijzp-q8t2", "abc", {"rows": [], "cached_at": FRESH})
    for f in tmp_path.rglob("*"):
        if f.is_file():
            f.write_text("{not json")
    assert s.get_cache("ijzp-q8t2", "abc") is None
    assert s.get_index()[0] == {"updated_at": None, "datasets": {}}
    assert s.sweep_cache(7) == 0


def test_every_read_path_survives_corruption_and_recovers(tmp_path):
    s = FileStore(tmp_path)
    s.put_anchor("x394-e874", 2024, {"rows": []})
    s.put_cache("ijzp-q8t2", "abc", {"rows": [], "cached_at": FRESH})
    _, gen = s.get_index()
    s.put_index({"updated_at": "t", "datasets": {}}, gen)
    for f in tmp_path.rglob("*.json"):
        f.write_bytes(b"\xff\xfe\x00 truncated")  # not even valid UTF-8
    assert s.get_anchor("x394-e874", 2024) is None
    assert s.get_cache("ijzp-q8t2", "abc") is None
    idx, gen = s.get_index()
    assert idx == {"updated_at": None, "datasets": {}} and gen == 0
    s.put_index({"updated_at": "t2", "datasets": {}}, gen)
    s.put_cache("ijzp-q8t2", "abc", {"rows": [2], "cached_at": FRESH})
    s.put_anchor("x394-e874", 2024, {"rows": [3]})
    assert s.get_index()[0]["updated_at"] == "t2"
    assert s.get_cache("ijzp-q8t2", "abc")["rows"] == [2]
    assert s.get_anchor("x394-e874", 2024) == {"rows": [3]}


def test_valid_json_of_the_wrong_shape_is_a_miss(tmp_path):
    s = FileStore(tmp_path)
    s.put_cache("d", "k", {"cached_at": FRESH})
    s.put_anchor("d", 1, {"a": 1})
    (tmp_path / "index.json").write_text("[1, 2]")
    for f in tmp_path.rglob("*.json"):
        if f.name != "index.json":
            f.write_text('["a list"]')
    assert s.get_cache("d", "k") is None
    assert s.get_anchor("d", 1) is None
    assert s.get_index() == ({"updated_at": None, "datasets": {}}, 0)
    (tmp_path / "index.json").write_text('{"generation": "x", "index": {}}')
    assert s.get_index()[1] == 0


def test_sweep_skips_entries_without_a_usable_cached_at(tmp_path):
    s = FileStore(tmp_path)
    s.put_cache("d", "no-stamp", {"rows": []})
    s.put_cache("d", "bad-stamp", {"cached_at": "yesterday-ish"})
    s.put_cache("d", "naive", {"cached_at": "2020-01-01T00:00:00"})
    s.put_cache("d", "old", {"cached_at": "2020-01-01T00:00:00+00:00"})
    assert s.sweep_cache(7, now=FRESH) == 1
    assert s.get_cache("d", "no-stamp") is not None


def test_sweep_keeps_the_council_person_cache(tmp_path):
    s = FileStore(tmp_path)
    old = "2020-01-01T00:00:00+00:00"
    s.put_cache("council", "person:x", {"ward": "27", "cached_at": old})
    s.put_cache("ijzp-q8t2", "abc", {"rows": [], "cached_at": old})
    assert s.sweep_cache(7, now=FRESH) == 1
    assert s.get_cache("council", "person:x") is not None


def test_a_cache_key_with_a_colon_or_slash_is_safe(tmp_path):
    s = FileStore(tmp_path)
    s.put_cache("council", "person:../../etc", {"ward": "1", "cached_at": FRESH})
    assert s.get_cache("council", "person:../../etc")["ward"] == "1"
    assert all(tmp_path in p.parents for p in tmp_path.rglob("*") if p.is_file())


def test_hostile_dataset_ids_and_log_names_stay_inside_root(tmp_path):
    root = tmp_path / "root"
    s = FileStore(root)
    for bad in ["..", ".", "../escape", "a/b", ""]:
        s.put_cache(bad, "k", {"cached_at": FRESH})
        s.put_anchor(bad, 1, {"a": 1})
        s.put_log(bad, {"a": 1})
        assert s.get_cache(bad, "k") is not None
    assert [p for p in tmp_path.rglob("*") if p.is_file() and root not in p.parents] == []


def test_a_failed_write_leaves_no_temp_file_and_keeps_the_old_entry(tmp_path):
    s = FileStore(tmp_path)
    s.put_cache("d", "k", {"rows": [1], "cached_at": FRESH})
    before = sorted(p.name for p in tmp_path.rglob("*"))
    with pytest.raises(TypeError):
        s.put_cache("d", "k", {"rows": {1, 2}, "cached_at": FRESH})  # not JSON-serializable
    assert sorted(p.name for p in tmp_path.rglob("*")) == before
    assert s.get_cache("d", "k")["rows"] == [1]


def test_a_failed_replace_cleans_up_its_temp_file(tmp_path, monkeypatch):
    s = FileStore(tmp_path)
    s.put_cache("d", "k", {"rows": [1], "cached_at": FRESH})
    before = sorted(p.name for p in tmp_path.rglob("*"))

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        s.put_cache("d", "k", {"rows": [2], "cached_at": FRESH})
    monkeypatch.undo()
    assert sorted(p.name for p in tmp_path.rglob("*")) == before
    assert s.get_cache("d", "k")["rows"] == [1]


def test_stray_temp_files_are_not_entries(tmp_path):
    s = FileStore(tmp_path)
    s.put_cache("d", "k", {"cached_at": "2020-01-01T00:00:00+00:00"})
    directory = next((tmp_path / "cache").iterdir())
    (directory / ".abc123.tmp").write_text('{"cached_at": "2020-01-01T00:00:00+00:00"}')
    (directory / "half.tmp").write_text("{")
    assert s.sweep_cache(7, now=FRESH) == 1
    assert sorted(p.name for p in directory.iterdir()) == [".abc123.tmp", "half.tmp"]


def test_each_default_index_is_a_fresh_copy(tmp_path):
    s = FileStore(tmp_path)
    s.get_index()[0]["datasets"]["x"] = {"mutated": True}
    assert s.get_index()[0] == {"updated_at": None, "datasets": {}}
