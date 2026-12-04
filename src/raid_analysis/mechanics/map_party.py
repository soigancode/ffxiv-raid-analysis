"""Party positions, health and original damage references shared by mechanic maps."""

from bisect import bisect_right
from collections import defaultdict
from operator import itemgetter
from typing import Any

from .cast_predecessor import target_kind
from .map_health import display_health

Record = dict[str, Any]


def _map_tracks(pull: Record, carriers: list[Record], losses: dict[int, list[Record]]) -> dict[int, list[Record]]:
    tracks = {}
    carriers_by_player = {c["player"]: c for c in carriers}
    for player in sorted(carriers_by_player.keys() | set(pull.get("players") or ())):
        track = pull.get("map_positions", {}).get(str(player))
        if track is None:
            # Older standalone observations have only the samples gathered for fitting.
            carrier = carriers_by_player.get(player, {})
            track = [*carrier.get("positions", []), *carrier.get("position_conflicts", [])]
        tracks[player] = [s for s in track if not any(
            d["time_ms"] <= s["time_ms"] and (d["end_ms"] is None or s["time_ms"] < d["end_ms"])
            for d in losses[player])]
    # Death and resurrection both break continuity. At identical timestamps the
    # life change sorts last so an ambiguous sample cannot carry into a new life.
    changes = [*pull.get("death_events", []), *pull.get("recoveries", []), *pull.get("map_deaths", [])]
    for player, at in {(c["player"], c["time_ms"]) for c in changes}:
        if player in tracks:
            tracks[player].append({"time_ms": at})
    for zero in pull.get("map_zero_hp", []):
        track = tracks.get(zero["player"])
        if track is not None:
            at = zero["time_ms"]
            sample = zero.get("last_position", {})
            # A coordinate measured on reaching zero can end a bracket for an
            # earlier frame. A later life may never use it to start a bracket.
            point = sample if sample.get("time_ms") == at else {"time_ms": at}
            track.append({**point, "terminal": True})
    for track in tracks.values():
        track.sort(key=itemgetter("time_ms"))
    return tracks


def _player_sample(player: int, sample: Record) -> Record:
    fields = ("time_ms", "event", "position", "event_type", "resource_side", "tick")
    return {"player": player, **{key: sample[key] for key in fields if key in sample}}


def conflict_samples(frame: Record) -> dict[int, list[Record]]:
    """Order original readings at both ends of a disputed bracket by distance in time."""
    groups: dict[int, list[Record]] = {}
    for conflict in frame.get('position_conflicts', []):
        readings = groups.setdefault(conflict['player'], [])
        readings.extend({**r, 'player': conflict['player'], 'time_ms': conflict['time_ms']}
                        for r in conflict.get('readings', []))
        if following := conflict.get('following'):
            readings.append(following)
    for sample in frame.get('players', []):
        if sample['player'] in groups:
            groups[sample['player']].append(sample)
    for readings in groups.values():
        # Equidistant timestamps favour the earlier one. At the same instant,
        # use log order. Resource side distinguishes two readings on one event.
        readings.sort(key=lambda s: (abs(s['time_ms'] - frame['time_ms']), s['time_ms'],
                                     s['event'], s.get('resource_side', ''), tuple(s['position'])))
    return groups


def map_hit(cast: Record, player: int, number: int, conflicts: dict[tuple[int, int], list[int]]) -> Record:
    key = str(number)
    hit = {"player": player, "event": number, "time_ms": cast.get("hit_times_ms", {}).get(key),
           "amount": cast.get("hit_amounts", {}).get(key), **cast.get("hit_coordinates", {}).get(key, {})}
    readings = [hit]
    if "calculated" in hit:
        # A map annotation must not mutate a retained observation.
        hit["calculated"] = dict(hit["calculated"])
        readings.append(hit["calculated"])
    for reading in readings:
        references = conflicts.get((player, reading["time_ms"]))
        if references and reading.get("position") is not None:
            reading["conflicting_position_events"] = references
    return hit


def map_cast(pull: Record, cast: Record, conflicts: dict[tuple[int, int], list[int]]) -> Record:
    ability = cast["ability"]
    return {**{k: cast.get(k) for k in ("time_ms", "event", "source", "instance", "ability", "position",
                                         "target", "hit_players")},
            "name": pull.get("abilities", {}).get(str(ability), {}).get("name") or cast.get("name") or f"Ability {ability}",
            "target_kind": target_kind(pull, cast),
            "hits": [map_hit(cast, p, n, conflicts) for p, n in cast.get("hits", [])]}


