"""Describe how observations in the current pull compare with saved encounter facts."""

from collections.abc import Iterator

from ..service import Record
from .time_format import elapsed_clock


def _timing(span: list[int]) -> str:
    low, high = (elapsed_clock(value, precise=True) for value in span)
    return low if low == high else f"{low}–{high}"


def _seconds(span: list[int], *, signed: bool = False) -> str:
    spec = "+.3f" if signed else ".3f"
    low, high = (format(value / 1000, spec) for value in span)
    return f"{low} s" if low == high else f"{low} to {high} s"


def history_lines(history: Record) -> Iterator[str]:
    for circle in history["expanding_circles"]:
        speed_low, speed_high = circle["speed_range_per_second"]
        speed = f"{speed_low:g}" if speed_low == speed_high else f"{speed_low:g}–{speed_high:g}"
        description = (f"{circle['anchor_name']} and {circle['status_name']} appear together here "
                       f"(cast event {circle['anchor_event']}). Prior fits suggest an expanding circle "
                       f"at {speed} FF Logs coordinate units/s.")
        if offset := circle["onset_offset_range_ms"]:
            description += f" Estimated start was {_seconds(offset, signed=True)} relative to the cast."
        if alternatives := circle["alternative_anchors"]:
            description += " Other possible origins included " + ", ".join(a["name"] for a in alternatives) + "."
        if circle["player_timer_competitive"]:
            description += " Player-specific timing also fit the observations."
        yield description
        for effect in circle["followup_effects"]:
            duration = effect["duration_range_ms"]
            timer = f" (logged duration {_seconds(duration)})" if duration else ""
            yield (f"Previously, {effect['attack_name']} damaged the carrier after {circle['status_name']} "
                   f"ended and applied or refreshed {effect['effect_name']}{timer}.")
    for effect in history["applied_statuses"]:
        yield (f"{effect['attack_name']} and {effect['status_name']} match a previously observed attack "
               f"and status application (current events {effect['cast_event']} and {effect['application_event']}).")
    for ability in history["abilities"]:
        for kind in ("cast", "damage"):
            current, span = ability[f"current_{kind}_ms"], ability[f"first_{kind}_range_ms"]
            if current is not None and span is not None:
                when = elapsed_clock(current, precise=True)
                yield (f"{ability['name']} · first {kind} {when} in this pull "
                       f"(event {ability[kind + '_event']}) · previously {_timing(span)}.")
