from __future__ import annotations

import json
import logging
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


# Libraries whose `logging` records can carry request data: the `mcp` SDK (a rejected argument's
# text, a peer-supplied header, a crashed tool's traceback) and `urllib3` (a retried URL, query
# string and all). The public entry points (`serve` and the stdio server) contain these; the hosted
# service builds the same MCP server and keeps their records.
CONTAINED_LOGGERS = ("mcp", "urllib3")
# uvicorn's loggers: `uvicorn.error` carries an exception escaping the app, traceback and all.
# Only `serve` contains them (`contain_uvicorn_logs`, from `http_server.run`, the one place this
# package runs uvicorn); the hosted service runs uvicorn its own way and is not touched.
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error")
UVICORN_ACCESS_LOGGER = "uvicorn.access"


class _ContainedRecords(logging.Handler):
    """Re-emits a library record as one `log` line holding only what cannot come from a request: its
    severity, its logger's name, its message template when it has arguments (a constant in the
    library's source; without arguments the message may be an f-string, so it is dropped), and the
    class names of an attached exception and its cause. Arguments, tracebacks and exception text
    never leave."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            fields: dict[str, Any] = {"logger": record.name}
            if record.args and isinstance(record.msg, str):
                fields["event"] = record.msg
            exc = record.exc_info[1] if record.exc_info else None
            if exc is None and isinstance(record.msg, BaseException):
                exc = record.msg  # logged as `logger.error(exc)`, as uvicorn logs a bind failure
            if exc is not None:
                fields["error"] = type(exc).__name__
                if exc.__cause__ is not None:
                    fields["cause"] = type(exc.__cause__).__name__
            log(record.levelname, "library log", **fields)
        except Exception:  # noqa: BLE001 — e.g. a closed stdout; see handleError
            self.handleError(record)

    def handleError(self, record: logging.LogRecord) -> None:
        """Nothing: the default prints the raw record and its arguments to stderr."""


def contain_library_logs(names: tuple[str, ...] = CONTAINED_LOGGERS) -> None:
    """Keep the `names` loggers from emitting request data: below WARNING nothing is emitted; at
    WARNING and above a record becomes one `_ContainedRecords` line, and it no longer reaches the
    root logger's handlers. Idempotent; a server builder calls it after the SDK configures logging."""
    for name in names:
        logger = logging.getLogger(name)
        logger.setLevel(logging.WARNING)
        logger.propagate = False
        if not any(isinstance(h, _ContainedRecords) for h in logger.handlers):
            logger.addHandler(_ContainedRecords())


def contain_uvicorn_logs() -> None:
    """Contain `UVICORN_LOGGERS`, and silence uvicorn's access logger outright: its line is the
    request line, query string and all. A level above CRITICAL, not a handler, because uvicorn's
    `access_log=False` empties that logger's handlers after this runs, and a record that finds no
    handler goes to the standard library's last-resort stderr handler raw."""
    contain_library_logs(UVICORN_LOGGERS)
    access = logging.getLogger(UVICORN_ACCESS_LOGGER)
    access.setLevel(logging.CRITICAL + 1)
    access.propagate = False


def contain_root_logs() -> None:
    """Contain every logger, named or not: the root logger loses its handlers, gets a
    `_ContainedRecords` one, and drops anything below WARNING; `warnings` go through logging
    (`py.warnings`), so a library warning cannot print its text either. For the processes this
    package runs itself (`serve`, the stdio server); the hosted service never calls it."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    root.addHandler(_ContainedRecords())
    root.setLevel(logging.WARNING)
    logging.captureWarnings(True)
