"""Illustrate the least displacement from an estimate that clears the fitted cast rims."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import combinations, product
from math import atan2, ceil, cos, degrees, dist, floor, hypot, radians, sin, sqrt, tau

from ..mechanics.radial_map import Record
from .contact_replay import Point
from .map_geometry import Circle, MapGeometry


@dataclass(frozen=True)
class Clearance:
    point: Point | None
    reason: str | None
    events: tuple[int, ...]
    sample_events: tuple[int, ...] = ()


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


def _permitted_at_precision(point: Point, misses: Sequence[Circle], hits: Sequence[Circle],
                            missed_rings: Sequence[tuple[Circle, Circle]]) -> bool:
    # The upper radius is a strict upper bound on the damaging disk. A point
    # on that outer rim clears it. The measured inner core includes its edge.
    return (all(not c.contains(point, inclusive=False) for c in misses)
            and all(c.contains(point) for c in hits)
            and all(hole.contains(point) or not rim.contains(point, inclusive=False) for hole, rim in missed_rings))


def nearest_clearance(centre: Point, misses: Sequence[Circle], hits: Sequence[Circle],
                      events: tuple[int, ...] = (), *, missed_rings: Sequence[tuple[Circle, Circle]] = ()) -> Clearance:
    """Find a closest point beyond every missed rim and within every hit core.

    The continuous solution must be unique. For display, choose a compatible
    neighbouring hundredth of an SVG unit. Each missed ring admits either its
    measured safe hole or the area beyond its outer rim.
    """
    if _permitted_at_precision(centre, misses, hits, missed_rings):
        return Clearance(centre, None, events)
    circles = list(dict.fromkeys([*misses, *hits, *(edge for ring in missed_rings for edge in ring)]))
    valid = [point for point in _boundary_points(centre, circles)
             if all(hypot(point[0] - c.x, point[1] - c.y) >= c.radius - _EPSILON for c in misses)
             and all(hypot(point[0] - c.x, point[1] - c.y) <= c.radius + _EPSILON for c in hits)
             and all(hypot(point[0] - hole.x, point[1] - hole.y) <= hole.radius + _EPSILON
                     or hypot(point[0] - rim.x, point[1] - rim.y) >= rim.radius - _EPSILON
                     for hole, rim in missed_rings)]
    if not valid:
        return Clearance(None, "The simultaneous hit cores and missed rims have no common position.", events)
    return _render_nearest(centre, valid, lambda p: _permitted_at_precision(p, misses, hits, missed_rings), events)


def _render_nearest(centre: Point, valid: list[Point], permitted: Callable[[Point], bool],
                    events: tuple[int, ...]) -> Clearance:
    closest = min(valid, key=lambda p: dist(centre, p))
    distance = dist(centre, closest)
    if any(dist(p, centre) <= distance + _EPSILON and dist(p, closest) > _EPSILON for p in valid):
        return Clearance(None, "Several directions give the same minimum displacement.", events)

    # Rounding an exterior point can put its rendered centre back inside a
    # disk. Require a feasible neighbour of the unique continuous solution.
    near_x, near_y = ((floor(v * 100), ceil(v * 100)) for v in closest)
    available = {(x / 100, y / 100) for x, y in product(near_x, near_y)
                 if permitted((x / 100, y / 100))}
    if not available:
        return Clearance(None, "The nearest solution cannot be placed at map precision.", events)
    rendered = min(available, key=lambda p: dist(closest, p))
    if any(p != rendered and abs(dist(closest, p) - dist(closest, rendered)) <= _EPSILON for p in available):
        return Clearance(None, "Several placements are equally close at map precision.", events)
    return Clearance(rendered, None, events)


def cone_clearance(centre: Point, origin: Point, sectors: Sequence[tuple[float, float]],
                   events: tuple[int, ...]) -> Clearance:
    """Project onto a safe gap between co-located cones, using each angular upper bound."""
    dx, dy = centre[0] - origin[0], centre[1] - origin[1]

    def clear(point: Point, tolerance: float = 0.) -> bool:
        if dist(point, origin) <= _EPSILON:
            return False
        bearing = degrees(atan2(point[0] - origin[0], origin[1] - point[1]))
        return all(abs((bearing - heading + 180) % 360 - 180) >= half - tolerance for heading, half in sectors)

    if clear(centre):
        return Clearance(centre, None, events)
    # Each edge is a ray. Its nearest point is the perpendicular projection
    # when that falls ahead of the common origin. Check all other sectors too.
    candidates = []
    for heading, half in sectors:
        for angle in (heading - half, heading + half):
            x, y = sin(radians(angle)), -cos(radians(angle))
            along = dx * x + dy * y
            point = origin[0] + along * x, origin[1] + along * y
            if along > 0 and clear(point, _EPSILON):
                candidates.append(point)
    if not candidates:
        return Clearance(None, "The cone edges give no unique safe position.", events)
    return _render_nearest(centre, candidates, clear, events)


def _from_clear_endpoint(start: Point, estimate: Point, rims: list[Circle]) -> Point | None:
    """Follow the recorded segment from a clear sample up to the first rim it enters."""
    if any(c.contains(start, inclusive=False) for c in rims):
        return None
    dx, dy = estimate[0] - start[0], estimate[1] - start[1]
    length = hypot(dx, dy)
    if length == 0:
        return start
    ux, uy = dx / length, dy / length
    limit = length
    for circle in rims:
        x, y = circle.x - start[0], circle.y - start[1]
        along = x * ux + y * uy
        half_chord_squared = circle.radius**2 - (x * uy - y * ux)**2
        if half_chord_squared <= 0 or along <= 0:
            continue
        entry = along - sqrt(half_chord_squared)
        limit = min(limit, max(0., entry))
    return start[0] + limit * ux, start[1] + limit * uy


def _miss_radius(footprint: Record) -> float | None:
    """An outer estimate for illustrating a miss, including when direct samples disagree."""
    stationary = footprint.get("stationary", {})
    if footprint.get("display_basis") in ("stationary", "stationary_candidate"):
        if stationary.get("status") in ("supported", "limited") and stationary["lower"] < stationary["upper"]:
            return stationary["upper"]
        return None
    reach = footprint.get("observed_reach")
    if reach is None:
        return None
    if footprint.get("status") == "bounded" and (upper := footprint.get("nearest_miss")) is not None and reach < upper:
        return upper
    # Keep contradictory direct readings visible. Independent unchanged-position
    # brackets can still supply an outer estimate for a conditional illustration.
    if (stationary.get("status") in ("limited", "supported") and stationary.get("surrounding_misses")
            and stationary.get("miss_pulls", 0) >= 2 and stationary.get("holdout_decisive_misses", 0) > 0
            and stationary.get("holdout_errors") == 0 and max(reach, stationary["lower"]) < stationary["upper"]):
        return stationary["upper"]
    return None


def _sampled_dodge(geometry: MapGeometry, frame: Record, player: int, events: tuple[int, ...],
                   carrier: Record | None) -> Clearance | None:
    at = frame["time_ms"]
    before = next((s for s in frame["players"] if s["player"] == player), None)
    after = next((s for s in frame.get("next_positions", []) if s["player"] == player), None)
    if (not before or not after or "event" not in before or "event" not in after
            or not before["time_ms"] < at < after["time_ms"] or player in geometry.packet_positions[at]
            or player in frame.get("dead_players", []) or any(s["player"] == player for s in frame.get("zero_hp", []))
            or (carrier and carrier.get("removal_event") in frame["removals"])):
        return None
    rims = []
    for cast in frame["casts"]:
        recipients = {h["player"] for h in cast.get("hits", [])}
        radius = _miss_radius(cast.get("footprint") or {})
        if radius is None or player in recipients or cast.get("hit_players") != len(recipients):
            return None
        rims.append(Circle(*geometry.point(cast["position"]), round(radius * geometry.scale, 2)))
    front = geometry.replay[at].radius
    if (front is not None and carrier and not carrier.get("excluded") and carrier.get("removal_ms") is not None
            and at < carrier["removal_ms"] and carrier.get("contact_status") != "earlier_inside"):
        # An active carrier must still be strictly outside the reconstructed front.
        rims.append(Circle(*geometry.point((geometry.x, geometry.y)), round(front * geometry.scale, 2) + .01))
    start, end = geometry.point(before["position"]), geometry.point(after["position"])
    fraction = (at - before["time_ms"]) / (after["time_ms"] - before["time_ms"])
    estimate = start[0] + fraction * (end[0] - start[0]), start[1] + fraction * (end[1] - start[1])
    candidates = [p for endpoint in (start, end) if (p := _from_clear_endpoint(endpoint, estimate, rims)) is not None]
    if not candidates:
        return Clearance(None, "Neither neighbouring sample clears all estimated rims. The cast-time position is unknown.",
                         events, (before["event"], after["event"]))
    placed = _render_nearest(estimate, candidates, lambda p: _permitted_at_precision(p, rims, [], []), events)
    return Clearance(placed.point, placed.reason, events, (before["event"], after["event"]))


def cast_clearance(geometry: MapGeometry, frame: Record, player: int, centre: Point, *, replay: bool,
                   carrier: Record | None = None) -> Clearance | None:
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
        if alternative := _sampled_dodge(geometry, frame, player, events, carrier):
            return alternative
        return Clearance(None, "A cast has an unresolved boundary or hit outcome for this player.", events)
    misses, hits = [], []
    for check in checks:
        core, rim = geometry.circles(check.cast)
        if regions[check.cast["event"]].outside:
            hits.append(core)
        elif rim is not None:
            misses.append(rim)
    return nearest_clearance(centre, misses, hits, events)
