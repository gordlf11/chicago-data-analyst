import json

from chicago_data_analyst.core.errors import CODES, SocrataUnavailable, ToolError, UnknownDataset
from chicago_data_analyst.core.logging_ import log


def test_to_dict_minimal():
    e = ToolError("UNKNOWN_DATASET", "no such dataset")
    assert e.to_dict() == {"error": "no such dataset", "code": "UNKNOWN_DATASET"}


def test_to_dict_with_detail():
    e = ToolError("INVALID_GEO_GRAIN", "bad grain", detail={"allowed": ["citywide"]})
    d = e.to_dict()
    assert d["code"] == "INVALID_GEO_GRAIN" and d["detail"] == {"allowed": ["citywide"]}


def test_all_codes_present():
    expected = {
        "UNKNOWN_CATEGORY", "UNKNOWN_DATASET", "INVALID_METRIC", "INVALID_GEO_GRAIN",
        "INVALID_WINDOW", "INVALID_ARGUMENT", "NOT_COMPANIONS", "EMPTY_WINDOW",
        "WRITE_CONFLICT", "RATE_LIMITED", "SOCRATA_UNAVAILABLE", "INTERNAL",
        "INVALID_DATE", "INVALID_QUERY", "INVALID_RECORD", "UNKNOWN_RECORD", "CLERK_UNAVAILABLE",
    }
    assert CODES == frozenset(expected)


def test_specific_exceptions_carry_code():
    assert SocrataUnavailable("down").code == "SOCRATA_UNAVAILABLE"
    assert UnknownDataset("zzzz").code == "UNKNOWN_DATASET"


def test_log_emits_one_json_line(capsys):
    log("info", "hello", tool="get_trend", duration_ms=12)
    out = json.loads(capsys.readouterr().out.strip())
    assert out == {"severity": "info", "message": "hello", "tool": "get_trend", "duration_ms": 12}
