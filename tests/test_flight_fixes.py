"""Readbacks, the route and the descent weather as flights showed them."""

from types import SimpleNamespace

from localtc.atc_core import routing
from localtc.atc_core.readback import extract
from localtc.atc_core.readback.normalize import normalize
from localtc.crew.watches import descent_weather_words


def test_a_frequency_said_with_a_full_stop_after_decimal():
    assert extract.frequencies(normalize("contact 1, 3, 3 decimal. 1, 3 Lufthansa 4")) == [133.13]


def test_a_coded_fix_read_back_by_its_spelling():
    assert extract.fixes(normalize("direct Charleroi India 004"), "CI004") == ["CI004"]


def test_close_fixes_on_a_sid_are_reached_only_close_in():
    pts = [("A", 50.0, 4.0), ("CI003", 50.1, 4.1), ("CI004", 50.3, 4.2), ("CI011", 50.5, 4.3)]
    assert routing.FIX_REACHED_MIN_NM <= routing._reached_nm(pts, 2) < routing.FIX_REACHED_NM
    far = [("A", 50.0, 4.0), ("B", 51.0, 4.0), ("C", 52.0, 4.0)]
    assert routing._reached_nm(far, 1) == routing.FIX_REACHED_NM


def test_the_descent_weather_has_what_the_perf_page_wants():
    wind = SimpleNamespace(direction_mag=240, speed_kt=12, gust_kt=None, variable=False)
    weather = SimpleNamespace(wind=wind, visibility_sm=10.0, ceiling_ft=None, temperature_c=8, altimeter_inhg=29.92)
    info = SimpleNamespace(weather=weather, runway="24", letter="K")
    words = descent_weather_words(info, "Frankfurt", "EDDF")
    assert words.startswith("Frankfurt latest, information Kilo")
    assert "runway 24" in words and "temperature 8" in words and "QNH" in words
