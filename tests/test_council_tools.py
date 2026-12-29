import copy
from datetime import UTC, datetime

import pytest

from chicago_data_analyst.core.clerk import ClerkError, ClerkNotFound
from chicago_data_analyst.core.config import load_public_settings
from chicago_data_analyst.core.council_tools import get_roll_call_payload, search_legislation_payload
from chicago_data_analyst.core.errors import ToolError
from chicago_data_analyst.core.services import Services
from chicago_data_analyst.core.store import MemoryStore

NOW = datetime(2026, 11, 29, 12, 0, 0, tzinfo=UTC)
GUID = "3f2504e0-4f89-11d3-9a0c-0305e82c3301"
NIL_GUID = "00000000-0000-0000-0000-000000000000"

MATTER = {
    "recordNumber": "O2022-883", "matterId": "AFC1", "title": "Redevelopment <b>agreement</b>",
    "actions": [  # the Clerk sends actions newest first
        {"actionDate": "2022-03-23T15:00:00+00:00", "actionName": "Passed", "actionByName": "City Council",
         "votes": [{"voterName": "Doe, Jane", "vote": "Yea", "personId": "p27"},
                   {"voterName": "Roe, Sam", "vote": "Absent", "personId": "p3"},
                   # A vacant seat, as the live Clerk sends it: a nil-GUID person id.
                   {"voterName": "(11th Ward) VACANCY", "vote": "Vacant", "personId": NIL_GUID}]},
        {"actionDate": "2022-03-21T00:00:00+00:00", "actionName": "Direct Introduction", "votes": []},
    ],
}
SEARCH_ROW = {  # the live list-row shape: sponsors/actions are null, the sponsor is a plain string
    "recordNumber": "O2022-883", "matterId": "AFC1", "title": "Redevelopment <b>agreement</b>",
    "status": "90-Final", "subStatus": "Passed", "filingSponsor": "Waguespack, Scott",
    "sponsors": None, "actions": None,
    "introductionDate": "2022-03-21T10:00:00+00:00", "finalActionDate": "2022-03-23T10:00:00+00:00",
}
PEOPLE = {"p27": {"ward": "27"}, "p3": {"ward": "03"}}


class FakeClerk:
    def __init__(self, matter=MATTER, rows=(SEARCH_ROW,), down=False):
        self._matter = matter
        self._rows = list(rows)
        self.down = down
        self.calls = 0
        self.person_calls = 0
        self.search_args = None
        self.matter_ids = []
        self.person_ids = []

    def _call(self):
        self.calls += 1
        if self.down:
            raise ClerkError("down")

    def matters_search(self, query, on=None, since=None, until=None, top=10, skip=0):
        self._call()
        self.search_args = {"query": query, "on": on, "since": since, "until": until, "top": top}
        if skip:
            self.search_args["skip"] = skip
        return copy.deepcopy(self._rows[skip:skip + top]), len(self._rows)

    def matter_by_record(self, record_number):
        self._call()
        # The live Clerk matches `recordNumber eq '…'` without regard to case.
        if self._matter is None or record_number.upper() != self._matter["recordNumber"].upper():
            return None
        return copy.deepcopy(self._matter)

    def matter(self, matter_id):
        self._call()
        self.matter_ids.append(matter_id)
        if self._matter is None:
            raise ClerkNotFound("404")
        return copy.deepcopy(self._matter)

    def person(self, person_id):
        self.person_calls += 1
        self.person_ids.append(person_id)
        if person_id == "pGone":
            raise ClerkNotFound("404")
        if person_id not in PEOPLE:
            raise ClerkError("timed out")
        return dict(PEOPLE[person_id])


def _svc(clerk: FakeClerk) -> Services:
    return Services(
        watchlist={}, taxonomy={}, client=None,  # type: ignore[arg-type]
        store=MemoryStore(), settings=load_public_settings({}),
        clerk=clerk,  # type: ignore[arg-type]
    )


@pytest.fixture
def fake_clerk():
    return FakeClerk()


@pytest.fixture
def svc(fake_clerk):
    return _svc(fake_clerk)


