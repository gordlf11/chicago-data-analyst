.PHONY: test lint bundle
test: ; pytest
lint: ; ruff check src tests && mypy src/chicago_data_analyst

# The Claude Desktop bundle (needs Node.js for npx). .mcpbignore keeps tests/ and this Makefile out.
MCPB = npx --yes @anthropic-ai/mcpb@2.1.2
VERSION := $(shell python3 -c 'import json; print(json.load(open("manifest.json"))["version"])')
BUNDLE = dist/chicago-data-analyst-$(VERSION).mcpb
bundle: ; $(MCPB) validate manifest.json && $(MCPB) pack . $(BUNDLE)
