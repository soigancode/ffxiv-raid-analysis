"""Retain resolved hostile casts and select local context for a closing overlap."""

from collections import Counter, defaultdict
from collections.abc import Iterable
from math import atan2, dist, isfinite, pi
from typing import Any

Record = dict[str, Any]
Row = tuple[int, int, Record]

# A reading window on either side of each cast, independent of mechanic duration.
CONTEXT_MS = 10_000


def surrounds_origin(offsets: Iterable[tuple[float, float]]) -> bool:
    """True when the measured directions do not all fit in a half-plane."""
    angles = sorted({atan2(y, x) for x, y in offsets if x or y})
    if len(angles) < 3:
        return False
    gaps = [b - a for a, b in zip(angles, angles[1:])]
    return max(*gaps, 2 * pi + angles[0] - angles[-1]) < pi


def cast_waves(casts: list[Record]) -> dict[tuple[int, int], int]:
    """Count simultaneous instances of one cast spread across distinct locations."""
    groups: dict[tuple[int, int], dict[int, tuple[float, ...]]] = defaultdict(dict)
    for cast in casts:
        if cast.get("instance") is not None and cast.get("position") is not None:
            groups[cast["source"], cast["ability"]][cast["instance"]] = tuple(cast["position"])
    return {key: len(actors) for key, actors in groups.items() if len(set(actors.values())) > 1}


def primary_casts(casts: list[Record], anchor_event: int | None) -> list[Record]:
    """Select the opening cast and the positioned enemy instances belonging to a wave."""
    waves = cast_waves(casts)
    return [c for c in casts if c["event"] == anchor_event
            or (c.get("instance") is not None and (c["source"], c["ability"]) in waves)]


def coordinates(resources: object) -> list[int | float] | None:
    if not isinstance(resources, dict):
        return None
    point: list[int | float] = []
    for axis in ("x", "y"):
        value = resources.get(axis)
        if not (type(value) is int or type(value) is float) or not isfinite(value):
            return None
        point.append(value)
    return point


def resolved_casts(rows: list[Row], players: set[int], enemies: set[int]) -> list[Record]:
    casts: list[Record] = []
    by_packet: dict[tuple, list[Record]] = defaultdict(list)
    damage: list[Row] = []
    calculations: dict[int, dict[int, list[Row]]] = defaultdict(lambda: defaultdict(list))
    no_packet: dict[tuple, dict[int | None, int]] = defaultdict(dict)
    for time, number, event in rows:
        source, ability = event.get("sourceID"), event.get("abilityGameID")
        if source not in enemies or type(ability) is not int or event.get("simulated"):
            continue
        packet, instance = event.get("packetID"), event.get("sourceInstance")
        if event["type"] == "cast":
            cast = {"time_ms": time, "event": number, "source": source, "instance": instance,
                    "ability": ability, "packet": packet,
                    "position": coordinates(event.get("sourceResources")), "hits": [],
                    "hit_players": 0 if players and type(packet) is int else None}
            casts.append(cast)
            if type(packet) is int:
                by_packet[source, ability, packet].append(cast)
        elif event["type"] in ("damage", "calculateddamage") and event.get("targetID") in players and not event.get("tick"):
            if type(packet) is int:
                damage.append((time, number, event))
            else:
                # Without a packet this hit cannot be assigned to a specific earlier cast.
                no_packet[source, ability][instance] = time

    for time, number, event in damage:
        key = (event["sourceID"], event["abilityGameID"], event["packetID"])
        instance = event.get("sourceInstance")
        candidates = [c for c in by_packet.get(key, ())
                      if c["instance"] == instance or c["instance"] is None or instance is None]
        if len(candidates) == 1 and candidates[0]["instance"] == instance and candidates[0]["time_ms"] <= time:
            cast = candidates[0]
            player = event["targetID"]
            if event["type"] == "calculateddamage":
                calculations[cast["event"]][player].append((time, number, event))
            else:
                cast["hits"].append([player, number])
                cast.setdefault("hit_times_ms", {})[str(number)] = time
                amount = event.get("amount")
                if type(amount) is int and amount >= 0:
                    cast.setdefault("hit_amounts", {})[str(number)] = amount
                position = coordinates(event.get("targetResources"))
                if position is not None:
                    cast.setdefault("hit_coordinates", {})[str(number)] = {"position": position}
        else:
            for cast in candidates:
                cast["hit_players"] = None
    for cast in casts:
        unidentified = no_packet.get((cast["source"], cast["ability"]), {})
        players_hit = Counter(player for player, _ in cast["hits"])
        targets = calculations[cast["event"]]
        for player, number in cast["hits"]:
            # Only one calculation and one application can identify this pair.
            # Both timestamps describe original events, even when the target moved.
            rows_for_target = targets.get(player, [])
            if players_hit[player] == 1 and len(rows_for_target) == 1:
                time, event_number, event = rows_for_target[0]
                if time <= cast["hit_times_ms"][str(number)]:
                    detail = cast.setdefault("hit_coordinates", {}).setdefault(str(number), {})
                    detail["calculated"] = {"event": event_number, "time_ms": time,
                                            "position": coordinates(event.get("targetResources"))}
        if (targets.keys() - players_hit.keys() or
                any((instance is None or cast["instance"] in (None, instance)) and cast["time_ms"] <= at
                    for instance, at in unidentified.items())):
            cast["hit_players"] = None
        elif cast["hit_players"] is not None:
            cast["hit_players"] = len(players_hit)
    return casts


