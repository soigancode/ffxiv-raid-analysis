"""Find recurring soakers at the corresponding tower on other pulls of one report."""

from collections import defaultdict
from math import dist

from .cast_context import CONTEXT_MS, Record


def soak_waves(pull: Record, pairs: list[list[Record]]) -> list[Record]:
    """Index original paired casts in order. A broken pair makes later ordinals uncertain."""
    paired = {(g[0]["source"], g[0]["ability"], g[0]["time_ms"]): g for g in pairs
              if len(g) == 2 and not any(c.get("roster_evidence") for c in g)}
    families = {(source, ability) for source, ability, _ in paired}
    times: dict[tuple[int, int], set[int]] = defaultdict(set)
    for cast in pull.get("resolved_casts", []):
        key = cast["source"], cast["ability"]
        if key in families:
            times[key].add(cast["time_ms"])
    samples = {s["cast_event"]: s.get("selected", []) for s in pull.get("tower_radius_samples", [])}
    waves = []
    for (source, ability), seen in times.items():
        ordered = sorted(seen)
        for i, at in enumerate(ordered):
            pair = paired.get((source, ability, at))
            if not pair:
                break
            boss = pull.get("map_boss", {}).get(str(at), {})
            readings = boss.get("samples", [])
            centre = boss.get("position")
            if (boss.get("method") == "held" or not readings
                    or any(s["position"] != centre for s in readings)):
                centre = None
            towers = []
            for cast in pair:
                target = cast.get("target")
                point = next((p for p in samples.get(cast["event"], []) if p["player"] == target), {})
                towers.append({"event": cast["event"], "origin": cast["position"], "target": target,
                               "position": point.get("position"), "position_events": point.get("position_events", []),
                               "hits": cast.get("hits", []), "hit_players": cast.get("hit_players"),
                               "unresolved": cast.get("unresolved_recipients", [])})
            gaps = [abs(ordered[j] - at) for j in (i - 1, i + 1) if 0 <= j < len(ordered)]
            waves.append({"source": source, "ability": ability, "wave": i + 1, "time_ms": at,
                          "adjacent_gap": min(gaps, default=None), "towers": towers, "centre": centre,
                          "boss_events": [s["event"] for s in readings] if centre else []})
    return waves


def _radial_order(wave: Record) -> list[Record]:
    if wave["centre"] is None:
        return []
    towers = sorted(wave["towers"], key=lambda t: dist(wave["centre"], t["origin"]))
    if dist(wave["centre"], towers[0]["origin"]) == dist(wave["centre"], towers[1]["origin"]):
        return []
    return towers


def _layout(wave: Record, towers: list[Record]) -> tuple:
    # Preserve which side of the boss each tower appeared on while allowing coordinate jitter.
    return tuple((v > c) - (v < c) for tower in towers for v, c in zip(tower["origin"], wave["centre"]))


def _counterpart(local: Record, other: Record, tower: Record, rank: int | None) -> tuple[Record, bool] | None:
    if any(other[k] != local[k] for k in ("source", "ability", "wave")):
        return None
    skew = abs(other["time_ms"] - local["time_ms"])
    if skew > CONTEXT_MS or any(gap is not None and 2 * skew >= gap
                                for gap in (local["adjacent_gap"], other["adjacent_gap"])):
        return None
    if rank is None:
        if {tuple(t["origin"]) for t in local["towers"]} == {tuple(t["origin"]) for t in other["towers"]}:
            return next(t for t in other["towers"] if t["origin"] == tower["origin"]), True
        return None
    ordered = _radial_order(other)
    if not ordered:
        return None
    # Each tower must still be closer in radial distance to its counterpart than to the opposite tower.
    local_order = _radial_order(local)
    here = [dist(t["origin"], local["centre"]) for t in local_order]
    there = [dist(t["origin"], other["centre"]) for t in ordered]
    if any(abs(here[n] - there[n]) >= min(abs(here[n] - there[1 - n]), abs(there[n] - here[1 - n]))
           for n in (0, 1)):
        return None
    return ordered[rank], _layout(local, local_order) == _layout(other, ordered)


def _occupied(tower: Record, companion: Record, radius: Record, players: list[int]) -> bool:
    target = tower["target"]
    if (radius["status"] == "contradicted" or target not in players or tower["position"] is None
            or {p for p, _ in tower["hits"]} != {target}):
        return False
    distance = dist(tower["position"], tower["origin"])
    upper = radius["upper"] if radius["status"] == "conditional" else None
    if distance and (upper is None or distance >= upper):
        return False
    if tower["hit_players"] == 1:
        return True
    # A missing packet can leave another known recipient in doubt. Its explicit target
    # position on the simultaneous companion cast can independently put it outside.
    possible = {p for p, _ in tower["unresolved"]}
    if not possible:
        return False
    others = possible - {target}
    return not others or (others == {companion["target"]} and upper is not None
                           and companion["position"] is not None and dist(companion["position"], tower["origin"]) >= upper)


def usual_soaker(subject: Record, at_event: int, waves: list[Record], peers: list[Record], radius: Record,
                 frame: Record) -> Record | None:
    """Compare the same occurrence and relative tower, including mirrored layouts and contrary targets."""
    local = next((w for w in waves if any(t["event"] == at_event for t in w["towers"])), None)
    if local is None:
        return None
    local_order = _radial_order(local)
    tower = next(t for t in local["towers"] if t["event"] == at_event)
    rank = local_order.index(tower) if local_order else None
    role = ("inner", "outer")[rank] if rank is not None else "same_position"
    examples = []
    for peer in peers:
        if peer.get("outcome") not in ("clear", "wipe"):
            continue
        for other in peer.get("soak_waves", []):
            correspondence = _counterpart(local, other, tower, rank)
            if correspondence is None:
                continue
            match, same_layout = correspondence
            companion = next(t for t in other["towers"] if t is not match)
            examples.append({"fight_id": peer["fight_id"], "time_ms": other["time_ms"], **match,
                             "companion": companion, "centre": other["centre"], "boss_events": other["boss_events"],
                             "same_layout": same_layout, "observed": _occupied(match, companion, radius, subject["players"])})
    if not examples:
        return None
    confirmed = [e for e in examples if e["observed"]]
    players = {e["target"] for e in examples if e["target"] in subject["players"]}
    players.update(p for e in examples for p, _ in e["hits"])
    player = None
    if len(players) == 1 and len(confirmed) >= 2 and any(e["same_layout"] for e in confirmed):
        player = confirmed[0]["target"]
    companion = next(t for t in local["towers"] if t is not tower)
    if player is not None and (player == companion["target"] or any(p == player for p, _ in companion["hits"])):
        player = None
    alive = next((s for s in frame.get("health", []) if s["player"] == player), None)
    unavailable = next((d for d in [*subject.get("map_zero_hp", []), *subject.get("map_deaths", [])]
                        if d["player"] == player and d["time_ms"] <= local["time_ms"]
                        and (d["end_ms"] is None or local["time_ms"] < d["end_ms"])), None)
    availability = "dead" if unavailable else "alive" if alive and alive["hp"] > 0 else "unknown"
    return {"player": player, "wave": local["wave"], "position": role, "support": len(confirmed) if player else 0,
            "observed": len(confirmed), "unresolved": len(examples) - len(confirmed), "examples": examples,
            "availability": availability, "availability_sample": unavailable or alive,
            "subject_companion": companion}
