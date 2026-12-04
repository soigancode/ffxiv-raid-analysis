"""Draw the cast snapshots and applied hits behind an avoidable-damage finding."""

from collections import defaultdict
from collections.abc import Sequence
from html import escape
from math import atan2, cos, degrees, dist, hypot, radians, sin

from ..mechanics.cast_positions import interpolate_position
from ..mechanics.map_party import conflict_samples
from ..service import Record, player_label, short_player_labels
from .cast_clearance import Clearance, cone_clearance, nearest_clearance
from .job_colours import job_colour
from .map_geometry import Circle
from .map_parts import (
    LOG_UNITS_PER_YALM, diagram_shell, dodge_label, map_names, position_line_legend, scale_bar, step_control,
)
from .party_plot import PartyViewport, boss_layer, party_readout
from .time_format import elapsed_clock


def _footprint_extents(frames: list[Record]) -> list[tuple[float, float]]:
    points = []
    for frame in frames:
        for cast in frame['casts']:
            shape = cast.get('shape') or {}
            edge = shape.get('outer_bounds') or []
            radius = (edge[-1] if edge else None) or shape.get('radius') or shape.get('inner_radius')
            if radius and cast.get('position') is not None:
                x, y = cast['position']
                points.extend([(x - radius, y - radius), (x + radius, y + radius)])
            for hit in cast['hits']:
                calc = hit.get('calculated') or {}
                if calc.get('position') is not None and calc.get('time_ms') == cast['time_ms']:
                    points.append(tuple(calc['position']))
    return points


def _disc(x: float, y: float, r: float) -> str:
    return f'M{x-r:.3f} {y:.3f}a{r:.3f} {r:.3f} 0 1 0 {2*r:.3f} 0a{r:.3f} {r:.3f} 0 1 0 {-2*r:.3f} 0Z'


def _edge_bands(cast: Record, view: PartyViewport) -> str:
    shape = cast.get('shape') or {}
    if shape.get('kind') not in ('circle', 'donut') or cast.get('position') is None:
        return ''
    x, y = view.point(cast['position'])
    rings = []
    for edge in ('inner', 'outer'):
        bounds = shape.get(f'{edge}_bounds')
        if not bounds or None in bounds:
            continue
        low, high = bounds
        if high > low:
            radius = (low + high) * view.scale / 2
            width = (high - low) * view.scale
            rings.append(f'<circle class="map-aoe-band" data-edge="{edge}" cx="{x:.3f}" cy="{y:.3f}" '
                         f'r="{radius:.3f}" stroke-width="{width:.3f}"><title>{escape(cast["name"])} · '
                         f'{edge} edge {low / LOG_UNITS_PER_YALM:.2f}–{high / LOG_UNITS_PER_YALM:.2f} yalms</title></circle>')
    return ''.join(rings)


def _footprint(cast: Record, view: PartyViewport) -> str:
    shape = cast.get('shape')
    if not shape or cast.get('position') is None:
        return ''
    x, y = view.point(cast['position'])
    kind = shape['kind']
    # Unbounded sectors reach the edge of the viewport. The clipping edge is
    # never drawn as if the packet measured an outer radius.
    radius = shape.get('radius')
    r = hypot(max(x, 320-x), max(y, 320-y)) + 1 if radius is None else radius * view.scale
    clock = elapsed_clock(cast['time_ms'], precise=True)
    if kind == 'direction':
        bearing = radians(shape['facing_deg'])
        end_x, end_y = x + r * sin(bearing), y - r * cos(bearing)
        return (f'<path class="cast-facing" data-kind="direction" data-event="{int(cast["event"])}" '
                f'd="M{x:.3f} {y:.3f}L{end_x:.3f} {end_y:.3f}"><title>{escape(cast["name"])} · '
                f'recorded facing · cast at {clock}</title></path>')
    if kind == 'cone':
        heading, half = shape['heading_deg'], shape['half_angle_deg']
        start, end = radians(heading - half), radians(heading + half)
        ax, ay = x + r*sin(start), y - r*cos(start)
        bx, by = x + r*sin(end), y - r*cos(end)
        path = f'M{x:.3f} {y:.3f}L{ax:.3f} {ay:.3f}A{r:.3f} {r:.3f} 0 {int(half > 90)} 1 {bx:.3f} {by:.3f}Z'
    elif kind in ('circle', 'donut'):
        path = _disc(x, y, r)
        if kind == 'donut':
            path += _disc(x, y, shape['inner_radius'] * view.scale)
    else:
        return ''
    highlight = ' hit-shape' if cast['hits'] else ''
    title = f'{cast["name"]} · {kind} estimate · cast at {clock}'
    return (f'<path class="cast-footprint{highlight}" data-kind="{kind}" data-event="{int(cast["event"])}" '
            f'fill-rule="evenodd" d="{path}"><title>{escape(title)}</title></path>')