def _unanimous():
    matter = copy.deepcopy(MATTER)
    for vote in matter["actions"][0]["votes"]:
        vote["vote"] = "Yea"
    return matter


def _with_voter(person_id, name="Poe, Al"):
    """MATTER plus one more voter; `pX` times out, `pGone` is unknown to the Clerk (404)."""
    matter = copy.deepcopy(MATTER)
    matter["actions"][0]["votes"].append({"voterName": name, "vote": "Yea", "personId": person_id})
    return matter


def _no_votes():
    matter = copy.deepcopy(MATTER)
    matter["actions"][0]["votes"] = []
    return matter


# --- get_roll_call -------------------------------------------------------------------------------

def test_roll_call_shape(svc):
    out = get_roll_call_payload(svc, "O2022-883", None, now=NOW)
    rc = out["roll_calls"]
    assert len(rc) == 1 and rc[0]["date"] == "2022-03-23" and rc[0]["body"] == "City Council"
    assert rc[0]["action"] == "Passed"
    assert rc[0]["tally"]["yea"] == 1 and rc[0]["tally"]["absent"] == 1 and rc[0]["tally"]["vacant"] == 1
    assert [v["ward"] for v in rc[0]["votes"]] == ["3", "27", None]  # unresolved last, still listed
    assert out["title"] == "Redevelopment agreement"  # sanitised
    assert out["clerk_url"].endswith("matterId=AFC1")
    assert out["citation"] == "Office of the City Clerk, City of Chicago — eLMS, O2022-883."
    assert out["note"] is None  # the vacancy's null ward is the Clerk's record, not a failed lookup


def test_a_vacancy_is_not_looked_up(svc, fake_clerk):
    out = get_roll_call_payload(svc, "O2022-883", None, now=NOW)
    vacancy = [v for v in out["roll_calls"][0]["votes"] if v["name"] == "(11th Ward) VACANCY"]
    assert vacancy == [{"name": "(11th Ward) VACANCY", "ward": None, "vote": "Vacant"}]
    assert NIL_GUID not in fake_clerk.person_ids and fake_clerk.person_calls == 2


def test_an_empty_person_id_is_not_looked_up():
    clerk = FakeClerk(matter=_with_voter(""))
    out = get_roll_call_payload(_svc(clerk), "O2022-883", None, now=NOW)
    assert clerk.person_calls == 2 and out["note"] is None


def test_a_person_the_clerk_does_not_know_is_not_a_failed_lookup():
    out = get_roll_call_payload(_svc(FakeClerk(matter=_with_voter("pGone"))), "O2022-883", None, now=NOW)
    assert [v["ward"] for v in out["roll_calls"][0]["votes"] if v["name"] == "Poe, Al"] == [None]
    assert out["note"] is None


def test_a_person_the_clerk_does_not_know_with_a_ward_filter_gives_the_missing_ward_note():
    out = get_roll_call_payload(_svc(FakeClerk(matter=_with_voter("pGone"))), "O2022-883", "2", now=NOW)
    assert "ask again" not in out["note"].lower() and "no ward in the Clerk's record" in out["note"]


def test_a_timed_out_person_lookup_gives_the_retry_note():
    out = get_roll_call_payload(_svc(FakeClerk(matter=_with_voter("pX"))), "O2022-883", None, now=NOW)
    assert out["note"].startswith("Some members' wards could not be looked up and are shown as null")
    assert "ask again" in out["note"].lower()


def test_ward_filter_narrows_votes_not_the_tally(svc):
    rc = get_roll_call_payload(svc, "O2022-883", "27", now=NOW)["roll_calls"][0]
    assert [v["name"] for v in rc["votes"]] == ["Doe, Jane"] and rc["tally"]["yea"] == 1


def test_ward_filter_forgives_zero_padding(svc):
    rc = get_roll_call_payload(svc, "O2022-883", "03", now=NOW)["roll_calls"][0]
    assert [v["name"] for v in rc["votes"]] == ["Roe, Sam"]


@pytest.mark.parametrize("bad", ["51", "0", "ward 3", "", 51, 7.5, True])
def test_bad_ward_is_refused(svc, fake_clerk, bad):
    with pytest.raises(ToolError) as e:
        get_roll_call_payload(svc, "O2022-883", bad, now=NOW)
    assert e.value.code == "INVALID_ARGUMENT" and fake_clerk.calls == 0


