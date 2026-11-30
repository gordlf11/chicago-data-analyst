"""The public docs: the README names every tool and no deploy command; the license is MIT.

Checks that must name private strings live in tests/cloud/test_public_guards.py.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from chicago_data_analyst.cli import build_local_server
from chicago_data_analyst.core import logging_

ROOT = Path(__file__).parent.parent


@pytest.fixture(autouse=True)
def _restore_log_routing(monkeypatch):
    # build_local_server flips a module-level switch; monkeypatch restores it after each test.
    monkeypatch.setattr(logging_, "_force_stderr", False)


def test_readme_lists_every_tool(tmp_path):
    readme = (ROOT / "README.md").read_text()
    names = [t.name for t in asyncio.run(build_local_server({"CHI_CACHE_DIR": str(tmp_path)}).list_tools())]
    assert len(names) == 12
    assert [n for n in names if f"`{n}`" not in readme] == []


def test_readme_has_no_deploy_command():
    assert "gcloud" not in (ROOT / "README.md").read_text()


def test_license_is_mit():
    text = (ROOT / "LICENSE").read_text()
    assert text.startswith("MIT License")
    assert "2026 Larry Gordon" in text


def _install_section(readme: str) -> str:
    return readme.split("\n## Install\n", 1)[1].split("\n## ", 1)[0]


def test_readme_install_opens_with_the_connector_by_url():
    options = [line for line in _install_section((ROOT / "README.md").read_text()).splitlines()
               if line.startswith("**a. ")]
    assert len(options) == 1 and "by URL" in options[0]


def test_readme_documents_serve():
    readme = (ROOT / "README.md").read_text()
    assert "chicago-data-analyst serve --allow-cidrs" in readme and "--open" in readme