def mark_deaths(pull: Record, casts: dict[int, list[Record]],
                 preceding_zero: dict[tuple[int, int], Record]) -> tuple[dict[int, list[Record]], dict[tuple[int, int], Record]]:
    """Date each loss once and identify only casts joined to its lethal damage by packet."""
    losses: dict[int, list[Record]] = defaultdict(list)
    lethal_damage = {}
    for death in pull.get("death_events", pull.get("map_deaths", [])):
        if death.get("event") is None:
            continue
        player, at, event = death["player"], death["time_ms"], death["event"]
        zero = preceding_zero.get((player, at))
        loss = {"player": player, "time_ms": at, "event": event}
        if death.get("killing_name"):
            loss["killing_name"] = death["killing_name"]
        if zero:
            loss["zero_event"] = zero["event"]
        losses[zero["time_ms"] if zero else at].append(loss)
        hit = death.get("hit")
        if hit and (hit.get("amount") or 0) > 0 and ((hit.get("overkill") or 0) > 0 or
                                                     (zero and hit["event"] == zero["event"])):
            lethal_damage[player, hit["event"]] = death
            if "ability" in hit and "time_ms" in hit:
                ability = hit["ability"]
                loss["lethal_hit"] = {
                    "event": hit["event"], "time_ms": hit["time_ms"],
                    "name": pull.get("abilities", {}).get(str(ability), {}).get("name") or f"Ability {ability}",
                }
    for group in casts.values():
        for cast in group:
            for hit in cast["hits"]:
                death = lethal_damage.get((hit["player"], hit["event"]))
                if death is not None:
                    hit["death_event"] = death["event"]
    return losses, lethal_damage


class MapParty:
    """Track original samples across each player's recorded life boundaries."""

    def __init__(self, pull: Record, carriers: list[Record]):
        self.losses: dict[int, list[Record]] = defaultdict(list)
        zeros = pull.get("map_zero_hp", [])
        for interval in [*pull.get("map_deaths", []), *zeros]:
            self.losses[interval["player"]].append(interval)
        self.preceding_zero = {(z["player"], z["end_ms"]): z for z in zeros if z["end_ms"] is not None}
        self.tracks = _map_tracks(pull, carriers, self.losses)
        self.health = pull.get("map_health", {})

    def at(self, at: int, stop: int) -> Record:
        """Return exact or last samples and their uninterrupted interpolation brackets."""
        players = []
        health = []
        health_last_known = []
        next_positions = []
        dead_positions = []
        zero_hp = []
        dead_players = []
        position_conflicts = []
        for player, track in self.tracks.items():
            interval = next((d for d in self.losses[player] if d["time_ms"] <= at and
                             (d["end_ms"] is None or at < d["end_ms"])), None)
            readings = self.health.get(str(player), [])
            index = bisect_right(readings, at, key=itemgetter("time_ms"))
            reading = display_health(readings[index - 1]) if index else None
            if reading is not None and (interval is None or reading["hp"] == 0):
                destination = health_last_known if "unavailable_ms" in reading else health
                destination.append({"player": player, **reading})
            if interval is not None:
                dead_players.append(player)
                # Only a measured zero or a confirmed death can produce a cross.
                # The coordinate freezes at the first zero, including after confirmation.
                if interval.get("kind") == "zero_hp":
                    zero_hp.append({k: interval[k] for k in ("player", "time_ms", "event")})
                    loss = interval
                    marker = {"zero_event": interval["event"], "zero_ms": interval["time_ms"]}
                else:
                    loss = self.preceding_zero.get((player, interval["time_ms"]), interval)
                    marker = {"death_event": interval.get("event"), "death_ms": interval["time_ms"]}
                if sample := loss.get("last_position"):
                    dead_positions.append({**_player_sample(player, sample), **marker})
                continue
            before = bisect_right(track, at, key=itemgetter("time_ms"))
            if not before:
                continue
            sample = track[before - 1]
            if sample.get("terminal") or not ("position" in sample or "events" in sample):
                continue
            conflict = None
            if "position" in sample:
                players.append(_player_sample(player, sample))
            else:
                conflict = {"player": player, **sample}
                position_conflicts.append(conflict)
            if sample["time_ms"] == at or before == len(track) or track[before]["time_ms"] > stop:
                continue
            # Only the adjacent timestamp can complete the bracket. A life
            # boundary at the same time as a coordinate still wins the tie.
            end = bisect_right(track, track[before]["time_ms"], lo=before, key=itemgetter("time_ms"))
            after = track[end - 1]
            if "events" in after:
                position_conflicts.append({"player": player, **after})
            elif "position" in after:
                if conflict is not None:
                    # Preserve the opposite endpoint for the display choice. A
                    # disputed position cannot start an interpolation bracket.
                    conflict["following"] = _player_sample(player, after)
                else:
                    next_positions.append(_player_sample(player, after))
        return {"players": players, "next_positions": next_positions, "position_conflicts": position_conflicts,
                "health": health, "health_last_known": health_last_known, "dead_players": dead_players,
                "dead_positions": dead_positions, "zero_hp": zero_hp}
