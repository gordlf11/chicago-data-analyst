"""Saved map pages (core/map_page.py) and the local server's maps folder (cli)."""

from __future__ import annotations

import os
import subprocess
from datetime import UTC, datetime

from chicago_data_analyst import cli
from chicago_data_analyst.core import logging_, map_page
from chicago_data_analyst.core.map_page import map_file_name, save_map_page, sweep_maps

NOW = datetime(2026, 11, 29, tzinfo=UTC)
DAY = 86_400


def _aged(path, days):
    t = NOW.timestamp() - days * DAY
    os.utime(path, (t, t))


def test_the_file_name_is_readable():
    window = {"start": "2025-11-30", "end": "2026-11-30"}
    assert map_file_name("ydr8-5enu", "Permits issued", window) == "ydr8-5enu_permits-issued_2025-11-30_2026-11-30.html"


def test_the_page_scales_the_svg_on_white():
    page = map_page.map_page('<svg viewBox="0 0 800 1084"></svg>', "A & B", 800, 1084)
    assert page.startswith("<!doctype html>") and "<title>A &amp; B</title>" in page
    assert "background:#fff" in page and "min(100vw,73.8vh)" in page


def test_save_refuses_a_name_with_a_path_in_it(tmp_path):
    for name in ("../x.html", "a/b.html", "..", ""):
        try:
            save_map_page(tmp_path, name, "x")
        except ValueError:
            continue
        raise AssertionError(name)
    assert list(tmp_path.iterdir()) == []


def test_the_sweep_removes_only_old_pages_in_the_maps_folder(tmp_path):
    maps = tmp_path / "maps"
    maps.mkdir()
    old, fresh, other, stray = maps / "old.html", maps / "new.html", maps / "notes.txt", maps / ".abc.tmp"
    nested = maps / "sub"
    nested.mkdir()
    outside = tmp_path / "outside.html"
    for f in (old, fresh, other, stray, nested / "deep.html", outside):
        f.write_text("x")
        _aged(f, 30)
    _aged(fresh, 1)
    assert sweep_maps(maps, 7, now=NOW) == 2
    assert sorted(p.name for p in maps.iterdir()) == ["new.html", "notes.txt", "sub"]
    assert (nested / "deep.html").exists() and outside.exists()
    assert sweep_maps(tmp_path / "absent", 7, now=NOW) == 0


def test_the_local_server_sets_the_maps_folder_and_sweeps_it(tmp_path, monkeypatch):
    monkeypatch.setattr(logging_, "_force_stderr", False)
    seen = {}
    real = cli.build_mcp_server
    monkeypatch.setattr(cli, "build_mcp_server", lambda services: seen.setdefault("s", services) and real(services))
    maps = tmp_path / "maps"
    maps.mkdir()
    (maps / "ancient.html").write_text("x")
    _aged(maps / "ancient.html", 400)
    cli.build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
    assert seen["s"].maps_dir == tmp_path.absolute() / "maps"
    assert not (maps / "ancient.html").exists()


def test_without_a_writable_cache_there_is_no_maps_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(logging_, "_force_stderr", False)
    seen = {}
    real = cli.build_mcp_server
    monkeypatch.setattr(cli, "build_mcp_server", lambda services: seen.setdefault("s", services) and real(services))
    blocker = tmp_path / "file"
    blocker.write_text("x")
    cli.build_local_server({"CHI_CACHE_DIR": str(blocker / "cache")})
    assert seen["s"].maps_dir is None
    assert capsys.readouterr().out == ""


def test_open_in_browser_runs_webbrowser_in_a_silent_child(monkeypatch):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(map_page.subprocess, "run", fake_run)
    assert map_page.open_in_browser("file:///tmp/x.html") is True
    (argv, kwargs), = calls
    assert argv[-1] == "file:///tmp/x.html" and "webbrowser" in argv[-2] and "-I" in argv
    assert kwargs["stdout"] is kwargs["stderr"] is kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["timeout"] > 0


def test_open_in_browser_never_raises(monkeypatch):
    def failing(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(map_page.subprocess, "run", failing)
    assert map_page.open_in_browser("file:///x") is False
    monkeypatch.setattr(map_page.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 1))
    assert map_page.open_in_browser("file:///x") is False


def test_an_unreadable_maps_folder_does_not_stop_the_server(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(logging_, "_force_stderr", False)
    maps = tmp_path / "maps"
    maps.mkdir()
    real_iterdir = type(maps).iterdir

    def iterdir(self):
        if self == maps.absolute():
            raise PermissionError(13, "Permission denied", str(self))
        return real_iterdir(self)

    monkeypatch.setattr(type(maps), "iterdir", iterdir)
    server = cli.build_local_server({"CHI_CACHE_DIR": str(tmp_path)})
    assert server is not None
    captured = capsys.readouterr()
    assert captured.out == "" and "map sweep skipped" in captured.err


def test_the_sweep_skips_a_file_it_cannot_inspect(tmp_path, monkeypatch):
    maps = tmp_path / "maps"
    maps.mkdir()
    for name in ("a.html", "b.html"):
        (maps / name).write_text("x")
        _aged(maps / name, 30)
    real_stat = type(maps).stat

    def stat(self, *args, **kwargs):
        if self.name == "a.html":
            raise PermissionError(13, "Permission denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(type(maps), "stat", stat)
    assert sweep_maps(maps, 7, now=NOW) == 1
    monkeypatch.undo()
    assert sorted(p.name for p in maps.iterdir()) == ["a.html"]


def test_no_name_part_but_the_dates_carries_a_dot():
    window = {"start": "2025-11-30", "end": "2026-11-30"}
    name = map_file_name("con.ydr8", "nul.Permits v1.2", window)
    assert name == "con-ydr8_nul-permits-v1-2_2025-11-30_2026-11-30.html"
    assert name.count(".") == 1


def test_open_in_browser_waits_only_briefly_and_hides_a_windows_console(monkeypatch):
    calls = []
    monkeypatch.setattr(map_page.subprocess, "run", lambda argv, **kw: calls.append(kw) or subprocess.CompletedProcess(argv, 0))
    map_page.open_in_browser("file:///x")
    assert calls[0]["timeout"] <= 5 and "creationflags" not in calls[0]
    monkeypatch.setattr(map_page.sys, "platform", "win32")
    monkeypatch.setattr(map_page.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    map_page.open_in_browser("file:///x")
    assert calls[1]["creationflags"] == 0x08000000
