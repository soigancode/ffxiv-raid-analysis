"""Use the map's displayed player centres and cast circles to check recorded hits."""

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass

from ..mechanics.cast_context import primary_casts
from ..mechanics.map_party import conflict_samples
from ..mechanics.radial_map import Record
from .contact_replay import Point, contact_replay, interpolate_position


@dataclass(frozen=True)
class PositionCheck:
    inside_without_hit: frozenset[int]
    outside_with_hit: frozenset[int]
    uncertain_edge: frozenset[int]

    @property
    def disputed(self) -> bool:
        return bool(self.inside_without_hit or self.outside_with_hit)

    @property
    def conflicting_players(self) -> frozenset[int]:
        return self.inside_without_hit | self.outside_with_hit


@dataclass(frozen=True)
class CastCheck:
    cast: Record
    replay: PositionCheck
    logged: PositionCheck
    position_sources: frozenset[str]
    recipients: frozenset[int]
    complete: bool

    @property
    def comparison_disputed(self) -> bool:
        footprint = self.cast["footprint"]
        return (footprint.get("status") == "contradicted"
                or footprint.get("stationary", {}).get("status") == "contradicted")

    @property
    def disputed(self) -> bool:
        return self.replay.disputed or self.logged.disputed or self.comparison_disputed


def _radii(footprint: Record) -> tuple[float, float | None]:
    if footprint.get("display_basis") in ("stationary", "stationary_candidate"):
        stationary = footprint["stationary"]
        return stationary["lower"], stationary["upper"]
    return footprint["observed_reach"], None


@dataclass(frozen=True)
class Circle:
    x: float
    y: float
    radius: float

    def contains(self, point: Point, *, inclusive: bool = True) -> bool:
        # SVG centres and radii are published to two decimal places. Compare
        # those same hundredths exactly, including a centre on the boundary.
        dx = round(100 * point[0]) - round(100 * self.x)
        dy = round(100 * point[1]) - round(100 * self.y)
        square = dx * dx + dy * dy
        limit = round(100 * self.radius) ** 2
        return square <= limit if inclusive else square < limit


@dataclass(frozen=True)
class OutcomeRegion:
    event: int
    circle: Circle
    outside: bool
    players: frozenset[int]


def _interpolated(frame: Record) -> dict[int, Point]:
    at = frame["time_ms"]
    following = {s["player"]: s for s in frame.get("next_positions", [])}
    return {s["player"]: interpolate_position(s, after, at) for s in frame["players"]
            if (after := following.get(s["player"])) and s["time_ms"] < at < after["time_ms"]}


def _packet_positions(frame: Record, anchor: int) -> dict[int, dict[Point, set[int]]]:
    records = [(r["player"], r) for r in frame.get("damage_receipts", [])]
    for cast in primary_casts(frame["casts"], anchor):
        for hit in cast.get("hits", []):
            records.append((hit["player"], hit))
            if calculation := hit.get("calculated"):
                records.append((hit["player"], calculation))
    result: dict[int, dict[Point, set[int]]] = {}
    for player, record in records:
        if record.get("time_ms") == frame["time_ms"] and (point := record.get("position")) is not None:
            result.setdefault(player, {}).setdefault((point[0], point[1]), set()).add(record["event"])
    return result