def _inside(point, cast: Record) -> bool:
    shape, (cx, cy) = cast['shape'], cast['position']
    dx, dy = point[0] - cx, point[1] - cy
    distance = hypot(dx, dy)
    if shape.get('radius') is not None and distance > shape['radius']:
        return False
    if shape['kind'] == 'donut':
        return distance >= shape['inner_radius']
    if shape['kind'] == 'cone':
        heading = degrees(atan2(dx, -dy))
        return distance == 0 or abs((heading - shape['heading_deg'] + 180) % 360 - 180) <= shape['half_angle_deg']
    return True


def _radial_clearance(casts: list[Record], player: int, position, view: PartyViewport) -> Clearance | None:
    """Clear missed disks and rings while remaining within any simultaneous hit's measured core."""
    disks, hits, rings = [], [], []
    for cast in casts:
        shape = cast['shape']
        outer = shape.get('outer_bounds')
        if shape['kind'] not in ('circle', 'donut') or not outer or outer[1] is None:
            return None
        x, y = view.point(cast['position'])
        receipts = [h for h in cast['hits'] if h['player'] == player]
        if receipts:
            if outer[0] is None or not all((h.get('amount') or 0) > 0 for h in receipts):
                return None
            hits.append(Circle(x, y, outer[0] * view.scale))
            if shape['kind'] == 'donut':
                inner = shape.get('inner_bounds')
                if not inner or inner[1] is None:
                    return None
                disks.append(Circle(x, y, inner[1] * view.scale))
            continue
        rim = Circle(x, y, outer[1] * view.scale)
        if shape['kind'] == 'circle':
            disks.append(rim)
        else:
            inner = shape.get('inner_bounds')
            if not inner or inner[0] is None:
                return None
            rings.append((Circle(x, y, inner[0] * view.scale), rim))
    return nearest_clearance(view.point(position), disks, hits, tuple(c['event'] for c in casts), missed_rings=rings)


def _replay_positions(snapshot: Record, at: int) -> tuple[dict[int, Sequence[float]], set[int]]:
    """Use the same living-player placements as the party dots, and flag direct or disputed readings."""
    following = {s['player']: s for s in snapshot.get('next_positions', [])}
    positions, fixed = {}, set()
    for sample in snapshot.get('players', []):
        player = sample['player']
        after = following.get(player)
        if after and sample['time_ms'] < at < after['time_ms']:
            positions[player] = interpolate_position(sample, after, at)
        else:
            positions[player] = sample['position']
        if sample['time_ms'] == at:
            fixed.add(player)
    for player, choices in conflict_samples({**snapshot, 'time_ms': at}).items():
        fixed.add(player)
        if choices:
            positions[player] = choices[0]['position']
    return positions, fixed


