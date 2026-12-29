import itertools
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
import responses

from chicago_data_analyst.core.clerk import ClerkClient, ClerkError, ClerkNotFound

BASE = "https://api.chicityclerkelms.chicago.gov"


def _sleeper():
    calls: list[float] = []

    def sleep(seconds: float) -> None:
        calls.append(seconds)

    return sleep, calls


@responses.activate
def test_meetings_since_pages_through_two_pages_and_skip_advances():
    # A short page mid-set (1 of an implied-larger `count`) is deliberately unrealistic for a
    # top=50 request, to exercise the M1 fix: `skip` must advance by rows actually returned, not
    # by PAGE_SIZE, or a short page would cause rows to be silently skipped.
    page1 = {
        "data": [{"meetingId": "1", "date": "2026-07-01T00:00:00Z", "body": "City Council"}],
        "meta": {"skip": 0, "top": 50, "count": 2},
    }
    page2 = {
        "data": [{"meetingId": "2", "date": "2026-07-08T00:00:00Z", "body": "City Council"}],
        "meta": {"skip": 1, "top": 50, "count": 2},
    }
    responses.add(responses.GET, f"{BASE}/meeting", json=page1, status=200)
    responses.add(responses.GET, f"{BASE}/meeting", json=page2, status=200)

    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    rows = list(client.meetings_since(datetime(2022, 5, 1, tzinfo=UTC)))

    assert [r["meetingId"] for r in rows] == ["1", "2"]
    assert responses.calls[0].request.params["skip"] == "0"
    # M1 fix: skip advances by the number of rows actually returned (1), not by PAGE_SIZE (50) —
    # a short page mid-set must never cause rows to be silently skipped.
    assert responses.calls[1].request.params["skip"] == "1"


@responses.activate
def test_meetings_since_builds_the_iso_filter_string_verbatim():
    responses.add(
        responses.GET, f"{BASE}/meeting",
        json={"data": [], "meta": {"skip": 0, "top": 50, "count": 0, "pages": 1}}, status=200,
    )
    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    list(client.meetings_since(datetime(2022, 5, 1, tzinfo=UTC), body="City Council"))

    sent_filter = responses.calls[0].request.params["filter"]
    assert sent_filter == "date ge 2022-05-01T00:00:00Z and body eq 'City Council'"


@responses.activate
def test_retries_on_503_then_succeeds():
    responses.add(responses.GET, f"{BASE}/matter/R2026-0026834", status=503)
    responses.add(responses.GET, f"{BASE}/matter/R2026-0026834", json={"recordNumber": "R2026-0026834"}, status=200)

    sleep, calls = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    matter = client.matter("R2026-0026834")

    assert matter["recordNumber"] == "R2026-0026834"
    assert len(responses.calls) == 2
    assert len(calls) >= 1  # backoff sleep happened between the two attempts


@responses.activate
def test_404_raises_clerk_error():
    responses.add(responses.GET, f"{BASE}/matter/does-not-exist", status=404)
    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    with pytest.raises(ClerkError):
        client.matter("does-not-exist")


@responses.activate
def test_404_with_an_empty_body_is_clerk_not_found_and_still_a_clerk_error():
    responses.add(responses.GET, f"{BASE}/matter/00000000-0000-0000-0000-000000000000", body="", status=404)
    sleep, _ = _sleeper()
    with pytest.raises(ClerkNotFound) as e:
        ClerkClient(BASE, sleep=sleep).matter("00000000-0000-0000-0000-000000000000")
    assert isinstance(e.value, ClerkError)
    assert len(responses.calls) == 1  # a 404 is an answer, not retried


@responses.activate
def test_other_4xx_is_a_clerk_error_but_not_clerk_not_found():
    responses.add(responses.GET, f"{BASE}/matter/x", status=400)
    sleep, _ = _sleeper()
    with pytest.raises(ClerkError) as e:
        ClerkClient(BASE, sleep=sleep).matter("x")
    assert not isinstance(e.value, ClerkNotFound)


