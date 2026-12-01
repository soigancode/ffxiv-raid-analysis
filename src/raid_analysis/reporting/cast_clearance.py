"""Illustrate the least displacement from an estimate that clears the fitted cast rims."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations, product
from math import atan2, ceil, cos, dist, floor, hypot, sin, sqrt, tau

from ..mechanics.radial_map import Record
from .contact_replay import Point
from .map_geometry import Circle, MapGeometry


@dataclass(frozen=True)
class Clearance:
    point: Point | None
    reason: str | None
    events: tuple[int, ...]


# Tolerance for analytic intersections, in SVG units. Published coordinates
# are checked separately using the same exact hundredths as the map circles.
_EPSILON = 1e-8


def _intersections(a: Circle, b: Circle) -> list[Point]:
    dx, dy = b.x - a.x, b.y - a.y
    separation = hypot(dx, dy)
    if (separation == 0 or separation > a.radius + b.radius + _EPSILON
            or separation < abs(a.radius - b.radius) - _EPSILON):
        return []
    along = (separation**2 + (a.radius - b.radius) * (a.radius + b.radius)) / (2 * separation)
    tangent = (abs(separation - a.radius - b.radius) <= _EPSILON
               or abs(separation - abs(a.radius - b.radius)) <= _EPSILON)
    height = 0. if tangent else sqrt(max(0., (a.radius - along) * (a.radius + along)))
    ux, uy = dx / separation, dy / separation
    x, y = a.x + along * ux, a.y + along * uy
    return [(x - height * uy, y + height * ux), (x + height * uy, y - height * ux)]


def _boundary_points(centre: Point, circles: list[Circle]) -> list[Point]:
    # A nearest feasible point lies on a circle. Within a feasible arc it is
    # the radial projection. An endpoint of an arc is a circle intersection.
    crossings: dict[Circle, list[Point]] = {circle: [] for circle in circles}
    points = []
    for a, b in combinations(circles, 2):
        joined = _intersections(a, b)
        crossings[a].extend(joined)
        crossings[b].extend(joined)
        points.extend(joined)
    for circle in circles:
        dx, dy = centre[0] - circle.x, centre[1] - circle.y
        length = hypot(dx, dy)
        if length:
            points.append((circle.x + dx / length * circle.radius, circle.y + dy / length * circle.radius))
        else:
            # Every point on this circle is equally far from the estimate.
            # Test every open arc as well as its ends, so an arbitrary compass
            # direction cannot turn an entire feasible arc into a unique answer.
            angles = sorted({atan2(y - circle.y, x - circle.x) for x, y in crossings[circle]} | {0., tau / 2})
            for start, end in zip(angles, [*angles[1:], angles[0] + tau]):
                mid = (start + end) / 2
                points.append((circle.x + circle.radius * cos(mid), circle.y + circle.radius * sin(mid)))
    return points


def _permitted_at_precision(point: Point, misses: Sequence[Circle], hits: Sequence[Circle]) -> bool:
    # The upper radius is a strict upper bound on the damaging disk. A point
    # on that outer rim clears it. The measured inner core includes its edge.
    return (all(not c.contains(point, inclusive=False) for c in misses)
            and all(c.contains(point) for c in hits))


def nearest_clearance(centre: Point, misses: Sequence[Circle], hits: Sequence[Circle],
                      events: tuple[int, ...] = ()) -> Clearance:
    """Find a closest point beyond every missed rim and within every hit core.

    The continuous solution must be unique. For display, choose a compatible
    neighbouring hundredth of an SVG unit. No other movement is inferred.
    """
    if _permitted_at_precision(centre, misses, hits):
        return Clearance(centre, None, events)
    circles = list(dict.fromkeys([*misses, *hits]))
    valid = [point for point in _boundary_points(centre, circles)
             if all(hypot(point[0] - c.x, point[1] - c.y) >= c.radius - _EPSILON for c in misses)
             and all(hypot(point[0] - c.x, point[1] - c.y) <= c.radius + _EPSILON for c in hits)]
    if not valid:
        return Clearance(None, "The simultaneous hit cores and missed rims have no common position.", events)
    closest = min(valid, key=lambda p: dist(centre, p))
    distance = dist(centre, closest)
    if any(dist(p, centre) <= distance + _EPSILON and dist(p, closest) > _EPSILON for p in valid):
        return Clearance(None, "Several directions give the same minimum displacement.", events)

    # Rounding an exterior point can put its rendered centre back inside a
    # disk. Require a feasible neighbour of the unique continuous solution.
    near_x, near_y = ((floor(v * 100), ceil(v * 100)) for v in closest)
    available = {(x / 100, y / 100) for x, y in product(near_x, near_y)
                 if _permitted_at_precision((x / 100, y / 100), misses, hits)}
    if not available:
        return Clearance(None, "The nearest solution cannot be placed at map precision.", events)
    rendered = min(available, key=lambda p: dist(closest, p))
    if any(p != rendered and abs(dist(closest, p) - dist(closest, rendered)) <= _EPSILON for p in available):
        return Clearance(None, "Several placements are equally close at map precision.", events)
    return Clearance(rendered, None, events)


def cast_clearance(geometry: MapGeometry, frame: Record, player: int, centre: Point, *, replay: bool) -> Clearance | None:
    """Illustrate a disputed estimated miss in one view, conditional on all displayed casts."""
    at = frame["time_ms"]
    checks = geometry.checks[at]
    if not any(player in (check.replay if replay else check.logged).inside_without_hit for check in checks):
        return None
    if any(s["player"] == player and s["time_ms"] == at for s in frame["players"]):
        return None
    events = tuple(cast["event"] for cast in frame["casts"])
    # The same requirements as the outcome shading establish bounded geometry,
    # living membership, complete misses, and strictly positive applied hits.
    regions = {r.event: r for r in geometry.outcome_regions(frame, set()) if player in r.players}
    if any(event not in regions for event in events):
        return Clearance(None, "A cast has an unresolved boundary or hit outcome for this player.", events)
    misses, hits = [], []
    for check in checks:
        core, rim = geometry.circles(check.cast)
        if regions[check.cast["event"]].outside:
            hits.append(core)
        elif rim is not None:
            misses.append(rim)
    return nearest_clearance(centre, misses, hits, events)