def _position_checks(
    frame: Record, view: PartyViewport, labels: dict[int, str],
) -> tuple[dict[int, Record], list[str], list[str]]:
    """Check each receipt or miss at its own cast. Draw one possible placement at the displayed time."""
    casts, at = frame['casts'], frame['time_ms']
    snapshots = {int(t): s for t, s in frame.get('cast_positions', {}).items()}
    snapshots[at] = frame
    placements = {t: _replay_positions(s, t) for t, s in snapshots.items()}
    displayed, fixed = placements[at]
    covered: dict[int, int] = defaultdict(int)
    locked = set(fixed)
    inside_misses, outside_hits, in_reach = set(), set(), set()
    missed_at: dict[int, set[int]] = defaultdict(set)
    for cast in casts:
        time, shape = cast['time_ms'], cast.get('shape') or {}
        if time not in placements or shape.get('kind') not in ('circle', 'donut', 'cone') or cast.get('position') is None:
            continue
        positions, observed = placements[time]
        recipients = {h['player'] for h in cast['hits']}
        for player, position in positions.items():
            hit = player in recipients
            if not hit and cast.get('hit_players') is None:
                continue
            covered[player] += 1
            if _inside(position, cast) == hit:
                continue
            (outside_hits if hit else inside_misses).add(player)
            if not hit:
                missed_at[time].add(player)
            if player in observed:
                locked.add(player)
            if not hit and shape['kind'] == 'cone' and dist(position, cast['position']) <= shape.get('observed_reach', 0):
                in_reach.add(player)

    dodges: dict[int, Record] = {}
    clear_at_frame = set()
    unresolved = []
    volley = all((c.get('shape') or {}).get('kind') == 'cone' for c in casts)
    for player in sorted(inside_misses & displayed.keys()):
        if covered[player] != len(casts) or any(c['shape'].get('status') == 'conflict' for c in casts):
            continue
        replay = displayed[player]
        receipts = [(c, h) for c in casts for h in c['hits'] if h['player'] == player]
        # A different emitter time can put the estimate inside even though
        # the dot already clears every drawn cone at this frame's time.
        if volley and not receipts and not any(_inside(replay, c) for c in casts):
            clear_at_frame.add(player)
            continue
        if player in locked:
            continue
        if volley:
            # One possible point that would clear the whole volley. Only move
            # an unhit estimate when an actual cast-time overlap falls within
            # the measured reach, and the displayed point also needs to move.
            if (receipts or player not in in_reach or
                    not all(c['position'] == casts[0]['position'] and c['shape'].get('half_angle_bounds_deg')
                            for c in casts)):
                continue
            sectors = [(c['shape']['heading_deg'], c['shape']['half_angle_bounds_deg'][1]) for c in casts]
            clearance = cone_clearance(view.point(replay), view.point(casts[0]['position']), sectors,
                                       tuple(c['event'] for c in casts))
        else:
            if any(p.get('time_ms') == c['time_ms'] and p.get('position') is not None
                   for c, h in receipts for p in (h, h.get('calculated') or {})):
                continue
            clearance = _radial_clearance(casts, player, replay, view)
        if clearance is None:
            continue
        if clearance.point is not None:
            dodges[player] = {'point': clearance.point, 'cast_events': clearance.events}
        elif clearance.reason and clearance.reason not in unresolved:
            unresolved.append(clearance.reason)
    notes = []
    if clear_at_frame:
        notes.append(f'Clear at frame time · {map_names(clear_at_frame, labels)}.')
    if remaining := inside_misses - dodges.keys() - clear_at_frame:
        notes.append(f'Position overlaps a missed AoE · {map_names(remaining, labels)}.')
    if outside_hits:
        notes.append(f'Hit outside the estimated AoE · {map_names(outside_hits, labels)}.')
    log_notes = [f'Position overlaps a missed AoE at {elapsed_clock(time, precise=True)} · {map_names(players, labels)}.'
                 for time, players in sorted(missed_at.items()) if time != at]
    return dodges, notes + unresolved, log_notes


def _shape_notes(casts: list[Record]) -> list[str]:
    notes = []
    for cast in casts:
        shape = cast.get('shape') or {}
        kind = shape.get('kind')
        if kind == 'cone':
            if bounds := shape.get('half_angle_bounds_deg'):
                angle = 2 * shape['half_angle_deg']
                note = (f'Cone width ≈{angle:.0f}° (observed bounds {2*bounds[0]:.1f}–{2*bounds[1]:.1f}°).')
                if shape.get('width_basis') == 'shared_sequence':
                    note += ' Width estimated from later waves.'
            elif shape.get('status') == 'conflict':
                note = 'Cone edges are uncertain. Unhit players were sampled inside the observed spread.'
            else:
                note = 'Cone edges estimated from player positions.'
        elif kind == 'direction':
            note = ('Recorded facings only. Hit and unhit positions disagree on the cone width.'
                    if shape.get('status') == 'conflict' else 'Recorded facings only. Cone width unknown.')
        elif kind in ('circle', 'donut'):
            edges = []
            for key, label in [('inner_bounds', 'inner'), ('outer_bounds', 'outer')]:
                bounds = shape.get(key)
                if bounds and None not in bounds:
                    lo, hi = bounds
                    edges.append(f'{label} edge {lo / LOG_UNITS_PER_YALM:.1f}–{hi / LOG_UNITS_PER_YALM:.1f} yalms')
            if shape.get('radius') is None:
                edges.append('outer reach unknown')
            note = f'{cast["name"]} · {kind} estimate' + (f' ({", ".join(edges)})' if edges else '') + '.'
            if shape.get('status') == 'conflict':
                note += ' An unhit player was sampled in the observed damage band.'
        else:
            note = f'{cast["name"]} · AoE shape unresolved.'
        if note not in notes:
            notes.append(note)
    return notes


