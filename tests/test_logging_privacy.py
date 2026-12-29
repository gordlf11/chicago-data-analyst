"""The public promise that the server keeps no record of what was asked: every tool is called over
Streamable HTTP (as `serve` runs it) and once through the stdio server object, with distinctive
argument values on success, failure, crash and rejected-argument paths, and nothing the logs hold may
carry one of them. Each call leaves exactly one `tool call` line: tool, status and duration only."""

import asyncio
import copy
import json
import logging
import re
import warnings

import pytest
from mcp.server.mcpserver.exceptions import ToolError as SdkToolError
from starlette.testclient import TestClient

from chicago_data_analyst import cli, http_server, mcp_server
from chicago_data_analyst.core import logging_
from chicago_data_analyst.core.clerk import ClerkError
from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.errors import SocrataUnavailable
from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.services import Services, seed_path
from chicago_data_analyst.core.store import MemoryStore
from chicago_data_analyst.core.taxonomy import load_taxonomy
from chicago_data_analyst.http_server import build_http_app

MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}

DATASET = "ijzp-q8t2"
PERMITS, REQUESTS = "ydr8-5enu", "v6vf-nfxy"  # companions; permits declares two metrics
PROJECTS = "rym7-49n8"  # a grant table (lists_projects)
RECORD = "O1999-777"
QUERY = "zq-sentinel-query"
APPLICANT = "zq-sentinel-applicant"
TITLE = "zq-sentinel-title"
CAPTION = "zq-sentinel-caption"
SINCE, UNTIL, ON = "2019-03-04", "2019-05-06", "2019-07-08"
WARD = "37"
GEO = "zq-sentinel-geo"
ZIP = "99137"

# Text that must never reach a log, whatever path a call takes.
FORBIDDEN = (
    DATASET, PERMITS, REQUESTS, PROJECTS, RECORD, QUERY, APPLICANT, TITLE, CAPTION, SINCE, UNTIL, ON, GEO, ZIP,
    "zq-sentinel",  # every other sentinel below starts with this
)
TOOL_CALL_KEYS = {"severity", "message", "tool", "status", "duration_ms"}
# Every line the package may write, by message, with the keys it may carry ("library log" lines may
# leave out any of their optional keys). Anything else is rejected.
LINE_KEYS = {
    "tool call": TOOL_CALL_KEYS,
    "tool crashed": {"severity", "message", "tool", "error", "where"},
    "upstream error": {"severity", "message", "source", "status", "kind"},
    "library log": {"severity", "message", "logger", "event", "error", "cause"},
    "serving": {"severity", "message", "port", "version"},
    "latest approval lookup failed": {"severity", "message", "error"},
    "ward map not saved": {"severity", "message", "error"},
    "ward map not opened": {"severity", "message", "error"},
    "cache write failed": {"severity", "message", "error"},
}
EXACT = {"tool call", "tool crashed", "upstream error", "serving"}
CRASH_SITE = re.compile(r"^[\w.]+:\w+:\d+$")


class Portal:
    """A portal that answers with no rows, refuses (its error text echoing the request, as the real
    portal's can), or crashes."""

    def __init__(self, mode="ok"):
        self.mode = mode

    def _check(self, dataset_id, params):
        if self.mode == "down":
            raise SocrataUnavailable(f"Socrata returned 503 for {dataset_id} {params}", status=503, kind="http")
        if self.mode == "crash":
            raise RuntimeError(f"portal blew up on {dataset_id} {params}")

    def get_metadata(self, dataset_id):
        self._check(dataset_id, {})
        return {}

    def query(self, dataset_id, params):
        self._check(dataset_id, params)
        return []

    def paginate(self, dataset_id, params, page_size=5000):
        self._check(dataset_id, params)
        return iter([])

    def search(self, query, limit=10):
        self._check("catalog", {"q": query, "limit": limit})
        return [{"id": DATASET, "name": f"result for {query}"}]


