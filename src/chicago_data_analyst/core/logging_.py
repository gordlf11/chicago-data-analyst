from __future__ import annotations

import json
import sys
from typing import Any

_force_stderr = False


def route_logs_to_stderr() -> None:
    """Send every `log` line to stderr from now on. A stdio server calls this once at startup: stdout
    is its protocol channel, so one stray line there would corrupt the stream. The hosted service
    never calls it and keeps logging to stdout."""
    global _force_stderr
    _force_stderr = True


def log(severity: str, message: str, *, to_stderr: bool = False, **ctx: Any) -> None:
    """One JSON line per call. Stdout by default (the hosted service's convention); pass
    `to_stderr=True` from code that can run under a stdio server, where stdout is the protocol channel.
    """
    line = {"severity": severity, "message": message, **ctx}
    print(json.dumps(line), file=sys.stderr if (to_stderr or _force_stderr) else sys.stdout, flush=True)
