from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from chicago_data_analyst.core.store import COUNCIL_CACHE_DATASET_ID, WriteConflict

_DEFAULT_INDEX: dict[str, Any] = {"updated_at": None, "datasets": {}}


def _segment(value: str) -> str:
    """A directory/file name that can never be empty, a dot-segment, or contain a separator."""
    return "s_" + quote(value, safe="").replace(".", "%2E").replace("*", "%2A")


class FileStore:
    """`Store` backed by JSON files under `root`.

    Writes go to a temp file in the destination directory and are `os.replace`d into place, so a
    reader never sees a half-written entry. Anything unreadable (corrupt, truncated, wrong shape)
    reads as a miss and is simply overwritten by the next write. Temp files are dot-prefixed and
    end in `.tmp`; every listing matches `*.json` only, so they are never mistaken for entries.
    """

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    # -- helpers ---------------------------------------------------------------------------
    def _read(self, path: Path) -> dict[str, Any] | None:
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return result if isinstance(result, dict) else None

    def _write(self, path: Path, obj: dict[str, Any]) -> None:
        data = json.dumps(obj)  # serialize first: a bad payload must not leave a temp file
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _cache_dir(self, dataset_id: str) -> Path:
        return self._root / "cache" / _segment(dataset_id)

    def _cache_path(self, dataset_id: str, query_hash: str) -> Path:
        digest = hashlib.sha256(query_hash.encode()).hexdigest()
        return self._cache_dir(dataset_id) / f"{digest}.json"

    # -- index -----------------------------------------------------------------------------
    def get_index(self) -> tuple[dict[str, Any], int]:
        raw = self._read(self._root / "index.json")
        if raw is not None:
            gen, index = raw.get("generation"), raw.get("index")
            if isinstance(gen, int) and not isinstance(gen, bool) and isinstance(index, dict):
                return dict(index), gen
        return copy.deepcopy(_DEFAULT_INDEX), 0

    def put_index(self, index: dict[str, Any], expected_generation: int) -> None:
        _, current = self.get_index()
        if expected_generation != current:
            raise WriteConflict("index generation mismatch")
        self._write(self._root / "index.json", {"generation": current + 1, "index": index})

    # -- anchor ----------------------------------------------------------------------------
    def _anchor_path(self, dataset_id: str, year: int) -> Path:
        return self._root / "anchor" / _segment(dataset_id) / f"{int(year)}.json"

    def get_anchor(self, dataset_id: str, year: int) -> dict[str, Any] | None:
        return self._read(self._anchor_path(dataset_id, year))

    def put_anchor(self, dataset_id: str, year: int, obj: dict[str, Any]) -> None:
        self._write(self._anchor_path(dataset_id, year), obj)

    # -- cache -----------------------------------------------------------------------------
    def get_cache(self, dataset_id: str, query_hash: str) -> dict[str, Any] | None:
        return self._read(self._cache_path(dataset_id, query_hash))

    def put_cache(self, dataset_id: str, query_hash: str, obj: dict[str, Any]) -> None:
        self._write(self._cache_path(dataset_id, query_hash), obj)

    def sweep_cache(self, older_than_days: int, now: str | None = None) -> int:
        cutoff = (
            datetime.fromisoformat(now) if now else datetime.now(UTC)
        ) - timedelta(days=older_than_days)
        council_dir = self._cache_dir(COUNCIL_CACHE_DATASET_ID)
        removed = 0
        for path in (self._root / "cache").glob("*/*.json"):
            if path.parent == council_dir:
                continue
            obj = self._read(path)
            if obj is None:
                continue  # unreadable: left for the next put to overwrite
            try:
                cached_at = datetime.fromisoformat(obj["cached_at"])
                stale = cached_at < cutoff
            except (KeyError, TypeError, ValueError):
                continue
            if stale:
                try:
                    path.unlink()
                except OSError:
                    continue
                removed += 1
        return removed

    # -- log -------------------------------------------------------------------------------
    def put_log(self, name: str, obj: dict[str, Any]) -> None:
        self._write(self._root / "refresh_log" / f"{_segment(name)}.json", obj)
