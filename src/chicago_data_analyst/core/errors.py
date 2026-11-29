from __future__ import annotations

from typing import Any

CODES: frozenset[str] = frozenset({
    "UNKNOWN_CATEGORY", "UNKNOWN_DATASET", "INVALID_METRIC", "INVALID_GEO_GRAIN",
    "INVALID_WINDOW", "INVALID_ARGUMENT", "NOT_COMPANIONS", "EMPTY_WINDOW",
    "WRITE_CONFLICT", "RATE_LIMITED", "SOCRATA_UNAVAILABLE", "INTERNAL",
    "INVALID_DATE", "INVALID_QUERY", "INVALID_RECORD", "UNKNOWN_RECORD", "CLERK_UNAVAILABLE",
})


class ToolError(Exception):
    def __init__(self, code: str, message: str, detail: dict[str, Any] | None = None) -> None:
        assert code in CODES, f"unknown error code {code!r}"
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"error": self.message, "code": self.code}
        if self.detail is not None:
            d["detail"] = self.detail
        return d


class SocrataUnavailable(ToolError):
    def __init__(self, message: str) -> None:
        super().__init__("SOCRATA_UNAVAILABLE", message)


class UnknownDataset(ToolError):
    def __init__(self, dataset_id: str) -> None:
        super().__init__("UNKNOWN_DATASET", f"unknown dataset: {dataset_id}")