class MapGeometry:
    def __init__(self, finding: Record):
        # Contact reconstruction uses the full event stream. Normalise the
        # drawing coordinates using the mechanic milestones, independently of
        # which callout the reader opens or how tightly the viewport is fitted.
        frames = list(mechanic_steps(finding).values())
        self.replay = contact_replay(finding)
        self.choices = {f["time_ms"]: conflict_samples(f) for f in finding["map_frames"]}
        self.interpolated = {f["time_ms"]: _interpolated(f) for f in finding["map_frames"]}
        self.packet_positions = {f["time_ms"]: _packet_positions(f, finding["anchor"]["event"])
                                 for f in finding["map_frames"]}
        self.x, self.y = finding["anchor"]["position"]
        extent = max((frame["radius"] or 0 for frame in frames), default=0)
        for frame in frames:
            at = frame["time_ms"]
            extent = max(extent, self.replay[at].radius or 0)
            for x, y in self.interpolated[at].values():
                extent = max(extent, abs(x - self.x), abs(y - self.y))
            for measured in self.packet_positions[at].values():
                for x, y in measured:
                    extent = max(extent, abs(x - self.x), abs(y - self.y))
            for item in [*frame["players"], *frame.get("dead_positions", []), *frame["casts"]]:
                x, y = item["position"]
                inner, outer = _radii(item["footprint"]) if item.get("footprint") else (0, None)
                reach = outer if outer is not None else inner
                extent = max(extent, abs(x - self.x) + reach, abs(y - self.y) + reach)
        self.scale = 134 / max(extent, 1)
        self.checks = {f["time_ms"]: self._checks(f) for f in finding["map_frames"]}
        self.disputed_frames = {at for at, checks in self.checks.items() if any(c.position_sources for c in checks)}

    def point(self, position: Sequence[float]) -> Point:
        x, y = position
        return round(160 + self.scale * (x - self.x), 2), round(160 + self.scale * (y - self.y), 2)

    def player_samples(self, frame: Record) -> dict[int, Record]:
        samples = {s["player"]: s for s in frame["players"]}
        samples.update({p: choices[0] for p, choices in self.choices[frame["time_ms"]].items() if choices})
        for player in frame.get("dead_players", []):
            samples.pop(player, None)
        for sample in (*frame.get("dead_positions", []), *frame.get("zero_hp", [])):
            samples.pop(sample["player"], None)
        return samples

    def replay_position(self, at: int, player: int) -> Point | None:
        contact = self.replay[at].contacts.get(player)
        if contact is not None:
            return contact.position
        if choices := self.choices[at].get(player):
            x, y = choices[0]["position"]
            return x, y
        return self.interpolated[at].get(player)

    def circles(self, cast: Record) -> tuple[Circle, Circle | None]:
        x, y = self.point(cast["position"])
        inner, outer = _radii(cast["footprint"])
        return (Circle(x, y, round(inner * self.scale, 2)),
                None if outer is None else Circle(x, y, round(outer * self.scale, 2)))

    def viewport(self, frames: Iterable[Record], dodges: Iterable[Point]) -> tuple[float, float, float]:
        """Fit both views of the displayed sequence after hit checks and dodge placement."""
        shapes = [Circle(160, 160, 11)]  # Boss diamond, including its stroke.
        for frame in frames:
            at = frame["time_ms"]
            front = max(frame["radius"] or 0, self.replay[at].radius or 0)
            shapes.append(Circle(160, 160, front * self.scale + 1))
            for cast in frame["casts"]:
                if cast.get("footprint"):
                    inner, outer = self.circles(cast)
                    rim = outer or inner
                    shapes.append(Circle(rim.x, rim.y, rim.radius + 1))
                shapes.append(Circle(*self.point(cast["position"]), 6))
            for readings in self.choices[at].values():
                shapes.extend(Circle(*self.point(s["position"]), 5) for s in readings)
            for sample in self.player_samples(frame).values():
                shapes.append(Circle(*self.point(sample["position"]), 9))
                if point := self.replay_position(at, sample["player"]):
                    shapes.append(Circle(*self.point(point), 9))
            shapes.extend(Circle(*self.point(s["position"]), 5) for s in frame.get("dead_positions", []))
            shapes.extend(Circle(*self.point(p), 10) for locations in self.packet_positions[at].values() for p in locations)
            disputed = {p for c in self.checks[at] for view in (c.replay, c.logged) for p in view.conflicting_players}
            disputed.intersection_update(s["player"] for s in frame["players"] if s["time_ms"] < at)
            shapes.extend(Circle(*self.point(s["position"]), 4) for s in frame.get("next_positions", [])
                          if s["player"] in disputed)
        shapes.extend(Circle(*point, 9) for point in dodges)
        left, right = min(c.x - c.radius for c in shapes), max(c.x + c.radius for c in shapes)
        top, bottom = min(c.y - c.radius for c in shapes), max(c.y + c.radius for c in shapes)
        # Four display units on each side, plus a footer for the scale and axes.
        # Limit magnification for an occurrence with only coincident symbols.
        size = max((right - left) * 320 / 312, (bottom - top) * 320 / 292, 160)
        return (left + right - size) / 2, (top + bottom - size * 300 / 320) / 2, size

    def outcome_regions(self, frame: Record, dead: set[int]) -> list[OutcomeRegion]:
        """Where the packet outcomes rule out a centre, conditional on disk bounds and eligibility."""
        known = set(self.player_samples(frame))
        known.update(h["player"] for h in frame.get("health", []) if h["hp"] > 0)
        damaged = {c["event"]: frozenset(h["player"] for h in c.get("hits", [])
                                         if type(amount := h.get("amount")) is int and amount > 0)
                   for c in frame["casts"]}
        known.update(p for recipients in damaged.values() for p in recipients)
        living = known - dead - {s["player"] for s in [*frame.get("zero_hp", []), *frame.get("dead_positions", [])]}
        regions = []
        for check in self.checks[frame["time_ms"]]:
            cast = check.cast
            footprint = cast["footprint"]
            if (footprint.get("display_basis") not in ("stationary", "stationary_candidate")
                    or footprint["stationary"].get("status") not in ("supported", "limited")):
                continue
            inner, outer = self.circles(cast)
            if outer is None or outer.radius <= inner.radius:
                continue
            if check.complete and (misses := living - check.recipients):
                regions.append(OutcomeRegion(cast["event"], inner, False, frozenset(misses)))
            if hits := damaged[cast["event"]] & living:
                regions.append(OutcomeRegion(cast["event"], outer, True, hits))
        return regions

    def _checks(self, frame: Record) -> list[CastCheck]:
        checks = []
        at = frame["time_ms"]
        samples = self.player_samples(frame)
        exact = {p for p, s in samples.items() if s["time_ms"] == at}
        logged = {p: self.point(s["position"]) for p, s in samples.items()}
        replay = {s["player"]: self.point(self.replay_position(at, s["player"]) or s["position"])
                  for s in samples.values()}
        for cast in frame["casts"]:
            footprint = cast.get("footprint")
            if not footprint:
                continue
            inner, outer = self.circles(cast)
            hits = frozenset(h["player"] for h in cast.get("hits", []))
            complete = cast.get("hit_players") == len(hits)
            # Only living dots have positions in frame.players. A corpse or a
            # missing coordinate cannot corroborate or contradict this cast.
            def compare(points: dict[int, Point]) -> PositionCheck:
                inside = {p for p, centre in points.items() if inner.contains(centre)}
                edge = {p for p, centre in points.items()
                        if outer is not None and p not in inside and outer.contains(centre, inclusive=False)}
                return PositionCheck(frozenset(inside - hits) if complete else frozenset(),
                                     frozenset((hits & points.keys()) - inside - edge), frozenset(edge))

            replay_check, logged_check = compare(replay), compare(logged)
            replay_players, logged_players = replay_check.conflicting_players, logged_check.conflicting_players
            sources = set()
            if exact & (replay_players | logged_players):
                sources.add("cast_time")
            sources.update("nearest" if self.choices[at].get(p) else "held" for p in logged_players - exact)
            for player in replay_players - exact:
                if player in self.replay[at].contacts:
                    sources.add("contact_estimate")
                elif player in self.interpolated[at]:
                    sources.add("interpolated")
                else:
                    sources.add("nearest" if self.choices[at].get(player) else "held")
            checks.append(CastCheck(cast, replay_check, logged_check, frozenset(sources), hits, complete))
        return checks


