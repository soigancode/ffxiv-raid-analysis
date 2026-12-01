"""Measure where packet-confirmed damage was seen around a positioned caster."""

from collections import defaultdict
from collections.abc import Iterable
from math import hypot
from typing import Any

from .cast_context import Row, primary_casts, surrounds_origin
from .cast_positions import STATIONARY_WINDOW_MS, cast_positions
from .overlap import compatible_peers
from .radial_evidence import Position

Record = dict[str, Any]


def cast_reach_samples(rows: list[Row], positions: dict[int, list[Position]], casts: list[Record],
                       health: dict[int, list[Record]], deaths: list[Record]) -> tuple[list[Record], list[Record], list[Record]]:
    """Compare recorded cast recipients with positioned live non-recipients at the same timestamp."""
    positive = {n for _, n, e in rows if e["type"] == "damage" and (e.get("amount") or 0) > 0}
    lethal = {n for _, n, e in rows if n in positive and (e.get("overkill") or 0) > 0}
    source_points = defaultdict(set)
    times = set()
    for cast in casts:
        if cast["position"] is not None:
            at = cast["time_ms"]
            source_points[cast["source"], cast["instance"], at].add(tuple(cast["position"]))
            if cast["hit_players"] is not None or cast["hits"]:
                times.add(at)
    if not times:
        return [], [], []
    readings = cast_positions(times, positions, health, deaths, lethal)
    hits, misses, stationary = [], [], []
    for cast in casts:
        at = cast["time_ms"]
        origins = source_points.get((cast["source"], cast["instance"], at))
        if cast["position"] is None or not origins or len(origins) != 1:
            continue
        target_events: dict[int, list[int]] = defaultdict(list)
        for player, number in cast["hits"]:
            target_events[player].append(number)
        cx, cy = cast["position"]
        for reading in readings[at]:
            damage = target_events.get(reading.player, [])
            if damage and (len(damage) != 1 or damage[0] not in positive):
                continue
            if not damage and cast["hit_players"] is None:
                # A calculated target without applied damage can still have
                # been inside. Other verified recipients retain their evidence.
                continue
            x, y = reading.point
            base = {"source": cast["source"], "ability": cast["ability"], "offset": [x - cx, y - cy]}
            if reading.exact_events and (damage or reading.live_at_cast):
                refs = [cast["event"], *reading.exact_events, *damage]
                (hits if damage else misses).append({**base, "events": list(dict.fromkeys(refs))})
            if reading.bracket_events and (damage or reading.live_at_bracket):
                refs = [cast["event"], *reading.bracket_events, *damage]
                stationary.append({**base, "hit": bool(damage), "events": list(dict.fromkeys(refs))})
    return hits, misses, stationary


def _refs(peer: Record, sample: Record) -> list[str]:
    return [f'{peer["report_code"]}/fight {peer["fight_id"]}/event {n}' for n in sample["events"]]


def _stationary_bounds(samples: list[tuple[Record, Record]]) -> Record | None:
    """Test a closed disk against independently timed equal-position brackets on other pulls."""
    hits = [(hypot(*sample["offset"]), peer, sample) for peer, sample in samples if sample["hit"]]
    misses = [(hypot(*sample["offset"]), peer, sample) for peer, sample in samples if not sample["hit"]]
    if not hits or not misses:
        return None
    lower, hit_peer, hit = max(hits, key=lambda row: row[0])
    upper, miss_peer, miss = min(misses, key=lambda row: row[0])
    hit_pulls = {peer["start_epoch_ms"] for _, peer, _ in hits}
    miss_pulls = {peer["start_epoch_ms"] for _, peer, _ in misses}
    surrounding_hits = surrounds_origin(sample["offset"] for _, _, sample in hits)
    surrounding_misses = surrounds_origin(sample["offset"] for _, _, sample in misses)
    tests = errors = ambiguous = midpoint_errors = decisive_hits = decisive_misses = 0
    for fold in hit_pulls | miss_pulls:
        train_hits = [r for r, p, _ in hits if p["start_epoch_ms"] != fold]
        train_misses = [r for r, p, _ in misses if p["start_epoch_ms"] != fold]
        if not train_hits or not train_misses:
            continue
        inside, outside = max(train_hits), min(train_misses)
        if inside >= outside:
            continue
        midpoint = (inside + outside) / 2
        for radius, peer, sample in (*hits, *misses):
            if peer["start_epoch_ms"] != fold:
                continue
            tests += 1
            if inside < radius < outside:
                ambiguous += 1
            elif (radius <= inside) != sample["hit"]:
                errors += 1
            elif sample["hit"]:
                decisive_hits += 1
            else:
                decisive_misses += 1
            midpoint_errors += (radius <= midpoint) != sample["hit"]
    repeatable = (lower < upper and min(len(hit_pulls), len(miss_pulls)) >= 2 and
                  errors == 0 and min(decisive_hits, decisive_misses) > 0 and surrounding_misses)
    if lower >= upper:
        status = "contradicted"
    elif repeatable and surrounding_hits:
        status = "supported"
    else:
        status = "limited"
    return {"lower": lower, "upper": upper, "window_ms": STATIONARY_WINDOW_MS, "status": status,
            "repeatable": repeatable, "hit_count": len(hits), "miss_count": len(misses),
            "hit_pulls": len(hit_pulls), "miss_pulls": len(miss_pulls),
            "surrounding_hits": surrounding_hits, "surrounding_misses": surrounding_misses,
            "holdout_tests": tests, "holdout_errors": errors, "holdout_ambiguous": ambiguous,
            "holdout_decisive_hits": decisive_hits, "holdout_decisive_misses": decisive_misses,
            "midpoint_errors": midpoint_errors, "evidence": list(dict.fromkeys([*_refs(hit_peer, hit),
                                                                                *_refs(miss_peer, miss)]))}


