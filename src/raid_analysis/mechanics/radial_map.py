"""Assemble dated cast origins and player samples for a fitted expanding circle."""

from collections import defaultdict
from typing import Any

from .cast_context import CONTEXT_MS, primary_casts
from .map_health import hit_health_outcomes
from .map_party import MapParty, map_hit, mark_deaths

Record = dict[str, Any]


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
                               "hits": [map_hit(cast, p, n, conflicts) for p, n in cast.get("hits", [])],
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
    party = MapParty(pull, carriers)
    death_onsets, lethal_hits = mark_deaths(pull, casts, party.preceding_zero)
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
        radius = (at - onset) * speed / 1000 if onset <= at <= last_supported else None
        frames.append({"time_ms": at, "radius": radius, **party.at(at, stop),
                       "deaths": death_onsets.get(at, []), "casts": casts.get(at, []),
                       "damage_receipts": receipts.get(at, []), "health_outcomes": outcomes.get(at, []),
                       "removals": sorted(removals.get(at, []))})
    return frames
