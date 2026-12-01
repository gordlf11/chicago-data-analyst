"""Tool arguments a model sends as numbers (core/arguments.py): normalising, and refusing a ward or
community area that does not exist instead of answering with an empty series."""

from __future__ import annotations

import pytest

from chicago_data_analyst.core.arguments import count_arg, geo_arg, ward_arg
from chicago_data_analyst.core.errors import ToolError


@pytest.mark.parametrize("value", [27, "27", " 27 ", "027", 27.0])
def test_a_ward_comes_out_as_its_plain_number(value):
    assert ward_arg(value) == "27"


@pytest.mark.parametrize("value", [1, 50, "1", "50"])
def test_the_first_and_last_ward_are_accepted(value):
    assert ward_arg(value) == str(int(value))


@pytest.mark.parametrize("value", [0, 51, "51", "0", 99, -1, "-1", 51.0, "999"])
def test_a_ward_that_does_not_exist_is_refused(value):
    with pytest.raises(ToolError) as exc:
        ward_arg(value)
    assert exc.value.code == "INVALID_ARGUMENT"
    assert "1 to 50" in exc.value.message and "ward" in exc.value.message


def test_a_ward_given_as_geo_value_is_refused_under_that_name():
    with pytest.raises(ToolError) as exc:
        geo_arg("ward", 51)
    assert exc.value.code == "INVALID_ARGUMENT"
    assert "geo_value" in exc.value.message and "1 to 50" in exc.value.message


def test_no_ward_and_text_that_is_not_a_number_pass_through():
    assert ward_arg(None) is None
    assert ward_arg("north side") == "north side"


@pytest.mark.parametrize("value, expected", [(1, "1"), (77, "77"), ("77", "77"), (" 8 ", "8"), ("08", "8")])
def test_a_community_area_number_is_accepted(value, expected):
    assert geo_arg("community_area", value) == expected


@pytest.mark.parametrize("value", [0, 78, 99, "99", "0", -3])
def test_a_community_area_that_does_not_exist_is_refused(value):
    with pytest.raises(ToolError) as exc:
        geo_arg("community_area", value)
    assert exc.value.code == "INVALID_ARGUMENT"
    assert "1 to 77" in exc.value.message and "community area" in exc.value.message


def test_other_geographies_keep_their_text_exactly():
    assert geo_arg("beat", "0111") == "0111"
    assert geo_arg("zip_code", "60614") == "60614"
    assert geo_arg("district", 9) == "9"
    assert geo_arg("community_area", None) is None
    assert geo_arg("community_area", "LOOP") == "LOOP"


def test_a_count_comes_out_as_an_int():
    assert count_arg("10") == 10 and count_arg(10.0) == 10