def _origins(frame: Record, view: PartyViewport) -> str:
    by_position = defaultdict(list)
    for cast in frame['casts']:
        if cast.get('position') is not None:
            by_position[tuple(cast['position'])].append(cast['name'])
    marks = []
    boss = frame.get('boss') or {}
    for position, names in by_position.items():
        if boss.get('position') is not None and tuple(boss['position']) == position:
            continue
        x, y = view.point(position)
        title = ' / '.join(dict.fromkeys(names)) + ' · cast origin'
        marks.append(f'<g class="map-cast" transform="translate({x:.2f} {y:.2f})"><title>{escape(title)}</title>'
                     '<path d="M0 -6 6 5H-6Z"/></g>')
    return ''.join(marks)


def _hit_positions(frame: Record, result: Record, view: PartyViewport) -> str:
    """Keep the original damage calculation visible at the time its own sector resolved."""
    names, jobs = result.get('player_names', {}), result.get('player_jobs', {})
    marks = []
    for cast in frame['casts']:
        for hit in cast['hits']:
            packet = hit.get('calculated') or hit
            if packet.get('time_ms') != cast['time_ms'] or packet.get('position') is None:
                continue
            x, y = view.point(packet['position'])
            player = int(hit['player'])
            label = escape(f'{player_label(player, names)} · {cast["name"]} hit position · '
                           f'{elapsed_clock(packet["time_ms"], precise=True)}')
            marks.append(f'<g class="map-hit-actor" data-player="{player}" style="--job-colour:{job_colour(jobs.get(player))}">'
                         f'<path class="map-packet-position" data-event="{int(packet["event"])}" '
                         f'transform="translate({x:.2f} {y:.2f})" d="M-9 0h3m12 0h3M0 -9v3m0 12v3">'
                         f'<title>{label}</title></path></g>')
    return ''.join(marks)


def _outcomes(frame: Record) -> tuple[dict[int, list[Record]], dict[int, str], dict[int, str]]:
    outcomes = defaultdict(list)
    applied = {}
    for outcome in frame.get('health_outcomes', []):
        outcomes[outcome['cast_event']].append(outcome)
        applied[outcome['hit_event']] = outcome
    statuses = {}
    flags = {}
    for cast in frame['casts']:
        for hit in cast['hits']:
            outcome = applied.get(hit['event'], {})
            after = outcome.get('after') or {}
            lethal = (hit.get('death_event') is not None or outcome.get('death_event') is not None
                      or after.get('hp') == 0 and not outcome.get('after_conflict_events')
                      and (outcome.get('pre_hit') or {}).get('hp', 0) > 0 and (hit.get('amount') or 0) > 0)
            if lethal:
                flags[hit['player']] = 'map-warning-mark'
            if hit.get('avoidable_evidence'):
                statuses[hit['player']] = 'Avoidable hit'
                if hit.get('survived') or after.get('hp', 0) > 0 and not outcome.get('after_conflict_events'):
                    flags.setdefault(hit['player'], 'map-avoidable-mark')
            else:
                statuses.setdefault(hit['player'], 'Hit')
    return outcomes, statuses, flags


