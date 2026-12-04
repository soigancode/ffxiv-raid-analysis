"""Reconstruct one expanding front under the assumption that removal marks centre contact."""

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from math import dist
from typing import Literal

from ..mechanics.cast_positions import interpolate_position as interpolate_position
from ..mechanics.map_party import conflict_samples
from ..mechanics.radial_map import Record

Point = tuple[float, float]


@dataclass(frozen=True)
class ContactPoint:
    position: Point
    method: Literal["observed", "interpolated", "last_bearing", "nearest_bearing"]

    @property
    def estimated(self) -> bool:
        return self.method != "observed"


@dataclass(frozen=True)
class ReplayFrame:
    radius: float | None
    contacts: dict[int, ContactPoint]
    issue: str | None = None


def _ordered_with(at: int, radius: float, knots: dict[int, float]) -> bool:
    return all(radius >= r for t, r in knots.items() if t < at) and all(
        radius <= r for t, r in knots.items() if t > at)


def _add_consistent(knots: dict[int, float], proposals: dict[int, list[float]]) -> set[int]:
    """Retain bracket estimates only when compatible with stronger and equally ranked estimates."""
    possible = {at: radii[0] for at, radii in proposals.items() if at not in knots
                and min(radii) == max(radii) and _ordered_with(at, radii[0], knots)}
    accepted = {at: radius for at, radius in possible.items() if _ordered_with(at, radius, possible)}
    knots.update(accepted)
    return set(accepted)


def _preferred(before: Record, after: Record | None, at: int) -> ContactPoint:
    x, y = before["position"]
    if before["time_ms"] == at:
        return ContactPoint((x, y), "observed")
    if after is None:
        return ContactPoint((x, y), "last_bearing")
    return ContactPoint(interpolate_position(before, after, at), "interpolated")


def _on_edge(point: ContactPoint, centre: Point, radius: float) -> ContactPoint | None:
    distance = dist(centre, point.position)
    if distance == radius or point.method == "observed":
        return point
    if distance == 0:
        return None  # The last position gives no direction from the origin.
    x, y = point.position
    cx, cy = centre
    return ContactPoint((cx + (x - cx) * radius / distance, cy + (y - cy) * radius / distance), point.method)


def _radius_at(at: int, times: list[int], knots: dict[int, float], speed: float | None) -> float | None:
    right = bisect_right(times, at)
    if not right:
        return None
    start = times[right - 1]
    radius = knots[start]
    if at == start:
        return radius
    if right < len(times):
        end = times[right]
        return radius + (knots[end] - radius) * (at - start) / (end - start)
    return None if speed is None else radius + (at - start) * speed / 1000


def _check_active_positions(knots: dict[int, float], moving: set[int], stationary: set[int],
                            bounds: list[tuple[int, float, int]], speed: float | None) -> str | None:
    """Drop estimated endpoints of an incompatible segment, keeping original contact measurements fixed."""
    while True:
        times = sorted(knots)
        discard: set[int] = set()
        for at, distance, event in bounds:
            radius = _radius_at(at, times, knots, speed)
            if radius is None or distance > radius:
                continue
            right = bisect_right(times, at)
            ends = {times[right - 1]}
            if at not in knots and right < len(times):
                ends.add(times[right])
            estimates = ends & moving or ends & stationary
            if not estimates:
                return f"A centre sampled before debuff removal was on or inside the reconstructed edge (event {event})."
            discard.update(estimates)
        if not discard:
            return None
        for at in discard:
            del knots[at]