def test_record_is_forgiven_case_and_spaces(svc):
    assert get_roll_call_payload(svc, "  o2022-883 ", None, now=NOW)["record"] == "O2022-883"


def test_the_clerks_own_mixed_case_record_number_is_kept():
    matter = copy.deepcopy(MATTER)
    matter["recordNumber"] = "Or2023-0001331"
    out = get_roll_call_payload(_svc(FakeClerk(matter=matter)), " or2023-0001331 ", None, now=NOW)
    assert out["record"] == "Or2023-0001331"
    assert out["citation"] == "Office of the City Clerk, City of Chicago — eLMS, Or2023-0001331."
    assert out["clerk_url"].endswith("matterId=AFC1")


def test_a_matter_without_a_record_number_falls_back_to_the_typed_one():
    matter = copy.deepcopy(MATTER)
    del matter["recordNumber"]

    class NoNumberClerk(FakeClerk):
        def matter_by_record(self, record_number):
            self._call()
            return copy.deepcopy(self._matter)

    out = get_roll_call_payload(_svc(NoNumberClerk(matter=matter)), "o2022-883", None, now=NOW)
    assert out["record"] == "O2022-883" and out["citation"].endswith("O2022-883.")


def test_a_failed_ward_lookup_with_a_ward_filter_is_not_reported_as_no_vote():
    # pX's lookup fails; filtering on a ward nobody resolved to must not claim that ward cast no vote.
    out = get_roll_call_payload(_svc(FakeClerk(matter=_with_voter("pX"))), "O2022-883", "2", now=NOW)
    assert out["roll_calls"][0]["votes"] == []
    assert "No vote from ward" not in out["note"]
    assert "could not be looked up" in out["note"] and "may be incomplete" in out["note"]


def test_a_ward_filter_with_every_ward_resolved_reports_no_vote():
    matter = copy.deepcopy(MATTER)
    matter["actions"][0]["votes"] = matter["actions"][0]["votes"][:2]  # drop the vacancy
    out = get_roll_call_payload(_svc(FakeClerk(matter=matter)), "O2022-883", "2", now=NOW)
    assert out["note"] == "No vote from ward 2 appears in the Clerk's roll calls for this matter."


def test_a_vacancy_with_a_ward_filter_blocks_the_no_vote_note():
    out = get_roll_call_payload(_svc(FakeClerk()), "O2022-883", "2", now=NOW)
    assert "No vote from ward" not in out["note"] and "may be incomplete" in out["note"]


def test_a_guid_is_taken_as_a_matter_id_and_sent_upper_case(svc, fake_clerk):
    out = get_roll_call_payload(svc, f" {GUID} ", None, now=NOW)  # typed lower case
    assert out["record"] == "O2022-883" and len(out["roll_calls"]) == 1
    assert fake_clerk.matter_ids == [GUID.upper()]  # the Clerk's ids are upper case, case-sensitive


def test_an_unknown_guid_is_an_unknown_record_not_an_outage():
    with pytest.raises(ToolError) as e:
        get_roll_call_payload(_svc(FakeClerk(matter=None)), GUID, None, now=NOW)
    assert e.value.code == "UNKNOWN_RECORD"


def test_an_integer_ward_is_accepted(svc):
    rc = get_roll_call_payload(svc, "O2022-883", 27, now=NOW)["roll_calls"][0]
    assert [v["name"] for v in rc["votes"]] == ["Doe, Jane"]


def test_roll_calls_are_newest_first_whatever_order_the_clerk_sends():
    matter = copy.deepcopy(MATTER)
    older = copy.deepcopy(matter["actions"][0])
    older.update({"actionDate": "2022-02-01T10:00:00+00:00", "actionName": "Deferred"})
    matter["actions"] = [older, matter["actions"][0], matter["actions"][1]]
    rc = get_roll_call_payload(_svc(FakeClerk(matter=matter)), "O2022-883", None, now=NOW)["roll_calls"]
    assert [r["date"] for r in rc] == ["2022-03-23", "2022-02-01"]


