"""`chicago-data-analyst mcp` (stdio) and `chicago-data-analyst serve` (Streamable HTTP).

Over stdio, stdout is the protocol channel, so everything human-readable goes to stderr.
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.file_store import FileStore
from chicago_data_analyst.core.logging_ import (
    contain_library_logs,
    contain_root_logs,
    log,
    route_logs_to_stderr,
)
from chicago_data_analyst.core.maintained_store import MaintainedStore
from chicago_data_analyst.core.map_page import sweep_maps
from chicago_data_analyst.core.services import build_services
from chicago_data_analyst.core.store import MemoryStore, Store
from chicago_data_analyst.mcp_server import build_mcp_server

# An ASGI application; starlette's own alias is not imported here (only http_server.py may).
ASGIApp = Callable[..., Awaitable[None]]
MAPS_DIR = "maps"
DEFAULT_PORT = 8080
USAGE = "usage: chicago-data-analyst mcp | serve (--allow-cidrs CIDRS | --open) [--port N] | --version"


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
    services = build_services(settings, store)
    if isinstance(store, FileStore):
        # A writable cache folder: ward maps are saved next to the cache, and old ones swept with it.
        maps_dir = Path(settings.cache_dir).absolute() / MAPS_DIR
        try:
            sweep_maps(maps_dir, settings.cache_sweep_days)
        except OSError as exc:
            print(f"map sweep skipped: {exc}", file=sys.stderr, flush=True)
        services = replace(services, maps_dir=maps_dir)
    server = build_mcp_server(services)
    # After the SDK's constructor, which configures logging. Only the public entry points contain the
    # libraries' loggers; the hosted service builds the same server and keeps their tracebacks.
    contain_library_logs()
    contain_root_logs()
    return server


def _refuse(message: str) -> SystemExit:
    print(f"serve: {message}", file=sys.stderr, flush=True)
    return SystemExit(2)


def build_http_server(
    env: Mapping[str, str] | None = None, *, allow_cidrs: str | None, open_: bool
) -> ASGIApp:
    """The Streamable HTTP app. Fails closed: it needs an allow-list (the argument, else
    `CHI_ALLOW_CIDRS`) or an explicit `open_`, never both. Logs stay on stdout; no maps are written.
    The store is a `MaintainedStore`: a long-running server must neither fail a call on a full disk
    nor let its cache grow without bound.

    `http_server` (uvicorn, starlette) is imported here, not at module level, so the stdio server
    and the desktop bundle never load it."""
    from chicago_data_analyst import http_server
    environ = os.environ if env is None else env
    cidrs = allow_cidrs if allow_cidrs is not None else environ.get("CHI_ALLOW_CIDRS")
    if open_ and cidrs is not None:
        raise _refuse("give an allow-list or --open, not both")
    networks = None
    if not open_:
        if cidrs is None:
            raise _refuse("refusing to start without --allow-cidrs (or CHI_ALLOW_CIDRS); use --open to admit anyone")
        try:
            networks = http_server.parse_cidrs(cidrs)
        except ValueError as exc:
            raise _refuse(str(exc)) from None
    settings = load_public_settings(env)
    services = build_services(settings, MaintainedStore(open_store(settings.cache_dir)))
    return http_server.build_http_app(services, networks, _package_version())


def _serve(args: list[str]) -> int:
    allow_cidrs: str | None = None
    open_ = False
    port_text: str | None = None
    rest = iter(args)
    for arg in rest:
        if arg == "--open":
            open_ = True
        elif arg in ("--allow-cidrs", "--port"):
            value = next(rest, None)
            if value is None:
                return _usage()
            if arg == "--port":
                port_text = value
            else:
                allow_cidrs = value
        else:
            return _usage()
    port_text = port_text if port_text is not None else os.environ.get("PORT", str(DEFAULT_PORT))
    if not port_text.isascii() or not port_text.isdigit() or not 0 < int(port_text) < 65536:
        return _usage()
    app = build_http_server(allow_cidrs=allow_cidrs, open_=open_)
    from chicago_data_analyst import http_server  # lazily: see build_http_server
    log("INFO", "serving", port=int(port_text), version=_package_version())
    http_server.run(app, int(port_text))
    return 0


def _usage() -> int:
    print(USAGE, file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args == ["--version"]:
        print(_package_version())
        return 0
    if args == ["mcp"]:
        build_local_server().run("stdio")
        return 0
    if args[:1] == ["serve"]:
        return _serve(args[1:])
    return _usage()