def avoidable_diagram(finding: Record, result: Record, index: int, focus_step: int | None = None, *,
                      initially_open: bool = True) -> str:
    """Show inferred cast areas with snapshot positions and subsequent HP changes."""
    frames = finding['map_frames']
    if not frames:
        return ''
    view = PartyViewport(frames, _footprint_extents(frames))
    group = f'map-{int(result["pull"])}-{index}'
    names = short_player_labels(result.get('player_names', {}))
    steps, panels = [], []
    for i, frame in enumerate(frames):
        casts, at = frame['casts'], frame['time_ms']
        clock = elapsed_clock(at, precise=True)
        label = ' / '.join(dict.fromkeys(c['name'] for c in casts))
        panel = f'{group}-frame-{i}'
        outcomes, statuses, flags = _outcomes(frame)
        marker = 'map-warning-mark' if 'map-warning-mark' in flags.values() else next(iter(flags.values()), '')
        receipts = [h for c in casts for h in c['hits']]
        count = len(receipts)
        avoidable = sum(1 for h in receipts if h.get('avoidable_evidence'))
        qualifier = 'avoidable' if count and avoidable == count else 'player'
        caption = f'{label} · {count} {qualifier} {"hit" if count == 1 else "hits"}'
        if any(c.get('hit_players') is None for c in casts):
            minimum = f'at least {count} player {"hit" if count == 1 else "hits"}' if count else 'player hits unknown'
            caption = f'{label} · {minimum}'
        if lethal := sum(flag == 'map-warning-mark' for flag in flags.values()):
            caption += f' · {lethal} lethal'
        step_name = f'Wave {i + 1}' if len(frames) > 1 and label == finding['name'] else label
        steps.append(step_control(group, i, f'{clock} · {step_name}', f'{clock} · {caption}', i == (focus_step or 0), marker))
        areas = ''.join(_footprint(cast, view) for cast in casts)
        edge_bands = ''.join(_edge_bands(cast, view) for cast in casts)
        origins = _origins(frame, view)
        hits = _hit_positions(frame, result, view)
        boss, boss_key = boss_layer(frame['boss'], view) if frame.get('boss') else ('', '')
        dodges, notes, log_notes = _position_checks(frame, view, names)
        cast_times = [c['time_ms'] for c in casts]
        if span := max(cast_times) - min(cast_times):
            start, end = (elapsed_clock(t, precise=True) for t in (min(cast_times), max(cast_times)))
            log_notes.append(f'Cast packets {start}–{end} ({span} ms). Party shown at {clock}.')
        players, roster, party_note = party_readout(frame, result, panel, view, outcomes, statuses, 'Outcome',
                                                   hit_flags=flags, dodges=dodges)
        plot = (f'<svg class="map-plot" viewBox="0 0 320 320" role="img" aria-labelledby="{panel}-plot-title">'
                f'<title id="{panel}-plot-title">{escape(label)} · cast areas and party at {clock}</title>'
                f'<defs><clipPath id="{panel}-bounds"><rect width="320" height="297"/></clipPath></defs>'
                f'<g clip-path="url(#{panel}-bounds)">{areas}<g class="map-log-only">{edge_bands}</g></g>'
                f'<path class="map-guides" d="M160 4v292M4 149h312"/>{origins}{boss}{players}{hits}'
                f'{scale_bar(0, 0, 1, view.scale, yalms=True)}</svg>')
        legend = boss_key + ('<span class="cast-key">Cast origin</span>' if origins else '')
        footprints = [c for c in casts if (c.get('shape') or {}).get('kind') in ('circle', 'donut', 'cone')]
        if footprints:
            legend += '<span class="aoe-key">AoE estimate</span>'
        if any((c.get('shape') or {}).get('kind') == 'direction' and c.get('position') is not None for c in casts):
            legend += '<span class="facing-key">Recorded facing</span>'
        if edge_bands:
            legend += '<span class="map-log-only edge-range-key">Edge range</span>'
        if any(c['hits'] for c in footprints):
            legend += '<span class="hit-area-key">AoE that hit</span>'
        if hits:
            legend += '<span class="map-packet-key">Hit position</span>'
        if dodges:
            legend += f'<span class="dodge-key">{escape(dodge_label(dodges, names))}</span>'
        legend += position_line_legend(players)
        if 'map-dead-cross' in players:
            legend += '<span class="dead-key">Dead</span>'
        note = escape(' '.join(_shape_notes(casts) + notes))
        if party_note:
            note += ' ' + party_note
        if log_notes:
            note += f' <span class="map-log-only">{escape(" ".join(log_notes))}</span>'
        panels.append(f'<div class="map-frame" id="{panel}" role="group" tabindex="-1" aria-labelledby="{panel}-moment" '
                      f'data-index="{i}" data-time-ms="{at}"><figure class="map-arena">{plot}<div class="map-readout">'
                      f'<p class="map-moment" id="{panel}-moment"><span class="clock">{clock}</span> {escape(caption)}</p>'
                      f'{roster}</div><figcaption><div class="map-legend">{legend}</div>'
                      f'<p class="map-geometry-note">{note}</p></figcaption></figure></div>')
    return diagram_shell(group, finding['name'], finding['anchor']['time_ms'], steps, panels, initially_open)