class FakeClock:
    """Each read advances by `step` seconds."""

    def __init__(self, step):
        self.t = 0.0
        self.step = step

    def __call__(self):
        self.t += self.step
        return self.t


def _many_voters(n):
    matter = copy.deepcopy(MATTER)
    matter["actions"][0]["votes"] = [
        {"voterName": f"Member {i:02d}", "vote": "Yea", "personId": f"m{i}"} for i in range(1, n + 1)
    ]
    return matter


class ManyPeopleClerk(FakeClerk):
    def person(self, person_id):
        self.person_calls += 1
        return {"ward": person_id[1:]}


def test_ward_lookups_stop_when_the_budget_lapses():
    from chicago_data_analyst.core.council_tools import WARD_LOOKUP_BUDGET_SECONDS

    clerk = ManyPeopleClerk(matter=_many_voters(10))
    svc = _svc(clerk)
    # The clock is read once at the start and once before each lookup; at a quarter of the budget per
    # read, three lookups fit and the fourth finds the budget spent.
    clock = FakeClock(step=WARD_LOOKUP_BUDGET_SECONDS / 4)
    out = get_roll_call_payload(svc, "O2022-883", None, now=NOW, clock=clock)
    rc = out["roll_calls"]
    assert len(rc) == 1 and len(rc[0]["votes"]) == 10 and rc[0]["tally"]["yea"] == 10
    resolved = [v["ward"] for v in rc[0]["votes"] if v["ward"] is not None]
    assert len(resolved) == 3 and clerk.person_calls == 3
    assert [v["ward"] for v in rc[0]["votes"]][len(resolved):] == [None] * (10 - len(resolved))
    assert "could not be looked up and are shown as null" in out["note"] and "ask again" in out["note"].lower()

    # A second call continues where the first stopped: cached wards are free, new lookups resume.
    before = clerk.person_calls
    out2 = get_roll_call_payload(svc, "O2022-883", None, now=NOW, clock=FakeClock(step=0.0))
    assert all(v["ward"] is not None for v in out2["roll_calls"][0]["votes"])
    assert clerk.person_calls == before + (10 - len(resolved))
    assert out2["note"] is None


def test_a_lapsed_budget_with_a_ward_filter_says_the_list_may_be_incomplete():
    clerk = ManyPeopleClerk(matter=_many_voters(10))
    out = get_roll_call_payload(_svc(clerk), "O2022-883", "9", now=NOW, clock=FakeClock(step=1000.0))
    assert out["roll_calls"] and out["roll_calls"][0]["tally"]["yea"] == 10
    assert clerk.person_calls == 0
    assert "could not be looked up and are shown as null" in out["note"] and "may be incomplete" in out["note"]


@pytest.mark.parametrize("bad", ["drop table", "", "   ", "O2022-883' or 1 eq 1", "O" * 500, None, 42])
def test_nonsense_record_is_refused_before_any_call(svc, fake_clerk, bad):
    with pytest.raises(ToolError) as e:
        get_roll_call_payload(svc, bad, None, now=NOW)
    assert e.value.code == "INVALID_RECORD" and fake_clerk.calls == 0


def test_unknown_record_is_its_own_error():
    with pytest.raises(ToolError) as e:
        get_roll_call_payload(_svc(FakeClerk()), "O2099-1", None, now=NOW)
    assert e.value.code == "UNKNOWN_RECORD"


def test_no_roll_call_is_an_answer_not_an_error():
    out = get_roll_call_payload(_svc(FakeClerk(matter=_no_votes())), "O2022-883", None, now=NOW)
    assert out["roll_calls"] == []
    assert out["note"] == "The Clerk's record shows no recorded roll call for this matter."


def test_second_call_reuses_the_ward_cache():
    clerk = FakeClerk(matter=_with_voter("pX"))
    svc = _svc(clerk)
    get_roll_call_payload(svc, "O2022-883", None, now=NOW)
    n = clerk.person_calls
    get_roll_call_payload(svc, "O2022-883", None, now=NOW)
    assert clerk.person_calls == n + 1  # only the failing pX retried


