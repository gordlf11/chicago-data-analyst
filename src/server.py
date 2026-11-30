"""Entry point for the Claude Desktop bundle (see manifest.json): the same as `chicago-data-analyst mcp`.

The bundle host runs `uv run --directory <bundle> src/server.py`, which installs this project from
pyproject.toml and runs this file with no arguments.
"""

import sys

from chicago_data_analyst.cli import main

if __name__ == "__main__":
    sys.exit(main(["mcp"]))