MATTER = {
    "recordNumber": RECORD, "matterId": "AFC1", "title": "An ordinance",
    "actions": [
        {"actionDate": "2019-03-05T15:00:00+00:00", "actionName": "Passed", "actionByName": "City Council",
         "votes": [{"voterName": "Doe, Jane", "vote": "Yea", "personId": "p37"}]},
    ],
}
ROW = {
    "recordNumber": RECORD, "matterId": "AFC1", "title": "An ordinance", "status": "90-Final",
    "subStatus": "Passed", "filingSponsor": "Doe, Jane", "sponsors": None, "actions": None,
    "introductionDate": "2019-03-04T10:00:00+00:00", "finalActionDate": "2019-03-05T10:00:00+00:00",
}


class Clerk:
    def __init__(self, mode="ok"):
        self.mode = mode

    def _check(self, *request):
        if self.mode == "down":
            raise ClerkError(f"Clerk API returned 429 for {request}", status=429, kind="http")
        if self.mode == "crash":
            raise RuntimeError(f"clerk blew up on {request}")

    def matters_search(self, query, on=None, since=None, until=None, top=10, skip=0):
        self._check(query, on, since, until, top)
        return [copy.deepcopy(ROW)], 1

    def matter_by_record(self, record_number):
        self._check(record_number)
        return copy.deepcopy(MATTER) if record_number.upper() == RECORD else None

    def matter(self, matter_id):
        self._check(matter_id)
        return copy.deepcopy(MATTER)

    def person(self, person_id):
        self._check(person_id)
        return {"ward": WARD}


def _services(portal="ok", clerk="ok"):
    return Services(
        watchlist=load_watchlist(seed_path("watchlist.yaml")),
        taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
        client=Portal(portal),
        store=MemoryStore(),
        settings=load_public_settings({}),
        clerk=Clerk(clerk),  # type: ignore[arg-type]
    )


def _category():
    return next(iter(load_taxonomy(seed_path("taxonomy.yaml"))))


DATES = {"since": SINCE, "until": UNTIL}