def test_a_unanimous_roll_call_is_returned_too():  # unlike the ingest, nothing is filtered out
    rc = get_roll_call_payload(_svc(FakeClerk(matter=_unanimous())), "O2022-883", None, now=NOW)["roll_calls"]
    assert len(rc) == 1 and rc[0]["tally"]["nay"] == 0 and rc[0]["tally"]["yea"] == 3


def test_clerk_down_is_a_tool_error():
    with pytest.raises(ToolError) as e:
        get_roll_call_payload(_svc(FakeClerk(down=True)), "O2022-883", None, now=NOW)
    assert e.value.code == "CLERK_UNAVAILABLE"
    assert e.value.message == "The City Clerk's system did not answer. Try again in a minute."


# --- search_legislation --------------------------------------------------------------------------

def test_search_shape_and_validation(svc, fake_clerk):
    out = search_legislation_payload(svc, "Morton Salt", "2022-03-23", None, None, 10)
    assert out["matters"][0]["record"] == "O2022-883" and out["filters"]["on"] == "2022-03-23"
    m = out["matters"][0]
    assert m["title"] == "Redevelopment agreement" and m["status"] == "Passed"  # subStatus, not the code
    assert m["sponsor"] == "Waguespack, Scott"
    assert m["introduced"] == "2022-03-21" and m["final_action"] == "2022-03-23"
    assert m["clerk_url"].endswith("matterId=AFC1")
    assert out["count"] == 1 and out["query"] == "Morton Salt"
    assert out["citation"] == "Office of the City Clerk, City of Chicago — eLMS."
    for bad in ("", "   "):
        with pytest.raises(ToolError):
            search_legislation_payload(svc, bad, None, None, None, 10)
    with pytest.raises(ToolError):
        search_legislation_payload(svc, "x", "March 23", None, None, 10)


@pytest.mark.parametrize("bad", ["", "   ", None, 5, "x" * 1000])
def test_bad_query_is_refused_before_any_call(svc, fake_clerk, bad):
    with pytest.raises(ToolError) as e:
        search_legislation_payload(svc, bad, None, None, None, 10)
    assert e.value.code == "INVALID_QUERY" and fake_clerk.calls == 0


@pytest.mark.parametrize("bad", ["", "March 23", "2022-3-23", "2022-02-30", "9999-12-31", "0001-01-01",
                                 "2022-03-23T00:00", " 2022-03-23", 20220323])
@pytest.mark.parametrize("slot", ["on", "since", "until"])
def test_bad_dates_are_refused_before_any_call(svc, fake_clerk, bad, slot):
    args = {"on": None, "since": None, "until": None, slot: bad}
    with pytest.raises(ToolError) as e:
        search_legislation_payload(svc, "x", args["on"], args["since"], args["until"], 10)
    assert e.value.code == "INVALID_DATE" and fake_clerk.calls == 0


def test_since_after_until_is_refused(svc, fake_clerk):
    with pytest.raises(ToolError) as e:
        search_legislation_payload(svc, "x", None, "2023-01-01", "2022-01-01", 10)
    assert e.value.code == "INVALID_DATE" and fake_clerk.calls == 0


@pytest.mark.parametrize(("given", "sent"), [(0, 1), (-4, 1), (10, 10), (99, 25)])
def test_limit_is_clamped(svc, fake_clerk, given, sent):
    search_legislation_payload(svc, "x", None, None, None, given)
    assert fake_clerk.search_args["top"] == sent


def test_search_passes_trimmed_query_and_dates(svc, fake_clerk):
    out = search_legislation_payload(svc, "  bike lanes ", None, "2022-01-01", "2022-12-31", 5)
    assert fake_clerk.search_args == {
        "query": "bike + lanes", "on": None, "since": "2022-01-01", "until": "2022-12-31", "top": 5,
    }
    assert out["query"] == "bike lanes" and out["match"] == "all_words"
    assert out["filters"] == {"on": None, "since": "2022-01-01", "until": "2022-12-31"}


def _rows(n):
    return [{"recordNumber": f"O2022-{i}"} for i in range(1, n + 1)]


