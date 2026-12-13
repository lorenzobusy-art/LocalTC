"""A hold's way out, a "what?" on the radio, fixes with digits, and the copilot's fuel in a hold."""

from localtc.atc_core.llm.understand import _said_words
from localtc.atc_core.readback import normalize
from localtc.atc_core.readback.intents import match_intents
from localtc.crew import hold_fuel


def intents(text: str) -> list[tuple[str, dict]]:
    return [(m.intent, m.values) for m in match_intents(normalize(text))]


def test_a_what_on_the_radio_asks_for_the_instruction_again():
    """ "Roger. What? Itarrow 1128" after the go-around instruction got "read back the altitude"."""
    assert ("say_again", {}) in intents("Roger. What? Itarrow 1128.")
    assert ("say_again", {}) in intents("roger, what was that")
    assert ("say_again", {}) in intents("come again")
    assert not any(i == "say_again" for i, _ in intents("what is the wind"))
    assert not any(i == "say_again" for i, _ in intents("what altitude"))


def test_asking_to_leave_the_hold_is_asking_to_leave_it():
    assert ("request_hold", {"leave": True}) in intents("request holding exit.")
    assert ("request_hold", {"leave": True}) in intents("Itarrow 1128, request to exit the holding")


def test_a_fix_of_letters_and_digits_is_one_fix():
    """ "Request direct to D237J" was heard as direct "D", and the model's D237J turned away as never said."""
    assert ("request_direct", {"fix": "D237J"}) in intents("Itarrow 1128, request direct to D237J")
    assert ("request_direct", {"fix": "MI501"}) in intents("request direct MI501")
    assert ("request_direct", {"fix": "BLAKO"}) in intents("request direct BLAKO")
    assert _said_words("D237J", normalize("Itarrow 1128, request direct to D237J"))
    assert not _said_words("D237L", normalize("request direct to D237J"))


def test_the_fuel_to_hold_keeps_the_diversion_and_the_reserve():
    # An A320's numbers: 5,500 lb/h in the cruise at 450 kt, 4,400 holding; Bacau 70 miles away, 2,500 lb reserve.
    fuel = hold_fuel.endurance(9800.0, holding_pph=4400.0, cruise_burn_pph=5500.0, cruise_kt=450.0, alternate_nm=70.0,
                               reserve_lb=2500.0)
    assert round(fuel.keep_lb) == round(5500.0 * (70 / 450 + 0.5) + 2500.0)
    assert fuel.minutes == int((9800.0 - fuel.keep_lb) / 4400.0 * 60)
    assert 50 <= fuel.minutes <= 60
    short = hold_fuel.endurance(5000.0, holding_pph=4400.0, cruise_burn_pph=5500.0, cruise_kt=450.0, alternate_nm=70.0,
                                reserve_lb=2500.0)
    assert short.minutes <= 0
    # Not in the hold yet: the cruise burn at the holding share; no alternate known: a typical distance.
    guess = hold_fuel.endurance(9800.0, holding_pph=0.0, cruise_burn_pph=5500.0, cruise_kt=450.0, alternate_nm=None,
                                reserve_lb=None)
    assert guess.burn_pph == 5500.0 * hold_fuel.HOLD_BURN and guess.minutes > 0


def test_the_clock_after_some_minutes_wraps_at_midnight():
    assert hold_fuel.clock_after(11 * 3600 + 44 * 60, 38) == "1222"
    assert hold_fuel.clock_after(23 * 3600 + 50 * 60, 20) == "0010"
    assert hold_fuel.clock_after(None, 10) == ""


def test_the_network_pilots_the_sim_shows_are_marked_on_the_map():
    """Connected to VATSIM, Frankfurt's gates were full of traffic with no "VATSIM" on it: the pilot client's aircraft
    are the sim's traffic, and only the network's pilots the sim didn't show were marked."""
    from types import SimpleNamespace

    from localtc.ui.controller import AppController

    store = SimpleNamespace(network="vatsim", pilots=({"callsign": "DLH4CT"},))
    fake = SimpleNamespace(live=SimpleNamespace(online_store=store))
    traffic = [{"callsign": "DLH4CT", "type": "A320"}, {"callsign": "BOX222", "type": "777"}]
    AppController._mark_network(fake, traffic)
    assert [t["type"] for t in traffic] == ["A320 VATSIM", "777 SIM"]
    assert traffic[0]["source"] == "vatsim" and "source" not in traffic[1]


def test_a_level_said_digit_by_digit_is_the_level():
    """ "Descend 8, 0" for FL080 was turned away as never said, and ATC asked for the altitude again."""
    from localtc.atc_core.llm.grounding import grounded

    tokens = normalize("2, 9R, 1 to the left and Descend 8, 0, Itarrow 1128.")
    assert grounded("altitude", 8000, tokens) and not grounded("altitude", 9000, tokens)
    assert not grounded("altitude", 8000, normalize("heading 2 9 1, roger 8 0"))  # no verb for a level


def test_a_rewording_never_turns_a_readback_request_into_readback_correct():
    import pytest

    from localtc.atc_core.llm.phrase import PhraseError, check_reworded

    with pytest.raises(PhraseError):
        check_reworded('{"reply": "read back correct, maintain FL080"}', "read back maintain FL080", ())
    assert "FL080" in check_reworded('{"reply": "please read back, maintain FL080"}', "read back maintain FL080", ())


def test_the_transition_altitude_is_said_in_feet_outside_the_us():
    """Frankfurt (transition altitude 5,000 ft): "descend to FL050" was flown as FL050, 5,450 ft on QNH 1031, and the
    copilot called it 400 ft high. At the transition altitude it's "5,000 feet"; the US's 18,000 is FL180."""
    from localtc.atc_core import region as regions
    from localtc.atc_core.phraseology import speech

    with regions.speaking(regions.Region("icao", 5000)):
        assert speech.altitude_display(5000) == "5,000 feet" and speech.altitude(5000) == "five thousand feet"
        assert speech.altitude_display(7000) == "FL070"
    with regions.speaking(regions.Region("faa", 18000)):
        assert speech.altitude_display(18000) == "FL180" and speech.altitude_display(17000) == "17,000"
