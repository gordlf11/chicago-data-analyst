from chicago_data_analyst.core.clerk_shared import ward_key


def test_ward_key_strips_the_clerks_zero_padding():
    assert ward_key("01") == "1"
    assert ward_key("09") == "9"
    assert ward_key("10") == "10"
    assert ward_key(42) == "42"


def test_ward_key_leaves_non_numeric_values_alone():
    assert ward_key("Mayor") == "Mayor"
