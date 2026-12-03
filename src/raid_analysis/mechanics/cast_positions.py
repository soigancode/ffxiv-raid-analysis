"""Position and life evidence for a cast-centred distance measurement."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

from .cast_context import Row
from .radial_evidence import Position

Record = dict[str, Any]
# A sampling limit in milliseconds on each side, independent of the ability.
STATIONARY_WINDOW_MS = 1000


def interpolate_position(before: Record, after: Record, at: int) -> tuple[float, float]:
    x, y = before["position"]
    fraction = (at - before["time_ms"]) / (after["time_ms"] - before["time_ms"])
    nx, ny = after["position"]
    return x + fraction * (nx - x), y + fraction * (ny - y)


@dataclass
class CastPosition:
    player: int
    point: tuple[int | float, ...]
    exact_events: list[int]
    bracket_events: list[int]
    live_at_cast: bool
    live_at_bracket: bool


def cast_positions(times: set[int], positions: dict[int, list[Position]], health: dict[int, list[Record]],
                   deaths: list[Record], lethal: set[int]) -> dict[int, list[CastPosition]]:
    """Collect exact coordinates and unchanged adjacent coordinates bracketing each cast."""
    result: dict[int, list[CastPosition]] = defaultdict(list)
    lives: dict[int, list[Record]] = defaultdict(list)
    for death in deaths:
        lives[death["player"]].append(death)
    for player, raw in positions.items():
        by_time: dict[int, dict[tuple, int]] = defaultdict(dict)
        for sample in raw:
            at, event, point = sample[:3]
            by_time[at].setdefault(tuple(point), event)
        sequence = sorted(by_time)
        positive = {}
        interruptions = set()
        terminal = set()
        life_changes = set()
        for reading in health.get(player, []):
            at = reading["time_ms"]
            if reading["event_type"] in ("death", "resurrect"):
                life_changes.add(at)
            if reading.get("hp", 0) <= 0 or reading["event_type"] in ("death", "resurrect"):
                interruptions.add(at)
                if reading.get("hp") == 0 and reading["resource_side"] == "target" and reading["event"] in lethal:
                    terminal.add((at, reading["event"]))
            else:
                positive.setdefault(at, reading["event"])
        barriers = sorted(interruptions)
        for at in times:
            left = bisect_left(sequence, at)
            right = bisect_right(sequence, at, lo=left)
            exact = by_time.get(at, {})
            if len(exact) > 1:
                continue
            point, event = next(iter(exact.items()), (None, None))
            live = (at in positive and at not in interruptions and
                    not any(d["time_ms"] <= at and (d["end_ms"] is None or at <= d["end_ms"]) for d in lives[player]))
            exact_refs = [event] if event is not None else []
            if exact_refs and live:
                exact_refs.append(positive[at])
            bracket_refs = []
            bracket_live = False
            if left and right < len(sequence):
                before, after = sequence[left - 1], sequence[right]
                earlier, later = by_time[before], by_time[after]
                # The target's own lethal damage packet may carry its last coordinate.
                # At that endpoint a measured zero HP is expected. Require live HP
                # at the cast, and never cross a death or a raise to reach the sample.
                lethal_endpoint = (live and after not in life_changes and len(later) == 1
                                   and (after, next(iter(later.values()))) in terminal)
                end_barrier = bisect_left(barriers, after) if lethal_endpoint else bisect_right(barriers, after)
                if (max(at - before, after - at) <= STATIONARY_WINDOW_MS
                        and len(earlier) == len(later) == 1 and earlier.keys() == later.keys()
                        and (point is None or point in earlier)
                        and bisect_left(barriers, before) == end_barrier
                        and not any(d["time_ms"] <= after and (d["end_ms"] is None or d["end_ms"] >= before)
                                    for d in lives[player])):
                    point = next(iter(earlier))
                    bracket_refs = [earlier[point], later[point], *exact_refs]
                    bracket_live = before in positive and (after in positive or lethal_endpoint)
                    if bracket_live:
                        bracket_refs.extend([positive[before], positive[at] if lethal_endpoint else positive[after]])
            if point is not None and (exact_refs or bracket_refs):
                result[at].append(CastPosition(player, point, exact_refs, bracket_refs, live, bracket_live))
    return result


def cast_snapshot_positions(rows: list[Row], positions: dict[int, list[Position]], casts: list[Record],
                            health: dict[int, list[Record]], deaths: list[Record],
                            paired_times: tuple[int, ...]) -> dict[int, list[CastPosition]]:
    """Share one scan of original player positions across cast reach and paired-tower measurements."""
    origins = defaultdict(set)
    times = set(paired_times)
    for cast in casts:
        if cast["position"] is not None:
            at = cast["time_ms"]
            origins[cast["source"], cast["instance"], at].add(tuple(cast["position"]))
            if cast["hit_players"] is not None or cast["hits"]:
                times.add(at)
    if not times:
        return {}
    lethal = {n for _, n, e in rows if e["type"] == "damage"
              and (e.get("amount") or 0) > 0 and (e.get("overkill") or 0) > 0}
    readings = cast_positions(times, positions, health, deaths, lethal)
    return {c["event"]: readings[c["time_ms"]] for c in casts if c["position"] is not None
            and c["time_ms"] in times and len(origins[c["source"], c["instance"], c["time_ms"]]) == 1}
