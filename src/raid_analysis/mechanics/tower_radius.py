"""Test whether a shared radius could separate selected players from other live players."""

from collections import defaultdict
from math import dist
from typing import Any

from .cast_positions import CastPosition

Record = dict[str, Any]
Family = tuple[int, int]


def tower_radius_samples(families: dict[Family, list[list[Record]]], players: set[int],
                         snapshots: dict[int, list[CastPosition]]) -> list[Record]:
    """Record each positioned player once per original paired cast, including the occupied companion."""
    samples = []
    for (source, ability), pairs in families.items():
        for pair in pairs:
            for cast in pair:
                target = cast["target"]
                hits = defaultdict(list)
                for player, event in cast["hits"]:
                    hits[player].append(event)
                if target not in players and not (target == -1 and (cast["hit_players"] == 0 or hits)):
                    continue
                row = {"source": source, "ability": ability, "cast_event": cast["event"],
                       "time_ms": cast["time_ms"], "origin": cast["position"], "selected_player": target,
                       "selected": [], "unselected": []}
                # A different recipient may reflect redirected damage or a multi-target effect.
                # Preserve that discrepancy even if the player has no usable coordinates.
                extra_hits = [[player, event] for player, events in hits.items() if player != target for event in events]
                if extra_hits:
                    row["other_hits"] = extra_hits
                unresolved = {p for p, _ in cast.get("unresolved_recipients", ())}
                coverage = cast["hit_players"] is not None or (target in players and bool(unresolved))
                for reading in snapshots.get(cast["event"], ()):
                    selected = reading.player == target
                    if reading.player not in players:
                        continue
                    if not selected and (not coverage or reading.player in hits or reading.player in unresolved):
                        continue
                    if reading.exact_events and reading.live_at_cast:
                        basis, refs = "exact", reading.exact_events
                    elif not selected and reading.bracket_events and reading.live_at_bracket:
                        basis, refs = "stationary", reading.bracket_events
                    else:
                        continue
                    sample = {"player": reading.player, "position": list(reading.point), "basis": basis,
                              "position_events": list(dict.fromkeys(refs)), "hit_events": hits.get(reading.player, [])}
                    row["selected" if selected else "unselected"].append(sample)
                if row["selected"] or row["unselected"] or extra_hits:
                    samples.append(row)
    return samples


def tower_radius_estimate(family: Family, pulls: list[Record]) -> Record:
    """Check all compatible pulls, including the map's own casts, against the same selection hypothesis."""
    selected, unselected, other_hits = [], [], []
    folds = defaultdict(lambda: ([], []))
    for pull in pulls:
        for cast in pull.get("tower_radius_samples", ()):
            if (cast["source"], cast["ability"]) != family:
                continue
            origin = cast["origin"]
            ref = {"fight_id": pull["fight_id"], "cast_event": cast["cast_event"], "time_ms": cast["time_ms"],
                   "origin": origin, "selected_player": cast["selected_player"]}
            if cast.get("other_hits"):
                other_hits.append({**ref, "hits": cast["other_hits"]})
            for index, (field, group) in enumerate((("selected", selected), ("unselected", unselected))):
                for point in cast[field]:
                    radius = dist(origin, point["position"])
                    group.append({**ref, **point, "distance": radius})
                    folds[pull["fight_id"]][index].append(radius)

    witnesses = {}
    if selected:
        witnesses["selected"] = max(selected, key=lambda point: point["distance"])
    if unselected:
        witnesses["unselected"] = min(unselected, key=lambda point: point["distance"])
    lower = witnesses["selected"]["distance"] if selected else None
    upper = witnesses["unselected"]["distance"] if unselected else None
    held = {"pulls": 0, "decisive_selected": 0, "decisive_unselected": 0, "ambiguous": 0, "errors": 0}
    # Train on all but one pull. A held-out point inside the open gap cannot
    # discriminate between radii still consistent with the training pulls.
    for fight, (ins, outs) in folds.items():
        training = [groups for other, groups in folds.items() if other != fight]
        inside = max((max(values) for values, _ in training if values), default=None)
        outside = min((min(values) for _, values in training if values), default=None)
        if inside is None or outside is None or inside >= outside:
            continue
        held["pulls"] += 1
        held["decisive_selected"] += sum(r <= inside for r in ins)
        held["decisive_unselected"] += sum(r >= outside for r in outs)
        held["errors"] += sum(r >= outside for r in ins) + sum(r <= inside for r in outs)
        held["ambiguous"] += sum(inside < r < outside for r in (*ins, *outs))

    status, reason = "limited", "insufficient_positions"
    if lower is not None and upper is not None and lower >= upper:
        status, reason = "contradicted", "overlapping_distances"
    elif other_hits:
        reason = "additional_recipients"
    elif (sum(bool(ins) for ins, _ in folds.values()) >= 2 and sum(bool(outs) for _, outs in folds.values()) >= 2
          and held["decisive_selected"] and held["decisive_unselected"] and not held["errors"]):
        status, reason = "conditional", "repeated_separation"
    return {"status": status, "reason": reason, "lower": lower, "upper": upper, "selected_count": len(selected),
            "unselected_count": len(unselected), "pull_count": len(folds), "witnesses": witnesses,
            "other_hits": other_hits, "holdout": held}
