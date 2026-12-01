from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys

import pytest
from starlette.testclient import TestClient

from chicago_data_analyst import cli, http_server
from chicago_data_analyst.cli import build_http_server, build_local_server, main, open_store
from chicago_data_analyst.core import logging_
from chicago_data_analyst.core.file_store import FileStore
from chicago_data_analyst.core.store import MemoryStore


@pytest.fixture(autouse=True)
def _restore_log_routing(monkeypatch):
    # build_local_server flips a module-level switch; monkeypatch restores it after each test.
    monkeypatch.setattr(logging_, "_force_stderr", False)


def test_local_server_has_thirteen_tools_and_needs_no_cloud(tmp_path, monkeypatch):
    for mod in list(sys.modules):
        # Other tests in the run may already have imported these; clear them so we test this build only.
        if mod.startswith(("google", "chicago_data_analyst.cloud")):
            monkeypatch.delitem(sys.modules, mod)
    server = build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
    assert len(asyncio.run(server.list_tools())) == 13
    assert not [m for m in sys.modules if m.startswith("chicago_data_analyst.cloud")]


def test_a_writable_cache_dir_gives_a_file_store(tmp_path, capsys):
    store = open_store(str(tmp_path / "new" / "deeper"))
    assert isinstance(store, FileStore)
    assert capsys.readouterr().err == ""
    assert list((tmp_path / "new" / "deeper").iterdir()) == []  # the writability probe cleans up


