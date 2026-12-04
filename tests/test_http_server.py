import asyncio
import threading

import pytest
from starlette.testclient import TestClient

from chicago_data_analyst import http_server
from chicago_data_analyst.core.clerk import ClerkClient
from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.services import Services, seed_path
from chicago_data_analyst.core.store import MemoryStore
from chicago_data_analyst.core.taxonomy import load_taxonomy
from chicago_data_analyst.http_server import build_http_app, client_ip, parse_cidrs

ALLOWED = "203.0.113.0/24"  # documentation range; no real provider range in public tests
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
# A stateless Streamable HTTP POST must accept both a JSON reply and an event stream.
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


class FakeClient:
    def get_metadata(self, dataset_id):
        return {}

    def query(self, dataset_id, params):
        return []

    def paginate(self, dataset_id, params, page_size=5000):
        return []

    def search(self, query, limit=10):
        return []


def _services() -> Services:
    return Services(
        watchlist=load_watchlist(seed_path("watchlist.yaml")),
        taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
        client=FakeClient(),
        store=MemoryStore(),
        settings=load_public_settings({}),
        clerk=ClerkClient("https://clerk.invalid"),
    )


@pytest.fixture
def client():
    with TestClient(build_http_app(_services(), parse_cidrs(ALLOWED), "9.9.9")) as c:
        yield c


@pytest.fixture
def open_client():
    with TestClient(build_http_app(_services(), None, "9.9.9")) as c:
        yield c


def _list_tools(c, xff=None, **extra):
    headers = {**MCP_HEADERS, **extra}
    if xff is not None:
        headers["x-forwarded-for"] = xff.encode("utf-8")  # bytes, so non-ASCII reaches the server raw
    return c.post("/mcp", json=LIST_TOOLS, headers=headers)


def test_parse_cidrs_accepts_a_list_and_rejects_rubbish():
    assert [str(n) for n in parse_cidrs(" 203.0.113.0/24 , 2001:db8::/32 ")] == ["203.0.113.0/24", "2001:db8::/32"]
    assert [str(n) for n in parse_cidrs("203.0.113.0/24,,")] == ["203.0.113.0/24"]
    for bad in ("", " , ", "203.0.113.0/33", "not-a-range", "203.0.113.7/24"):
        with pytest.raises(ValueError):
            parse_cidrs(bad)


@pytest.mark.parametrize("text", ["0.0.0.0/0", "::/0", "203.0.113.0/24, 0.0.0.0/0", "::/0,2001:db8::/32"])
def test_parse_cidrs_refuses_a_range_that_admits_everyone(text):
    with pytest.raises(ValueError, match="--open"):
        parse_cidrs(text)


def test_parse_cidrs_names_the_bad_entry():
    with pytest.raises(ValueError, match="203.0.113.7/24"):
        parse_cidrs("198.51.100.0/24, 203.0.113.7/24")


def test_an_allowed_address_reaches_mcp_and_lists_thirteen_tools(client):
    r = _list_tools(client, "203.0.113.9")
    assert r.status_code == 200
    tools = r.json()["result"]["tools"]
    assert len(tools) == 13
    # What a client (and Claude's connector directory) reads off the wire for each tool.
    for tool in tools:
        assert tool["title"], tool["name"]
        assert tool["annotations"]["readOnlyHint"] is True, tool["name"]


def test_the_last_forwarded_entry_decides(client):
    assert _list_tools(client, "203.0.113.9, 198.51.100.4").status_code == 403
    assert _list_tools(client, "198.51.100.4, 203.0.113.9").status_code == 200


def test_an_ipv4_mapped_address_is_unwrapped_and_matched_as_ipv4(client):
    assert _list_tools(client, "::ffff:203.0.113.9").status_code == 200


def test_an_allowed_ipv6_range_admits_its_addresses():
    app = build_http_app(_services(), parse_cidrs("2001:db8::/32"), "9.9.9")
    with TestClient(app) as c:
        assert _list_tools(c, "2001:db8:1::1").status_code == 200
        assert _list_tools(c, "203.0.113.9").status_code == 403