def _sweep():
    """(services mode, tool, arguments, expected status) for every call the sweep makes."""
    ok, down, crash = ("ok", "ok"), ("down", "down"), ("crash", "crash")
    ward_geo = {"geo_grain": "ward", "geo_value": WARD}
    return [
        # Every tool on a success path.
        (ok, "list_categories", {}, "ok"),
        (ok, "list_datasets", {"category": _category()}, "ok"),
        (ok, "describe_dataset", {"dataset_id": DATASET}, "ok"),
        (ok, "search_dataset", {"query": QUERY, "limit": 5}, "ok"),
        (ok, "get_trend", {"dataset_id": DATASET, **ward_geo, "window": "12m"}, "ok"),
        (ok, "compare_datasets", {"dataset_a": PERMITS, "dataset_b": REQUESTS, **ward_geo,
                                  "metric_a": "Permits issued", "metric_b": "Requests"}, "ok"),
        (ok, "chart_figure", {"dataset_id": DATASET, **ward_geo, "title": TITLE, "caption": CAPTION}, "ok"),
        (ok, "list_projects", {"dataset_id": PROJECTS, "ward": WARD, **DATES, "applicant": APPLICANT,
                               "limit": 5}, "ok"),
        (ok, "search_legislation", {"query": QUERY, **DATES, "limit": 5}, "ok"),
        (ok, "get_roll_call", {"record": RECORD, "ward": WARD}, "ok"),
        (ok, "get_zip_wards", {"zip": ZIP}, "ok"),
        (ok, "get_by_ward", {"dataset_id": DATASET, **DATES}, "ok"),
        (ok, "ward_map", {"dataset_id": DATASET, **DATES, "title": TITLE, "open": True}, "ok"),
        # And on a failure path. list_categories has none offline, so it is simply called again.
        (ok, "list_categories", {}, "ok"),
        (ok, "list_datasets", {"category": "zq-sentinel-category"}, "UNKNOWN_CATEGORY"),
        (ok, "describe_dataset", {"dataset_id": "zq-sentinel-dataset"}, "UNKNOWN_DATASET"),
        (down, "search_dataset", {"query": QUERY, "limit": 5}, "SOCRATA_UNAVAILABLE"),
        (ok, "get_trend", {"dataset_id": DATASET, "metric": "zq-sentinel-metric"}, "INVALID_METRIC"),
        (ok, "compare_datasets", {"dataset_a": PERMITS, "dataset_b": REQUESTS,
                                  "metric_a": "zq-sentinel-metric-a", "metric_b": "zq-sentinel-metric-b"},
         "INVALID_METRIC"),
        (down, "chart_figure", {"dataset_id": DATASET, "geo_grain": "community_area", "geo_value": GEO,
                                "title": TITLE, "caption": CAPTION}, "SOCRATA_UNAVAILABLE"),
        (down, "list_projects", {"dataset_id": PROJECTS, "ward": WARD, **DATES, "applicant": APPLICANT},
         "SOCRATA_UNAVAILABLE"),
        (down, "search_legislation", {"query": QUERY, "on": ON}, "CLERK_UNAVAILABLE"),
        (ok, "search_legislation", {"query": QUERY, "on": "zq-sentinel-day"}, "INVALID_DATE"),
        (ok, "get_roll_call", {"record": "zq-sentinel-record"}, "INVALID_RECORD"),
        (down, "get_roll_call", {"record": RECORD, "ward": WARD}, "CLERK_UNAVAILABLE"),
        (ok, "get_by_ward", {"dataset_id": DATASET, "since": "zq-sentinel-since", "until": UNTIL},
         "INVALID_WINDOW"),
        (down, "ward_map", {"dataset_id": DATASET, **DATES, "title": TITLE, "open": True},
         "SOCRATA_UNAVAILABLE"),
        (down, "get_zip_wards", {"zip": ZIP}, "SOCRATA_UNAVAILABLE"),
        (ok, "get_zip_wards", {"zip": "zq-sentinel-zip"}, "INVALID_ARGUMENT"),
        # A crash inside a tool, whose exception text carries the arguments.
        (crash, "search_legislation", {"query": QUERY, **DATES}, "INTERNAL"),
        # Arguments the SDK refuses before the tool runs (pydantic echoes `input_value=` in its error).
        (ok, "get_trend", {"dataset_id": ["zq-sentinel-list"]}, "INVALID_ARGUMENT"),
        (ok, "search_legislation", {"query": {"zq-sentinel-key": QUERY}}, "INVALID_ARGUMENT"),
        (ok, "ward_map", {"dataset_id": DATASET, "open": "zq-sentinel-flag"}, "INVALID_ARGUMENT"),
        # A tool that does not exist: its name is the caller's text too.
        (ok, "zq-sentinel-tool", {"query": QUERY}, "UNKNOWN_TOOL"),
    ]


def _json_lines(text):
    lines = []
    for raw in text.splitlines():
        try:
            lines.append(json.loads(raw))
        except ValueError:
            lines.append({"unparsed": raw})
    return lines


def _assert_private(blob, lines, sweep):
    for value in FORBIDDEN:
        assert value not in blob, value
    for line in lines:
        message = line.get("message")
        assert message in LINE_KEYS, line
        keys = set(line)
        assert keys == LINE_KEYS[message] if message in EXACT else keys <= LINE_KEYS[message], line
        for key in ("error", "cause"):
            if key in line:
                assert line[key].isidentifier(), line  # an exception's class name, nothing more
        if message == "tool crashed":
            assert CRASH_SITE.match(line["where"]) and line["where"].startswith("chicago_data_analyst."), line
        if message == "upstream error":
            assert (line["source"], line["status"], line["kind"]) in {("portal", 503, "http"), ("clerk", 429, "http")}
    calls = [line for line in lines if line.get("message") == "tool call"]
    upstream = [line for line in lines if line.get("message") == "upstream error"]
    assert len(upstream) == sum(status.endswith("_UNAVAILABLE") for *_, status in sweep)
    crashes = [line for line in lines if line.get("message") == "tool crashed"]
    assert len(crashes) == sum(status == "INTERNAL" for *_, status in sweep) > 0
    assert all(isinstance(line["duration_ms"], int) and line["duration_ms"] >= 0 for line in calls)
    expected = [(name if not name.startswith("zq-") else "(unknown)", status) for _, name, _, status in sweep]
    assert [(line["tool"], line["status"]) for line in calls] == expected


