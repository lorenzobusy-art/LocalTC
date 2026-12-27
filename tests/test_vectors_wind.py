"""The radar pattern keeps its downwind out from the final, in a wind that would carry it in."""

from localtc.atc_core import procedures, vectors

from test_us_procedures import END, GEO


def _at(out_nm: float, side_nm: float):
    """(lat, lon) this far out along END's final and off it."""
    lat, lon = GEO.airport.lat, GEO.airport.lon
    step = 0.01
    o0, s0 = vectors.frame(GEO, END, lat, lon)
    o_lat, s_lat = vectors.frame(GEO, END, lat + step, lon)
    o_lon, s_lon = vectors.frame(GEO, END, lat, lon + step)
    a, b, c, d = (o_lat - o0) / step, (o_lon - o0) / step, (s_lat - s0) / step, (s_lon - s0) / step
    det = a * d - b * c
    x, y = out_nm - o0, side_nm - s0
    return lat + (x * d - b * y) / det, lon + (a * y - c * x) / det


def test_a_downwind_drifted_in_goes_out_again_instead_of_turning_base_at_once():
    lat, lon = _at(9.0, 2.3)
    leg = vectors.vector(GEO, END, lat, lon, after="downwind", side=1.0, heading_true=(END.heading_true + 184) % 360)
    assert leg.leg == "downwind"
    away = (leg.heading_true - (END.heading_true + 180) + 540) % 360 - 180
    assert away == -20  # turned out from the final (the pattern is on the right of the landing direction)


def test_a_star_is_only_left_for_a_long_way_round():
    assert procedures.SHORTCUT_NM >= 15.0