def nearby_casts(obs: Record, overlaps: list[Record]) -> list[Record]:
    """Group same-time casts from the same enemy actor using the stable ability ID."""
    findings = [f for f in overlaps if f["closing"]]
    if not findings:
        return []
    seen = {c["event"]: c for c in obs["resolved_casts"]}
    groups: dict[tuple[int, int, int], list[Record]] = defaultdict(list)
    for cast in obs["resolved_casts"]:
        groups[cast["time_ms"], cast["source"], cast["ability"]].append(cast)

    result = []
    for (time, source, ability), casts in sorted(groups.items()):
        anchors = set()
        for finding in findings:
            if min(abs(time - finding["first_ms"]), abs(time - finding["second_ms"])) <= CONTEXT_MS:
                anchors.add((finding["first_cast_event"], finding["first_ms"]))
                anchors.add((finding["second_cast_event"], finding["second_ms"]))
        if not anchors:
            continue
        # Identical packet/instance records at the same timestamp cannot prove two casts.
        distinct = {(c["instance"], c["packet"]) for c in casts}
        hits = [pair for c in casts for pair in c["hits"]]
        players = None if any(c["hit_players"] is None for c in casts) else len({p for p, _ in hits})
        samples = [seen[n]["position"] if n in seen and seen[n]["time_ms"] == t else None for n, t in anchors]
        origin = samples[0]
        span = None
        if (origin is not None and all(p == origin for p in samples)
                and all(c["position"] is not None for c in casts)):
            distances = [dist(origin, c["position"]) for c in casts]
            span = [round(min(distances)), round(max(distances))]
        result.append({"time_ms": time, "source": source, "ability": ability,
                       "name": obs["abilities"].get(str(ability), {}).get("name") or casts[0].get("name")
                       or f"Ability {ability}", "count": len(distinct),
                       "hit_players": players, "distance_range": span,
                       "cast_events": sorted(c["event"] for c in casts),
                       "damage_events": sorted(number for _, number in hits),
                       "origin_events": sorted(n for n, _ in anchors) if span is not None else []})
    return result


def nearby_statuses(obs: Record, overlaps: list[Record]) -> list[Record]:
    """Show the first observed debuff application per player before a verified carrier removal."""
    groups: dict[tuple[int, int], dict[int, int]] = defaultdict(dict)
    names = {}
    for finding in overlaps:
        removals = finding.get("carrier_removals", [])
        if not finding["closing"] or len(removals) != 2:
            continue
        first, second = removals
        ability = first["ability"]
        if ability != second["ability"]:
            continue
        names[ability] = first["name"]
        start = finding["first_ms"] - CONTEXT_MS
        earliest = {}
        for row in obs.get("status_applications", []):
            time, player = row["time_ms"], row["player"]
            if row["ability"] != ability or not start <= time < first["time_ms"]:
                continue
            # Rows are chronological. A duplicate receipt in the same frame still
            # describes one player and retains each of the reported event numbers.
            if earliest.setdefault(player, time) == time:
                groups[time, ability][row["event"]] = player
    return [{"time_ms": time, "ability": ability, "name": names[ability],
             "players": sorted(set(events.values())), "events": sorted(events)}
            for (time, ability), events in sorted(groups.items())]