@pytest.fixture
def capture(caplog):
    caplog.set_level(logging.DEBUG)
    return caplog


def test_no_tool_call_over_http_logs_an_argument_value(capsys, capture):
    sweep = _sweep()
    clients = {}
    try:
        for (portal, clerk), name, arguments, status in sweep:
            key = (portal, clerk)
            if key not in clients:
                clients[key] = TestClient(build_http_app(_services(portal, clerk), None, "9.9.9"))
                clients[key].__enter__()
            body = {"jsonrpc": "2.0", "id": len(clients), "method": "tools/call",
                    "params": {"name": name, "arguments": arguments}}
            reply = clients[key].post("/mcp", json=body, headers=MCP_HEADERS)
            assert reply.status_code == 200, (name, reply.text)
            result = reply.json()["result"]
            if status == "ok":
                assert not result.get("isError"), (name, result)
                assert "code" not in result["structuredContent"], (name, result)
    finally:
        for c in clients.values():
            c.__exit__(None, None, None)
    out = capsys.readouterr()
    blob = out.out + out.err + capture.text
    _assert_private(blob, _json_lines(out.out) + _json_lines(out.err), sweep)


def test_no_tool_call_over_stdio_logs_an_argument_value(tmp_path, monkeypatch, capsys, capture):
    monkeypatch.setattr(logging_, "_force_stderr", False)  # restored after the test
    servers = {}

    def server_for(key):
        if key not in servers:
            monkeypatch.setattr(cli, "build_services", lambda settings, store: _services(*key))
            servers[key] = cli.build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
        return servers[key]

    def fail_to_save(directory, name, page):  # the file name carries the dataset id and metric
        raise OSError(f"could not write {directory / name}")

    monkeypatch.setattr(mcp_server, "save_map_page", fail_to_save)
    sweep = _sweep()
    for key, name, arguments, _ in sweep:
        try:
            asyncio.run(server_for(key).call_tool(name, arguments))
        except SdkToolError:
            pass  # rejected arguments and an unknown tool raise here; the HTTP layer reports them
    out = capsys.readouterr()
    assert out.out == ""  # stdout is the protocol channel
    blob = out.err + capture.text
    _assert_private(blob, _json_lines(out.err), sweep)


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)


def test_the_sdk_loggers_do_not_reach_the_root_logger_and_keep_only_a_fault_class(capsys):
    # Not caplog: pytest attaches its capture handler to every non-propagating logger as well, so it
    # would see the raw records this test emits on purpose. A handler on the root logger, where a
    # host's log handlers live, must see none of them.
    build_http_app(_services(), None, "9.9.9")  # the serve build; the stdio build is checked below
    root = _Collect()
    logging.getLogger().addHandler(root)
    try:
        sdk = logging.getLogger("mcp.server.mcpserver.server")
        sdk.info("Tool %r failed: %r", "get_trend", QUERY)
        try:
            raise SdkToolError("wrapped") from ValueError(f"bad {QUERY}")
        except SdkToolError:
            sdk.exception("Tool %r raised an unexpected exception", "get_trend")
        logging.getLogger("mcp.server.transport_security").warning(f"Invalid Host header: {QUERY}")
        logging.getLogger("urllib3.connectionpool").warning("Retrying after %r: %s", "reset", f"/x?q={QUERY}")
    finally:
        logging.getLogger().removeHandler(root)
    assert [r.name for r in root.records if r.name.startswith(("mcp", "urllib3"))] == []
    out = capsys.readouterr()
    assert QUERY not in out.out + out.err
    assert _json_lines(out.out) == [
        {"severity": "ERROR", "message": "library log", "logger": "mcp.server.mcpserver.server",
         "event": "Tool %r raised an unexpected exception", "error": "ToolError", "cause": "ValueError"},
        {"severity": "WARNING", "message": "library log", "logger": "mcp.server.transport_security"},
        {"severity": "WARNING", "message": "library log", "logger": "urllib3.connectionpool",
         "event": "Retrying after %r: %s"},
    ]


