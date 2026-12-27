"""An emergency by "mayday" alone only when it's said three times, and a misheard "cancel mayday" still cancels."""

from localtc.atc_core.engine import CANCEL_EMERGENCY, MAYDAY, MAYDAY_SAID
from localtc.crew import commands


def test_mayday_counts_said_three_times():
    assert len(MAYDAY.findall("Mayday, mayday, mayday, Itarrow 1128")) >= MAYDAY_SAID
    assert len(MAYDAY.findall("Mayday in 2050.")) < MAYDAY_SAID


def test_cancel_as_speech_to_text_writes_it():
    for said in ("Cancel mayday", "Council Mayday.", "Kanchal Mayday, Itarrow 1128", "Mayday cancel", "disregard the mayday"):
        assert CANCEL_EMERGENCY.search(said), said
    for said in ("Mayday, mayday, mayday, engine fire", "Mayday in 2050."):
        assert not CANCEL_EMERGENCY.search(said), said


def test_the_copilot_is_told_to_declare_it_the_same_way():
    def actions(text):
        return [c.action for c in commands.parse(text)]

    assert "emergency" not in actions("mayday")
    assert "emergency" in actions("mayday mayday mayday")
    assert "emergency" in actions("declare a mayday")
