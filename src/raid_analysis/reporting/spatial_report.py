"""Draw a fitted radial front and the spatial evidence for each observed moment."""

from bisect import bisect_left
from collections import defaultdict
from html import escape
from math import dist, floor, log10

from ..mechanics.cast_context import cast_waves, primary_casts
from ..mechanics.packet_evidence import logged_duration_ms
from ..service import Record, enemy_label, player_label, short_player_labels
from .brief import early_removal_events
from .cast_clearance import Clearance, cast_clearance
from .contact_replay import ContactPoint, Point
from .job_colours import PARTY_ROLE_ORDER, job_colour, job_role
from .map_geometry import MapGeometry, OutcomeRegion, frame_events, mechanic_steps, selectable_cast_events
from .map_health_report import consequence_row, delayed_consequences, health_cell, impact_sources, roster_outcomes
from .map_hit_report import conflict_evidence, hit_readout, packet_markers
from .report_icon import job_label
from .time_format import elapsed_clock

_LIFE_EVIDENCE = {"resurrection": "resurrection recorded", "cast_started": "began casting",
                  "positive_hp": "positive HP recorded", "later_death": "another death recorded"}


def _clock(at: int) -> str:
    return elapsed_clock(at, precise=True)


def _timer_text(remaining_ms: float) -> str:
    if remaining_ms < 60_000:
        return f"{remaining_ms / 1000:.3f} s"
    minutes, seconds = divmod(int(remaining_ms) // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s"


def _application_timer(application: Record, applied: int | None, at: int) -> str:
    duration = logged_duration_ms(application)
    if applied is None or duration is None:
        return "Timer unknown"
    remaining = duration - (at - applied)
    return _timer_text(remaining) if remaining > 0 else "Timer elapsed"


def _sample_label(name: str, job_name: str, sample_time: int, frame_time: int, ending: bool) -> str:
    state = "last sampled" if sample_time < frame_time else "updated"
    label = f"{name} · {job_name} · {state} at {_clock(sample_time)}"
    return label + " · debuff ended" if ending else label


def _centre_reading(sample: Record | None, frame: Record, anchor: Record) -> str:
    if sample is None:
        return "Centre unknown at resolution."
    age = frame["time_ms"] - sample["time_ms"]
    if age:
        return f"Last centre sample {age:,} ms earlier."
    if frame["radius"] is None:
        return "Centre sampled at resolution."
    gap = dist(anchor["position"], sample["position"]) - frame["radius"]
    if gap == 0:
        return "Sampled centre on the estimated edge."
    side = "outside" if gap > 0 else "inside"
    magnitude = abs(gap)
    units = round(magnitude)
    amount = "under 1 log unit" if magnitude < 1 else f"≈{units:,} log unit{'s' if units != 1 else ''}"
    return f"Sampled centre {amount} {side} the estimated edge."


def _contact_reading(contact: ContactPoint) -> str:
    if not contact.estimated:
        return "Contact at sampled centre."
    if contact.method == "interpolated":
        return "Contact centre estimated from surrounding position samples."
    return "Contact centre estimated along last known direction."


def _player_dot(x: float, y: float, ending: bool) -> str:
    centre = f'cx="{x:.2f}" cy="{y:.2f}"'
    halo = f'<circle class="map-halo" {centre} r="8"/>' if ending else ""
    return f'{halo}<circle class="map-dot" {centre} r="4.8"/>'


def _conflict_square(centre: Point, basis: str, events: str) -> str:
    x, y = centre
    kind = "observed" if basis == "observed" else "estimate"
    label = {"observed": "Measured centre", "replay": "Replay estimate", "held": "Last known position"}[basis]
    return (f'<rect class="map-disputed-dot" data-kind="{kind}" data-basis="{basis}" data-cast-events="{events}" '
            f'x="{x - 6:.2f}" y="{y - 6:.2f}" width="12" height="12">'
            f'<title>{label} disagrees with cast hits (events {events})</title></rect>')


def _position_source(sample: Record) -> str:
    side = sample.get("resource_side")
    kind = sample.get("event_type")
    if not side or not kind:
        return ""
    tick = " tick" if sample.get("tick") else ""
    return f" · {kind}{tick}, {side} coordinates"


def _extent_label(footprint: Record) -> str:
    basis = footprint.get("display_basis")
    if basis in ("stationary", "stationary_candidate"):
        stationary = footprint["stationary"]
        label = "Provisional" if basis == "stationary_candidate" else "Estimated"
        detail = " · limited sampling directions" if basis == "stationary_candidate" and not (
            stationary.get("surrounding_hits") and stationary.get("surrounding_misses")) else ""
        return (f'{label} AoE edge {stationary["lower"]:.1f}–{stationary["upper"]:.1f} log units '
                f'from stationary samples{detail}.')
    reach = footprint["observed_reach"]
    if footprint.get("status") == "contradicted":
        label = f'AoE edge unresolved. Circle shows disputed cast-time reach {reach:.1f} log units.'
    else:
        label = f'Cast AoE estimate · furthest sampled hit {reach:.1f} log units.'
    stationary = footprint.get("stationary", {})
    if stationary.get("status") == "limited":
        label += (f' Stationary samples suggest {stationary["lower"]:.1f}–{stationary["upper"]:.1f} '
                  'log units with insufficient independent coverage.')
    return label


def _cast_hits(casts: list[Record], names: dict[int, str], losses: dict[int, str], avoidable: set[int]) -> str:
    packets: dict[int, set[int]] = defaultdict(set)
    for cast in casts:
        for hit in cast.get("hits", []):
            packets[hit["player"]].add(hit["event"])
    complete = all(cast.get("hit_players") == len({hit["player"] for hit in cast.get("hits", [])})
                   for cast in casts)
    if not packets:
        return "0 player hits." if complete else "Hit count unknown."
    recipients = []
    for player, events in sorted(packets.items()):
        label = player_label(player, names)
        if len(events) > 1:
            label += f" ×{len(events)}"
        outcomes = sorted({losses[event] for event in events if event in losses})
        survived = len((events & avoidable) - losses.keys())
        if survived:
            outcomes.append("avoidable, survived" if len(events) == 1
                            else f"{survived} avoidable {'hit' if survived == 1 else 'hits'} survived")
        if outcomes:
            label += f" ({', '.join(outcomes)})"
        recipients.append(label)
    count = sum(len(events) for events in packets.values())
    return f"{'' if complete else 'At least '}{count} {'hit' if count == 1 else 'hits'} on {', '.join(recipients)}."


def _references_by_pull(refs: list[str]) -> str:
    groups: dict[str, set[int]] = defaultdict(set)
    for ref in refs:
        pull, event = ref.rsplit("/event ", 1)
        groups[pull].add(int(event))
    return " · ".join(f"{pull} · {'event' if len(events) == 1 else 'events'} {', '.join(map(str, sorted(events)))}"
                      for pull, events in groups.items())


def _outcome_overlay(regions: list[OutcomeRegion], panel_id: str, viewport: tuple[float, float, float]) -> str:
    if not regions:
        return ""
    shapes = []
    x, y, size = viewport
    bounds = f"M{x:.2f} {y:.2f}H{x + size:.2f}V{y + size:.2f}H{x:.2f}Z"
    for region in regions:
        circle = region.circle
        players = " ".join(str(p) for p in sorted(region.players))
        attrs = f'class="map-ruled-out" data-event="{int(region.event)}" data-players="{players}"'
        if region.outside:
            # Cut an open disk out of the map rectangle. Each hit rules out
            # its own exterior; stacking the shapes retains their union.
            left, right = circle.x - circle.radius, circle.x + circle.radius
            arc = f"A{circle.radius:.2f} {circle.radius:.2f} 0 1 0"
            shapes.append(f'<path {attrs} fill-rule="evenodd" d="{bounds} M{left:.2f} {circle.y:.2f}'
                          f' {arc} {right:.2f} {circle.y:.2f} {arc} {left:.2f} {circle.y:.2f}Z"/>')
        else:
            shapes.append(f'<circle {attrs} cx="{circle.x:.2f}" cy="{circle.y:.2f}" r="{circle.radius:.2f}"/>')
    return f'<g id="{panel_id}-outcomes" class="map-outcome-regions">{"".join(shapes)}</g>'


def _outcome_description(regions: list[OutcomeRegion], player: int) -> str:
    parts = []
    for outside, description in ((False, "inside the core"), (True, "at or beyond the outer edge")):
        events = [str(r.event) for r in regions if r.outside == outside and player in r.players]
        if events:
            unit = "cast" if len(events) == 1 else "casts"
            parts.append(f"{description} of {unit} {', '.join(events)}")
    return ("Assuming disk geometry and hit eligibility, the records rule out " + " and ".join(parts) + "."
            if parts else "")


def _unreported_deaths(frames: list[Record], steps: dict[int, Record],
                       consequences: dict[int, list[Record]]) -> dict[tuple[int, int], list[Record]]:
    """Show an otherwise unaccounted loss once, at the first milestone after its source event."""
    times = [frame["time_ms"] for frame in steps.values()]
    notes: dict[tuple[int, int], list[Record]] = defaultdict(list)
    if not times:
        return notes
    explained = {hit["death_event"] for hits in consequences.values() for hit in hits if "death_event" in hit}
    explained.update(hit["death_event"] for frame in steps.values() for cast in frame["casts"]
                     for hit in cast.get("hits", []) if "death_event" in hit)
    for frame in frames:
        for death in frame.get("deaths", []):
            source = death.get("lethal_hit") or death
            at = source["time_ms"]
            if death["event"] in explained or not times[0] <= at <= times[-1]:
                continue
            notes[times[bisect_left(times, at)], death["player"]].append(death)
    return notes


class _Diagram:
    def __init__(self, finding: Record, result: Record, callouts: frozenset[tuple[int, int]] = frozenset()):
        self.finding = finding
        self.anchor = finding["anchor"]
        self.geometry = MapGeometry(finding)
        self.names = result.get("player_names", {})
        self.short_names = short_player_labels(self.names)
        self.enemies = result.get("enemy_names", {})
        self.carriers = {c["player"]: c for c in finding["carriers"]}
        self.jobs = result.get("player_jobs", {})
        self.party = sorted(self.jobs.keys() | self.carriers.keys(),
                            key=lambda p: (PARTY_ROLE_ORDER.index(job_role(self.jobs.get(p))), p))
        self.removal_times = {event: frame["time_ms"] for frame in finding["map_frames"] for event in frame["removals"]}
        self.effects_by_player: dict[int, list[Record]] = defaultdict(list)
        for effect in finding.get("effect_intervals", []):
            self.effects_by_player[effect["player"]].append(effect)
        self.effect_names = {e["name"] for e in finding.get("effect_intervals", [])}
        self.deaths_by_player: dict[int, list[Record]] = defaultdict(list)
        for death in result.get("map_deaths", []):
            self.deaths_by_player[death["player"]].append(death)
        self.outcome_regions = {}
        self.clearances: dict[tuple[int, int, bool], Clearance] = {}
        self.losses = delayed_consequences(finding, result)
        self.roster_hits = roster_outcomes(finding["map_frames"], self.losses)
        self.linked_events = callouts | frozenset(
            (f["time_ms"], c["event"]) for f in finding["map_frames"] for c in f["casts"]
            if c["event"] in self.roster_hits)
        self.steps = mechanic_steps(finding, self.linked_events)
        self.death_notes = _unreported_deaths(finding["map_frames"], self.steps, self.losses)
        for frame in self.steps.values():
            at = frame["time_ms"]
            dead = {p for p, spans in self.deaths_by_player.items()
                    if any(d["time_ms"] <= at and (d["end_ms"] is None or at < d["end_ms"]) for d in spans)}
            self.outcome_regions[at] = self.geometry.outcome_regions(frame, dead)
            if at in self.geometry.disputed_frames:
                for sample in frame["players"]:
                    player = sample["player"]
                    if sample["time_ms"] == at or player in dead:
                        continue
                    for replay in (False, True):
                        replayed = self.geometry.replay_position(at, player) if replay else None
                        centre = self.geometry.point(replayed or sample["position"])
                        alternative = cast_clearance(self.geometry, frame, player, centre, replay=replay)
                        if alternative:
                            self.clearances[at, player, replay] = alternative
        self.viewport = self.geometry.viewport(self.steps.values(), (c.point for c in self.clearances.values() if c.point))

    def _roster_status(self, carrier: Record | None, at: int) -> str:
        if carrier is None:
            return "—"
        applied = self.finding.get("time_ms")
        if applied is not None and at < applied:
            return "Not applied"
        removed = carrier.get("removal_ms", self.removal_times.get(carrier["removal_event"]))
        exclusion = carrier.get("excluded")
        if removed is not None and carrier["removal_event"] is not None and at >= removed:
            if exclusion == "dispel":
                return "Dispelled"
            return "Removed" if exclusion else "Cleansed"
        uncertain = carrier.get("timer_uncertain_ms")
        if uncertain is not None and at >= uncertain:
            return "Timer unknown"
        if "timer_uncertain_ms" not in carrier and exclusion not in (None, "censored", "possible_expiry", "dispel"):
            return "Timer unknown"
        return _application_timer(carrier, applied, at)

    def _gap_line(self, sample: Record, frame: Record, x: float, y: float) -> str:
        radius = frame["radius"]
        if radius is None or sample["time_ms"] != frame["time_ms"]:
            return ""
        distance = dist(sample["position"], self.anchor["position"])
        if distance == 0 or distance == radius:
            return ""
        edge_x = 160 + (x - 160) * radius / distance
        edge_y = 160 + (y - 160) * radius / distance
        return (f'<line class="map-gap" x1="{edge_x:.2f}" y1="{edge_y:.2f}" '
                f'x2="{x:.2f}" y2="{y:.2f}"/>')

    def _position_note(self, frame: Record) -> str:
        at = frame["time_ms"]
        ages = [at - s["time_ms"] for s in frame["players"]]
        if not ages:
            return ""
        direct = ages.count(0)
        earlier = [age for age in ages if age > 0]
        log = [f"{direct} at frame time"] if direct else []
        if earlier:
            low, high = min(earlier), max(earlier)
            span = f"{low / 1000:.3f}" if low == high else f"{low / 1000:.3f}–{high / 1000:.3f}"
            log.append(f"{len(earlier)} from {span} s earlier")
        contacts = {p for p, c in self.geometry.replay[at].contacts.items() if c.estimated}
        between = len(self.geometry.interpolated[at].keys() - contacts)
        held = len(earlier) - between - len(contacts)
        counts = [(direct, "at frame time"), (between, "interpolated"),
                  (len(contacts), "at reconstructed contact"), (held, "last known")]
        replay = ", ".join(f"{n} {label}" for n, label in counts if n)
        return (f'<p class="map-note">Player positions · {replay}.</p>'
                f'<p class="map-note">Logged positions · {", ".join(log)}.</p>')

    def _sample_marks(self, sample: Record, following: Record | None, at: int, held_events: str) -> str:
        """Show the observations that bracket a rejected estimate, with their original times."""
        marks = []
        if following is not None:
            x, y = self.geometry.point(sample["position"])
            nx, ny = self.geometry.point(following["position"])
            marks.append(f'<line class="map-sample-chord" x1="{x:.2f}" y1="{y:.2f}" '
                         f'x2="{nx:.2f}" y2="{ny:.2f}"><title>Straight line between samples</title></line>')
        for point in (sample, following):
            if point is None:
                continue
            x, y = self.geometry.point(point["position"])
            offset = point["time_ms"] - at
            when = "before" if offset < 0 else "after"
            title = f'Position sampled {abs(offset) / 1000:.3f} s {when} cast · event {point["event"]}'
            evidence = ""
            if point is sample and held_events:
                evidence = f' data-cast-events="{held_events}"'
                title += f" · holding this position disagrees with cast hits (events {held_events})"
            marks.append(f'<circle class="map-sample-point" data-event="{int(point["event"])}" data-side="{when}"'
                         f'{evidence} data-time-ms="{int(point["time_ms"])}" cx="{x:.2f}" cy="{y:.2f}" r="2.6">'
                         f'<title>{title}</title></circle>')
        return "".join(marks)

    def _conflict_marker(self, sample: Record, frame: Record, replayed: Point, resolving: bool) -> str | None:
        player, at = sample["player"], frame["time_ms"]
        checks = self.geometry.checks[at]
        replay_events = " ".join(str(c.cast["event"]) for c in checks if player in c.replay.conflicting_players)
        held_events = " ".join(str(c.cast["event"]) for c in checks if player in c.logged.conflicting_players)
        if not (replay_events or held_events):
            return None

        held = self.geometry.point(sample["position"])
        if sample["time_ms"] == at:
            square = _conflict_square(held, "observed", held_events)
            gap = self._gap_line(sample, frame, *held) if resolving else ""
            return _player_dot(*held, resolving) + f'<g class="map-log-only">{gap}{square}</g>'

        following = next((p for p in frame.get("next_positions", []) if p["player"] == player), None)
        sources = self._sample_marks(sample, following, at, held_events)
        replay_dodge = self.clearances.get((at, player, True))
        from_replay = replay_dodge is not None and replay_dodge.point is not None
        dodge = replay_dodge if from_replay else self.clearances.get((at, player, False))
        if replay_events:
            sources += _conflict_square(replayed, "replay", replay_events)
        else:
            rx, ry = replayed
            sources += (f'<circle class="map-replay-centre" cx="{rx:.2f}" cy="{ry:.2f}" r="4.3">'
                        '<title>Replay estimate</title></circle>')
            sources += _conflict_square(held, "held", held_events)

        # A replay dodge stays stationary when its evidence is revealed.
        # If only the earlier position conflicts, keep its illustration in the log view.
        shared = ""
        if dodge and dodge.point is not None:
            x, y = replayed if from_replay else held
            dx, dy = dodge.point
            offset = dist((x, y), (dx, dy)) / self.geometry.scale
            title = escape(f'{player_label(player, self.names)} · possible dodge · '
                           f'about {offset:.0f} log units from this estimate to clear the fitted rims')
            refs = " ".join(str(e) for e in dodge.events)
            marker = (f'<g class="map-clearance-point" data-cast-events="{refs}"><title>{title}</title>'
                      f'{_player_dot(dx, dy, resolving)}</g>')
            sources += f'<line class="map-clearance-line" x1="{x:.2f}" y1="{y:.2f}" x2="{dx:.2f}" y2="{dy:.2f}"/>'
            if from_replay:
                shared = marker
            else:
                if replay_events and held != replayed:
                    sources += _conflict_square(held, "held", held_events)
                sources += marker
        normal = "" if replay_events else f'<g class="map-replay-only">{_player_dot(*replayed, resolving)}</g>'
        return f'{normal}<g class="map-log-only">{sources}</g>{shared}'

    def _player(self, sample: Record, frame: Record, ending: set[int], panel_id: str) -> str:
        player = sample["player"]
        x, y = self.geometry.point(sample["position"])
        job = self.jobs.get(player)
        title = _sample_label(player_label(player, self.names), job_label(job), sample["time_ms"],
                              frame["time_ms"], player in ending)
        resolved = player in ending
        state = " ending" if resolved else ""
        at = frame["time_ms"]
        position = self.geometry.replay_position(at, player)
        replayed = self.geometry.point(position) if position is not None else (x, y)
        dot = self._conflict_marker(sample, frame, replayed, resolved)
        if dot is None:
            dot = _player_dot(x, y, resolved)
            if resolved:
                dot = self._gap_line(sample, frame, x, y) + dot
            if position is not None:
                contact = self.geometry.replay[at].contacts.get(player)
                reading = _contact_reading(contact) if contact else "Position interpolated between recorded samples."
                attribute = f'data-contact="{contact.method}"' if contact else 'data-position="interpolated"'
                replay_title = escape(f"{player_label(player, self.names)} · {reading}")
                dot = (f'<g class="map-log-only"><title>{escape(title)}</title>{dot}</g>'
                       f'<g class="map-replay-only" {attribute}><title>{replay_title}</title>'
                       f'{_player_dot(*replayed, resolved)}</g>')
        return (f'<g id="{panel_id}-player-{int(player)}" class="map-player{state}" '
                f'style="--job-colour:{job_colour(job)}" data-event="{int(sample["event"])}" '
                f'data-player="{int(player)}" data-time-ms="{int(sample["time_ms"])}"><title>{escape(title)}</title>{dot}</g>')

    def _dead_player(self, sample: Record, panel_id: str) -> str:
        player = sample["player"]
        job = self.jobs.get(player)
        x, y = self.geometry.point(sample["position"])
        if "zero_ms" in sample:
            when = f"Dead · measured zero HP at {_clock(sample['zero_ms'])}"
            evidence = f'data-zero-ms="{int(sample["zero_ms"])}" data-zero-event="{int(sample["zero_event"])}"'
        else:
            when = f"Dead · death recorded at {_clock(sample['death_ms'])}"
            evidence = f'data-death-ms="{int(sample["death_ms"])}" data-death-event="{int(sample["death_event"])}"'
        title = escape(f"{player_label(player, self.names)} · {job_label(job)} · {when}"
                       f" · last sampled at {_clock(sample['time_ms'])}")
        return (f'<g id="{panel_id}-player-{int(player)}" class="map-player dead" data-player="{int(player)}" '
                f'style="--job-colour:{job_colour(job)}" data-event="{int(sample["event"])}" '
                f'data-time-ms="{int(sample["time_ms"])}" {evidence} transform="translate({x:.2f} {y:.2f})">'
                f'<title>{title}</title><path class="map-dead-cross" '
                'd="M-3 -4.5 0 -1.5 3 -4.5 4.5 -3 1.5 0 4.5 3 3 4.5 0 1.5 -3 4.5 -4.5 3 -1.5 0 -4.5 -3Z"/>'
                '</g>')

    def plot(self, frame: Record, ending: set[int], panel_id: str) -> str:
        title = f"Cast locations and player samples at {_clock(frame['time_ms'])}"
        x0, y0, size = self.viewport
        unit = size / 320
        parts = [f'<svg class="map-plot" viewBox="{x0:.4f} {y0:.4f} {size:.4f} {size:.4f}" role="img" aria-label="{title}">',
                 f'<title>{title}</title>', _outcome_overlay(self.outcome_regions[frame["time_ms"]], panel_id, self.viewport),
                 f'<path class="map-guides" d="M{x0 + 4*unit:.2f} 160H{x0 + 316*unit:.2f} '
                 f'M160 {y0 + 4*unit:.2f}V{y0 + 296*unit:.2f}"/>']
        for cast in frame["casts"]:
            footprint = cast.get("footprint")
            if not footprint:
                continue
            circle, outer = self.geometry.circles(cast)
            style = " anchor-aoe" if cast["event"] == self.anchor["event"] else ""
            label = escape(f"{cast['name']} · {_extent_label(footprint)}")
            parts.append(f'<circle class="map-aoe{style}" data-event="{int(cast["event"])}" '
                         f'cx="{circle.x:.2f}" cy="{circle.y:.2f}" r="{circle.radius:.2f}"><title>{label}</title></circle>')
            if outer is not None:
                middle = (circle.radius + outer.radius) / 2
                width = outer.radius - circle.radius
                parts.append(f'<circle class="map-aoe-band{style}" data-event="{int(cast["event"])}" '
                             f'data-outer-r="{outer.radius:.2f}" cx="{circle.x:.2f}" cy="{circle.y:.2f}" '
                             f'r="{middle:.3f}" stroke-width="{width:.2f}"><title>{label}</title></circle>')
        radius = frame["radius"]
        if radius is not None:
            parts.append(f'<circle class="map-front map-log-only" cx="160" cy="160" r="{radius * self.geometry.scale:.2f}"/>')
        origin = escape(f"{enemy_label(self.anchor['source'], self.enemies)} · {self.anchor['name']} at {_clock(self.anchor['time_ms'])}")
        parts.append(f'<path class="map-origin" data-event="{int(self.anchor["event"])}" '
                     f'd="M160 151l9 9-9 9-9-9Z"><title>{origin}</title></path>')

        for cast in frame["casts"]:
            if cast["event"] == self.anchor["event"]:
                continue
            x, y = self.geometry.point(cast["position"])
            actor = enemy_label(cast["source"], self.enemies)
            title = escape(f"{actor} · {cast['name']} · event {cast['event']}")
            parts.append(f'<g class="map-cast" data-event="{int(cast["event"])}" data-source="{int(cast["source"])}" '
                         f'transform="translate({x:.2f} {y:.2f})"><title>{title}</title>'
                         '<path d="M0 -5.5L5 4H-5Z"/></g>')

        # Keep the resolving carrier visible at shared coordinates until the reader
        # singles out another carrier through the roster.
        for sample in frame.get("dead_positions", []):
            parts.append(self._dead_player(sample, panel_id))
        for sample in sorted(frame["players"], key=lambda s: s["player"] in ending):
            parts.append(self._player(sample, frame, ending, panel_id))
        parts.append(packet_markers(self.geometry, frame["time_ms"], panel_id, self.names, self.jobs))
        # Paint the continuous replay edge through the resolving dot, including its interior.
        radius = self.geometry.replay[frame["time_ms"]].radius
        if radius is not None:
            parts.append(f'<circle class="map-front map-replay-only" cx="160" cy="160" r="{radius * self.geometry.scale:.2f}"/>')

        # A scale in raw log units keeps the map independent of game-specific conversions.
        target = 62 * unit / self.geometry.scale
        decade = 10 ** floor(log10(target))
        length = max(n * decade for n in (1, 2, 5) if n * decade <= target)
        end = 8 + length * self.geometry.scale / unit
        parts.append(f'<g transform="translate({x0:.4f} {y0:.4f}) scale({unit:.7f})">'
                     f'<path class="map-scale" d="M8 316v-3H{end:.2f}v3"/>'
                     f'<text class="map-scale-label" x="8" y="309">{length:g} log units</text>'
                     '<text class="map-scale-label" x="312" y="313" text-anchor="end">Log X → · Y ↓</text></g></svg>')
        return "".join(parts)

    def caption(self, frame: Record, ending: set[int], early: set[int]) -> tuple[str, str]:
        at = frame["time_ms"]
        deaths = frame.get("deaths", [])
        flagged = bool(deaths or early or frame_events(frame) & self.losses.keys())
        avoidable = {h["event"] for c in frame["casts"] for h in c.get("hits", []) if h.get("avoidable_evidence")}

        def names(players: set[int]) -> str:
            return ", ".join(player_label(p, self.names) for p in sorted(players))

        parts = []
        outcomes = frame.get("health_outcomes", [])
        impacts = [h for h in outcomes if h["hit_ms"] == at]
        main_casts = primary_casts(frame["casts"], self.anchor["event"])
        groups: dict[tuple[int, int, str], list[Record]] = defaultdict(list)
        for cast in sorted(frame["casts"], key=lambda cast: cast not in main_casts):
            groups[cast["source"], cast["ability"], cast["name"]].append(cast)
        for (source, _, name), group in groups.items():
            main = [cast for cast in group if cast in main_casts]
            instances = {c["instance"] for c in main or group if c.get("instance") is not None}
            repeat = f" ×{len(instances)}" if len(instances) > 1 else ""
            label = f"{enemy_label(source, self.enemies)} · {name}{repeat}"
            losses = {hit["hit_event"]: self._loss_label(hit) for cast in group
                      for hit in self.losses.get(cast["event"], [])}
            losses.update((hit["event"], "lethal") for cast in group for hit in cast.get("hits", [])
                          if hit.get("death_event") is not None)
            parts.append(f"{label} resolved · {_cast_hits(group, self.short_names, losses, avoidable)}")
            flagged |= bool(losses)
        if early:
            parts.append(f"{self.finding['status_name']} ended too early on {names(early)}.")
        if remaining := ending - early:
            parts.append(f"{self.finding['status_name']} ended on {names(remaining)}.")
        for player in sorted(ending):
            removal = self.carriers[player]["removal_event"]
            consequences: dict[tuple[str, str], set[int]] = defaultdict(set)
            for hit in self.losses.get(removal, []):
                consequences[hit["name"], self._loss_label(hit)].add(hit["player"])
            for (ability, outcome), victims in consequences.items():
                origin = f"{player_label(player, self.short_names)}’s debuff → " if len(ending) > 1 else ""
                recipients = ", ".join(player_label(v, self.short_names) for v in sorted(victims))
                if outcome == "lethal":
                    parts.append(f"{origin}{ability} killed {recipients}.")
                elif outcome == "0% HP":
                    parts.append(f"{origin}{ability} left {recipients} at 0% HP.")
                else:
                    parts.append(f"{origin}{ability} · linked closing loss for {recipients}.")
        if at == self.finding["onset_ms"]:
            parts.append("Estimated start of expansion.")
        flagged |= any(h.get("death_event") is not None for h in impacts)
        confirmed = {d["player"] for d in deaths}
        if confirmed:
            parts.append(f"Dead · {names(confirmed)}.")
        zero_players = {z["player"] for z in frame.get("zero_hp", []) if z["time_ms"] == at}
        if unconfirmed := zero_players - confirmed:
            parts.append(f"Dead · {names(unconfirmed)} (measured HP only).")
        receipts: dict[tuple[str, bool], set[int]] = defaultdict(set)
        applied_events = {h["hit_event"] for h in impacts}
        for r in frame.get("damage_receipts", []):
            if r["event"] not in applied_events:
                receipts[r["name"], r.get("death_event") is not None].add(r["player"])
        for (name, lethal_hit), players in receipts.items():
            action = "lethal hit" if lethal_hit else "damage received"
            parts.append(f"{name} {action} · {names(players)}.")
            flagged |= lethal_hit
        marker = "map-warning-mark" if flagged else "map-avoidable-mark" if avoidable else ""
        return " ".join(parts), marker

    @staticmethod
    def _loss_label(hit: Record) -> str:
        if hit.get("death_event") is not None:
            return "lethal"
        if (hit.get("after") or {}).get("hp") == 0 and not hit.get("after_conflict_events"):
            return "0% HP"
        return "closing loss"

    def _figure_caption(self, frame: Record, ending: set[int]) -> str:
        at = frame["time_ms"]
        checks = self.geometry.checks[at]
        who = enemy_label(self.anchor["source"], self.enemies, disambiguate=False)
        keys = [("origin-key", who)]
        cast_actors = {enemy_label(c["source"], self.enemies, disambiguate=False) for c in frame["casts"]
                       if c["event"] != self.anchor["event"]}
        if cast_actors:
            keys.append(("cast-key", next(iter(cast_actors)) if len(cast_actors) == 1 and who not in cast_actors
                         else "Enemy cast"))
        if checks:
            keys.append(("aoe-key", "AoE estimate"))
        if self.geometry.replay[at].radius is not None:
            keys.append(("front-key map-replay-only", "Expanding ring"))
        if frame["radius"] is not None:
            keys.append(("front-key map-log-only", "Fitted ring"))
        if any(s["player"] in ending for s in frame["players"]):
            keys.append(("ending-key", "Debuff ended"))
        if frame.get("dead_positions"):
            keys.append(("dead-key", "Dead"))
        if self.geometry.packet_positions[at]:
            keys.append(("map-packet-key map-log-only", "Hit sample"))
        if self.outcome_regions[at]:
            keys.append(("map-outcome-key", "Ruled out"))

        earlier = {s["player"] for s in frame["players"] if s["time_ms"] < at}
        dodges = {replay: {p for p in earlier if (alt := self.clearances.get((at, p, replay))) and alt.point is not None}
                  for replay in (True, False)}
        if dodges[True]:
            keys.append(("dodge-key", "Possible dodge"))
        elif dodges[False]:
            keys.append(("dodge-key map-log-only", "Possible dodge"))
        conflicting = any(c.replay.disputed or c.logged.disputed for c in checks)
        if conflicting:
            keys.append(("disputed-key map-log-only", "Position mismatch"))
        legend = "".join(f'<span class="{style}">{escape(label)}</span>' for style, label in keys)
        notes = []
        if conflicting:
            if any("cast_time" in c.position_sources for c in checks):
                notes.append("AoE estimate differs from a cast-time sample.")
            elif any(c.replay.disputed for c in checks):
                notes.append("Estimated positions differ from the recorded cast outcome.")
            else:
                notes.append("Earlier samples differ from the recorded cast outcome.")
            missing = earlier.intersection(p for c in checks for p in c.replay.conflicting_players) - dodges[True]
            if missing:
                short = self.short_names
                notes.append(f'Position unresolved for {", ".join(player_label(p, short) for p in sorted(missing))}.')
        elif any(c.comparison_disputed for c in checks):
            notes.append("Comparison pulls disagree on AoE reach.")
        if at in self.geometry.packet_conflicts:
            notes.append("Simultaneous position samples disagree.")
        if any(not c.get("footprint") for c in primary_casts(frame["casts"], self.anchor["event"])):
            notes.append("AoE reach unknown.")
        if self.geometry.replay[at].issue:
            notes.append("Ring reconstruction unresolved.")
        hint = f'<p class="map-geometry-note">{escape(" ".join(notes))}</p>' if notes else ""
        return f'<figcaption><div class="map-legend" aria-label="Map legend">{legend}</div>{hint}</figcaption>'

    def _cast_readout(self, frame: Record) -> str:
        names = self.short_names
        summaries, warnings, comparison_notes, edge_notes = [], [], [], []
        measured = {s["player"] for s in frame["players"] if s["time_ms"] == frame["time_ms"]}
        following = {s["player"]: s for s in frame.get("next_positions", [])}
        peers_reported = set()
        for check in self.geometry.checks[frame["time_ms"]]:
            cast = check.cast
            footprint = cast["footprint"]
            stationary = footprint.get("stationary", {})
            key = (cast["source"], cast["ability"])
            if key not in peers_reported:
                summaries.append(f'<p class="map-extent">{escape(cast["name"])} · {escape(_extent_label(footprint))}</p>')
                if footprint.get("status") == "contradicted":
                    text = (f'{cast["name"]} cast-time samples disagree · no recorded hit at '
                            f'{footprint["nearest_miss"]:.1f} log units, hit at {footprint["observed_reach"]:.1f}.')
                    comparison_notes.append(f'<li>{escape(text)}</li>')
                if stationary.get("status") == "contradicted":
                    text = (f'{cast["name"]} stationary samples disagree · no recorded hit at '
                            f'{stationary["upper"]:.1f} log units, hit at {stationary["lower"]:.1f}.')
                    comparison_notes.append(f'<li>{escape(text)}</li>')
                peers_reported.add(key)
            label = cast["name"]
            simultaneous = [c for c in frame["casts"] if (c["source"], c["ability"]) == key]
            if len(simultaneous) > 1:
                instance = cast.get("instance")
                label += f" #{instance}" if instance is not None else f' · cast event {cast["event"]}'
            both = check.replay == check.logged
            views = [("", check.replay)] if both else [("Replay", check.replay), ("Last sample", check.logged)]
            for view, positions in views:
                prefix = f"{view} · " if view else ""
                groups = []
                for players, outcome, where in ((positions.inside_without_hit, "No hit", "inside"),
                                                (positions.outside_with_hit, "Hit", "outside")):
                    for members, source in ((players & measured, "cast-time sample"),
                                            (players - measured, "estimate")):
                        if members:
                            recipients = ", ".join(player_label(p, names) for p in sorted(members))
                            groups.append(f"{outcome} · {source} {where} · {recipients}")
                if groups:
                    warnings.append(f'<li data-cast-event="{int(cast["event"])}">'
                                    f'{prefix}{escape(label)} · {escape(". ".join(groups))}.</li>')
                if positions.uncertain_edge:
                    recipients = ", ".join(player_label(p, names) for p in sorted(positions.uncertain_edge))
                    edge_notes.append(f'<span>{prefix}{escape(label)} · in the uncertain edge band · {escape(recipients)}. </span>')
            # A disk is convex. A straight line between two points inside it can
            # never reproduce a dodge outside, regardless of interpolation speed.
            inner, _ = self.geometry.circles(cast)
            inside_pairs = []
            for sample in frame["players"]:
                player = sample["player"]
                after = following.get(player)
                if (after and player in check.replay.inside_without_hit
                        and player not in self.geometry.replay[frame["time_ms"]].contacts
                        and all(inner.contains(self.geometry.point(s["position"])) for s in (sample, after))):
                    gap = (after["time_ms"] - sample["time_ms"]) / 1000
                    inside_pairs.append(f"{player_label(player, names)} ({gap:.3f} s apart)")
            if inside_pairs:
                warnings.append(f'<li>{escape(label)} · both samples inside the core · '
                                f'{escape(", ".join(inside_pairs))}. A dodge between them would be missed.</li>')
        missing = [c for c in primary_casts(frame["casts"], self.anchor["event"]) if not c.get("footprint")]
        for name in dict.fromkeys(c["name"] for c in missing):
            summaries.append(f'<p class="map-extent">{escape(name)} · AoE reach unknown.</p>')
        if warnings:
            reasons: dict[str, set[int]] = defaultdict(set)
            for sample in frame["players"]:
                player = sample["player"]
                for replay in (True, False):
                    alternative = self.clearances.get((frame["time_ms"], player, replay))
                    if alternative and alternative.reason:
                        reasons[alternative.reason].add(player)
            for reason, members in reasons.items():
                recipients = ", ".join(player_label(p, names) for p in sorted(members))
                warnings.append(f'<li>{escape(recipients)} · {escape(reason)}</li>')
            summaries.append('<aside class="map-warning" aria-label="Cast-position evidence"><strong>Cast positions</strong>'
                             f'<ul>{"".join(warnings)}</ul></aside>')
        if comparison_notes:
            summaries.append('<aside class="map-comparison" aria-label="Comparison pull evidence">'
                             '<strong>Comparison pulls disagree</strong>'
                             f'<ul>{"".join(comparison_notes)}</ul></aside>')
        if edge_notes:
            summaries.append(f'<p class="map-extent">{"".join(edge_notes)}</p>')
        return "".join(summaries)

    def _roster(self, frame: Record, ending: set[int], panel_id: str) -> tuple[str, list[str], list[tuple[int, int, str]]]:
        at = frame["time_ms"]
        samples = {s["player"]: s for s in frame["players"]}
        dead_positions = {s["player"]: s for s in frame.get("dead_positions", [])}
        zeros = {z["player"]: z for z in frame.get("zero_hp", [])}
        health = {s["player"]: s for s in (*frame.get("health_last_known", []), *frame.get("health", []))}
        following = {s["player"]: s for s in frame.get("next_positions", [])}
        cast_origins = selectable_cast_events(frame, self.anchor["event"], self.linked_events) & self.roster_hits.keys()
        qualifiers = {event: "from cast" for event in cast_origins if ending}
        if len(ending) > 1 or cast_origins:
            qualifiers.update({self.carriers[p]["removal_event"]: f"{player_label(p, self.short_names)}’s debuff"
                               for p in ending})
        consequences: dict[int, list[tuple[int, Record]]] = defaultdict(list)
        for origin in set(frame["removals"]) | cast_origins:
            for hit in self.roster_hits.get(origin, []):
                consequences[hit["player"]].append((origin, hit))
        roster = []
        notes = []
        missing = []
        sources = []
        previous_role = None
        for player in self.party:
            carrier = self.carriers.get(player)
            name = player_label(player, self.names)
            job = self.jobs.get(player)
            job_name = job_label(job)
            role = job_role(job)
            death = next((d for d in reversed(self.deaths_by_player[player]) if d["time_ms"] <= at), None)
            dead = death is not None and (death["end_ms"] is None or at < death["end_ms"])
            zero = zeros.get(player)
            down = dead or zero is not None
            job_state = f"{job_name} · Dead" if down else job_name
            resolving = player in ending and not down
            state = " ending" if resolving else ""
            if previous_role is not None and role != previous_role:
                state += " role-start"
            previous_role = role
            reading_id = f'{panel_id}-centre-{int(player)}'
            label = (f'<span class="map-swatch" aria-hidden="true"></span>'
                     f'<span class="map-name">{escape(name)}</span> <small class="map-job">{escape(job_name)}</small>')
            status = "Dead" if down else self._roster_status(carrier, at)
            if zero is not None:
                sources.append((zero["time_ms"], zero["event"], f"{name} reached 0 HP"))
            if death is not None:
                sources.append((death["time_ms"], death["event"], f"{name} died"))
                if not dead:
                    detail = _LIFE_EVIDENCE[death["end_reason"]]
                    sources.append((death["end_ms"], death["end_event"], f"{name} · {detail}"))
            sample = dead_positions.get(player) if down else samples.get(player)
            outcome = _outcome_description(self.outcome_regions[at], player)
            if sample is not None:
                sources.append((sample["time_ms"], sample["event"],
                                f"{name} · position {tuple(sample['position'])}{_position_source(sample)}"))
                if down:
                    description = f"Locate {name} · {job_state} · last sampled at {_clock(sample['time_ms'])}"
                else:
                    description = "Locate " + _sample_label(name, job_name, sample["time_ms"], at, resolving)
                    for replay in (True, False):
                        dodge = self.clearances.get((at, player, replay))
                        if dodge and dodge.point is not None:
                            description += " · possible dodge" if replay else " · possible dodge in Show log positions"
                            break
                if not down and player in following:
                    description += f" · next sample at {_clock(following[player]['time_ms'])}"
                target = f"{panel_id}-player-{int(player)}"
            elif player in self.geometry.packet_positions[at]:
                description = f"{name} · {job_state} · damage coordinate available in Show log positions"
                target = f"{panel_id}-hit-{int(player)}"
            else:
                description = f"{name} · {job_state} · position unknown"
                target = f"{panel_id}-outcomes"
                if not resolving:
                    missing.append(name)
            if sample is not None or outcome or player in self.geometry.packet_positions[at]:
                description = escape(f"{description}. {outcome}" if outcome else description)
                described_by = f' aria-describedby="{reading_id}"' if resolving else ""
                shaded = " data-has-outcome" if outcome else ""
                label = (f'<button type="button" aria-controls="{target}" '
                         f'aria-label="{description}"{described_by}{shaded} title="{description}">{label}</button>')
            else:
                label = f'<span>{label}</span>'
            if resolving:
                reading = escape(_centre_reading(samples.get(player), frame, self.anchor))
                contact = self.geometry.replay[at].contacts.get(player)
                if contact:
                    reading = f'{_contact_reading(contact)} {reading}'
                notes.append(f'<p class="map-note" id="{reading_id}">{escape(name)} · {reading}</p>')
            hp = health.get(player)
            if not dead and hp is not None:
                sources.append((hp["time_ms"], hp["event"], f'{name} · {hp["hp"]:,}/{hp["max_hp"]:,} HP'
                                f' · {hp["resource_side"]} on {hp["event_type"]}'))
                if "unavailable_ms" in hp:
                    detail = "HP readings disagree" if hp["conflicting_hp"] else "HP unavailable"
                    sources.extend((hp["unavailable_ms"], event, f"{name} · {detail}")
                                   for event in hp["unavailable_events"])
            health_html = health_cell(hp, death if dead else None, at)
            timers = []
            effects = [] if down else self.effects_by_player.get(player, [])
            for effect in effects:
                if effect["time_ms"] <= at < effect["end_ms"]:
                    remaining = _application_timer(effect, effect["time_ms"], at)
                    prefix = f'{escape(effect["name"])} · ' if len(self.effect_names) > 1 else ""
                    timers.append(f'<span class="map-effect-timer">{prefix}{remaining}</span>')
                    sources.append((effect["time_ms"], effect["event"], f'{name} · {effect["name"]} applied or refreshed'))
            if carrier and carrier.get("application_event") is not None and self.finding.get("time_ms") is not None:
                sources.append((self.finding["time_ms"], carrier["application_event"],
                                f'{name} · {self.finding["status_name"]} applied'))
            effects_cell = f'<td class="map-effects">{"".join(timers)}</td>' if self.effect_names else ""
            heading = f'{panel_id}-member-{int(player)}'
            roster.append(f'<tr class="map-member{state}" data-player="{int(player)}" data-role="{role}" '
                          f'style="--job-colour:{job_colour(job)}"><th scope="row" id="{heading}" title="{role} · {escape(job_state)}">'
                          f'{label}</th>{health_html}'
                          f'<td class="map-status">{status}</td>{effects_cell}</tr>')
            for loss in self.death_notes.get((at, player), []):
                hit = loss.get("lethal_hit")
                if hit:
                    when = hit["time_ms"]
                    cause = f'{hit["name"]} · lethal hit'
                    sources.append((when, hit["event"], f'{name} · {cause}'))
                else:
                    when = loss["time_ms"]
                    cause = f'Death · {loss["killing_name"]}' if loss.get("killing_name") else "Death · cause unrecorded"
                sources.append((loss["time_ms"], loss["event"], f'{name} died'))
                roster.append(f'<tr class="map-death-note" data-for-player="{int(player)}" '
                              f'data-death-event="{int(loss["event"])}"><td colspan="{4 if self.effect_names else 3}" '
                              f'headers="{heading}"><span class="clock">{_clock(when)}</span> {escape(cause)}</td></tr>')
            for origin, hit in sorted(consequences[player], key=lambda pair: (pair[1]["hit_ms"], pair[1]["hit_event"])):
                roster.append(consequence_row(hit, origin, at, heading, 4 if self.effect_names else 3,
                                              qualifiers.get(origin, "")))
                sources.extend(impact_sources(hit, self.names))
        if missing:
            notes.append(f'<p class="map-note">No usable position sample for {escape(", ".join(missing))}.</p>')
        effect_heading = ""
        if self.effect_names:
            name = next(iter(self.effect_names)) if len(self.effect_names) == 1 else "Other debuffs"
            effect_heading = f'<th scope="col" class="map-effects">{escape(name)}</th>'
        table = ('<table class="map-roster" aria-label="Party HP and remaining debuff times"><thead><tr>'
                 '<th scope="col">Player</th><th scope="col" class="map-hp">HP</th>'
                 f'<th scope="col" class="map-status">{escape(self.finding["status_name"])}</th>{effect_heading}'
                 f'</tr></thead><tbody>{"".join(roster)}</tbody></table>')
        return table, notes, sources

    def panel(self, frame: Record, panel_id: str, index: int, ending: set[int], caption: str) -> str:
        at = frame["time_ms"]
        roster, notes, sources = self._roster(frame, ending, panel_id)
        for death in frame.get("deaths", []):
            sources.append((death["time_ms"], death["event"], f"{player_label(death['player'], self.names)} died"))
        origin = f"{enemy_label(self.anchor['source'], self.enemies)} · {self.anchor['name']} origin at {tuple(self.anchor['position'])}"
        if self.anchor.get("instance") is not None:
            origin += f" (instance {self.anchor['instance']})"
        sources.append((self.anchor["time_ms"], self.anchor["event"], origin))
        for sample in frame.get("next_positions", []):
            name = player_label(sample["player"], self.names)
            sources.append((sample["time_ms"], sample["event"],
                            f"{name} · next position sample {tuple(sample['position'])}{_position_source(sample)}"))
        reach_sources = {}
        roster_sources: dict[tuple[int, tuple[int, ...]], set[int]] = defaultdict(set)
        undated_hits = []
        for cast in frame["casts"]:
            if footprint := cast.get("footprint"):
                reach_sources[cast["source"], cast["ability"]] = (cast["name"], footprint)
            if pulls := cast.get("roster_evidence"):
                roster_sources[cast["source"], tuple(sorted(set(pulls)))].add(cast["event"])
            if cast["event"] != self.anchor["event"]:
                instance = f" #{cast['instance']}" if cast.get("instance") is not None else ""
                description = f"{enemy_label(cast['source'], self.enemies)}{instance} · {cast['name']} at {tuple(cast['position'])}"
                sources.append((at, cast["event"], description))
            for hit in cast.get("hits", []):
                detail = f'{cast["name"]} hit {player_label(hit["player"], self.names)} · cast event {cast["event"]}'
                if hit.get("death_event") is not None:
                    detail += f' · linked death event {hit["death_event"]}'
                elif refs := hit.get("avoidable_evidence"):
                    detail += f" · avoided by the party on a matching clear · {_references_by_pull(refs)}"
                if (position := hit.get("position")) is not None:
                    detail += f' · applied damage target position {tuple(position)}'
                detail += conflict_evidence(hit)
                if calculated := hit.get("calculated"):
                    target = calculated.get("position")
                    reading = (f'target position {tuple(target)}' if target is not None else "target coordinate unavailable")
                    description = (f'{cast["name"]} calculated damage on {player_label(hit["player"], self.names)} '
                                   f'· {reading} · cast event {cast["event"]}')
                    sources.append((calculated["time_ms"], calculated["event"], description + conflict_evidence(calculated)))
                if hit.get("time_ms") is None:
                    undated_hits.append(f'<li>{escape(detail)} · damage event {int(hit["event"])}</li>')
                else:
                    sources.append((hit["time_ms"], hit["event"], detail))
        for r in frame.get("damage_receipts", []):
            if r["cast_time_ms"] != at:
                description = (f'{r["name"]} damage on {player_label(r["player"], self.names)} '
                               f'· applied damage target position {tuple(r["position"])} · cast event {r["cast_event"]}')
                sources.append((at, r["event"], description + conflict_evidence(r)))
        followup_notes = []
        for carrier in self.finding["carriers"]:
            if carrier["player"] in ending:
                sources.append((at, carrier["removal_event"], f"{self.finding['status_name']} ended on {player_label(carrier['player'], self.names)}"))
                if followup := carrier.get("followup"):
                    hits = [h for h in frame.get("health_outcomes", [])
                            if h.get("removal_event") == carrier["removal_event"]]
                    if not hits:
                        lag = followup["time_ms"] - at
                        when = f"{lag} ms later" if lag > 0 else "in the same frame"
                        followup_notes.append(f"{followup['name']} cast {when}.")
                    sources.append((followup["time_ms"], followup["event"], f"{followup['name']} · linked damage packet"))
        caption = " ".join([caption, *dict.fromkeys(followup_notes)])
        impacts = [h for h in frame.get("health_outcomes", []) if h["hit_ms"] == at]
        for hit in impacts:
            sources.extend(impact_sources(hit, self.names))
        if any(h.get("after_conflict_events") for h in impacts):
            caption += " Simultaneous HP readings disagree."
        evidence = "".join(f'<li><span class="clock">{_clock(t)}</span> {escape(detail)} · event {int(event)}</li>'
                           for t, event, detail in sorted(set(sources)))
        evidence += "".join(undated_hits)
        for (source, peer_pulls), events in sorted(roster_sources.items()):
            actor = enemy_label(source, self.enemies)
            pulls_label = "pull" if len(peer_pulls) == 1 else "pulls"
            event_label = "cast event" if len(events) == 1 else "cast events"
            detail = (f'{actor} · {event_label} {", ".join(map(str, sorted(events)))}. '
                      f'Absent from this pull’s enemy roster. Listed as hostile in {pulls_label} '
                      f'{", ".join(map(str, peer_pulls))} of this report.')
            evidence += f'<li class="map-cast-roster-source"><span class="clock">{_clock(at)}</span> {escape(detail)}</li>'
        for name, footprint in reach_sources.values():
            refs = ", ".join(footprint["evidence"])
            maximum = footprint["observed_reach"]
            comparison = (f'{name} · furthest cast-time hit {maximum:.1f} log units '
                          f'({footprint["hit_count"]} hits across {footprint["pull_count"]} comparison pulls). '
                          if maximum is not None else f'{name} · no hit had a usable position at cast time. ')
            if footprint.get("nearest_miss") is not None:
                comparison += f'Closest sampled non-recipient {footprint["nearest_miss"]:.1f} log units. '
                if maximum is not None:
                    comparison += f'{footprint["conflict_count"]} at or inside the cast-time hit maximum. '
            else:
                comparison += 'No sampled non-recipient bounds the outer edge. '
            evidence += f'<li>{escape(comparison)}{escape(refs)}</li>'
            stationary = footprint.get("stationary")
            if stationary:
                extrema = []
                if stationary.get("lower") is not None:
                    extrema.append(f'furthest hit {stationary["lower"]:.1f} across {stationary["hit_pulls"]} pulls')
                if stationary.get("upper") is not None:
                    extrema.append(f'nearest non-recipient {stationary["upper"]:.1f} across {stationary["miss_pulls"]} pulls')
                stable = (f'{name} · stationary samples ({stationary["status"]}) · {", ".join(extrema)} log units. '
                          f'Held-out samples {stationary["holdout_tests"]}, outside compatible bounds '
                          f'{stationary["holdout_errors"]}, within uncertain edge {stationary["holdout_ambiguous"]}.')
                evidence += f'<li>{escape(stable)} {escape(", ".join(stationary["evidence"]))}</li>'
        issue = self.geometry.replay[at].issue
        if issue:
            notes.append(f'<p class="map-note">{escape(issue)}</p>')
        group = panel_id.rsplit("-frame-", 1)[0]
        packets = hit_readout(frame, self.geometry, self.anchor["event"], self.short_names)
        return (f'<div class="map-frame" id="{panel_id}" role="group" tabindex="-1" aria-labelledby="{panel_id}-moment" '
                f'data-index="{index}" data-time-ms="{int(at)}">'
                f'<figure class="map-arena">{self.plot(frame, ending, panel_id)}<div class="map-readout">'
                f'<p class="map-moment" id="{panel_id}-moment"><span class="clock">{_clock(at)}</span> {escape(caption)}</p>'
                f'{roster}</div>{self._figure_caption(frame, ending)}</figure>'
                f'<div class="map-diagnostics map-log-only">{packets}{self._cast_readout(frame)}'
                f'{self._position_note(frame)}{"".join(notes)}</div>'
                f'<details class="map-sources map-log-only"><summary>Position samples and events</summary>'
                f'<ul>{evidence}</ul></details></div>')


def mechanic_diagram(finding: Record, result: Record, index: int, focus_event: int | None = None, *,
                     callouts: frozenset[tuple[int, int]] = frozenset(), initially_open: bool = True) -> str:
    """Return a self-contained, keyboard-selectable map of one inferred occurrence."""
    if not finding.get("map_frames"):
        return ""
    anchor = finding["anchor"]
    diagram = _Diagram(finding, result, callouts)
    frames = diagram.steps
    if not frames:
        return ""
    group = f'map-{int(result["pull"])}-{int(index)}'
    # A report opened from a wipe callout starts on its resolution. Other occurrences
    # start at the observed cast, so the named controls follow the mechanic in order.
    selected = next((f for f in frames.values() if focus_event in frame_events(f)), next(iter(frames.values())))
    short_names = diagram.short_names
    early_events = early_removal_events(result.get("overlaps", []))
    steps, panels = [], []
    for i, frame in frames.items():
        control, panel = f"{group}-time-{i}", f"{group}-frame-{i}"
        checked = " checked" if frame is selected else ""
        ending = {c["player"] for c in finding["carriers"] if c["removal_event"] in frame["removals"]}
        early = {p for p in ending if diagram.carriers[p]["removal_event"] in early_events}
        caption, marker = diagram.caption(frame, ending, early)
        when = _clock(frame["time_ms"])
        milestones = []
        if frame["time_ms"] == anchor["time_ms"]:
            milestones.append(anchor["name"])
        if frame["time_ms"] == finding["onset_ms"]:
            milestones.append("Circle start (est.)")
        if ending:
            milestones.append(" & ".join(player_label(p, short_names) for p in sorted(ending)))
        for (source, _), count in cast_waves(frame["casts"]).items():
            milestones.append(f"{enemy_label(source, diagram.enemies)} ×{count}")
        represented = {c["event"] for c in primary_casts(frame["casts"], anchor["event"])}
        additional = selectable_cast_events(frame, anchor["event"], diagram.linked_events) - represented
        milestones.extend(dict.fromkeys(c["name"] for c in frame["casts"] if c["event"] in additional))
        label = " · ".join(milestones) if milestones else when
        flag = f'<b class="{marker}" aria-hidden="true">!</b> ' if marker else ""
        description = escape(f"{when} · {caption}")
        steps.append(f'<label title="{description}"><input type="radio" class="map-time" id="{control}" '
                     f'name="{group}-time" value="{i}" aria-label="{description}" aria-controls="{panel}"{checked}>'
                     f'<span>{flag}{escape(label)}</span></label>')
        panels.append(diagram.panel(frame, panel, i, ending, caption))
    notes = []
    if not any(c["contact_status"] == "bracketed" for c in finding["carriers"]):
        notes.append("First contact is unresolved.")
    if finding["validation"]["player_timer_competitive"]:
        notes.append("Player timing also fits.")
    note = f'<p class="map-note map-log-only">{escape(" ".join(notes))}</p>' if notes else ""
    opened = " open" if initially_open else ""
    return (f'<details id="{group}" class="mechanic-diagram"{opened}><summary>Mechanic map · {escape(anchor["name"])} '
            f'<span class="clock">{_clock(anchor["time_ms"])}</span></summary>'
            '<fieldset class="map-times"><legend class="sr-only">Mechanic events</legend>'
            f'<div class="map-steps">{"".join(steps)}</div></fieldset>'
            '<label class="map-view-switch"><input type="checkbox"> Show log positions</label>'
            f'{"".join(panels)}'
            f'{note}</details>')


def diagram_styles(results: list[Record]) -> str:
    """Share time-step and roster selectors across the offline document."""
    findings = [f for r in results for f in r.get("radial_findings", []) if f.get("map_frames")]
    steps = max((len(f["map_frames"]) for f in findings), default=0)
    rules = [f'.mechanic-diagram:has(.map-time[value="{i}"]:checked) > .map-frame[data-index="{i}"] '
             '{ display: grid; }' for i in range(steps)]
    players = {int(c["player"]) for f in findings for c in f["carriers"]}
    players.update(player for r in results if r.get("radial_findings") for player in r.get("player_jobs", {}))
    for player in sorted(players):
        button = f'.map-member[data-player="{player}"] button'
        marker = f'.map-player[data-player="{player}"]'
        packet = f'.map-hit-actor[data-player="{player}"]'
        region = f'.map-ruled-out[data-players~="{player}"]'
        hovered = f'.map-frame:has({button}:hover)'
        focused = f'.map-frame:not(:has(.map-member button:hover)):has({button}:focus)'
        rules.append(f'{hovered} {marker}, {focused} {marker} {{ opacity: 1; }}')
        rules.append(f'{hovered} {packet}, {focused} {packet} {{ opacity: 1; }}')
        rules.append(f'{hovered} {region}, {focused} {region} {{ display: inline; }}')
    return "\n".join(rules)
