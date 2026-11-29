from __future__ import annotations

import asyncio
import os
import sys

import pytest

from chicago_data_analyst import cli
from chicago_data_analyst.cli import build_local_server, main, open_store
from chicago_data_analyst.core import logging_
from chicago_data_analyst.core.file_store import FileStore
from chicago_data_analyst.core.store import MemoryStore


@pytest.fixture(autouse=True)
def _restore_log_routing(monkeypatch):
    # build_local_server flips a module-level switch; monkeypatch restores it after each test.
    monkeypatch.setattr(logging_, "_force_stderr", False)


def test_local_server_has_ten_tools_and_needs_no_cloud(tmp_path, monkeypatch):
    for mod in list(sys.modules):
        # Other tests in the run may already have imported these; clear them so we test this build only.
        if mod.startswith(("google", "chicago_data_analyst.cloud")):
            monkeypatch.delitem(sys.modules, mod)
    server = build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
    assert len(asyncio.run(server.list_tools())) == 10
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
    assert len(asyncio.run(server.list_tools())) == 10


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
    assert main(["--version"]) == 0 and capsys.readouterr().out.strip() == "1.0.0"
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
