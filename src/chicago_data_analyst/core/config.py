from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from chicago_data_analyst.core.view_link import view_link_base


@dataclass(frozen=True)
class PublicSettings:
    socrata_domain: str
    socrata_key_id: str | None
    socrata_key_secret: str | None
    socrata_rate_sleep: float
    cache_ttl_seconds: int
    cache_sweep_days: int
    clerk_api_base: str
    cache_dir: str
    # Address of a hosted page that shows by-ward values; None (the default) = tools return no link.
    view_link_base: str | None


def _credential(value: str | None) -> str | None:
    """A credential from the environment, or None when it is blank or an unfilled `${...}` placeholder
    (what a bundle host passes for an optional field the user left empty)."""
    v = (value or "").strip()
    return None if not v or (v.startswith("${") and v.endswith("}")) else v


def load_public_settings(env: Mapping[str, str] | None = None) -> PublicSettings:
    import os

    e = env if env is not None else os.environ
    return PublicSettings(
        socrata_domain=e.get("SOCRATA_DOMAIN", "data.cityofchicago.org"),
        socrata_key_id=_credential(e.get("SOCRATA_KEY_ID")),
        socrata_key_secret=_credential(e.get("SOCRATA_KEY_SECRET")),
        socrata_rate_sleep=float(e.get("SOCRATA_RATE_SLEEP", "0.2")),
        cache_ttl_seconds=int(e.get("CACHE_TTL_SECONDS", "3600")),
        cache_sweep_days=int(e.get("CACHE_SWEEP_DAYS", "7")),
        clerk_api_base=e.get("CLERK_API_BASE", "https://api.chicityclerkelms.chicago.gov"),
        cache_dir=str(Path(e.get("CHI_CACHE_DIR") or "~/.chicago-data-analyst").expanduser()),
        view_link_base=view_link_base(e.get("CHI_VIEW_LINK_BASE")),
    )
