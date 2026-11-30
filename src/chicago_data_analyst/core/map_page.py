"""The local install's saved maps: a ward map written as a small HTML page under `<cache_dir>/maps/`,
so a user can open it by double-click, or have the tool open it in their default browser.

Only the local (stdio) server uses this: `Services.maps_dir` is set by `cli.build_local_server` and
nowhere else, so the hosted service never writes a page or opens anything.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any

PAGE_SUFFIX = ".html"
PART_MAX = 48
# The helper only hands the URL to the platform's launcher (osascript on macOS, os.startfile on
# Windows, xdg-open in the background on Linux), each of which returns without waiting for the
# browser; so a short wait is enough and the tool call is never held for long.
OPEN_TIMEOUT_SECONDS = 5


def _slug(value: str) -> str:
    """Lower case, only `[a-z0-9._-]`, no leading dot or dash, at most `PART_MAX` characters."""
    text = re.sub(r"[^a-z0-9._-]+", "-", value.lower())
    text = re.sub(r"-{2,}", "-", text).lstrip(".-")[:PART_MAX].rstrip(".-")
    return text or "x"


def map_file_name(dataset_id: str, metric_label: str, window: Mapping[str, str]) -> str:
    """A readable, safe file name, e.g. `ydr8-5enu_permits-issued_2025-11-30_2026-11-30.html`.
    Built only from `[a-z0-9._-]` with no path separator, so no argument can leave `maps/`. The
    dataset and metric parts carry no dot either, so the name can never begin with a Windows device
    stem followed by a dot (`con.`, `nul.`)."""
    names = (_slug(dataset_id).replace(".", "-"), _slug(metric_label).replace(".", "-"))
    return "_".join((*names, _slug(window["start"]), _slug(window["end"]))) + PAGE_SUFFIX


def map_page(svg: str, title: str, width: int, height: int) -> str:
    """A self-contained page: the SVG inline, centred on white, scaled to fit the window."""
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title>"
        "<style>html,body{margin:0;background:#fff}"
        "body{display:flex;justify-content:center;align-items:center;min-height:100vh}"
        f"svg{{display:block;width:min(100vw,{100 * width / height:.1f}vh);height:auto}}</style>"
        f"</head><body>{svg}</body></html>\n"
    )


def save_map_page(maps_dir: Path, name: str, page: str) -> Path:
    """Write `page` to `maps_dir/name` atomically (temp file + `os.replace`); returns the absolute
    path. Raises `OSError` on any failure, and `ValueError` for a name that is not a plain file name."""
    if Path(name).name != name or name in {"", ".", ".."}:
        raise ValueError(f"not a plain file name: {name!r}")
    maps_dir.mkdir(parents=True, exist_ok=True)
    target = (maps_dir / name).absolute()
    data = page.encode("utf-8")
    fd, tmp = tempfile.mkstemp(dir=maps_dir, prefix=".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


def sweep_maps(maps_dir: Path, older_than_days: int, now: datetime | None = None) -> int:
    """Remove saved pages (and stray temp files) in `maps_dir` itself older than the window.
    Never looks outside `maps_dir` and never descends into a subdirectory. A file it cannot inspect
    or remove is skipped; only an unlistable `maps_dir` raises (`OSError`)."""
    if not maps_dir.is_dir():
        return 0
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=older_than_days)).timestamp()
    removed = 0
    for path in list(maps_dir.iterdir()):
        if not (path.suffix == PAGE_SUFFIX or (path.name.startswith(".") and path.suffix == ".tmp")):
            continue
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_mtime >= cutoff:
                continue
            path.unlink()
        except OSError:
            continue
        removed += 1
    return removed


_OPEN_SCRIPT = "import sys, webbrowser; sys.exit(0 if webbrowser.open(sys.argv[1]) else 1)"


def open_in_browser(url: str) -> bool:
    """Open `url` in the user's default browser with the standard library's `webbrowser`.

    It runs in a short-lived child Python with stdin, stdout and stderr on the null device: a browser
    launcher that `webbrowser` starts would otherwise inherit this process's stdout, which is the
    MCP protocol channel. Returns whether a browser reported success; never raises.
    """
    extra: dict[str, Any] = {}
    if sys.platform == "win32":
        extra["creationflags"] = subprocess.CREATE_NO_WINDOW  # no console window flashes up
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-c", _OPEN_SCRIPT, url],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=OPEN_TIMEOUT_SECONDS, check=False, **extra,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0
