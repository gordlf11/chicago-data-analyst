from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any, Protocol

import requests

from chicago_data_analyst.core.errors import SocrataUnavailable


class SocrataApi(Protocol):
    def get_metadata(self, dataset_id: str) -> dict[str, Any]: ...
    def query(self, dataset_id: str, params: dict[str, str]) -> list[dict[str, Any]]: ...
    def paginate(
        self, dataset_id: str, params: dict[str, str], page_size: int = 5000,
    ) -> Iterator[list[dict[str, Any]]]: ...
    def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]: ...


# A year of citywide crime grouped by ward takes the portal over 30 seconds on a cold cache.
TIMEOUT_SECONDS = 60
RETRY_PAUSE_SECONDS = 1.0


def _failure_kind(exc: requests.RequestException) -> str:
    return "timeout" if isinstance(exc, requests.Timeout) else "network"


class SocrataClient:
    def __init__(self, domain: str, key_id: str | None, key_secret: str | None, rate_sleep: float) -> None:
        self._domain = domain
        self._auth = (key_id, key_secret) if key_id and key_secret else None
        self._rate_sleep = rate_sleep

    def get_metadata(self, dataset_id: str) -> dict[str, Any]:
        url = f"https://{self._domain}/api/views/{dataset_id}.json"
        result = self._get(url, params=None)
        return result if isinstance(result, dict) else {}

    def query(self, dataset_id: str, params: dict[str, str]) -> list[dict[str, Any]]:
        url = f"https://{self._domain}/resource/{dataset_id}.json"
        result = self._get(url, params=params)
        return result if isinstance(result, list) else []

    def paginate(
        self, dataset_id: str, params: dict[str, str], page_size: int = 5000,
    ) -> Iterator[list[dict[str, Any]]]:
        offset = 0
        while True:
            page_params = {**params, "$limit": str(page_size), "$offset": str(offset)}
            rows = self.query(dataset_id, page_params)
            if not rows:
                return
            yield rows
            if len(rows) < page_size:
                return
            offset += page_size
            if self._rate_sleep:
                time.sleep(self._rate_sleep)

    def search(self, query: str, limit: int = 10) -> list[dict[str, Any]]:
        result = self._get(
            # The portal serves the same catalog as Socrata's shared discovery host; asking the portal
            # keeps every request on the one data host the README names.
            f"https://{self._domain}/api/catalog/v1",
            params={
                "domains": self._domain,
                "search_context": self._domain,
                "only": "dataset",
                "q": query,
                "limit": str(limit),
            },
        )
        entries = result.get("results", []) if isinstance(result, dict) else []
        return [
            {
                "id": e.get("resource", {}).get("id"),
                "title": e.get("resource", {}).get("name"),
                "description": e.get("resource", {}).get("description"),
                "category": e.get("classification", {}).get("domain_category"),
                "link": e.get("permalink"),
                "updated_at": e.get("resource", {}).get("updatedAt"),
            }
            for e in entries
        ]

    def _get(self, url: str, params: dict[str, str] | None) -> Any:
        resp = self._request(url, params)
        if resp.status_code >= 500:
            # The portal's 5xx answers are often momentary; one more try, after a short pause.
            time.sleep(RETRY_PAUSE_SECONDS)
            resp = self._request(url, params)
        if resp.status_code >= 500:
            raise SocrataUnavailable(f"Socrata returned {resp.status_code}", status=resp.status_code, kind="http")
        if resp.status_code >= 400:
            raise SocrataUnavailable(
                f"Socrata rejected the request: {resp.status_code} {resp.text[:200]}",
                status=resp.status_code, kind="http",
            )
        if self._rate_sleep:
            time.sleep(self._rate_sleep)
        return resp.json()

    def _request(self, url: str, params: dict[str, str] | None) -> requests.Response:
        try:
            return requests.get(url, params=params, auth=self._auth, timeout=TIMEOUT_SECONDS)
        except requests.RequestException as exc:
            raise SocrataUnavailable(f"network error calling Socrata: {exc}", kind=_failure_kind(exc)) from exc
