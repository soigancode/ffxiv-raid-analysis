"""Replay directional volleys and paired areas, with avoidability tested on living clear parties."""

from collections import defaultdict
from collections.abc import Iterable
from operator import itemgetter
from typing import Any

from .cast_avoidance import live_party, survival_sources
from .cast_context import CONTEXT_MS
from .directional_shapes import directional_shapes, directional_waves
from .map_health import hit_health_outcomes
from .map_party import MapParty, map_cast, mark_deaths
from .overlap import compatible_peers
from .radial_cast_shapes import radial_pairs, radial_shapes

Record = dict[str, Any]
Wave = list[Record]


def _signature(wave: Wave) -> list[list[int]]:
    return sorted([cast["source"], cast["ability"]] for cast in wave)


def _series_key(wave: Wave, abilities: Record) -> tuple:
    first = wave[0]
    if len(wave) > 2:
        # A first volley can use another ID for the same named attack. The
        # geometry fit and clear comparison retain each wave's original IDs.
        name = abilities.get(str(first["ability"]), {}).get("name") or first["ability"]
        return "volley", first["source"], name, len(wave), tuple(first["position"])
    return "pair", *map(tuple, _signature(wave))


def area_sequences(casts: list[Record], abilities: Record) -> list[list[Wave]]:
    """Keep neighbouring volleys together until a different family fires or the context ends."""
    waves = [*directional_waves(casts), *radial_pairs(casts)]
    sequences: list[list[Wave]] = []
    for wave in sorted(waves, key=lambda group: (group[0]["time_ms"], group[0]["event"])):
        if (not sequences or _series_key(wave, abilities) != _series_key(sequences[-1][-1], abilities)
                or wave[0]["time_ms"] - sequences[-1][-1][-1]["time_ms"] > CONTEXT_MS):
            sequences.append([])
        sequences[-1].append(wave)
    return sequences


def _occurrences(casts: list[Record], sequences: list[list[Wave]]) -> list[Record]:
    """Keep ambiguous original casts in the comparison even if they had too little geometry to map."""
    grouped = {c["event"] for sequence in sequences for wave in sequence for c in wave}
    uncertain: dict[tuple[int, int], list[int]] = defaultdict(list)
    for cast in casts:
        # A cast can appear on the map with a source identified by another pull.
        # Use the original hostile roster on both sides for an avoidability witness.
        if cast["event"] not in grouped or cast.get("roster_evidence"):
            uncertain[cast["source"], cast["ability"]].append(cast["time_ms"])
    result = []
    for sequence in sequences:
        starts = [wave[0]["time_ms"] for wave in sequence]
        families = {(c["source"], c["ability"]) for wave in sequence for c in wave}
        first, last = starts[0] - CONTEXT_MS, sequence[-1][-1]["time_ms"] + CONTEXT_MS
        nearby = any(first <= at <= last for family in families for at in uncertain[family])
        result.append({"signature": [_signature(wave) for wave in sequence], "starts": starts, "ambiguous": nearby})
    return result


def comparison_sequences(pull: Record) -> list[Record]:
    """Index every candidate on a clear before inspecting its outcomes for a clean comparison."""
    if (pull.get("outcome") != "clear" or not pull.get("classified_roster") or not pull.get("players")
            or len(pull["players"]) != pull.get("party_size")):
        return []
    controls = []
    casts = pull.get("resolved_casts", [])
    sequences = area_sequences(casts, pull.get("abilities", {}))
    for sequence, occurrence in zip(sequences, _occurrences(casts, sequences)):
        waves = []
        for wave in sequence:
            control: Record = {}
            if all(c.get("hit_players") == 0 and not c["hits"] and type(c.get("packet")) is int for c in wave):
                if live := live_party(pull, wave[0]["time_ms"]):
                    until, refs = live
                    if until >= wave[-1]["time_ms"]:
                        control.update(until_ms=until, end_ms=wave[-1]["time_ms"],
                                       events=[*(c["event"] for c in wave), *refs])
            waves.append(control)
        controls.append({**occurrence, "waves": waves})
    return controls


def _matches(first: Record, second: Record) -> bool:
    return (first["signature"] == second["signature"] and len(first["starts"]) == len(second["starts"])
            and all(abs(a - b) <= CONTEXT_MS for a, b in zip(first["starts"], second["starts"])))


def _matched_clears(occurrence: Record, local: list[Record], peers: list[Record]) -> list[tuple[Record, Record]]:
    matches = []
    if occurrence["ambiguous"]:
        return matches
    for peer in peers:
        if peer.get("outcome") != "clear":
            continue
        candidates = [s for s in peer.get("area_controls", []) if _matches(occurrence, s)]
        if (len(candidates) == 1 and not candidates[0].get("ambiguous", True)
                and sum(_matches(entry, candidates[0]) for entry in local) == 1):
            matches.append((peer, candidates[0]))
    return matches