def test_an_uncreatable_cache_dir_falls_back_to_memory(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    store = open_store(str(blocker / "sub"))
    assert isinstance(store, MemoryStore)
    err = capsys.readouterr().err
    assert err.startswith("cache disabled:") and "in-memory" in err


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_an_existing_but_unwritable_cache_dir_falls_back_to_memory(tmp_path, capsys):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        store = open_store(str(ro))
    finally:
        ro.chmod(0o700)
    assert isinstance(store, MemoryStore)
    assert "cache disabled" in capsys.readouterr().err


def test_an_unwritable_cache_still_builds_a_working_server(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    server = build_local_server({"CHI_CACHE_DIR": str(blocker / "sub")})
    assert len(asyncio.run(server.list_tools())) == 13


def test_nothing_reaches_stdout_after_setup(tmp_path, capsys):
    build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
    logging_.log("INFO", "after setup", detail=1)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert '"after setup"' in captured.err


def test_log_still_goes_to_stdout_until_a_stdio_server_is_built(capsys):
    logging_.log("INFO", "hosted")
    captured = capsys.readouterr()
    assert '"hosted"' in captured.out and captured.err == ""


def test_version_and_usage(capsys):
    assert main(["--version"]) == 0 and capsys.readouterr().out.strip() == "1.2.0"
    assert main([]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "usage:" in captured.err
    assert main(["bogus"]) == 2


def test_mcp_runs_the_server_over_stdio(monkeypatch):
    calls = []

    class FakeServer:
        def run(self, transport):
            calls.append(transport)

    monkeypatch.setattr(cli, "build_local_server", lambda: FakeServer())
    assert main(["mcp"]) == 0
    assert calls == ["stdio"]


# --- serve -----------------------------------------------------------------------------------------

ALLOWED = "203.0.113.0/24"  # documentation range
LIST_TOOLS = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _post(c, body, ip):
    return c.post("/mcp", json=body, headers={**MCP_HEADERS, "x-forwarded-for": ip})


def test_serve_refuses_to_start_without_a_list_or_open(capsys):
    with pytest.raises(SystemExit) as e:
        build_http_server({}, allow_cidrs=None, open_=False)
    assert e.value.code == 2 and "allow-cidrs" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["", "nonsense", "203.0.113.0/33", " , "])
def test_serve_refuses_a_malformed_list(bad, tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        build_http_server({"CHI_CACHE_DIR": str(tmp_path)}, allow_cidrs=bad, open_=False)
    assert e.value.code == 2 and capsys.readouterr().err.strip()
    with pytest.raises(SystemExit) as e:
        build_http_server({"CHI_CACHE_DIR": str(tmp_path), "CHI_ALLOW_CIDRS": bad}, allow_cidrs=None, open_=False)
    assert e.value.code == 2


def test_serve_refuses_a_list_and_open_together(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        build_http_server({"CHI_CACHE_DIR": str(tmp_path)}, allow_cidrs=ALLOWED, open_=True)
    assert e.value.code == 2 and "not both" in capsys.readouterr().err


def test_serve_reads_the_list_from_the_environment(tmp_path):
    env = {"CHI_ALLOW_CIDRS": ALLOWED, "CHI_CACHE_DIR": str(tmp_path)}
    with TestClient(build_http_server(env, allow_cidrs=None, open_=False)) as c:
        assert _post(c, LIST_TOOLS, "203.0.113.9").status_code == 200
        assert _post(c, LIST_TOOLS, "198.51.100.9").status_code == 403


def test_serve_open_admits_any_address(tmp_path):
    with TestClient(build_http_server({"CHI_CACHE_DIR": str(tmp_path)}, allow_cidrs=None, open_=True)) as c:
        r = _post(c, LIST_TOOLS, "198.51.100.9")
        assert r.status_code == 200 and len(r.json()["result"]["tools"]) == 13


class _WardClient:
    def get_metadata(self, dataset_id):
        return {}

    def query(self, dataset_id, params):
        return [{"ward": str(n), "value": str(n * 10)} for n in range(1, 51)]

    def paginate(self, dataset_id, params, page_size=5000):
        return []

    def search(self, query, limit=10):
        return []


def test_serve_mode_never_saves_or_opens_maps(tmp_path, monkeypatch):
    from dataclasses import replace

    real = cli.build_services
    monkeypatch.setattr(cli, "build_services", lambda settings, store: replace(real(settings, store), client=_WardClient()))
    app = build_http_server({"CHI_CACHE_DIR": str(tmp_path)}, allow_cidrs=None, open_=True)
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "ward_map", "arguments": {"dataset_id": "ijzp-q8t2", "open": True}}}
    with TestClient(app) as c:
        out = _post(c, call, "203.0.113.9").json()["result"]["structuredContent"]
    assert out["svg"].startswith("<svg")
    assert not {"saved_to", "file_url", "opened"} & set(out)
    assert not (tmp_path / "maps").exists()


def test_serve_mode_keeps_logs_on_stdout(tmp_path):
    build_http_server({"CHI_CACHE_DIR": str(tmp_path)}, allow_cidrs=ALLOWED, open_=False)
    assert logging_._force_stderr is False


def test_main_serve_passes_the_port(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "build_http_server", lambda env=None, *, allow_cidrs, open_: ("app", allow_cidrs, open_))
    monkeypatch.setattr(http_server, "run", lambda app, port: seen.append((app, port)))
    monkeypatch.delenv("PORT", raising=False)
    assert main(["serve", "--allow-cidrs", ALLOWED, "--port", "9000"]) == 0
    assert seen[-1] == (("app", ALLOWED, False), 9000)
    monkeypatch.setenv("PORT", "9100")
    assert main(["serve", "--open"]) == 0
    assert seen[-1] == (("app", None, True), 9100)
    monkeypatch.delenv("PORT")
    assert main(["serve", "--open"]) == 0
    assert seen[-1][1] == 8080


@pytest.mark.parametrize("argv", [
    ["serve", "--bogus"], ["serve", "--allow-cidrs"], ["serve", "--open", "--port"],
    ["serve", "--open", "--port", "abc"], ["serve", "--open", "--port", "0"], ["serve", "--open", "--port", "70000"],
    ["serve", "extra"],
])
def test_main_serve_bad_arguments_print_usage(argv, monkeypatch, capsys):
    monkeypatch.setattr(http_server, "run", lambda app, port: pytest.fail("must not start"))
    assert main(argv) == 2
    assert "usage:" in capsys.readouterr().err


def test_the_stdio_path_never_imports_the_http_server(tmp_path):
    # A fresh interpreter: this test run has long since imported http_server itself.
    code = (
        "import sys; from chicago_data_analyst import cli; "
        f"cli.build_local_server({{'CHI_CACHE_DIR': {str(tmp_path)!r}}}); "
        "print('chicago_data_analyst.http_server' in sys.modules)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)
    assert out.stdout.strip() == "False"


def test_serve_runs_on_a_maintained_store(tmp_path, monkeypatch):
    from chicago_data_analyst.core.maintained_store import MaintainedStore

    seen = []
    real = cli.build_services
    monkeypatch.setattr(cli, "build_services", lambda settings, store: seen.append(store) or real(settings, store))
    build_http_server({"CHI_CACHE_DIR": str(tmp_path)}, allow_cidrs=ALLOWED, open_=False)
    assert isinstance(seen[0], MaintainedStore)
    assert (seen[0].sweep_every, seen[0].sweep_days) == (200, 1)


def test_the_stdio_server_does_not_use_a_maintained_store(tmp_path, monkeypatch):
    from chicago_data_analyst.core.maintained_store import MaintainedStore

    seen = []
    real = cli.build_services
    monkeypatch.setattr(cli, "build_services", lambda settings, store: seen.append(store) or real(settings, store))
    build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
    assert not isinstance(seen[0], MaintainedStore)


class _FullDisk(MemoryStore):
    def put_cache(self, dataset_id, query_hash, obj):
        raise OSError(28, "No space left on device")


def test_under_serve_a_failed_cache_write_does_not_fail_the_tool_call(tmp_path, monkeypatch, capsys):
    from dataclasses import replace

    from chicago_data_analyst.core import maintained_store

    monkeypatch.setattr(maintained_store, "_write_failure_logged", False)
    monkeypatch.setattr(cli, "open_store", lambda cache_dir: _FullDisk())
    real = cli.build_services
    monkeypatch.setattr(cli, "build_services", lambda settings, store: replace(real(settings, store), client=_WardClient()))
    app = build_http_server({"CHI_CACHE_DIR": str(tmp_path)}, allow_cidrs=None, open_=True)
    call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "get_by_ward", "arguments": {"dataset_id": "ijzp-q8t2"}}}
    with TestClient(app) as c:
        result = _post(c, call, "203.0.113.9").json()["result"]
    assert not result.get("isError"), result
    assert "code" not in result["structuredContent"]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    assert {"severity": "WARNING", "message": "cache write failed", "error": "OSError"} in lines
