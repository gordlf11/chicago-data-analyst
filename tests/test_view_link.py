"""core/view_link.py: the page address is taken only when it is a plain https address."""

from __future__ import annotations

import pytest

from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.services import seed_path
from chicago_data_analyst.core.view_link import VIEW_METRICS, view_link_base, ward_view_url


@pytest.mark.parametrize("value", [None, "", "  ", "http://example.org/x", "example.org/x",
                                   "https://example.org/x?a=1", "https://example.org/x#top"])
def test_an_unusable_address_is_no_address(value):
    assert view_link_base(value) is None


def test_the_address_comes_from_the_environment_and_is_off_by_default():
    assert load_public_settings({}).view_link_base is None
    assert load_public_settings({"CHI_VIEW_LINK_BASE": " https://example.org/c "}).view_link_base == "https://example.org/c"


def test_every_page_metric_is_a_real_metric_of_a_ward_dataset():
    watchlist = load_watchlist(seed_path("watchlist.yaml"))
    for dataset_id, label in VIEW_METRICS:
        notes = watchlist[dataset_id]
        assert "ward" in notes.geo_fields and label in [m.label for m in notes.metrics]


def test_values_are_encoded_into_the_query():
    url = ward_view_url("https://example.org/c", "ijzp-q8t2", "Incidents", "2024-01-01", "2025-01-01", "total", "a b&c")
    assert url is not None and url.endswith("utm_campaign=a+b%26c") and "scale=" not in url
