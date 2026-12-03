"""Map paired cast origins where an empty origin is followed by a party-wide hit."""

from collections import defaultdict
from collections.abc import Iterable
from operator import itemgetter
from typing import Any

from .cast_context import CONTEXT_MS
from .cast_predecessor import comparison_casts, positioned_waves, relative_direction, target_kind
from .map_health import hit_health_outcomes
from .map_party import MapParty, map_hit, mark_deaths
from .overlap import compatible_peers
from .tower_radius import tower_radius_estimate

Record = dict[str, Any]
Family = tuple[int, int]


def paired_tower_candidates(casts: list[Record]) -> dict[Family, list[list[Record]]]:
    families: dict[Family, list[list[Record]]] = defaultdict(list)
    for group in positioned_waves(casts):
        if not any(c.get("roster_evidence") for c in group):
            first = group[0]
            families[first["source"], first["ability"]].append(sorted(group, key=itemgetter("event")))
    # A larger wave can arrive in smaller timestamp groups. Its presence makes
    # a two-tower interpretation of this cast family ambiguous.
    return {key: waves for key, waves in families.items() if all(len(group) == 2 for group in waves)}


def tower_frame_times(casts: list[Record], players: set[int], families: dict[Family, list[list[Record]]]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Retain positions at candidate casts and HP at their original damage applications."""
    snapshots = []
    for (source, ability), pairs in families.items():
        empty: dict[tuple[int, tuple], list[int]] = defaultdict(list)
        for wave in pairs:
            snapshots.extend(wave)
            for c in wave:
                if c.get("target") == -1 and c.get("hit_players") == 0:
                    empty[c["instance"], tuple(c["position"])].append(c["time_ms"])
        for c in casts:
            if (c["source"] == source and c["ability"] != ability and c.get("position")
                    and c.get("hit_players") == len(players) and
                    any(0 < c["time_ms"] - at <= CONTEXT_MS
                        for at in empty.get((c["instance"], tuple(c["position"])), ()))):
                snapshots.append(c)
    times = {c["time_ms"] for c in snapshots}
    hits = {at for c in snapshots for at in c.get("hit_times_ms", {}).values()}
    return tuple(sorted(times)), tuple(sorted(times | hits))


def _recognised_families(pull: Record, local: list[Record], peers: list[Record]) -> dict[Family, list[Record]]:
    """Repeated empty-branch follow-ups and targeted controls must each span distinct pulls."""
    grouped: dict[Family, list[tuple[int, Record]]] = defaultdict(list)
    for record in [*peers, {"fight_id": pull["fight_id"], "comparison_casts": local}]:
        for row in record.get("comparison_casts", []):
            grouped[row["source"], row["ability"]].append((record["fight_id"], row))
    recognised = {}
    for key, group in grouped.items():
        if any(row.get("wave_size") != 2 for _, row in group):
            continue
        follows = {row["next_ability"] for _, row in group if row.get("party_followup") and row.get("player_companion")}
        if len(follows) != 1:
            continue
        follow, = follows
        examples: dict[str, dict[int, Record]] = {"player": {}, "no_player": {}}
        for fight, row in group:
            branch = row["target_kind"]
            if (row["next_ability"] == follow) != (branch == "no_player"):
                break
            if branch == "player" or row.get("party_followup") and row.get("player_companion"):
                examples[branch].setdefault(fight, {**row, "fight_id": fight})
        else:
            if all(len(by_fight) >= 2 for by_fight in examples.values()):
                recognised[key] = [r for by_fight in examples.values() for r in list(by_fight.values())[:2]]
    return recognised


def _map_cast(pull: Record, cast: Record, conflicts: dict[tuple[int, int], list[int]]) -> Record:
    ability = cast["ability"]
    return {**{k: cast.get(k) for k in ("time_ms", "event", "source", "instance", "ability", "position",
                                         "target", "hit_players")},
            "name": pull.get("abilities", {}).get(str(ability), {}).get("name") or f"Ability {ability}",
            "target_kind": target_kind(pull, cast),
            "hits": [map_hit(cast, p, n, conflicts) for p, n in cast.get("hits", [])]}


def tower_maps(pull: Record, peers: Iterable[Record], closing: Record | None) -> list[Record]:
    """Each frame uses this pull's observations, including on a clear with a matching cast family."""
    if not pull.get("classified_roster") or not pull.get("party_size") or len(pull.get("players") or ()) != pull["party_size"]:
        return []
    families = paired_tower_candidates(pull.get("resolved_casts", []))
    if not families:
        return []
    local = comparison_casts(pull)
    compatible = compatible_peers(pull, peers)
    recognised = _recognised_families(pull, local, compatible)
    larger = {(wave["source"], wave["ability"]) for peer in compatible for wave in peer.get("larger_waves", [])}
    links = {r["event"]: r["next_event"] for r in local if r.get("party_followup")}
    selected = set(recognised)
    predecessor = (closing or {}).get("preceding") or {}
    if (closing and closing.get("missed_target") and predecessor.get("event") in links
            and links[predecessor["event"]] == closing["event"]):
        selected.add((predecessor["source"], predecessor["ability"]))
    candidates = (families.keys() & selected) - larger
    if not candidates:
        return []

    casts = {c["event"]: c for c in pull["resolved_casts"]}
    party = MapParty(pull, [])
    conflicts = {(int(player), s["time_ms"]): s["events"]
                 for player, track in pull.get("map_positions", {}).items() for s in track if "events" in s}
    maps = []
    for key in sorted(candidates):
        pairs = sorted(families[key], key=lambda wave: wave[0]["time_ms"])
        frames = []
        anchor = None
        for pair in pairs:
            towers = [{**_map_cast(pull, c, conflicts), "direction": relative_direction(c, pair)} for c in pair]
            at = towers[0]["time_ms"]
            frames.append({"kind": "towers", "time_ms": at, "towers": towers, "casts": towers})
            followups: dict[int, list[Record]] = defaultdict(list)
            for tower in towers:
                if tower["event"] == predecessor.get("event"):
                    anchor = tower
                if tower["event"] in links:
                    follow = _map_cast(pull, casts[links[tower["event"]]], conflicts)
                    followups[follow["time_ms"]].append(follow)
            frames.extend({"kind": "followup", "time_ms": time, "towers": towers, "casts": group}
                          for time, group in followups.items())
        frames.sort(key=itemgetter("time_ms"))
        anchor = anchor or frames[0]["towers"][0]
        cast_frames: dict[int, list[Record]] = defaultdict(list)
        for frame in frames:
            cast_frames[frame["time_ms"]].extend(frame["casts"])
        onsets, lethal = mark_deaths(pull, cast_frames, party.preceding_zero)
        last_hit = max((hit["time_ms"] for cs in cast_frames.values() for c in cs for hit in c["hits"]
                        if hit.get("time_ms") is not None), default=frames[-1]["time_ms"])
        outcomes = hit_health_outcomes(pull, cast_frames, [], lethal, frames[0]["time_ms"],
                                      max(frames[-1]["time_ms"], last_hit))
        for frame in frames:
            at = frame["time_ms"]
            if boss := pull.get("map_boss", {}).get(str(at)):
                frame["boss"] = boss
            events = {c["event"] for c in frame["casts"]}
            frame.update(party.at(at, at + CONTEXT_MS), deaths=onsets.get(at, []),
                         health_outcomes=[h for h in outcomes.get(at, []) if h["cast_event"] in events])
        maps.append({**{k: anchor[k] for k in ("source", "ability", "name")}, "anchor": anchor,
                     "comparison_evidence": recognised.get(key, []), "map_frames": frames,
                     "radius_estimate": tower_radius_estimate(key, [pull, *compatible])})
    return maps
