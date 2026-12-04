"""Fit circular or annular footprints to simultaneously cast attacks at separate origins."""

from collections import defaultdict
from math import atan2, hypot, pi, tau
from operator import itemgetter
from typing import Any

from .cast_context import surrounds_origin
from .cast_positions import CastPosition

Record = dict[str, Any]
Family = tuple[int, int, int]  # source actor, ability, simultaneous companion ability


def radial_pairs(casts: list[Record]) -> list[list[Record]]:
    """Find distinct attacks resolved by two positioned instances of one actor at the same instant."""
    groups: dict[tuple[int, int], list[Record]] = defaultdict(list)
    for cast in casts:
        groups[cast["time_ms"], cast["source"]].append(cast)
    pairs = []
    for _, group in sorted(groups.items()):
        if len(group) != 2:
            continue
        first, second = group
        positioned = all(c.get("instance") is not None and c.get("position") is not None for c in group)
        if (positioned and first["ability"] != second["ability"] and first["instance"] != second["instance"]
                and first["position"] != second["position"]):
            pairs.append(group)
    return pairs


def radial_samples(casts: list[Record], snapshots: dict[int, list[CastPosition]]) -> list[Record]:
    """Collect original cast-time offsets and event numbers for the active report's paired casts."""
    samples = []
    for first, second in radial_pairs(casts):
        for cast, other in ((first, second), (second, first)):
            origin = cast["position"]
            hits: dict[int, list[int]] = defaultdict(list)
            for player, event in cast["hits"]:
                hits[player].append(event)
            for reading in snapshots.get(cast["event"], ()):
                events = hits.get(reading.player, [])
                if events:
                    # Immune or fully absorbed packets still count as recipients. Only positive
                    # applications constrain the damaging area. Never use the later HP-loss position.
                    if not any((cast.get("hit_amounts", {}).get(str(n)) or 0) > 0 for n in events):
                        continue
                    refs = reading.exact_events or reading.bracket_events
                elif cast["hit_players"] is not None and reading.exact_events and reading.live_at_cast:
                    refs = reading.exact_events
                elif cast["hit_players"] is not None and reading.bracket_events and reading.live_at_bracket:
                    refs = reading.bracket_events
                else:
                    continue
                if refs:
                    x, y = reading.point
                    samples.append({"source": cast["source"], "ability": cast["ability"],
                                    "companion": other["ability"], "hit": bool(events),
                                    "offset": [x - origin[0], y - origin[1]],
                                    "events": list(dict.fromkeys([cast["event"], other["event"], *refs, *events]))})
    return samples


def _spread_controls(samples: list[Record]) -> bool:
    """Require a repeated safe centre or a safe region sampled across at least a quarter-turn."""
    if len({s["pull"] for s in samples}) < 2:
        return False
    if len({s["pull"] for s in samples if not any(s["offset"])}) >= 2:
        return True
    bearings = sorted({atan2(s["offset"][1], s["offset"][0]) for s in samples if any(s["offset"])})
    if len(bearings) < 2:
        return False
    largest_gap = max(b - a for a, b in zip(bearings, [*bearings[1:], bearings[0] + tau]))
    return tau - largest_gap >= pi / 2


def _estimate(points: list[Record]) -> Record | None:
    hits = [p for p in points if p["hit"]]
    if not hits:
        return None
    distance = itemgetter("distance")
    first_hit, last_hit = min(hits, key=distance), max(hits, key=distance)
    inner, outer = [], []
    contradictions = []
    for point in points:
        if point["hit"]:
            continue
        if point["distance"] < first_hit["distance"]:
            inner.append(point)
        elif point["distance"] > last_hit["distance"]:
            outer.append(point)
        else:
            # Preserve the measured edges, and report the evidence against a radial fit.
            contradictions.append(point)
    if (not surrounds_origin(p["offset"] for p in [*inner, *outer])
            or not _spread_controls(outer) or (inner and not _spread_controls(inner))):
        return None
    outer_safe = min(outer, key=distance)
    outer_bounds = [last_hit["distance"], outer_safe["distance"]]
    witnesses = [last_hit, outer_safe, *contradictions[:1]]
    shape: Record = {"kind": "circle", "status": "conflict" if contradictions else "estimate", "outer_bounds": outer_bounds,
                     "radius": sum(outer_bounds) / 2, "hit_samples": len(hits),
                     "hit_pulls": len({p["pull"] for p in hits}), "conflict_count": len(contradictions)}
    if inner:
        inner_safe = max(inner, key=distance)
        inner_bounds = [inner_safe["distance"], first_hit["distance"]]
        witnesses.extend((inner_safe, first_hit))
        shape.update(kind="donut", inner_bounds=inner_bounds, inner_radius=sum(inner_bounds) / 2)
    # Original observations retain every sample. Replays cite the boundary witnesses
    # and one counterexample. These references only belong to the active report.
    shape["evidence"] = list(dict.fromkeys(ref for point in witnesses for ref in point["refs"]))
    return shape


def radial_shapes(casts: list[Record], pulls: list[Record]) -> dict[int, Record]:
    """Fit estimates for local casts using the subject and its already-compatible report peers.

    The bounds bracket each edge in original coordinate units. The midpoints are for
    display. The fit tests radial separation and cannot establish angular symmetry.
    """
    families: dict[Family, list[int]] = defaultdict(list)
    for first, second in radial_pairs(casts):
        for cast, other in ((first, second), (second, first)):
            families[cast["source"], cast["ability"], other["ability"]].append(cast["event"])
    points: dict[Family, list[Record]] = defaultdict(list)
    for pull in pulls:
        for sample in pull.get("radial_samples", ()):
            family = sample["source"], sample["ability"], sample["companion"]
            if family in families:
                prefix = f'{pull["report_code"]}/fight {pull["fight_id"]}/event '
                points[family].append({"pull": pull["start_epoch_ms"], "offset": sample["offset"],
                                       "hit": sample["hit"], "distance": hypot(*sample["offset"]),
                                       "refs": [f"{prefix}{event}" for event in sample["events"]]})
    result = {}
    for family, events in families.items():
        if shape := _estimate(points[family]):
            result.update((event, shape) for event in events)
    return result
