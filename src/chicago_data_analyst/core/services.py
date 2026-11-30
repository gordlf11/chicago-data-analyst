from __future__ import annotations

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from chicago_data_analyst.core.clerk import ClerkClient
from chicago_data_analyst.core.config import PublicSettings
from chicago_data_analyst.core.models import DatasetNotes, Subcategory
from chicago_data_analyst.core.notes import load_watchlist
from chicago_data_analyst.core.socrata_api import SocrataApi, SocrataClient
from chicago_data_analyst.core.store import Store
from chicago_data_analyst.core.taxonomy import load_taxonomy


def seed_path(name: str) -> Path:
    """Path of a seed YAML shipped inside the package (works for editable and regular installs)."""
    return Path(str(files("chicago_data_analyst") / "seed" / name))


@dataclass(frozen=True)
class Services:
    watchlist: dict[str, DatasetNotes]
    taxonomy: dict[str, list[Subcategory]]
    client: SocrataApi
    store: Store
    settings: PublicSettings
    clerk: ClerkClient
    council_store: Any | None = None
    # Where `ward_map` saves its page: `<cache_dir>/maps` in the local (stdio) install with a file
    # cache, set only by `cli.build_local_server`. None (hosted, or no writable cache) = save nothing,
    # open nothing.
    maps_dir: Path | None = None


def build_services(settings: PublicSettings, store: Store) -> Services:
    # Socrata and the Clerk API only. `council_store` stays None here; a host that has one attaches
    # it afterwards with dataclasses.replace.
    return Services(
        watchlist=load_watchlist(seed_path("watchlist.yaml")),
        taxonomy=load_taxonomy(seed_path("taxonomy.yaml")),
        client=SocrataClient(
            domain=settings.socrata_domain,
            key_id=settings.socrata_key_id,
            key_secret=settings.socrata_key_secret,
            rate_sleep=settings.socrata_rate_sleep,
        ),
        store=store,
        settings=settings,
        clerk=ClerkClient(settings.clerk_api_base),
    )