def contact_replay(finding: Record) -> dict[int, ReplayFrame]:
    """Presentation only. Keep original player samples and the independent fit in the finding."""
    frames = finding["map_frames"]
    onset = finding["onset_ms"]
    cx, cy = finding["anchor"]["position"]
    centre = (cx, cy)
    eligible = {c["removal_event"]: c["player"] for c in finding["carriers"]
                if c.get("removal_event") is not None and not c.get("excluded")
                and c.get("contact_status") not in ("excluded", "earlier_inside")}

    # The inferred onset and simultaneous position samples anchor the radius.
    # Older observations alone can supply a bearing, but never fix the radius.
    knots = {onset: 0.0}
    stationary: dict[int, list[float]] = defaultdict(list)
    moving: dict[int, list[float]] = defaultdict(list)
    preferred: dict[int, dict[int, ContactPoint]] = {}
    resolving: dict[int, set[int]] = {}
    conflict = None
    for frame in frames:
        at = frame["time_ms"]
        resolving[at] = {eligible[e] for e in frame["removals"] if e in eligible}
        points: dict[int, ContactPoint] = {}
        preferred[at] = points
        following = {s["player"]: s for s in frame.get("next_positions", [])}
        alternatives = conflict_samples(frame)
        for sample in frame["players"]:
            player = sample["player"]
            if player not in resolving[at] or at < onset or alternatives.get(player):
                continue
            after = following.get(player)
            point = _preferred(sample, after, at)
            points[player] = point
            radius = dist(centre, point.position)
            if point.method == "observed":
                if at in knots and knots[at] != radius:
                    conflict = "The recorded centres and onset require different radii at the same moment."
                knots[at] = radius
            elif after is not None:
                estimates = stationary if after["position"] == sample["position"] else moving
                estimates[at].append(radius)
        # A nearby unambiguous reading can supply a direction at removal. A
        # disputed bracket never sets the radius or contributes an exact contact.
        for player in resolving[at] & alternatives.keys():
            readings = alternatives[player]
            if not readings or at < onset:
                continue
            nearest = readings[0]
            positions = {tuple(s["position"]) for s in readings if s["time_ms"] == nearest["time_ms"]}
            if nearest["time_ms"] != at and len(positions) == 1:
                x, y = nearest["position"]
                points[player] = ContactPoint((x, y), "nearest_bearing")

    if not all(_ordered_with(at, radius, knots) for at, radius in knots.items()):
        conflict = "The recorded centres would require the circle to shrink."
    if conflict:
        return {f["time_ms"]: ReplayFrame(None, {}, conflict) for f in frames}

    # A stationary pair of samples gives a stronger estimate than a movement
    # interpolation. If equally strong estimates disagree, the surrounding
    # anchors set the shared radius and each player retains their own bearing.
    stationary_times = _add_consistent(knots, stationary)
    moving_times = _add_consistent(knots, moving)
    last = max((at for at, players in resolving.items() if players), default=onset - 1)
    speed = finding.get("speed_per_second")
    if speed is None:
        # Older standalone inputs can contain the fitted frames without a speed.
        speed = next((1000 * f["radius"] / (f["time_ms"] - onset) for f in frames
                      if f["radius"] is not None and f["time_ms"] > onset), None)

    # A held coordinate is evidence at its original timestamp, even when no
    # selectable frame falls there. Test it against the front at that time.
    removed_at = {player: at for at, players in resolving.items() for player in players}
    armed = finding.get("time_ms", onset)
    samples = [s for frame in frames for s in (*frame["players"], *frame.get("next_positions", []))]
    bounds = {(s["time_ms"], dist(centre, s["position"]), s["event"])
              for s in [*samples, *finding.get("map_active_positions", [])]
              if armed <= s["time_ms"] < removed_at.get(s["player"], s["time_ms"])}
    conflict = _check_active_positions(knots, moving_times, stationary_times, sorted(bounds), speed)
    if conflict:
        return {f["time_ms"]: ReplayFrame(None, {}, conflict) for f in frames}
    times = sorted(knots)

    replay = {}
    for frame in frames:
        at = frame["time_ms"]
        if not onset <= at <= last:
            issue = "Removal precedes the estimated circle start." if resolving[at] else None
            replay[at] = ReplayFrame(None, {}, issue)
            continue
        radius = _radius_at(at, times, knots, speed)
        if radius is None:
            replay[at] = ReplayFrame(None, {}, "The expansion speed is unavailable.")
            continue
        contacts = {p: placed for p, point in preferred[at].items()
                    if (placed := _on_edge(point, centre, radius)) is not None}
        issue = "A resolving player has no usable position or bearing." if contacts.keys() != resolving[at] else None
        following = {s["player"]: s for s in frame.get("next_positions", [])}
        warnings = set()
        for s in frame["players"]:
            if s["time_ms"] < at and armed <= at < removed_at.get(s["player"], at):
                point = _preferred(s, following.get(s["player"]), at)
                if dist(centre, point.position) <= radius:
                    warnings.add("An active carrier’s interpolated position is on or inside the edge."
                                 if point.method == "interpolated" else
                                 "An active carrier’s last known position is on or inside the edge. Their current position is unknown.")
        if warnings:
            warning = " ".join(sorted(warnings))
            issue = f"{issue} {warning}" if issue else warning
        replay[at] = ReplayFrame(radius, contacts, issue)
    return replay