class _Transport:
    """Just enough of an asyncio transport for uvicorn's h11 protocol, with no socket behind it."""

    def __init__(self):
        self.written = b""
        self.closed = False

    def get_extra_info(self, name, default=None):
        return {"peername": ("203.0.113.9", 50000), "sockname": ("127.0.0.1", 8080)}.get(name, default)

    def write(self, data):
        self.written += data

    def close(self):
        self.closed = True

    def is_closing(self):
        return self.closed

    def pause_reading(self):
        pass

    def resume_reading(self):
        pass

    def set_protocol(self, protocol):
        pass


SECRET_REQUEST = (
    b"POST /mcp?q=zq-sentinel-uvicorn-query HTTP/1.1\r\nHost: zq-sentinel-host\r\n"
    b"X-Api-Key: zq-sentinel-header\r\nContent-Length: 0\r\n\r\n"
)


async def _drive_uvicorn(app, data):
    """Feed `data` to uvicorn's own HTTP protocol, configured as `http_server.run` configures it, and
    wait for every request it starts."""
    try:
        import uvicorn
        from uvicorn.protocols.http.h11_impl import H11Protocol
        from uvicorn.server import ServerState

        config = uvicorn.Config(app, access_log=False, log_config=None, lifespan="off")
        config.load()
        state = ServerState()
        protocol = H11Protocol(
            config=config, server_state=state, app_state={}, _loop=asyncio.get_running_loop(),
        )
        transport = _Transport()
        protocol.connection_made(transport)
    except (ImportError, TypeError, AttributeError) as exc:
        pytest.fail(f"uvicorn internals changed - update this test ({type(exc).__name__}: {exc})")
    protocol.data_received(data)
    while state.tasks:
        await asyncio.gather(*list(state.tasks), return_exceptions=True)
    protocol.connection_lost(None)
    return transport


def test_uvicorns_loggers_keep_only_the_logger_and_the_class_under_serve(monkeypatch, capsys):
    # Not caplog, for the reason the SDK test gives: pytest attaches its handler to non-propagating
    # loggers too, so it would see the raw records emitted here on purpose. The root collector stands
    # in for a host's handlers.
    started = []
    monkeypatch.setattr(http_server.uvicorn, "run", lambda *a, **kw: started.append(kw))
    real = build_http_app(_services(), None, "9.9.9")

    async def raising(scope, receive, send):
        if scope["type"] != "http":
            return await real(scope, receive, send)
        raise RuntimeError(f"app blew up on {scope['query_string']!r} {scope['headers']!r}")

    http_server.run(raising, 8123)  # contains uvicorn's loggers, then (stubbed) starts uvicorn
    assert started and started[0]["log_config"] is None
    root = _Collect()
    logging.getLogger().addHandler(root)
    try:
        crashed = asyncio.run(_drive_uvicorn(raising, SECRET_REQUEST))
        malformed = asyncio.run(_drive_uvicorn(raising, b"\x00zq-sentinel-garbage\r\n\r\n"))
        error = logging.getLogger("uvicorn.error")
        try:
            raise ValueError("zq-sentinel-exc-text")
        except ValueError as exc:
            error.error("Exception in ASGI application %s\n", "zq-sentinel-arg", exc_info=exc)
        logging.getLogger("uvicorn.access").warning('%s - "%s %s"', "203.0.113.9", "GET", "/mcp?q=zq-sentinel")
        logging.getLogger("uvicorn").info("Uvicorn running on %s", "zq-sentinel-startup")
        error.error(OSError(48, "address already in use: zq-sentinel-bind"))  # as uvicorn logs a bind failure
    finally:
        logging.getLogger().removeHandler(root)
    assert crashed.written.startswith(b"HTTP/1.1 500") and malformed.written.startswith(b"HTTP/1.1 400")
    assert [r.name for r in root.records if r.name.startswith("uvicorn")] == []
    out = capsys.readouterr()
    assert "zq-sentinel" not in out.out + out.err
    assert _json_lines(out.out) == [
        {"severity": "ERROR", "message": "library log", "logger": "uvicorn.error", "error": "RuntimeError"},
        {"severity": "WARNING", "message": "library log", "logger": "uvicorn.error"},
        {"severity": "ERROR", "message": "library log", "logger": "uvicorn.error",
         "event": "Exception in ASGI application %s\n", "error": "ValueError"},
        {"severity": "ERROR", "message": "library log", "logger": "uvicorn.error", "error": "OSError"},
    ]  # the access logger is silent outright, even at WARNING


