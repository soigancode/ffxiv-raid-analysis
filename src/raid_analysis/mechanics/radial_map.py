"""Assemble dated cast origins and player samples for a fitted expanding circle."""

from bisect import bisect_right
from collections import defaultdict
from operator import itemgetter
from typing import Any

from .cast_context import CONTEXT_MS, primary_casts
from .map_health import display_health, hit_health_outcomes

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


def _map_hit(cast: Record, player: int, number: int, conflicts: dict[tuple[int, int], list[int]]) -> Record:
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


def _cast_frames(pull: Record, episode: Record, anchor: Record, last: int, stop: int) -> dict[int, list[Record]] | None:
    grouped: dict[tuple[int, int, int | None], list[Record]] = defaultdict(list)
    for cast in pull.get("resolved_casts", []):
        at = cast["time_ms"]
        if anchor["time_ms"] <= at <= stop and cast["position"] is not None:
            grouped[at, cast["source"], cast["instance"]].append(cast)

    frames: dict[int, list[Record]] = defaultdict(list)
    waves: dict[tuple[int, int, int], set[int]] = defaultdict(set)
    abilities = pull.get("abilities", {})
    conflicts = {(int(player), sample["time_ms"]): sample["events"]
                 for player, track in pull.get("map_positions", {}).items() for sample in track if "events" in sample}
    for (at, source, instance), group in grouped.items():
        if len({tuple(c["position"]) for c in group}) != 1:
            if (at, source, instance) == (anchor["time_ms"], anchor["source"], anchor.get("instance")):
                return None
            continue
        for cast in group:
            ability = cast["ability"]
            frames[at].append({"source": source, "instance": instance, "ability": ability,
                               "name": cast.get("name") or abilities.get(str(ability), {}).get("name") or f"Ability {ability}",
                               "hit_players": cast.get("hit_players"),
                               "hits": [_map_hit(cast, p, n, conflicts) for p, n in cast.get("hits", [])],
                               "event": cast["event"], "position": cast["position"],
                               **({"roster_evidence": cast["roster_evidence"]} if "roster_evidence" in cast else {})})
            if instance is not None:
                waves[at, source, ability].add(instance)

    repeated = {(source, ability) for (at, source, ability), instances in waves.items()
                if at <= last and len(instances) > 1}
    followups = {c["followup"]["event"] for c in episode["carriers"] if c.get("followup")}
    result = {}
    for at, casts in frames.items():
        displayed = [c for c in casts if at <= last or c["event"] in followups
                     or (c["source"], c["ability"]) in repeated]
        if displayed:
            result[at] = sorted(displayed, key=lambda c: c["event"])
    return result


def _player_sample(player: int, sample: Record) -> Record:
    fields = ("time_ms", "event", "position", "event_type", "resource_side", "tick")
    return {"player": player, **{key: sample[key] for key in fields if key in sample}}


