"""Find the last resolved cast by the same enemy instance before a lethal cast."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from itertools import groupby

from .cast_context import CONTEXT_MS, Record, cast_waves
from .overlap import compatible_peers


def _instance(cast: Record) -> int | None:
    instance = cast.get("instance")
    return instance if type(instance) is int and instance > 0 else None


def target_kind(pull: Record, cast: Record) -> str:
    target = cast.get("target")
    if type(target) is not int:
        return "unknown"
    if target == -1:  # FF Logs records the environment as the cast target.
        return "no_player"
    players = pull.get("players") or []
    if target in players:
        return "player"
    return "other" if target > 0 and len(players) == pull.get("party_size") else "unknown"


def positioned_waves(casts: list[Record]) -> Iterator[list[Record]]:
    waves = defaultdict(list)
    for cast in casts:
        waves[cast["time_ms"], cast["source"], cast["ability"]].append(cast)
    for group in waves.values():
        instances = {_instance(c) for c in group}
        if len(group) < 2 or None in instances or len(instances) != len(group):
            continue
        if all(c.get("position") is not None for c in group) and cast_waves(group):
            yield group


def relative_direction(previous: Record, wave: list[Record]) -> str | None:
    """Compare two sampled cast origins on the north-up map, without assuming an arena centre."""
    if len(wave) != 2:
        return None
    companion = next(c for c in wave if c["event"] != previous["event"])
    x, y = previous["position"]
    other_x, other_y = companion["position"]
    if x == other_x and y != other_y:
        return "south" if y > other_y else "north"
    if y == other_y and x != other_x:
        return "east" if x > other_x else "west"
    return None


def _neighbours(pull: Record, selected: list[Record], *, following: bool) -> dict[int, Record | None]:
    """An absent key is ambiguous. A None value is a fully observed window without a cast."""
    requested: dict[tuple[int, int], set[int]] = defaultdict(set)
    for cast in selected:
        instance = _instance(cast)
        if instance is not None and type(cast["source"]) is int and cast["source"] > 0:
            requested[cast["source"], instance].add(cast["event"])
    by_source: dict[int, list[Record]] = defaultdict(list)
    for cast in pull.get("resolved_casts", []):
        by_source[cast["source"]].append(cast)
    matches = {}
    for (source, instance), wanted in requested.items():
        # A cast with missing instance identity can interrupt any track for this source.
        rows = [c for c in by_source[source] if _instance(c) in (None, instance)]
        rows.sort(key=lambda c: c["time_ms"], reverse=following)
        nearest_time, nearest_cast = None, None
        for at, simultaneous in groupby(rows, key=lambda c: c["time_ms"]):
            first = next(simultaneous)
            current = first if _instance(first) == instance and next(simultaneous, None) is None else None
            if current is not None and current["event"] in wanted:
                if nearest_time is not None and abs(at - nearest_time) <= CONTEXT_MS:
                    if nearest_cast is not None:
                        matches[current["event"]] = nearest_cast
                elif following and at + CONTEXT_MS <= pull["duration_ms"]:
                    matches[current["event"]] = None
            nearest_time, nearest_cast = at, current
    return matches


def comparison_casts(pull: Record, waves: list[list[Record]] | None = None) -> list[Record]:
    """Index paired casts and their immediately following action for use on other pulls."""
    if waves is None:
        waves = list(positioned_waves(pull.get("resolved_casts", [])))
    paired = [cast for group in waves for cast in group
              if not cast.get("roster_evidence") and target_kind(pull, cast) in ("no_player", "player")]
    sizes = {c["event"]: len(wave) for wave in waves for c in wave}
    mixed_pairs = set()
    for wave in waves:
        if len(wave) == 2 and not any(c.get("roster_evidence") for c in wave):
            if any(target_kind(pull, c) == "player" for c in wave):
                mixed_pairs.update(c["event"] for c in wave)
    if not paired:
        return []
    following = _neighbours(pull, paired, following=True)
    records = []
    for cast in paired:
        if cast["event"] not in following:
            continue
        after = following[cast["event"]]
        # A player-targeted companion and a party-wide follow-up at the empty
        # origin distinguish candidate towers from other simultaneous casts.
        row = {"source": cast["source"], "ability": cast["ability"], "event": cast["event"],
               "wave_size": sizes[cast["event"]], "target_kind": target_kind(pull, cast),
               "next_ability": after["ability"] if after else None, "next_event": after["event"] if after else None}
        if (after and not after.get("roster_evidence") and row["wave_size"] == 2
                and cast.get("target") == -1 and cast["hit_players"] == 0
                and after["ability"] != cast["ability"] and after.get("position") == cast["position"]
                and after.get("hit_players") == pull.get("party_size") == len(pull.get("players") or ())
                and after.get("hit_players", 0)):
            row["party_followup"] = True
            row["player_companion"] = cast["event"] in mixed_pairs
        records.append(row)
    return records


def _comparisons(subject: Record, previous: Record, ability: int, peers: Iterable[Record]) -> Record:
    counts = {}
    for peer in compatible_peers(subject, peers):
        for row in peer.get("comparison_casts", []):
            if (row["source"], row["ability"]) != (previous["source"], previous["ability"]):
                continue
            group = counts.setdefault(row["target_kind"], {"casts": 0, "followed": 0, "pulls": set(), "examples": []})
            matched = row["next_ability"] == ability
            group["casts"] += 1
            group["followed"] += int(matched)
            group["pulls"].add(peer["fight_id"])
            group["examples"].append({"fight_id": peer["fight_id"], "event": row["event"],
                                      "next_event": row["next_event"], "followed": matched})
    for group in counts.values():
        group["pulls"] = len(group["pulls"])
    return counts


def preceding_cast(subject: Record, cast: Record, peers: Iterable[Record]) -> Record | None:
    """Describe the preceding cast and comparable target patterns without assigning a cause."""
    previous = _neighbours(subject, [cast], following=False).get(cast["event"])
    if previous is None or previous.get("roster_evidence") or cast.get("roster_evidence"):
        return None
    point, origin = previous.get("position"), cast.get("position")
    same_position = point == origin if point is not None and origin is not None else None
    wave = next((wave for wave in positioned_waves(subject.get("resolved_casts", []))
                 if any(c["event"] == previous["event"] for c in wave)), [])
    others = [{"event": c["event"], "instance": c["instance"], "target_kind": target_kind(subject, c),
               "hit_players": c["hit_players"]} for c in wave if c["event"] != previous["event"]]
    comparisons = _comparisons(subject, previous, cast["ability"], peers) if wave else {}
    ability = previous["ability"]
    name = subject.get("abilities", {}).get(str(ability), {}).get("name") or previous.get("name") or f"Ability {ability}"
    numbers = {cast["event"]}
    for source_cast in wave or [previous]:
        numbers.add(source_cast["event"])
        numbers.update(event for _, event in source_cast.get("hits", []))
    evidence = [f'{subject["report_code"]}/fight {subject["fight_id"]}/event {n}' for n in sorted(numbers)]
    return {"time_ms": previous["time_ms"], "event": previous["event"], "source": previous["source"],
            "instance": previous["instance"], "ability": ability, "name": name, "same_position": same_position,
            "target_kind": target_kind(subject, previous), "hit_players": previous["hit_players"],
            "companions": others, "relative_to_companion": relative_direction(previous, wave),
            "comparisons": comparisons, "evidence": evidence}