def _serve_setup(monkeypatch):
    """What `serve` does to logging: the app is built, then `http_server.run` (uvicorn stubbed)."""
    monkeypatch.setattr(http_server.uvicorn, "run", lambda *a, **kw: None)
    http_server.run(build_http_app(_services(), None, "9.9.9"), 8123)


SENTINEL = "zq-sentinel-library"
LIBRARIES = ("asyncio", "sse_starlette.sse", "requests", "charset_normalizer", "zz.some.library.nobody.listed")


def test_under_serve_every_logger_and_every_warning_is_contained(monkeypatch, capsys):
    _serve_setup(monkeypatch)
    for name in LIBRARIES:
        logger = logging.getLogger(name)
        logger.error("Task exception was never retrieved %s", SENTINEL, exc_info=ValueError(SENTINEL))
        logger.warning(f"preformatted {SENTINEL}")
        logger.info("info %s", SENTINEL)
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        warnings.warn(f"careful with {SENTINEL}", UserWarning, stacklevel=1)
    out = capsys.readouterr()
    assert SENTINEL not in out.out + out.err
    lines = _json_lines(out.out)
    assert {line["logger"] for line in lines} == {*LIBRARIES, "py.warnings"}
    for line in lines:
        assert line["message"] == "library log" and set(line) <= LINE_KEYS["library log"], line
        assert line["severity"] in {"WARNING", "ERROR"}, line  # INFO is dropped
    # logging logs a warning as its formatted text, so only the logger name is left of it
    assert {"severity": "WARNING", "message": "library log", "logger": "py.warnings"} in lines