def _mark_deaths(pull: Record, casts: dict[int, list[Record]],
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


def _damage_receipts(casts: dict[int, list[Record]], anchor_event: int, stop: int) -> dict[int, list[Record]]:
    """Keep actual target measurements at application time on the same mechanic timeline."""
    receipts: dict[int, list[Record]] = defaultdict(list)
    for at, group in casts.items():
        for cast in primary_casts(group, anchor_event):
            for hit in cast["hits"]:
                when = hit.get("time_ms")
                if when is not None and at <= when <= stop and hit.get("position") is not None:
                    fields = ("player", "event", "time_ms", "amount", "position", "conflicting_position_events", "death_event")
                    receipts[when].append({**{k: hit[k] for k in fields if k in hit},
                                           "cast_event": cast["event"], "cast_time_ms": at,
                                           **{k: cast[k] for k in ("ability", "name", "source", "instance")}})
    return receipts


def map_frames(pull: Record, episode: Record, anchor: Record, onset: int, speed: float,
               last_supported: int) -> list[Record]:
    carriers = episode["carriers"]
    last = max((c["removal_ms"] for c in carriers if c["removal_ms"] is not None and not c["excluded"]),
               default=last_supported)
    # The tail allows a positioned wave to finish damaging its targets. A new
    # status cohort ends the current occurrence, even inside that time window.
    stop = last + CONTEXT_MS
    for other in pull.get("radial_episodes", []):
        if other["status"] == episode["status"] and other["time_ms"] > last:
            stop = min(stop, other["time_ms"] - 1)
    casts = _cast_frames(pull, episode, anchor, last, stop)
    if casts is None:
        return []
    removals: dict[int, list[int]] = defaultdict(list)
    for carrier in carriers:
        at = carrier["removal_ms"]
        if at is not None and anchor["time_ms"] <= at <= last and carrier["removal_event"] is not None:
            removals[at].append(carrier["removal_event"])
    zeros = pull.get("map_zero_hp", [])
    losses: dict[int, list[Record]] = defaultdict(list)
    for interval in [*pull.get("map_deaths", []), *zeros]:
        losses[interval["player"]].append(interval)
    preceding_zero = {(z["player"], z["end_ms"]): z for z in zeros if z["end_ms"] is not None}
    death_onsets, lethal_hits = _mark_deaths(pull, casts, preceding_zero)
    tracks = _map_tracks(pull, carriers, losses)
    health_tracks = pull.get("map_health", {})
    receipts = _damage_receipts(casts, anchor["event"], stop)
    outcomes = hit_health_outcomes(pull, casts, carriers, lethal_hits, anchor["time_ms"], stop)
    times = {anchor["time_ms"], *removals, *casts, *receipts, *outcomes}
    if anchor["time_ms"] <= onset <= last_supported:
        times.add(onset)
    last_frame = max(times)
    times.update(z["time_ms"] for z in zeros if anchor["time_ms"] <= z["time_ms"] <= last_frame)
    times.update(at for at in death_onsets if anchor["time_ms"] <= at <= last_frame)
    frames = []
    for at in sorted(times):
        players = []
        health = []
        health_last_known = []
        next_positions = []
        dead_positions = []
        zero_hp = []
        for player, track in tracks.items():
            interval = next((d for d in losses[player] if d["time_ms"] <= at and
                             (d["end_ms"] is None or at < d["end_ms"])), None)
            readings = health_tracks.get(str(player), [])
            index = bisect_right(readings, at, key=itemgetter("time_ms"))
            reading = display_health(readings[index - 1]) if index else None
            if reading is not None and (interval is None or reading["hp"] == 0):
                destination = health_last_known if "unavailable_ms" in reading else health
                destination.append({"player": player, **reading})
            if interval is not None:
                # Only a measured zero or a confirmed death can produce a cross.
                # The coordinate freezes at the first zero, including after confirmation.
                if interval.get("kind") == "zero_hp":
                    zero_hp.append({k: interval[k] for k in ("player", "time_ms", "event")})
                    loss = interval
                    marker = {"zero_event": interval["event"], "zero_ms": interval["time_ms"]}
                else:
                    loss = preceding_zero.get((player, interval["time_ms"]), interval)
                    marker = {"death_event": interval.get("event"), "death_ms": interval["time_ms"]}
                if sample := loss.get("last_position"):
                    dead_positions.append({**_player_sample(player, sample), **marker})
                continue
            before = bisect_right(track, at, key=itemgetter("time_ms"))
            if before and "position" in (sample := track[before - 1]) and not sample.get("terminal"):
                players.append(_player_sample(player, sample))
                if sample["time_ms"] < at and before < len(track):
                    # Use the immediately adjacent packet. A conflict or life
                    # boundary invalidates a bracket, including ties at its end.
                    end = bisect_right(track, track[before]["time_ms"], lo=before, key=itemgetter("time_ms"))
                    after = track[end - 1]
                    if "position" in after and after["time_ms"] <= stop:
                        next_positions.append(_player_sample(player, after))
        radius = (at - onset) * speed / 1000 if onset <= at <= last_supported else None
        frames.append({"time_ms": at, "radius": radius, "players": players, "health": health,
                       "health_last_known": health_last_known,
                       "dead_positions": dead_positions, "zero_hp": zero_hp, "deaths": death_onsets.get(at, []),
                       "next_positions": next_positions, "casts": casts.get(at, []),
                       "damage_receipts": receipts.get(at, []), "health_outcomes": outcomes.get(at, []),
                       "removals": sorted(removals.get(at, []))})
    return frames
