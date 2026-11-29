"""`chicago-data-analyst mcp`: the MCP server over stdio, with a file-backed cache.

stdout is the protocol channel, so everything human-readable goes to stderr.
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Mapping
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.file_store import FileStore
from chicago_data_analyst.core.logging_ import route_logs_to_stderr
from chicago_data_analyst.core.services import build_services
from chicago_data_analyst.core.store import MemoryStore, Store
from chicago_data_analyst.mcp_server import build_mcp_server

USAGE = "usage: chicago-data-analyst mcp | --version"


def _package_version() -> str:
    try:
        return version("chicago-data-analyst")
    except PackageNotFoundError:  # pragma: no cover - running from a bare source tree
        return "unknown"


def open_store(cache_dir: str) -> Store:
    """A `FileStore` under `cache_dir`, or an in-memory store (with one stderr line) when the
    directory cannot be created or is not writable."""
    root = Path(cache_dir)
    try:
        root.mkdir(parents=True, exist_ok=True)
        # Prove writability by writing, not by os.access: that is what the cache will actually do.
        fd, probe = tempfile.mkstemp(dir=root, prefix=".probe-", suffix=".tmp")
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        print(f"cache disabled: {reason} ({cache_dir}); using an in-memory cache", file=sys.stderr, flush=True)
        return MemoryStore()
    return FileStore(root)


def build_local_server(env: Mapping[str, str] | None = None) -> MCPServer:
    route_logs_to_stderr()
    settings = load_public_settings(env)
    store = open_store(settings.cache_dir)
    try:
        store.sweep_cache(settings.cache_sweep_days)
    except OSError as exc:
        print(f"cache sweep skipped: {exc}", file=sys.stderr, flush=True)
    return build_mcp_server(build_services(settings, store))


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--version"]:
        print(_package_version())
        return 0
    if args == ["mcp"]:
        build_local_server().run("stdio")
        return 0
    print(USAGE, file=sys.stderr)
    return 2