@responses.activate
def test_retries_exhausted_raises_clerk_error():
    for _ in range(4):
        responses.add(responses.GET, f"{BASE}/matter/x", status=503)
    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep, max_retries=3)
    with pytest.raises(ClerkError):
        client.matter("x")
    assert len(responses.calls) == 4  # 1 original + 3 retries


@responses.activate
def test_rate_limiting_sleeps_between_calls():
    responses.add(responses.GET, f"{BASE}/person/1", json={"displayName": "A", "ward": "1"}, status=200)
    responses.add(responses.GET, f"{BASE}/person/2", json={"displayName": "B", "ward": "2"}, status=200)

    sleep, calls = _sleeper()
    client = ClerkClient(BASE, sleep=sleep, min_interval=0.25)
    client.person("1")
    client.person("2")

    # First call has no prior call to wait on; the second (fired immediately after) must wait
    # close to the full min_interval.
    assert len(calls) == 1
    assert calls[0] > 0.2


@responses.activate
def test_matters_page_builds_the_finalactiondate_and_routine_filter():
    responses.add(
        responses.GET, f"{BASE}/matter",
        json={"data": [], "meta": {"skip": 0, "top": 50, "count": 0, "pages": 0}}, status=200,
    )
    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    client.matters_page(datetime(2022, 5, 1, tzinfo=UTC), skip=0)

    params = responses.calls[0].request.params
    assert params["filter"] == "finalActionDate ge 2022-05-01T00:00:00Z and routine eq 'NO'"
    assert params["top"] == "50"
    assert params["skip"] == "0"
    assert params["sort"] == "finalActionDate asc"


@responses.activate
def test_matters_page_returns_the_raw_page_including_meta():
    body = {
        "data": [{"matterId": "M1", "recordNumber": "R2026-0026834", "finalActionDate": "2026-07-22T15:00:00Z"}],
        "meta": {"skip": 0, "top": 50, "count": 4033, "pages": 81},
    }
    responses.add(responses.GET, f"{BASE}/matter", json=body, status=200)
    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    page = client.matters_page(datetime(2022, 5, 1, tzinfo=UTC), skip=100)
    assert page == body


@responses.activate
def test_meeting_fetches_by_id():
    responses.add(
        responses.GET, f"{BASE}/meeting/M1",
        json={"meetingId": "M1", "body": "City Council", "date": "2026-07-22T15:00:00Z"}, status=200,
    )
    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    meeting = client.meeting("M1")
    assert meeting["body"] == "City Council"


@responses.activate
def test_non_json_200_body_raises_clerk_error_instead_of_a_raw_json_decode_error():
    responses.add(responses.GET, f"{BASE}/matter/R1", body="<html>not json</html>", status=200)
    sleep, _ = _sleeper()
    client = ClerkClient(BASE, sleep=sleep)
    with pytest.raises(ClerkError):
        client.matter("R1")


def _query(call_index: int = 0) -> dict[str, list[str]]:
    return parse_qs(urlparse(responses.calls[call_index].request.url).query)


@responses.activate
def test_matters_search_with_on_filters_one_day():
    responses.add(responses.GET, f"{BASE}/matter", json={"data": [{"recordNumber": "O2022-883"}]}, status=200)
    sleep, _ = _sleeper()
    rows = ClerkClient(BASE, sleep=sleep).matters_search("Morton Salt", on="2022-03-23")

    q = _query()
    assert rows == ([{"recordNumber": "O2022-883"}], None)
    assert q["search"] == ["Morton Salt"]
    assert q["top"] == ["10"]
    assert q["filter"] == [
        "finalActionDate ge 2022-03-23T00:00:00Z and finalActionDate lt 2022-03-24T00:00:00Z"
    ]


@responses.activate
def test_matters_search_without_dates_sends_no_filter():
    responses.add(responses.GET, f"{BASE}/matter", json={"data": []}, status=200)
    sleep, _ = _sleeper()
    assert ClerkClient(BASE, sleep=sleep).matters_search("bike lanes", top=5) == ([], None)

    q = _query()
    assert "filter" not in q and "skip" not in q
    assert q["top"] == ["5"]