def _avoidance(pull: Record, wave: Wave, controls: list[tuple[Record, Record]], slot: int) -> None:
    # A volley can span several original cast times. Wait through the subject's
    # application delay before treating a living, unhit control party as a witness.
    if not all(c["hit_players"] == len({h["player"] for h in c["hits"]}) for c in wave):
        return
    for cast in wave:
        for hit in cast["hits"]:
            if (hit.get("amount") or 0) <= 0 or hit.get("time_ms") is None:
                continue
            for peer, occurrence in controls:
                control = occurrence["waves"][slot]
                delay = hit["time_ms"] - cast["time_ms"]
                if "end_ms" not in control or control["until_ms"] < control["end_ms"] + delay:
                    continue
                witness = f'{peer["report_code"]}/fight {peer["fight_id"]}/event '
                subject = f'{pull["report_code"]}/fight {pull["fight_id"]}/event '
                hit["avoidable_evidence"] = [subject + str(cast["event"]), subject + str(hit["event"]),
                                             *(witness + str(number) for number in control["events"])]
                break


def _map_sequence(pull: Record, sequence: list[Wave], party: MapParty, conflicts: dict,
                  shapes: dict[int, Record], controls: list[tuple[Record, Record]]) -> Record:
    frames = []
    by_time: dict[int, list[Record]] = defaultdict(list)
    for slot, wave in enumerate(sequence):
        casts = [map_cast(pull, cast, conflicts) for cast in wave]
        for cast in casts:
            by_time[cast["time_ms"]].append(cast)
            cast["shape"] = shapes.get(cast["event"])
        _avoidance(pull, casts, controls, slot)
        snapshot = next((c for c in casts if c["hits"]), casts[0])
        at = snapshot["time_ms"]
        frame = {"time_ms": at, "casts": casts, **party.at(at, at + CONTEXT_MS)}
        # One party clock labels the wave. Keep the actual position brackets for
        # the other cast times so each emitter can check its own recipients.
        other_positions = {}
        for other in sorted({c["time_ms"] for c in casts} - {at}):
            state = party.at(other, other + CONTEXT_MS)
            other_positions[str(other)] = {
                key: state[key] for key in ("players", "next_positions", "position_conflicts", "dead_players")
            }
        if other_positions:
            frame["cast_positions"] = other_positions
        if boss := pull.get("map_boss", {}).get(str(at)):
            frame["boss"] = boss
        frames.append(frame)
    onsets, lethal = mark_deaths(pull, by_time, party.preceding_zero)
    finish = max([max(by_time), *(h["time_ms"] for cs in by_time.values() for c in cs for h in c["hits"]
                                  if h["time_ms"] is not None)])
    outcomes = hit_health_outcomes(pull, by_time, [], lethal, min(by_time), finish)
    for frame in frames:
        frame["deaths"] = onsets.get(frame["time_ms"], [])
        frame["health_outcomes"] = [o for c in frame["casts"] for o in outcomes.get(c["time_ms"], [])
                                    if o["cast_event"] == c["event"]]
        applied = {o["hit_event"]: o for o in frame["health_outcomes"]}
        for cast in frame["casts"]:
            for hit in cast["hits"]:
                track = pull.get("map_health", {}).get(str(hit["player"]), [])
                if refs := survival_sources(hit, applied.get(hit["event"]), track):
                    hit["survived"] = True
                    hit["survival_events"] = refs
    anchor = frames[0]["casts"][0]
    names = dict.fromkeys(c["name"] for c in frames[0]["casts"])
    return {"name": " / ".join(names), "anchor": anchor, "map_frames": frames}


def area_maps(pull: Record, candidates: Iterable[Record]) -> list[Record]:
    """Replay occurrences with recorded recipients and retain unknown shapes at their original cast centres."""
    if not pull.get("classified_roster") or not pull.get("players") or len(pull["players"]) != pull.get("party_size"):
        return []
    casts = pull.get("resolved_casts", [])
    sequences = area_sequences(casts, pull.get("abilities", {}))
    occurrences = _occurrences(casts, sequences)
    selected = [(s, o) for s, o in zip(sequences, occurrences) if any(c["hits"] for wave in s for c in wave)]
    if not selected:
        return []
    peers = compatible_peers(pull, candidates)
    sources = [pull, *peers]
    shapes = {**directional_shapes(casts, sources, sequences), **radial_shapes(casts, sources)}
    party = MapParty(pull, [])
    conflicts = {(int(player), s["time_ms"]): s["events"]
                 for player, track in pull.get("map_positions", {}).items() for s in track if "events" in s}
    return [_map_sequence(pull, seq, party, conflicts, shapes, _matched_clears(o, occurrences, peers))
            for seq, o in selected]


def opening_avoidable_losses(maps: list[Record], closing: list[Record]) -> list[Record]:
    """Only lead the callout with avoidable deaths that actually opened the final loss sequence."""
    lethal = {h["death_event"]: {"name": c["name"], "player": h["player"], "time_ms": h["time_ms"],
                                 "event": h["event"], "death_event": h["death_event"]}
              for finding in maps for f in finding["map_frames"] for c in f["casts"] for h in c["hits"]
              if h.get("avoidable_evidence") and h.get("death_event") is not None}
    leading = []
    for death in closing:
        if death["event"] not in lethal:
            break
        leading.append({**lethal[death["event"]], "death_ms": death["time_ms"]})
    return sorted(leading, key=itemgetter("time_ms", "event"))