def frame_events(frame: Record) -> set[int]:
    """Original events selectable by a wipe callout at this frame's time."""
    return set(frame.get("removals", [])) | {c["event"] for c in frame.get("casts", [])}


def selectable_cast_events(frame: Record, anchor_event: int | None,
                           linked_events: frozenset[tuple[int, int]] = frozenset()) -> set[int]:
    """Include individually linked casts even when they coincide with another mechanic."""
    casts = frame.get("casts", [])
    primary = {c["event"] for c in primary_casts(casts, anchor_event)}
    return primary | {c["event"] for c in casts if c.get("footprint") or (frame["time_ms"], c["event"]) in linked_events}


def mechanic_steps(finding: Record, linked_events: frozenset[tuple[int, int]] = frozenset()) -> dict[int, Record]:
    """Keep original frame indices for milestones, AoE evidence and linked events."""
    anchor = finding.get("anchor", {})
    onset = finding.get("onset_ms")
    steps = {}
    for index, frame in enumerate(finding.get("map_frames", [])):
        at = frame["time_ms"]
        if (at in (anchor.get("time_ms"), onset) or frame.get("removals")
                or selectable_cast_events(frame, anchor.get("event"), linked_events)):
            steps[index] = frame
    return steps


def iter_disputed_casts(finding: Record) -> Iterator[tuple[int, int, CastCheck]]:
    """Keep local position disagreements and cross-pull radius conflicts separately inspectable."""
    frames = finding.get("map_frames", [])
    if any(c.get("footprint") for frame in frames for c in frame["casts"]):
        geometry = MapGeometry(finding)
        for index, frame in mechanic_steps(finding).items():
            for check in geometry.checks[frame["time_ms"]]:
                if check.disputed:
                    yield index, frame["time_ms"], check


def disputed_cast_events(finding: Record) -> set[int]:
    """Count each cast once across both map views and its comparison evidence."""
    return {check.cast["event"] for _, _, check in iter_disputed_casts(finding)}
