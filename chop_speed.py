"""Conservative, measurable chop timing profiles.

Only the plane axe was present in the baseline log. Unknown/other axes keep
baseline cadence. These are command timings, not guaranteed game hit timings.
"""
from dataclasses import dataclass

CHOP_REVISION = 'chop-speed-v1'
PLANE_AXE_ID = 80
FAST_FALLBACK_SWINGS = 48


@dataclass(frozen=True)
class Timing:
    name: str
    swing_interval_s: float
    orbit_settle_s: float
    orbit_attack_guard_s: float = .35
    lmb_hold_s: float = .12


BASELINE = Timing('baseline', .50, .25)
PLANE_FAST = Timing('plane_fast', .42, .12)


def timing_for(item_id, swings, fallback=False):
    if item_id == PLANE_AXE_ID and swings < FAST_FALLBACK_SWINGS and not fallback:
        return PLANE_FAST
    return BASELINE
