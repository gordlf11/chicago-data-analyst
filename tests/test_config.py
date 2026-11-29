from chicago_data_analyst.core.config import load_public_settings


def test_public_settings_defaults():
    s = load_public_settings({})
    assert s.socrata_domain == "data.cityofchicago.org"
    assert s.cache_ttl_seconds == 3600 and s.cache_sweep_days == 7
    assert s.clerk_api_base == "https://api.chicityclerkelms.chicago.gov"


def test_cache_dir_default_is_under_home_and_overridable(tmp_path):
    assert load_public_settings({}).cache_dir.endswith(".chicago-data-analyst")
    assert load_public_settings({"CHI_CACHE_DIR": str(tmp_path)}).cache_dir == str(tmp_path)


def test_a_user_supplied_cache_dir_expands_the_home_tilde():
    from pathlib import Path

    assert load_public_settings({"CHI_CACHE_DIR": "~/chi-cache"}).cache_dir == str(Path.home() / "chi-cache")


def test_seed_files_load_from_the_package():
    from chicago_data_analyst.core.services import seed_path

    assert seed_path("watchlist.yaml").is_file() and seed_path("taxonomy.yaml").is_file()