@pytest.mark.parametrize(
    "xff",
    [
        "198.51.100.4",
        "garbage",
        "",
        " , ",
        "203.0.113.9,",
        "::ffff:198.51.100.4",
        "2001:db8:1::1",
        "203.0.113.9:443",
        "[203.0.113.9]",
        "[2001:db8::1]:443",
        "fe80::1%eth0",
        "203.0.113.9" * 2000,
        "2" * 10_000,
        "203.0.113.９",
        "ünïcode",
    ],
)
def test_everything_else_is_refused_without_crashing(client, xff):
    r = _list_tools(client, xff)
    assert r.status_code == 403
    assert r.json() == {"error": "forbidden"}


def _drive_guard(scope, xff=b"198.51.100.4"):
    """Drive the guard directly with a raw ASGI scope (no client-side URL or header normalising).
    Returns (messages the guard sent, whether the inner app was reached)."""
    reached = []

    async def inner(scope, receive, send):
        reached.append(scope)

    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    guard = http_server.AllowList(inner, parse_cidrs(ALLOWED))
    asyncio.run(guard({"headers": [(b"x-forwarded-for", xff)], **scope}, receive, send))
    return sent, bool(reached)


def _guarded_status(path, xff, method="POST", **extra):
    sent, reached = _drive_guard({"type": "http", "method": method, "path": path, **extra}, xff)
    assert not reached, "a refused request reached the app"
    return sent[0]["status"]


def test_raw_non_ascii_header_bytes_are_refused():
    assert _guarded_status("/mcp", b"\xff\xfe203.0.113.9\x00") == 403


@pytest.mark.parametrize(
    "path",
    ["/mcp", "/mcp/", "//mcp", "///mcp/", "/mcp/anything", "/", "/MCP", "/x",
     "/health/", "/health/x", "//health", "/.well-known/anything"],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_every_path_but_health_is_gated(path, method):
    assert _guarded_status(path, b"198.51.100.4", method) == 403


def test_a_root_path_cannot_skew_the_gate():
    assert _guarded_status("/x/mcp", b"198.51.100.4", root_path="/x") == 403
    assert _guarded_status("/x/health", b"198.51.100.4", "PUT", root_path="/x") == 403


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "OPTIONS", "PATCH"])
def test_health_with_another_method_is_gated(method):
    assert _guarded_status("/health", b"198.51.100.4", method) == 403


def test_a_websocket_from_a_refused_address_is_closed_with_1008():
    sent, reached = _drive_guard({"type": "websocket", "path": "/mcp"})
    assert not reached
    assert sent == [{"type": "websocket.close", "code": 1008}]


def test_an_unknown_scope_type_never_reaches_the_app():
    sent, reached = _drive_guard({"type": "something-new", "path": "/mcp"})
    assert not reached and sent == []


def test_only_lifespan_and_allowed_addresses_pass():
    assert _drive_guard({"type": "lifespan"})[1]
    assert _drive_guard({"type": "websocket", "path": "/mcp"}, b"203.0.113.9")[1]
    assert _drive_guard({"type": "http", "method": "GET", "path": "/health"})[1]
    assert _drive_guard({"type": "http", "method": "HEAD", "path": "/x/health", "root_path": "/x"})[1]


def test_no_forwarded_header_and_no_peer_is_refused():
    assert client_ip({"type": "http", "headers": []}) is None
    assert client_ip({"type": "http", "headers": [], "client": ("203.0.113.9", 5000)}) == "203.0.113.9"
    assert client_ip({"type": "http", "headers": [(b"x-forwarded-for", b"203.0.113.9, ")], "client": ("203.0.113.1", 1)}) is None


def test_repeated_forwarded_headers_use_the_last_entry_of_the_last_header():
    scope = {"type": "http", "headers": [(b"x-forwarded-for", b"203.0.113.9"), (b"X-Forwarded-For", b"198.51.100.4")]}
    assert client_ip(scope) == "198.51.100.4"


