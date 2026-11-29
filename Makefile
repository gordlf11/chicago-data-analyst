.PHONY: test lint bundle
test: ; pytest
lint: ; ruff check src tests && mypy src/chicago_data_analyst
bundle: ; @echo "make bundle is not available yet (placeholder)" >&2; exit 1