@responses.activate
def test_matters_search_pages_with_skip_and_returns_the_total():
    responses.add(
        responses.GET, f"{BASE}/matter",
        json={"data": [{"recordNumber": "O2022-1"}], "meta": {"skip": 25, "top": 25, "count": 97}}, status=200,
    )
    sleep, _ = _sleeper()
    rows, total = ClerkClient(BASE, sleep=sleep).matters_search("x", top=25, skip=25)
    assert rows == [{"recordNumber": "O2022-1"}] and total == 97
    assert _query()["skip"] == ["25"]


@responses.activate
def test_matters_search_since_and_until_are_joined_and_until_is_inclusive():
    responses.add(responses.GET, f"{BASE}/matter", json={}, status=200)
    sleep, _ = _sleeper()
    assert ClerkClient(BASE, sleep=sleep).matters_search("x", since="2022-01-01", until="2022-12-31") == ([], None)

    assert _query()["filter"] == [
        "finalActionDate ge 2022-01-01T00:00:00Z and finalActionDate lt 2023-01-01T00:00:00Z"
    ]


@responses.activate
def test_matter_by_record_fetches_the_full_matter():
    responses.add(responses.GET, f"{BASE}/matter", json={"data": [{"matterId": "AFC1"}]}, status=200)
    responses.add(
        responses.GET, f"{BASE}/matter/AFC1",
        json={"recordNumber": "O2022-883", "actions": [{"action": "Passed"}]}, status=200,
    )
    sleep, _ = _sleeper()
    matter = ClerkClient(BASE, sleep=sleep).matter_by_record("O2022-883")

    assert matter is not None
    assert matter["actions"]
    q = _query()
    assert q["filter"] == ["recordNumber eq 'O2022-883'"]
    assert q["top"] == ["1"]


@responses.activate
def test_matter_by_record_returns_none_when_unknown():
    responses.add(responses.GET, f"{BASE}/matter", json={"data": []}, status=200)
    sleep, _ = _sleeper()
    assert ClerkClient(BASE, sleep=sleep).matter_by_record("O2099-1") is None
    assert len(responses.calls) == 1


@responses.activate
def test_matter_by_record_refuses_a_quote():
    sleep, _ = _sleeper()
    with pytest.raises(ClerkError):
        ClerkClient(BASE, sleep=sleep).matter_by_record("O2022-883' or 1 eq 1")
    assert len(responses.calls) == 0


def test_the_throttle_keeps_its_spacing_across_threads():
    """Several threads calling at once must still start requests at least `min_interval` apart."""
    import threading

    clock_lock = threading.Lock()
    now = [100.0]
    starts: list[float] = []

    def clock() -> float:
        with clock_lock:
            return now[0]

    def sleep(seconds: float) -> None:
        # A fake sleep that advances only this thread's view: record the moment it would wake.
        local.woke = clock() + seconds

    local = threading.local()
    client = ClerkClient(BASE, sleep=sleep, min_interval=0.25, clock=clock)
    barrier = threading.Barrier(8)

    def worker() -> None:
        local.woke = None
        barrier.wait()
        client._throttle()
        with clock_lock:
            starts.append(local.woke if local.woke is not None else now[0])

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    starts.sort()
    assert len(starts) == 8
    gaps = [b - a for a, b in itertools.pairwise(starts)]
    assert all(gap >= 0.25 - 1e-9 for gap in gaps), gaps


def test_the_throttle_single_threaded_waits_the_remaining_interval():
    now = [10.0]
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    client = ClerkClient(BASE, sleep=sleep, min_interval=0.25, clock=lambda: now[0])
    client._throttle()
    now[0] += 0.1
    client._throttle()
    now[0] += 1.0
    client._throttle()
    assert waits == [pytest.approx(0.15)]
