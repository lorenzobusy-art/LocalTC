"""The copilot in a hold: how long the fuel lets the flight stay, and when it's time to go to the alternate.

A hold is given (weather below minimums, a closed runway, the traffic): once it's read back the copilot works it out
and says it, as a first officer would with the fuel page open:

    "Holding at HUMOR, expect further clearance 1222, in 38 minutes. We have 9,800 kilos. Keeping 2,600 for Bacau and
    the final reserve, we can hold about 52 minutes, until 1236. That covers the EFC."

- **The fuel kept** is the diversion's and the final reserve: the alternate (the plan's; without one, a typical
  distance) flown from the hold at the cruise burn measured on the way, plus half an hour for the climb out of a
  missed approach and the approach there; the reserve is the plan's (SimBrief's), else half an hour of holding.
- **The holding burn** is the fuel flow the sim gives once in the hold; before that, the cruise burn at the holding
  share the EFB plans with.
- **Minutes, and the clock.** The EFC is said in minutes from now too: the sim's clock and the pilot's can differ (a
  sim paused, or its time changed), and minutes don't.
- Then it watches: a revised EFC gets the sum again, ten minutes of holding fuel left is said, and at the diversion
  fuel the copilot says it's time to go and offers to ask ATC for the alternate ("Want me to ask?").
"""

from dataclasses import dataclass

HOLD_BURN = 0.8  # holding burns this share of the cruise burn (as efb.perf plans it)
MISSED_AND_APPROACH_H = 0.5  # the climb out of a missed approach, the way up and the approach at the alternate
ALTERNATE_DEFAULT_NM = 120.0  # no alternate filed, or not known where: fuel for this far (as the EFB)
RESERVE_H = 0.5  # no planned final reserve: half an hour of holding
WARN_MIN = 10  # this many minutes of holding fuel left: said
COVERS_MARGIN_MIN = 5  # the endurance this far past the EFC "covers" it


@dataclass(frozen=True)
class HoldFuel:
    fuel_lb: float  # on board
    keep_lb: float  # the diversion and the reserve
    burn_pph: float  # holding
    minutes: int  # of holding before the diversion fuel (may be negative)


def diversion_fuel_lb(distance_nm: float, cruise_burn_pph: float, cruise_kt: float) -> float:
    """The fuel to fly ``distance_nm`` to the alternate after a missed approach, at the cruise burn (a lower, shorter
    cruise costs about what this saves in time)."""
    return cruise_burn_pph * (distance_nm / max(cruise_kt, 100.0) + MISSED_AND_APPROACH_H)


def endurance(fuel_lb: float, *, holding_pph: float, cruise_burn_pph: float, cruise_kt: float,
              alternate_nm: float | None, reserve_lb: float | None) -> HoldFuel:
    """How long the flight can hold with ``fuel_lb`` before it must leave for the alternate."""
    burn = holding_pph if holding_pph > 0 else cruise_burn_pph * HOLD_BURN
    keep = diversion_fuel_lb(alternate_nm if alternate_nm is not None else ALTERNATE_DEFAULT_NM, cruise_burn_pph, cruise_kt)
    keep += reserve_lb if reserve_lb else burn * RESERVE_H
    minutes = int((fuel_lb - keep) / burn * 60.0) if burn > 0 else 0
    return HoldFuel(fuel_lb, keep, burn, minutes)


def clock_after(zulu_s: float | None, minutes: float) -> str:
    """The sim's clock ``minutes`` from now, "1236" (Z); "" when its time isn't known."""
    if zulu_s is None:
        return ""
    s = int(zulu_s + minutes * 60) % 86400
    return f"{s // 3600:02d}{s % 3600 // 60:02d}"
