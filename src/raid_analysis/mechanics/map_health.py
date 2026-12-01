"""Preserve measured HP fractions for mechanic frames."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import groupby
from operator import itemgetter
from typing import Any

from .radial_evidence import Position, last_map_position

Record = dict[str, Any]
_CALCULATED = {"calculateddamage", "calculatedheal"}


def health_reading(resources: Record, at: int, event: int, side: str, kind: str) -> Record | None:
    if "hitPoints" not in resources and "maxHitPoints" not in resources:
        return None
    point = {"time_ms": at, "event": event, "event_type": kind, "resource_side": side}
    hp, maximum = resources.get("hitPoints"), resources.get("maxHitPoints")
    if type(hp) is int and type(maximum) is int and maximum > 0 and 0 <= hp <= maximum:
        point.update(hp=hp, max_hp=maximum)
    return point


def _at_timestamp(points: list[Record]) -> Record:
    fractions = {(p.get("hp"), p.get("max_hp")) for p in points}
    if len(fractions) == 1 and "hp" in points[0]:
        if points[0]["hp"] > 0:
            return points[0]
        # A calculated packet may precede application of damage or healing.
        for point in points:
            if point["event_type"] not in _CALCULATED:
                return point
    # Keep contradictory packets and life changes distinct from a measured HP.
    return {"time_ms": points[0]["time_ms"], "events": sorted({p["event"] for p in points})}


def map_health_history(
    readings: dict[int, list[Record]], windows: list[tuple[int, int]],
    deaths: list[Record], positions: dict[int, list[Position]],
) -> tuple[dict[str, list[Record]], list[Record]]:
    """Keep dated HP readings and the first measured zero in each uninterrupted run."""
    if not windows:
        return {}, []
    intervals: dict[int, list[Record]] = defaultdict(list)
    for death in deaths:
        intervals[death["player"]].append(death)
    result = {}
    zeros = []
    for player in sorted(readings):
        track: list[Record] = []
        last_known = None
        zero: Record | None = None
        earliest = None
        returns = sorted(d["end_ms"] + (d["end_reason"] == "resurrection") for d in intervals[player]
                         if d["end_ms"] is not None)
        samples = sorted(readings[player], key=itemgetter("time_ms", "event"))
        for at, group in groupby(samples, key=itemgetter("time_ms")):
            points = list(group)
            # The death itself supplies a boundary. Ignore all later packets
            # until a recorded sign of life, even resources on another actor's death.
            if any(d["time_ms"] < at and (d["end_ms"] is None or at < d["end_ms"]) for d in intervals[player]):
                continue
            if zero is not None and all(p["event_type"] in _CALCULATED for p in points):
                # Only a measured reading or a life boundary can end a measured zero.
                continue
            point = _at_timestamp(points)
            if "hp" in point:
                last_known = point
            elif any(p["event_type"] in ("death", "resurrect") and "resource_side" not in p for p in points) or zero:
                # This death, return or interruption of measured zero closes the
                # life in which the previous reading was recorded.
                last_known = None
            elif last_known is not None:
                # Keep the actual source even if it falls before a retained
                # window whose preceding group already has unusable readings.
                point["last_known"] = last_known
            # The frame uses the agreed timestamp reading. Keep tied originals as
            # well, so a cast or applied hit can recover its own target resources.
            track.append({**point, "readings": points} if len(points) > 1 else point)
            if point.get("hp") == 0:
                if zero is None:
                    prior = bisect_right(returns, at)
                    if prior:
                        returned = returns[prior - 1]
                        earliest = max(earliest, returned) if earliest is not None else returned
                    zero = {"kind": "zero_hp", "player": player, "time_ms": at, "event": point["event"], "end_ms": None}
                    position = last_map_position(positions.get(player, []), at, earliest)
                    if position is not None:
                        zero["last_position"] = position
                    zeros.append(zero)
            elif zero is not None:
                zero["end_ms"] = at
                zero = None
                earliest = at
            if any(p["event_type"] == "resurrect" for p in points):
                earliest = at + 1
        selected = {}
        for start, end in windows:
            first = max(0, bisect_left(track, start, key=itemgetter("time_ms")) - 1)
            last = bisect_right(track, end, key=itemgetter("time_ms"))
            selected.update((point["time_ms"], point) for point in track[first:last])
        result[str(player)] = [selected[at] for at in sorted(selected)]
    return result, zeros


def _sample(point: Record) -> Record | None:
    return {k: v for k, v in point.items() if k != "readings"} if "hp" in point else None


def _last_known(point: Record, previous: Record | None) -> Record | None:
    if previous is None:
        return None
    fractions = {(p["hp"], p["max_hp"]) for p in point.get("readings", []) if "hp" in p}
    return {**previous, "unavailable_ms": point["time_ms"], "unavailable_events": point["events"],
            "conflicting_hp": len(fractions) > 1}


def display_health(point: Record) -> Record | None:
    """Keep the original HP reading and identify any newer group that withheld it."""
    return _sample(point) or _last_known(point, point.get("last_known"))


def _before(track: list[Record], at: int, event: int, *, display: bool = False) -> Record | None:
    """Read strictly before this packet, optionally supplying a display-only previous value."""
    i = bisect_left(track, at, key=itemgetter("time_ms"))
    sample = display_health if display else _sample
    if i < len(track) and track[i]["time_ms"] == at:
        group = track[i]
        prior = [p for p in group.get("readings", [group]) if p.get("event", event) < event]
        if prior:
            point = _at_timestamp(prior)
            if display and "hp" not in point:
                previous = display_health(track[i - 1]) if i else group.get("last_known")
                if (previous and previous["hp"] > 0 and
                        not any(p["event_type"] in ("death", "resurrect") and "resource_side" not in p for p in prior)):
                    return _last_known({**point, "readings": prior}, previous)
            return _sample(point)
        if any(n < event for n in group.get("events", [])):
            return sample(group)
    return sample(track[i - 1]) if i else None


def _applied_health(track: list[Record], at: int, event: int) -> tuple[Record | None, list[int]]:
    index = bisect_left(track, at, key=itemgetter("time_ms"))
    if index == len(track) or track[index]["time_ms"] != at:
        return None, []
    group = track[index]
    points = group.get("readings", [group])
    for point in points:
        if (point.get("event") == event and point.get("event_type") == "damage"
                and point.get("resource_side") == "target" and "hp" in point):
            fractions = {(p["hp"], p["max_hp"]) for p in points if "hp" in p}
            return _sample(point), group["events"] if len(fractions) > 1 else []
    return None, []


def hit_health_outcomes(pull: Record, casts: dict[int, list[Record]], carriers: list[Record],
                        deaths: dict[tuple[int, int], Record], start_ms: int, stop_ms: int) -> dict[int, list[Record]]:
    """Date each linked application and attach it to the cast or removal that precedes it."""
    # A hit can appear on the cast and the removal in the same frame. Prefer
    # the removal as the earlier reference point, keeping each original hit once.
    frames: dict[int, dict[int, Record]] = defaultdict(dict)
    tracks = pull.get("map_health", {})
    life_changes: dict[int, list[tuple[int, int | None]]] = defaultdict(list)
    for boundary in [*pull.get("map_deaths", []), *pull.get("map_zero_hp", []), *pull.get("recoveries", [])]:
        life_changes[boundary["player"]].append((boundary["time_ms"], boundary.get("event")))
        if boundary.get("end_ms") is not None:
            life_changes[boundary["player"]].append((boundary["end_ms"], boundary.get("end_event")))

    def add(cast_at: int, cast: Record, removal: Record | None = None) -> None:
        cast_event = cast["event"]
        selected = ((removal["removal_ms"], removal["removal_event"]) if removal else (cast_at, cast_event))
        if not start_ms <= selected[0] <= stop_ms:
            return
        for hit in cast.get("hits", []):
            landed = hit.get("time_ms")
            hit_event, player = hit["event"], hit["player"]
            if landed is None or landed > stop_ms or (landed, hit_event) < (cast_at, cast_event):
                continue
            track = tracks.get(str(player), [])
            after, conflicts = _applied_health(track, landed, hit_event)
            pre_hit = _before(track, landed, hit_event)
            common = {"player": player, "cast_event": cast_event, "name": cast["name"], "hit_event": hit_event,
                      "hit_ms": landed, "pre_hit": pre_hit, "after": after}
            if pre_hit is None and (previous := _before(track, landed, hit_event, display=True)) is not None:
                common["pre_hit_last_known"] = previous
            if conflicts:
                common["after_conflict_events"] = conflicts
            if death := deaths.get((player, hit_event)):
                common.update(death_event=death["event"], death_ms=death["time_ms"])
            # The applied packet is a timeline event even without coordinates.
            # Leave any other removal at this time independent of that impact.
            frames[landed].setdefault(hit_event, {**common, "before": pre_hit})
            if any(selected[0] <= t <= landed if n is None else selected < (t, n) < (landed, hit_event)
                   for t, n in life_changes[player]):
                continue
            at, number = selected
            before = _before(track, at, number + 1) if selected != (landed, hit_event) else pre_hit
            frames[at][hit_event] = {**common, "before": before,
                                     **({"removal_event": number} if removal else {})}

    for at, group in casts.items():
        for cast in group:
            add(at, cast)
    for carrier in carriers:
        if carrier.get("removal_event") is not None and (followup := carrier.get("followup")):
            add(followup["time_ms"], followup, carrier)
    return {at: sorted(hits.values(), key=itemgetter("hit_ms", "hit_event")) for at, hits in frames.items()}
