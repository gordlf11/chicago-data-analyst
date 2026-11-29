from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.services import seed_path
from chicago_data_analyst.core.taxonomy import list_categories, list_datasets, load_taxonomy


def _load():
    return load_taxonomy(seed_path("taxonomy.yaml")), load_watchlist(seed_path("watchlist.yaml"))


def test_all_seventeen_categories_present():
    taxonomy, _ = _load()
    assert len(taxonomy) == 17
    assert "Public Safety" in taxonomy
    assert "FOIA" in taxonomy


def test_list_categories_counts_covered_datasets():
    taxonomy, watchlist = _load()
    cats = {c["category"]: c["dataset_count"] for c in list_categories(taxonomy, watchlist)}
    assert cats["Public Safety"] == 1
    assert cats["Education"] == 0


def test_list_datasets_for_populated_category():
    taxonomy, watchlist = _load()
    result = list_datasets(taxonomy, watchlist, "Public Safety")
    assert result[0]["name"] == "Crime"
    assert result[0]["datasets"][0]["dataset_id"] == "ijzp-q8t2"
    assert result[0]["datasets"][0]["title"] == "Crimes - 2001 to Present"


def test_list_datasets_unknown_category_raises():
    from chicago_data_analyst.core.errors import ToolError

    taxonomy, watchlist = _load()
    try:
        list_datasets(taxonomy, watchlist, "Not A Category")
        assert False, "expected ToolError"
    except ToolError as e:
        assert e.code == "UNKNOWN_CATEGORY"
