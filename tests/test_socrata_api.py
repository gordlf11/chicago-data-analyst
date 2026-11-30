import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import responses

from chicago_data_analyst.core.errors import SocrataUnavailable
from chicago_data_analyst.core.socrata_api import SocrataClient

FIXTURES = Path(__file__).parent / "fixtures"


def _client() -> SocrataClient:
    return SocrataClient(domain="data.cityofchicago.org", key_id="id", key_secret="secret", rate_sleep=0)


@responses.activate
def test_get_metadata_sends_basic_auth():
    body = json.loads((FIXTURES / "socrata_metadata_ijzp.json").read_text())
    responses.add(
        responses.GET, "https://data.cityofchicago.org/api/views/ijzp-q8t2.json", json=body, status=200,
    )
    meta = _client().get_metadata("ijzp-q8t2")
    assert meta["name"] == "Crimes - 2001 to Present"
    sent = responses.calls[0].request
    assert sent.headers["Authorization"].startswith("Basic ")


@responses.activate
def test_query_returns_rows():
    body = json.loads((FIXTURES / "socrata_query_ijzp.json").read_text())
    responses.add(
        responses.GET, "https://data.cityofchicago.org/resource/ijzp-q8t2.json", json=body, status=200,
    )
    rows = _client().query("ijzp-q8t2", {"$select": "count(*) as value"})
    assert rows == body


@responses.activate
def test_5xx_raises_socrata_unavailable():
    responses.add(
        responses.GET, "https://data.cityofchicago.org/resource/ijzp-q8t2.json", status=503,
    )
    with pytest.raises(SocrataUnavailable):
        _client().query("ijzp-q8t2", {})


@responses.activate
def test_paginate_stops_on_short_page():
    page1 = [{"i": i} for i in range(5000)]
    page2 = [{"i": i} for i in range(3)]
    responses.add(
        responses.GET, "https://data.cityofchicago.org/resource/x394-e874.json", json=page1, status=200,
    )
    responses.add(
        responses.GET, "https://data.cityofchicago.org/resource/x394-e874.json", json=page2, status=200,
    )
    pages = list(_client().paginate("x394-e874", {}, page_size=5000))
    assert len(pages) == 2 and len(pages[1]) == 3


@responses.activate
def test_the_key_travels_only_in_basic_auth_never_in_a_url():
    """No code in the client logs a URL; what could (urllib3 at DEBUG) logs the URL it is given. So the
    property that matters holds by construction: the key is never in a URL or its query string, on any
    request the client makes, only in the Authorization header."""
    import base64

    key_id, key_secret = "zq-key-id-4f1c", "zq-key-secret-9b2e"
    client = SocrataClient(domain="data.cityofchicago.org", key_id=key_id, key_secret=key_secret, rate_sleep=0)
    responses.add(responses.GET, "https://data.cityofchicago.org/resource/ijzp-q8t2.json", json=[], status=200)
    responses.add(responses.GET, "https://data.cityofchicago.org/api/views/ijzp-q8t2.json", json={}, status=200)
    responses.add(responses.GET, "https://data.cityofchicago.org/api/catalog/v1", json={"results": []}, status=200)
    client.query("ijzp-q8t2", {"$select": "count(*) as value"})
    client.get_metadata("ijzp-q8t2")
    client.search("vacant buildings", limit=5)
    expected = "Basic " + base64.b64encode(f"{key_id}:{key_secret}".encode()).decode()
    assert len(responses.calls) == 3
    for call in responses.calls:
        assert key_id not in call.request.url and key_secret not in call.request.url
        assert "token" not in call.request.url.lower()
        assert call.request.headers["Authorization"] == expected


@responses.activate
def test_search_queries_the_portals_own_catalog_scoped_to_domain():
    body = json.loads((FIXTURES / "socrata_catalog_search.json").read_text())
    responses.add(responses.GET, "https://data.cityofchicago.org/api/catalog/v1", json=body, status=200)
    results = _client().search("vacant buildings", limit=5)
    assert results == [
        {
            "id": "ydr8-5enu",
            "title": "Building Permits",
            "description": "Permits issued by the Department of Buildings since 2006.",
            "category": "Buildings",
            "link": "https://data.cityofchicago.org/d/ydr8-5enu",
            "updated_at": "2026-09-30T07:11:02.000Z",
        },
        {
            "id": "uupf-x98q",
            "title": "Vacant and Abandoned Buildings - Violations",
            "description": "Cases for violation of the Vacant Buildings Ordinance.",
            "category": "Buildings",
            "link": "https://data.cityofchicago.org/d/uupf-x98q",
            "updated_at": "2026-09-29T06:00:00.000Z",
        },
    ]
    sent = responses.calls[0].request
    assert "domains=data.cityofchicago.org" in sent.url
    assert "search_context=data.cityofchicago.org" in sent.url
    assert "only=dataset" in sent.url
    assert "limit=5" in sent.url
    assert "q=vacant+buildings" in sent.url


@responses.activate
def test_search_5xx_raises_socrata_unavailable():
    responses.add(responses.GET, "https://data.cityofchicago.org/api/catalog/v1", status=503)
    with pytest.raises(SocrataUnavailable):
        _client().search("anything")


@responses.activate
def test_every_request_goes_to_the_configured_portal_host():
    # Any https URL answers, so a call to some other host would be recorded rather than refused.
    responses.add(responses.GET, re.compile(r"https://.*"), json={"results": []}, status=200)
    client = SocrataClient(domain="data.example.org", key_id=None, key_secret=None, rate_sleep=0)
    client.search("permits")
    client.get_metadata("abcd-1234")
    client.query("abcd-1234", {"$select": "count(*)"})
    list(client.paginate("abcd-1234", {"$select": "count(*)"}))
    hosts = [urlsplit(c.request.url).hostname for c in responses.calls]
    assert len(hosts) == 4
    assert set(hosts) == {"data.example.org"}
