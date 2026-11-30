"""The MCP server over Streamable HTTP, behind a fail-closed source-address allow-list.

The only public module that imports ``starlette`` and ``uvicorn`` (both arrive with ``mcp``).
"""

from __future__ import annotations

import ipaddress
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from chicago_data_analyst.core.logging_ import contain_library_logs, contain_root_logs, contain_uvicorn_logs
from chicago_data_analyst.core.services import Services
from chicago_data_analyst.mcp_server import build_mcp_server

Network = ipaddress.IPv4Network | ipaddress.IPv6Network

# No real address is this long; anything longer is refused without being parsed.
_MAX_ADDRESS_LENGTH = 64


def parse_cidrs(text: str) -> tuple[Network, ...]:
    """Parse a comma-separated list of address ranges; blanks are skipped.

    Raises ``ValueError`` naming the bad entry when one is malformed, has host bits set or has
    prefix length 0 (``0.0.0.0/0``, ``::/0``: running open is ``--open``'s job), and when the list
    holds no range at all.
    """
    networks: list[Network] = []
    for raw in text.split(","):
        entry = raw.strip()
        if not entry:
            continue
        try:
            network = ipaddress.ip_network(entry, strict=True)
        except ValueError as exc:
            raise ValueError(f"not a valid address range: {entry!r} ({exc})") from None
        if network.prefixlen == 0:
            raise ValueError(
                f"{entry!r} admits every address; use --open to run without an allow-list"
            )
        networks.append(network)
    if not networks:
        raise ValueError("the allow-list holds no address range")
    return tuple(networks)


def client_ip(scope: Scope) -> str | None:
    """The last ``X-Forwarded-For`` entry (the one the nearest proxy appended), else the socket peer.

    When the header is present its last entry decides, even if that entry is empty (→ ``None``):
    a forwarded request never falls back to the proxy's own address.
    """
    forwarded: bytes | None = None
    for name, value in scope.get("headers", []):
        if name.lower() == b"x-forwarded-for":
            forwarded = value  # repeated headers concatenate; the last one holds the last entry
    if forwarded is not None:
        last = forwarded.decode("latin-1").rsplit(",", 1)[-1].strip()
        return last or None
    client = scope.get("client")
    return str(client[0]) if client else None


def _parse_address(text: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if not text or len(text) > _MAX_ADDRESS_LENGTH or "%" in text:  # "%": IPv6 zone ids are refused
        return None
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return None
    # An IPv4-mapped IPv6 address (::ffff:a.b.c.d) is that IPv4 host: unwrap it and match as IPv4.
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


class AllowList:
    """Refuse every request unless its source address is inside one of ``networks``.

    Exactly two things are not gated: the ``lifespan`` scope, and an ``http`` GET or HEAD whose
    route path (``path`` minus ``root_path``, as the router sees it) is exactly ``/health``.
    Everything else (any other path or method, ``websocket``, any unknown scope type) needs an
    allowed address; a missing or unparsable address is refused. A refused ``http`` request gets
    ``403 {"error": "forbidden"}``, a refused ``websocket`` is closed with code 1008, and any other
    refused scope is dropped without reaching the app.
    """

    def __init__(self, app: ASGIApp, networks: tuple[Network, ...]) -> None:
        self.app = app
        self.networks = networks

    def allowed(self, scope: Scope) -> bool:
        address = _parse_address(client_ip(scope))
        return address is not None and any(address in network for network in self.networks)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" or _is_open_health_check(scope) or self.allowed(scope):
            await self.app(scope, receive, send)
        elif scope["type"] == "http":
            await JSONResponse({"error": "forbidden"}, status_code=403)(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})


def _route_path(scope: Scope) -> str:
    """The path the router matches on: ``path`` with a leading ``root_path`` removed (Starlette's rule)."""
    path: str = scope.get("path", "")
    root_path: str = scope.get("root_path", "")
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    return path[len(root_path):] if path[len(root_path)] == "/" else path


def _is_open_health_check(scope: Scope) -> bool:
    """Exactly ``GET``/``HEAD /health`` over http. No slash-collapsing: ``//health`` is not routed to the
    health check, so it is not exempt either."""
    return scope["type"] == "http" and scope.get("method") in ("GET", "HEAD") and _route_path(scope) == "/health"


class PostOnly:
    """Answer every ``http`` GET or HEAD except the ``/health`` check with ``405`` and ``Allow: POST``.

    The server is stateless and answers in JSON, so it has nothing to stream; a GET on ``/mcp`` would
    otherwise hold an event stream open until the platform's request timeout, taking a concurrency
    slot and keeping the instance busy. Every other method and scope goes to the app unchanged.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("method") in ("GET", "HEAD") and not _is_open_health_check(scope):
            response = JSONResponse({"error": "method not allowed"}, status_code=405, headers={"Allow": "POST"})
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def build_http_app(services: Services, networks: tuple[Network, ...] | None, version: str) -> ASGIApp:
    """``GET /health`` plus the MCP server at ``/mcp``, POST only (``PostOnly``). Unless ``networks`` is
    ``None``, the whole app sits behind ``AllowList``: only GET/HEAD ``/health`` and the lifespan scope
    bypass it, so a refused address gets 403 before any 405."""
    mcp = build_mcp_server(services)
    mcp_app = mcp.streamable_http_app(
        json_response=True,
        stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    contain_library_logs()  # after the SDK's constructor, which configures logging

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            yield

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "version": version})

    app: ASGIApp = PostOnly(Starlette(
        routes=[Route("/health", health, methods=["GET"]), Mount("/", app=mcp_app)],
        lifespan=lifespan,
    ))
    if networks is not None:
        app = AllowList(app, networks)
    return app


def run(app: ASGIApp, port: int) -> None:
    """Serve ``app`` on every interface; per-request access logs stay off.

    uvicorn installs no logging config of its own (``log_config=None``); its loggers are contained
    instead, so an escaping exception or a malformed request leaves one JSON line with the logger
    name and exception class names, never a traceback, a request line or a header. Its INFO
    startup and shutdown lines are dropped, and its access logger is silenced outright. Every other
    logger is contained through the root logger, and warnings with it.
    """
    contain_root_logs()
    contain_uvicorn_logs()
    uvicorn.run(  # a container listens on all interfaces
        app, host="0.0.0.0", port=port, access_log=False, log_config=None,
    )