def attach_cast_reaches(findings: list[Record], subject: Record, peers: Iterable[Record]) -> None:
    """Map observed reach to the anchor and simultaneous waves, leaving other casts alone."""
    marked: dict[tuple[int, int], list[tuple[Record, Record]]] = defaultdict(list)
    for finding in findings:
        for frame in finding["map_frames"]:
            for cast in primary_casts(frame["casts"], finding["anchor"]["event"]):
                marked[cast["source"], cast["ability"]].append((finding, cast))
    if not marked:
        return
    hit_samples: dict[tuple[int, int], list[tuple[Record, Record]]] = defaultdict(list)
    miss_samples: dict[tuple[int, int], list[tuple[Record, Record]]] = defaultdict(list)
    stationary: dict[tuple[int, int], list[tuple[Record, Record]]] = defaultdict(list)
    for peer in compatible_peers(subject, peers):
        for field, groups in (("cast_hit_samples", hit_samples), ("cast_miss_samples", miss_samples),
                              ("cast_stationary_samples", stationary)):
            for sample in peer.get(field, []):
                key = sample["source"], sample["ability"]
                if key in marked:
                    groups[key].append((peer, sample))

    for key in marked:
        hits = hit_samples[key]
        pulls = {p["start_epoch_ms"] for p, _ in hits}
        direct_supported = len(pulls) >= 2 and surrounds_origin(h["offset"] for _, h in hits)
        bounds = _stationary_bounds(stationary[key])
        if not direct_supported and (bounds is None or bounds["status"] != "supported"):
            continue
        hit_refs = []
        reach = None
        if hits:
            peer, furthest = max(hits, key=lambda pair: hypot(*pair[1]["offset"]))
            reach = hypot(*furthest["offset"])
            hit_refs = _refs(peer, furthest)
        misses = miss_samples[key]
        miss_refs = []
        nearest = None
        if misses:
            miss_peer, closest = min(misses, key=lambda pair: hypot(*pair[1]["offset"]))
            nearest = hypot(*closest["offset"])
            miss_refs = _refs(miss_peer, closest)
        conflicts = sum(hypot(*sample["offset"]) <= reach for _, sample in misses) if reach is not None else 0
        status = "contradicted" if conflicts else "bounded" if misses else "hits_only"
        if not direct_supported and not conflicts:
            status = "insufficient"
        evidence = list(dict.fromkeys([*hit_refs, *miss_refs]))
        footprint = {"status": status, "observed_reach": reach, "nearest_miss": nearest,
                     "hit_count": len(hits), "pull_count": len(pulls), "miss_count": len(misses),
                     "conflict_count": conflicts, "hit_evidence": hit_refs, "miss_evidence": miss_refs,
                     "evidence": evidence}
        footprint.update(display_basis="exact", display_radius=reach)
        if bounds is not None:
            footprint["stationary"] = bounds
            if bounds["repeatable"]:
                footprint["display_basis"] = "stationary" if bounds["status"] == "supported" else "stationary_candidate"
                footprint["display_radius"] = (bounds["lower"] + bounds["upper"]) / 2
            evidence.extend(ref for ref in bounds["evidence"] if ref not in evidence)
        for finding, cast in marked[key]:
            cast["footprint"] = footprint
            finding["evidence"].extend(ref for ref in evidence if ref not in finding["evidence"])
