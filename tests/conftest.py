import logging
import warnings

import pytest
from _pytest.logging import LogCaptureHandler

from chicago_data_analyst.core.logging_ import _ContainedRecords


@pytest.fixture(autouse=True)
def _restore_root_logging():
    """`serve` and the stdio server contain the root logger (its handlers replaced, warnings routed
    through logging); put it back after each test so later tests log as pytest expects. pytest's
    per-phase capture handlers come and go on their own, so they are not restored."""
    root = logging.getLogger()
    lasting = [h for h in root.handlers if not isinstance(h, LogCaptureHandler)]
    level, showwarning = root.level, warnings.showwarning
    yield
    logging.captureWarnings(False)
    warnings.showwarning = showwarning
    for handler in [h for h in root.handlers if isinstance(h, _ContainedRecords)]:
        root.removeHandler(handler)
    for handler in lasting:
        if handler not in root.handlers:
            root.addHandler(handler)
    root.setLevel(level)
