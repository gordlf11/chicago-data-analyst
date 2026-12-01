"""The Claude Desktop bundle's manifest.json agrees with the package it ships.

Spec checked 2026-11-29 against github.com/modelcontextprotocol/mcpb (MANIFEST.md, src/schemas/0.4.ts,
examples/hello-world-uv). Two differences from the plan's sketch, both deliberate:
- The Socrata credential is two optional sensitive fields (`socrata_key_id`, `socrata_key_secret`),
  not one `socrata_app_token`: the client authenticates with a key id + secret pair (HTTP Basic).
- Each field has `"default": ""`. The reference host substitutes `${user_config.x}` only for keys it
  has a value or a default for; an empty optional field with no default would reach the server as
  the literal placeholder.
"""

from __future__ import annotations

import asyncio
import json
import tomllib
from pathlib import Path

import pytest

from chicago_data_analyst.cli import build_local_server
from chicago_data_analyst.core import logging_

ROOT = Path(__file__).parent.parent
MANIFEST = json.loads((ROOT / "manifest.json").read_text())
CREDENTIALS = {"socrata_key_id": "SOCRATA_KEY_ID", "socrata_key_secret": "SOCRATA_KEY_SECRET"}


@pytest.fixture(autouse=True)
def _restore_log_routing(monkeypatch):
    # build_local_server flips a module-level switch; monkeypatch restores it after each test.
    monkeypatch.setattr(logging_, "_force_stderr", False)


def test_manifest_matches_the_package(tmp_path):
    m = MANIFEST
    assert m["manifest_version"] == "0.4" and m["server"]["type"] == "uv"
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert m["name"] == project["name"] == "chicago-data-analyst"
    assert m["version"] == "1.2.0" == project["version"]
    assert m["license"] == "MIT"
    assert m["author"]["name"] == "Larry Gordon" and set(m["author"]) == {"name", "url"}  # no email
    assert m["repository"]["url"] == "https://github.com/gordlf11/chicago-data-analyst"
    names = sorted(t.name for t in asyncio.run(build_local_server({"CHI_CACHE_DIR": str(tmp_path)}).list_tools()))
    assert sorted(t["name"] for t in m["tools"]) == names and len(names) == 13
    assert all(t["description"].strip() for t in m["tools"])


def test_the_socrata_credentials_are_optional_sensitive_and_reach_the_env():
    config = MANIFEST["user_config"]
    assert set(config) == set(CREDENTIALS)
    env = MANIFEST["server"]["mcp_config"]["env"]
    for field, var in CREDENTIALS.items():
        option = config[field]
        assert option["type"] == "string"
        assert option["sensitive"] is True and option["required"] is False
        assert option["default"] == ""
        assert env[var] == "${user_config." + field + "}"


def test_the_entry_point_runs_the_mcp_server():
    server = MANIFEST["server"]
    entry = ROOT / server["entry_point"]
    assert entry.is_file()
    assert server["mcp_config"]["command"] == "uv"
    assert server["mcp_config"]["args"] == ["run", "--directory", "${__dirname}", server["entry_point"]]
    assert 'main(["mcp"])' in entry.read_text()


def test_the_icon_is_a_512_square_png():
    data = (ROOT / MANIFEST["icon"]).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[12:16] == b"IHDR"
    assert int.from_bytes(data[16:20]) == 512 and int.from_bytes(data[20:24]) == 512