def test_a_search_cut_at_the_limit_says_so_and_can_be_paged():
    svc = _svc(FakeClerk(rows=_rows(7)))
    first = search_legislation_payload(svc, "x", None, None, None, 3)
    assert (first["count"], first["total"], first["offset"]) == (3, 7, 0)
    assert first["truncated"] is True and first["next_offset"] == 3
    assert "1 to 3 of 7" in first["note"] and "offset=3" in first["note"]
    last = search_legislation_payload(svc, "x", None, None, None, 3, 6)
    assert [m["record"] for m in last["matters"]] == ["O2022-7"]
    assert last["truncated"] is False and last["next_offset"] is None and last["note"] is None


def test_an_offset_past_the_end_says_how_many_there_are():
    out = search_legislation_payload(_svc(FakeClerk(rows=_rows(2))), "x", None, None, None, 3, 10)
    assert out["matters"] == [] and out["truncated"] is False and "2 matters" in out["note"]


@pytest.mark.parametrize("bad", [-1, True, "3", 1.5])
def test_a_bad_offset_is_refused_before_any_call(svc, fake_clerk, bad):
    with pytest.raises(ToolError) as e:
        search_legislation_payload(svc, "x", None, None, None, 10, bad)
    assert e.value.code == "INVALID_ARGUMENT" and fake_clerk.calls == 0


def test_without_a_total_from_the_clerk_a_full_page_may_have_more():
    class _NoTotal(FakeClerk):
        def matters_search(self, *args, **kwargs):
            return super().matters_search(*args, **kwargs)[0], None

    out = search_legislation_payload(_svc(_NoTotal(rows=_rows(5))), "x", None, None, None, 3)
    assert out["total"] is None and out["truncated"] is True and out["next_offset"] == 3


def test_search_clerk_down_is_a_tool_error():
    with pytest.raises(ToolError) as e:
        search_legislation_payload(_svc(FakeClerk(down=True)), "x", None, None, None, 10)
    assert e.value.code == "CLERK_UNAVAILABLE"


def test_status_falls_back_to_the_coded_value():
    row = {"recordNumber": "O2022-1", "status": "90-Final"}
    out = search_legislation_payload(_svc(FakeClerk(rows=[row])), "x", None, None, None, 10)
    assert out["matters"][0]["status"] == "90-Final"


def test_search_tolerates_sparse_rows():
    out = search_legislation_payload(_svc(FakeClerk(rows=[{"recordNumber": "O2022-1"}, "junk"])), "x", None, None, None, 10)
    assert out["count"] == 1
    assert out["matters"][0] == {
        "record": "O2022-1", "title": "", "status": None, "sponsor": None,
        "introduced": None, "final_action": None, "clerk_url": "",
    }


# --- nothing the Clerk sends beyond the named fields passes through ------------------------------

ROLL_CALL_KEYS = {
    "record", "title", "clerk_url", "roll_calls", "note", "citation",
    "date", "body", "action", "tally", "votes",
    "yea", "nay", "notVoting", "absent", "recused", "vacant",
    "name", "ward", "vote",
}
SEARCH_KEYS = {
    "query", "match", "filters", "on", "since", "until", "count", "matters", "citation",
    "total", "offset", "truncated", "next_offset", "note",
    "record", "title", "status", "sponsor", "introduced", "final_action", "clerk_url",
}


def _keys(o):
    if isinstance(o, dict):
        return set(o) | {k for v in o.values() for k in _keys(v)}
    if isinstance(o, list):
        return {k for v in o for k in _keys(v)}
    return set()


def _with_extras(d):
    out = copy.deepcopy(d)
    out.update({"extraField": "x", "anotherKey": {"nested": "x"}})
    return out


def test_payload_keys_are_exactly_the_published_ones():
    matter = _with_extras(MATTER)
    matter["actions"] = [_with_extras(a) for a in matter["actions"]]
    matter["actions"][0]["votes"] = [_with_extras(v) for v in matter["actions"][0]["votes"]]
    clerk = FakeClerk(matter=matter, rows=[_with_extras(SEARCH_ROW)])

    assert _keys(get_roll_call_payload(_svc(clerk), "O2022-883", None, now=NOW)) == ROLL_CALL_KEYS
    assert _keys(search_legislation_payload(_svc(clerk), "x", None, None, None, 5)) == SEARCH_KEYS