def test_the_stdio_server_contains_the_root_logger_on_stderr(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(logging_, "_force_stderr", False)
    monkeypatch.setattr(cli, "build_services", lambda settings, store: _services())
    cli.build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
    logging.getLogger("zz.another.library").error("boom %s", SENTINEL, exc_info=RuntimeError(SENTINEL))
    out = capsys.readouterr()
    assert out.out == "" and SENTINEL not in out.err
    assert _json_lines(out.err)[-1] == {
        "severity": "ERROR", "message": "library log", "logger": "zz.another.library", "event": "boom %s",
        "error": "RuntimeError",
    }


@pytest.fixture
def pristine_library_loggers():
    """The `mcp` and `urllib3` loggers as a fresh process has them, put back as they were afterwards."""
    saved = {}
    for name in logging_.CONTAINED_LOGGERS:
        logger = logging.getLogger(name)
        saved[name] = (logger.level, logger.propagate, list(logger.handlers))
        logger.setLevel(logging.NOTSET)
        logger.propagate = True
        for handler in [h for h in logger.handlers if isinstance(h, logging_._ContainedRecords)]:
            logger.removeHandler(handler)
    yield
    for name, (level, propagate, handlers) in saved.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.propagate = propagate
        logger.handlers[:] = handlers


def _library_logger_state():
    return [
        (logging.getLogger(n).level, logging.getLogger(n).propagate,
         [type(h).__name__ for h in logging.getLogger(n).handlers])
        for n in logging_.CONTAINED_LOGGERS
    ]


def test_the_hosted_build_leaves_the_library_loggers_alone(pristine_library_loggers):
    before = _library_logger_state()
    mcp_server.build_mcp_server(_services())  # what cloud/app.py calls: its SDK tracebacks stay
    assert _library_logger_state() == before


@pytest.mark.parametrize("entry", ["serve", "stdio"])
def test_both_public_entry_points_contain_the_library_loggers(entry, pristine_library_loggers, tmp_path):
    if entry == "serve":
        build_http_app(_services(), None, "9.9.9")
    else:
        cli.build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
        logging_._force_stderr = False
    for name in logging_.CONTAINED_LOGGERS:
        logger = logging.getLogger(name)
        assert logger.level == logging.WARNING and logger.propagate is False
        assert any(isinstance(h, logging_._ContainedRecords) for h in logger.handlers)


def test_the_hosted_build_leaves_the_root_logger_as_it_was():
    root = logging.getLogger()
    before = (list(root.handlers), root.level, warnings.showwarning)
    mcp_server.build_mcp_server(_services())  # what cloud/app.py calls
    assert (list(root.handlers), root.level, warnings.showwarning) == before


def test_serve_logs_one_startup_line_with_its_port_and_version(monkeypatch, capsys):
    monkeypatch.setattr(cli, "build_http_server", lambda env=None, *, allow_cidrs, open_: "app")
    monkeypatch.setattr(http_server, "run", lambda app, port: None)
    monkeypatch.delenv("PORT", raising=False)
    assert cli.main(["serve", "--open", "--port", "9000"]) == 0
    assert _json_lines(capsys.readouterr().out) == [
        {"severity": "INFO", "message": "serving", "port": 9000, "version": cli._package_version()},
    ]


def test_a_contained_record_that_cannot_be_written_is_dropped_silently(monkeypatch, capsys):
    logging_.contain_library_logs()

    def broken(*args, **kwargs):
        raise BrokenPipeError("stdout is gone")

    monkeypatch.setattr(logging_, "log", broken)
    logging.getLogger("mcp.server.zz").error("failed on %s", SENTINEL, exc_info=ValueError(SENTINEL))
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


@pytest.mark.parametrize(("fail", "status", "kind"), [
    ("503", 503, "http"), ("429", 429, "http"), ("400", 400, "http"),
    ("connection", None, "network"), ("timeout", None, "timeout"),
])
def test_portal_and_clerk_failures_carry_a_status_and_a_kind(fail, status, kind):
    import requests
    import responses

    from chicago_data_analyst.core.clerk import ClerkClient
    from chicago_data_analyst.core.socrata_api import SocrataClient

    portal_url = "https://data.cityofchicago.org/resource/ijzp-q8t2.json"
    clerk_url = "https://clerk.invalid/matter/AFC1"
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mocked:
        for url in (portal_url, clerk_url):
            if fail == "connection":
                mocked.add(responses.GET, url, body=requests.ConnectionError("refused"))
            elif fail == "timeout":
                mocked.add(responses.GET, url, body=requests.Timeout("slow"))
            else:
                mocked.add(responses.GET, url, status=int(fail), body="no")
        with pytest.raises(SocrataUnavailable) as portal:
            SocrataClient("data.cityofchicago.org", None, None, rate_sleep=0).query("ijzp-q8t2", {})
        with pytest.raises(ClerkError) as clerk:
            ClerkClient("https://clerk.invalid", sleep=lambda s: None, max_retries=0, min_interval=0).matter("AFC1")
    assert (portal.value.status, portal.value.kind) == (status, kind)
    assert (clerk.value.status, clerk.value.kind) == (status, kind)


def test_a_result_the_sdk_cannot_convert_is_logged_as_internal_not_ok(capsys):
    server = mcp_server.build_mcp_server(_services())

    def unconvertible() -> dict[str, int]:
        """Returns what its own output schema refuses."""
        return {"value": "not a number"}

    server.add_tool(mcp_server.guarded("unconvertible", unconvertible), name="unconvertible")
    server.tool_names = server.tool_names | {"unconvertible"}
    with pytest.raises(SdkToolError):
        asyncio.run(server.call_tool("unconvertible", {}))
    calls = [line for line in _json_lines(capsys.readouterr().out) if line.get("message") == "tool call"]
    assert [(line["tool"], line["status"]) for line in calls] == [("unconvertible", "INTERNAL")]
