"""A descent read back is not a request, "1020 set" is the altimeter's, and Olbia isn't handed a flight 100 miles out."""

from localtc.atc_core.engine import APPROACH_HANDOFF_MAX_NM, ASKS_FOR
from localtc.crew import commands


def test_a_readback_with_expect_higher_in_it_is_not_asking():
    assert not ASKS_FOR.search("1128 when ready. Send 3,000. Cleared the course for Mike. Expect higher.")
    assert ASKS_FOR.search("Itarrow 1128 request 3,000")


def test_a_bare_qnh_set_is_the_altimeter():
    assert [(c.action, c.value, c.target) for c in commands.parse("1020 set.")] == [("altimeter", "1020", "hpa")]
    assert not commands.parse("1000 set.")


def test_approach_is_not_given_a_flight_a_hundred_miles_out():
    assert APPROACH_HANDOFF_MAX_NM <= 60
