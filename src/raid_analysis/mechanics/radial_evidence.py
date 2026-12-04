"""Extract simultaneous status applications, individual endings and observed positions."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from itertools import groupby
from operator import itemgetter
from typing import Any, NamedTuple

from .cast_context import CONTEXT_MS
from .packet_evidence import REMOVAL_LAG_MS, logged_duration_ms, unique_prior_removals

Record = dict[str, Any]
Row = tuple[int, int, Record]


class ObservedPosition(NamedTuple):
    time_ms: int
    event: int
    point: list[int | float]
    independent: bool
    event_type: str
    resource_side: str
    tick: bool


Position = ObservedPosition | tuple[int, int, list[int | float], bool]

# Bounds on retained observations, independent of any fitted speed, radius or trigger.
EPISODE_WINDOW_MS = 60_000
POST_REMOVAL_MS = 1_000
_CHANGES = {"applydebuff", "refreshdebuff", "applydebuffstack", "removedebuffstack", "removedebuff"}


def _carrier(application: Row, changes: list[Row], boundaries: list[Row],
             dispels: list[Row], end: int) -> Record:
    start, number, applied = application
    duration = logged_duration_ms(applied, "duration")
    carrier = {"player": applied["targetID"], "application_event": number, "removal_ms": None,
               "duration_ms": duration, "timer_uncertain_ms": start, "timer_uncertain_event": None,
               "removal_event": None, "excluded": None, "exclusion_events": [],
               "followup": None, "positions": [], "position_conflicts": []}
    # An observation starts at the actual application. A refresh, competing application
    # or life boundary invalidates the proposed uninterrupted status interval.
    prior = [r for r in changes if r[0] < start]
    if prior and prior[-1][2]["type"] != "removedebuff" and not any(prior[-1][0] <= r[0] < start for r in boundaries):
        return {**carrier, "excluded": "already_active", "exclusion_events": [prior[-1][1]]}
    simultaneous = [r[1] for r in changes if r[0] == start and r[1] != number]
    if simultaneous:
        return {**carrier, "excluded": "ambiguous_application", "exclusion_events": simultaneous}
    following = [r for r in changes if start < r[0] <= end]
    stop = following[0][0] if following else end
    interrupted = [r for r in boundaries if start <= r[0] <= stop]
    dispelled = [r for r in dispels if start <= r[0] <= stop]
    # The original application timer can be read only up to the first event
    # that may have replaced or ended it, or the end of our observation window.
    first_break = min([*interrupted, *dispelled, *following[:1]], key=itemgetter(0, 1), default=None)
    carrier["timer_uncertain_ms"] = first_break[0] if first_break else end
    carrier["timer_uncertain_event"] = first_break[1] if first_break else None
    if interrupted:
        return {**carrier, "excluded": "life_boundary", "exclusion_events": [r[1] for r in interrupted]}
    if not following:
        return {**carrier, "excluded": "censored"}
    at, event, remove = following[0]
    frame = [r[1] for r in following if r[0] == at]
    if len(frame) != 1 or remove["type"] != "removedebuff":
        return {**carrier, "excluded": "status_changed", "exclusion_events": frame}
    # A wildcard source is common on both application and removal. Where both
    # records identify a source or instance, contradictory identities preclude a link.
    for key in ("sourceID", "sourceInstance"):
        a, b = applied.get(key), remove.get(key)
        if a not in (None, -1) and b not in (None, -1) and a != b:
            return {**carrier, "excluded": "different_source", "exclusion_events": frame}
    carrier.update(removal_ms=at, removal_event=event)
    if dispelled:
        return {**carrier, "excluded": "dispel", "exclusion_events": [r[1] for r in dispelled]}
    carrier.update(timer_uncertain_ms=None, timer_uncertain_event=None)
    if duration is not None and at - start >= duration - REMOVAL_LAG_MS:
        return {**carrier, "excluded": "possible_expiry", "exclusion_events": [number, event]}
    return carrier


def _trajectory(samples: list[Position], start: int, end: int, associated: set[int], *, for_map: bool = False
                ) -> tuple[list[Record], list[Record]]:
    points, conflicts = [], []
    first = bisect_left(samples, start, key=itemgetter(0))
    last = bisect_right(samples, end, key=itemgetter(0))
    for at, frame in groupby(samples[first:last], key=itemgetter(0)):
        rows = list(frame)
        if len({tuple(row[2]) for row in rows}) > 1:
            conflict = {"time_ms": at, "events": sorted({row[1] for row in rows})}
            if for_map:
                # The replay may draw one of these readings. The disagreement
                # stays intact and cannot supply a position for fitting.
                readings = []
                for row in rows:
                    reading = {"event": row[1], "position": row[2]}
                    if isinstance(row, ObservedPosition):
                        reading.update(event_type=row.event_type, resource_side=row.resource_side)
                    readings.append(reading)
                conflict["readings"] = readings
            conflicts.append(conflict)
            continue
        # If both an associated attack and an independent event record exactly
        # the same position in this frame, cite the independent observation.
        selected = min(rows, key=lambda r: (not r[3] or r[1] in associated, r[1]))
        _, number, position, independent = selected[:4]
        point: Record = {"time_ms": at, "event": number, "position": position}
        if for_map:
            if isinstance(selected, ObservedPosition):
                point.update(event_type=selected.event_type, resource_side=selected.resource_side, tick=selected.tick)
        else:
            point.update(from_followup=number in associated, independent=independent and number not in associated)
        points.append(point)
    return points, conflicts


def last_map_position(samples: list[Position], at: int, earliest: int | None) -> Record | None:
    """Last unambiguous logged coordinate in this life, from chronological samples."""
    stop = bisect_right(samples, at, key=itemgetter(0))
    if not stop:
        return None
    timestamp = samples[stop - 1][0]
    if earliest is not None and timestamp < earliest:
        return None
    points, _ = _trajectory(samples, timestamp, timestamp, set(), for_map=True)
    return next(iter(points), None)


def party_map_windows(episodes: list[Record]) -> list[tuple[int, int]]:
    windows = []
    for episode in episodes:
        if episode["anchors"]:
            start = min(c["time_ms"] for c in episode["anchors"])
            end = max(c["removal_ms"] for c in episode["carriers"] if not c["excluded"]) + CONTEXT_MS
            windows.append((start, end))
    return windows


def map_position_history(positions: dict[int, list[Position]], players: set[int],
                         windows: list[tuple[int, int]], cast_times: tuple[int, ...] = ()) -> dict[str, list[Record]]:
    """Keep continuous episode windows and the original brackets of individual cast frames."""
    if not windows and not cast_times:
        return {}
    history = {}
    for player in sorted(players):
        samples = positions.get(player, [])
        frames: dict[int, Record] = {}
        # Sparse tower snapshots need only the adjacent timestamp groups. A
        # whole trajectory between two tower waves can span unrelated mechanics.
        brackets = set()
        for at in cast_times:
            right = bisect_right(samples, at, key=itemgetter(0))
            if right:
                brackets.add(samples[right - 1][0])
            if right < len(samples) and samples[right][0] <= at + CONTEXT_MS:
                brackets.add(samples[right][0])
        for at in brackets:
            points, conflicts = _trajectory(samples, at, at, set(), for_map=True)
            frames[at] = (points or conflicts)[0]
        for start, end in windows:
            prior = bisect_left(samples, start, key=itemgetter(0))
            if prior:
                start = samples[prior - 1][0]
            points, conflicts = _trajectory(samples, start, end, set(), for_map=True)
            for point in points:
                frames[point["time_ms"]] = point
            for conflict in conflicts:
                frames[conflict["time_ms"]] = conflict
        history[str(player)] = [frames[t] for t in sorted(frames)]
    return history


def radial_episodes(rows: list[Row], positions: dict[int, list[Position]], casts: list[Record],
                    packets: list[Record], players: set[int], names: dict[int, str]) -> list[Record]:
    """Keep candidates and competing explanations; assign no geometric meaning here."""
    changes: dict[tuple[int, int], list[Row]] = defaultdict(list)
    dispels: dict[tuple[int, int], list[Row]] = defaultdict(list)
    boundaries: dict[int, list[Row]] = defaultdict(list)
    groups: dict[tuple, dict[int, Row]] = defaultdict(dict)
    effect_kinds: dict[int, str] = {}
    for row in rows:
        at, _, event = row
        target, kind = event.get("targetID"), event["type"]
        if target not in players or event.get("simulated"):
            continue
        if kind in ("resurrect", "death"):
            boundaries[target].append(row)
        ability = event.get("extraAbilityGameID" if kind == "dispel" else "abilityGameID")
        if type(ability) is not int or ability <= 0:
            continue
        if kind == "dispel":
            dispels[target, ability].append(row)
        if kind in _CHANGES:
            changes[target, ability].append(row)
            effect_kinds[row[1]] = kind
        if kind == "applydebuff":
            groups[at, ability, event.get("sourceID"), event.get("sourceInstance")].setdefault(target, row)

    following: dict[int, list[Record]] = defaultdict(list)
    for packet in packets:
        for removal in unique_prior_removals(packet).values():
            player = removal["player"]
            if (packet["cast_target"] in players and packet["cast_target"] != player
                    or not any(h["player"] == player and (h["amount"] or 0) > 0 for h in packet["hits"])):
                continue
            following[removal["event"]].append(packet)

    for samples in positions.values():
        samples.sort(key=lambda r: (r[0], r[1]))
    result = []
    for (start, ability, _, _), applications in groups.items():
        # A single player or a pair cannot establish a spatial front.
        if len(applications) < 3:
            continue
        end = start + EPISODE_WINDOW_MS
        carriers = []
        for player, application in sorted(applications.items()):
            carrier = _carrier(application, changes[player, ability], boundaries[player], dispels[player, ability], end)
            associated = set()
            matches = following.get(carrier["removal_event"], [])
            if not carrier["excluded"] and len(matches) == 1:
                packet, = matches
                hits, effects = packet["hits"], packet["applied"]
                carrier["followup"] = {key: packet[key] for key in ("ability", "name", "source", "time_ms", "event")}
                carrier["followup"].update(
                    hits=[{k: hit[k] for k in ("player", "event", "time_ms", "amount")} for hit in hits],
                    effects=[{**effect, "kind": effect_kinds[effect["event"]]} for effect in effects],
                )
                associated = {packet["event"], *(h["event"] for h in hits), *(s["event"] for s in effects)}
                associated.update(h["snapshot_event"] for h in hits if h["snapshot_event"] is not None)
            if not carrier["excluded"]:
                stop = carrier["removal_ms"] + POST_REMOVAL_MS
                # A death, resurrection or reapplication ends this trajectory even
                # when it falls inside the short post-removal sampling window.
                cutoffs = [r[0] for r in boundaries[player] + changes[player, ability]
                           if carrier["removal_ms"] < r[0] <= stop]
                if cutoffs:
                    stop = min(cutoffs) - 1
                carrier["positions"], carrier["position_conflicts"] = _trajectory(
                    positions.get(player, []), start, stop, associated)
            carriers.append(carrier)
        first = min((c["removal_ms"] for c in carriers if not c["excluded"]), default=None)
        anchors = [{**{k: c[k] for k in ("source", "instance", "ability", "time_ms", "event", "position")},
                    "name": names.get(c["ability"]) or f"Ability {c['ability']}"}
                   for c in casts if first is not None and start <= c["time_ms"] < first and c["position"] is not None]
        result.append({"status": ability, "status_name": names.get(ability) or f"Ability {ability}",
                       "time_ms": start, "anchors": anchors, "carriers": carriers})
    return result