def test_a_public_hostname_is_served_not_421(client):
    r = _list_tools(client, "203.0.113.9", host="chicago.example.org")
    assert r.status_code == 200


def test_health_is_open_and_reports_the_version(client):
    r = client.get("/health", headers={"x-forwarded-for": "198.51.100.4"})
    assert r.status_code == 200
    assert r.json() == {"ok": True, "version": "9.9.9"}
    assert client.head("/health", headers={"x-forwarded-for": "198.51.100.4"}).status_code == 200


def test_health_with_another_method_from_a_refused_address_is_403(client):
    r = client.post("/health", headers={"x-forwarded-for": "198.51.100.4"})
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}


@pytest.mark.parametrize("path", ["/", "/MCP", "/x", "/health/", "/health/x", "/.well-known/anything"])
def test_unknown_paths_from_a_refused_address_are_403_and_from_an_allowed_one_405(client, path):
    assert client.get(path, headers={"x-forwarded-for": "198.51.100.4"}).status_code == 403
    r = client.get(path, headers={"x-forwarded-for": "203.0.113.9"})
    assert r.status_code == 405 and r.headers["allow"] == "POST"
    assert client.post(path, headers={"x-forwarded-for": "203.0.113.9"}).status_code == 404


def _get_within(c, method, path, headers, seconds=10.0):
    """Send the request on a thread and wait at most `seconds`: a held-open stream never returns."""
    result = {}
    thread = threading.Thread(
        target=lambda: result.setdefault("r", c.request(method, path, headers=headers)), daemon=True,
    )
    thread.start()
    thread.join(seconds)
    assert not thread.is_alive(), f"{method} {path} held the connection open"
    return result["r"]


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("path", ["/mcp", "/mcp/"])
def test_an_allowed_get_on_mcp_is_405_at_once_and_opens_no_stream(client, method, path):
    headers = {"x-forwarded-for": "203.0.113.9", "accept": "text/event-stream"}
    r = _get_within(client, method, path, headers)
    assert r.status_code == 405
    assert r.headers["allow"] == "POST"
    if method == "GET":
        assert r.json() == {"error": "method not allowed"}


def test_get_on_mcp_is_405_when_open_too(open_client):
    r = _get_within(open_client, "GET", "/mcp", {"accept": "text/event-stream"})
    assert r.status_code == 405 and r.headers["allow"] == "POST"


def test_a_refused_get_on_mcp_is_still_403_first(client):
    r = client.get("/mcp", headers={"x-forwarded-for": "198.51.100.4", "accept": "text/event-stream"})
    assert r.status_code == 403 and r.json() == {"error": "forbidden"}


def test_post_and_health_are_untouched_by_the_get_refusal(client):
    assert len(_list_tools(client, "203.0.113.9").json()["result"]["tools"]) == 13
    assert client.get("/health", headers={"x-forwarded-for": "203.0.113.9"}).json()["version"] == "9.9.9"


@pytest.mark.parametrize("method", ["DELETE", "PUT"])
def test_delete_and_put_are_still_answered_by_the_mcp_app(client, method):
    r = client.request(method, "/mcp", headers={**MCP_HEADERS, "x-forwarded-for": "203.0.113.9"})
    assert r.status_code == 405
    assert r.json() != {"error": "method not allowed"}  # the SDK's own answer, not the GET refusal


def test_no_networks_means_open(open_client):
    for xff in ("198.51.100.4", "garbage", None):
        assert _list_tools(open_client, xff).status_code == 200


def test_run_hands_the_app_to_uvicorn_on_all_interfaces_without_access_logs(monkeypatch):
    calls = []
    monkeypatch.setattr(http_server.uvicorn, "run", lambda *a, **kw: calls.append((a, kw)))
    sentinel = object()
    http_server.run(sentinel, 8123)
    assert calls == [((sentinel,), {"host": "0.0.0.0", "port": 8123, "access_log": False, "log_config": None})]
