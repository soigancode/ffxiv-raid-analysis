"""Draw the boss, tower centres and party at each cast."""

from collections.abc import Sequence
from html import escape

from ..service import Record, player_label, short_player_labels
from .contact_replay import interpolate_position
from .job_colours import PARTY_ROLE_ORDER, job_colour, job_role
from .map_health_report import consequence_row, delayed_consequences, health_cell
from .map_parts import LOG_UNITS_PER_YALM, dead_player, diagram_shell, player_dot, scale_bar, step_control
from .report_icon import job_label
from .time_format import elapsed_clock


def _clock(at: int) -> str:
    return elapsed_clock(at, precise=True)


class _Viewport:
    """Use a single north-up scale for the sequence, including the log-position overlay."""

    def __init__(self, frames: list[Record], outer_radius: float | None):
        points = [row['position'] for frame in frames
                  for key in ('towers', 'casts', 'players', 'next_positions', 'dead_positions')
                  for row in frame.get(key, []) if row.get('position') is not None]
        for frame in frames:
            if outer_radius is not None and frame['kind'] == 'towers':
                for tower in frame['towers']:
                    if tower.get('position') is not None:
                        x, y = tower['position']
                        points.extend([(x - outer_radius, y - outer_radius), (x + outer_radius, y + outer_radius)])
            boss = frame.get('boss') or {}
            points.extend(s['position'] for s in boss.get('samples', []) if s.get('position') is not None)
            if boss.get('position') is not None:
                points.append(boss['position'])
        xs, ys = zip(*points)
        self.x = (min(xs) + max(xs)) / 2
        self.y = (min(ys) + max(ys)) / 2
        self.scale = 268 / max(max(xs) - min(xs), max(ys) - min(ys), 1)

    def point(self, xy: Sequence[float]) -> tuple[float, float]:
        return 160 + (xy[0] - self.x) * self.scale, 149 + (xy[1] - self.y) * self.scale


def _target(cast: Record, names: dict[int, str]) -> str:
    kind = cast['target_kind']
    if kind == 'player':
        return player_label(cast['target'], names)
    return {'no_player': 'No player target', 'other': 'Non-party target'}.get(kind, 'Target unknown')


def _hit_count(casts: Sequence[Record]) -> str:
    count = 0
    complete = True
    for cast in casts:
        if cast['hit_players'] is None:
            complete = False
            count += len({h['player'] for h in cast['hits']})
        else:
            count += cast['hit_players']
    if not complete and count == 0:
        return 'Player hits unknown'
    prefix = '' if complete else 'At least '
    return f'{prefix}{count} player {"hit" if count == 1 else "hits"}'


def _tower_label(cast: Record, index: int) -> tuple[str, str]:
    if direction := cast.get('direction'):
        return direction[0].upper(), direction.capitalize()
    letter = chr(ord('A') + index)
    return letter, f'Tower {letter}'


def _boss_diamond(point: Sequence[float], view: _Viewport) -> str:
    x, y = view.point(point)
    return f'<path class="map-origin" transform="translate({x:.2f} {y:.2f})" d="M0 -9 9 0 0 9 -9 0Z"/>'


def _boss_layer(boss: Record, view: _Viewport) -> tuple[str, str]:
    name = escape(boss.get('name') or 'Boss')
    samples = boss.get('samples', [])
    # Draw agreeing samples once in the log view.
    observed = list(dict.fromkeys(tuple(s['position']) for s in samples if s.get('position') is not None))
    originals = ''.join(_boss_diamond(point, view) for point in observed)
    point = boss.get('position')
    if point is None:
        note = escape(boss.get('reason') or 'Boss position unavailable.')
        marks = f'<g class="map-log-only"><title>{note}</title>{originals}</g>' if originals else ''
        return marks, f'<span>{note}</span>'

    method = boss['method']
    if method == 'held':
        when = f'last seen at {_clock(samples[-1]["time_ms"])}'
    elif method == 'exact':
        when = f'recorded at {_clock(samples[0]["time_ms"])}'
    else:
        when = f'between samples at {_clock(samples[0]["time_ms"])} and {_clock(samples[-1]["time_ms"])}'
    glyph = _boss_diamond(point, view)
    if len(observed) > 1:
        glyph = f'<g class="map-replay-only">{glyph}</g><g class="map-log-only">{originals}</g>'
    instance = boss.get('instance')
    instance_attr = f' data-instance="{int(instance)}"' if instance is not None else ''
    mark = (f'<g class="map-boss" data-actor="{int(boss["actor"])}"{instance_attr} data-position="{escape(method)}">'
            f'<title>{name} · {when}</title>{glyph}</g>')
    label = f'{name} · {when}' if method == 'held' else name
    return mark, f'<span class="origin-key">{label}</span>'


def _tower_marks(frame: Record, view: _Viewport, names: dict[int, str], band: tuple[float, float] | None) -> str:
    earlier = frame['kind'] == 'followup'
    bands, marks = [], []
    for i, cast in enumerate(frame['towers']):
        if cast.get('position') is None:
            continue
        x, y = view.point(cast['position'])
        if band and not earlier:
            inner, outer = band
            bands.append(f'<circle class="tower-radius-band" data-event="{int(cast["event"])}" '
                         f'cx="{x:.2f}" cy="{y:.2f}" r="{(inner + outer) * view.scale / 2:.4f}" '
                         f'stroke-width="{(outer - inner) * view.scale:.4f}"/>')
        kind = escape(cast['target_kind'])
        title = f'{"Earlier tower" if earlier else "Tower"} · {_target(cast, names)} · {_hit_count([cast])}'
        prior = ' data-earlier="true"' if earlier else ''
        short, _ = _tower_label(cast, i)
        side = 'x="-17" text-anchor="end"' if x > 160 else 'x="17"'
        # The small ring and crosshair mark a coordinate, in fixed screen units.
        marks.append(f'<g class="tower-centre" data-event="{int(cast["event"])}" data-target-kind="{kind}"{prior} '
                     f'transform="translate({x:.2f} {y:.2f})"><title>{escape(title)}</title>'
                     '<circle r="10"/><path d="M-14 0h8m12 0h8M0 -14v8m0 12v8"/>'
                     f'<text {side} y="4">{escape(short)}</text></g>')
    if earlier:
        for cast in frame['casts']:
            if cast.get('position') is not None:
                x, y = view.point(cast['position'])
                marks.append(f'<g class="map-cast" data-event="{int(cast["event"])}" '
                             f'transform="translate({x:.2f} {y:.2f})"><title>{escape(cast["name"])} · cast origin</title>'
                             '<path d="M0 -6 6 5H-6Z"/></g>')
    return ''.join(bands + marks)


def _live_player(sample: Record, following: Record | None, at: int, panel: str, view: _Viewport,
                 name: str, job: str | None) -> tuple[str, str]:
    x, y = view.point(sample['position'])
    player, event, when = int(sample['player']), int(sample['event']), int(sample['time_ms'])
    basis = 'exact' if when == at else 'held'
    description = f'{name} · {"sampled" if when == at else "last sampled"} at {_clock(when)} · event {event}'
    marks = player_dot(x, y)
    if following and when < at < following['time_ms']:
        basis = 'interpolated'
        nx, ny = view.point(following['position'])
        px, py = view.point(interpolate_position(sample, following, at))
        next_event = int(following['event'])
        description = (f'{name} · interpolated between {_clock(when)} and {_clock(following["time_ms"])} '
                       f'· events {event}, {next_event}')
        marks = (f'<g class="map-replay-only">{player_dot(px, py)}</g><g class="map-log-only">'
                 f'<line class="map-sample-chord" x1="{x:.2f}" y1="{y:.2f}" x2="{nx:.2f}" y2="{ny:.2f}"/>'
                 f'{marks}<circle class="map-sample-point" data-side="after" data-event="{next_event}" '
                 f'cx="{nx:.2f}" cy="{ny:.2f}" r="3"/></g>')
    return (f'<g class="map-player" id="{panel}-player-{player}" data-player="{player}" data-event="{event}" '
            f'data-position="{basis}" data-time-ms="{when}" style="--job-colour:{job_colour(job)}">'
            f'<title>{escape(description)}</title>{marks}</g>'), description


def _yalms(distance: float) -> str:
    return f'{distance / LOG_UNITS_PER_YALM:.2f}'


def _party(frame: Record, result: Record, panel: str, view: _Viewport,
           losses: dict[int, list[Record]]) -> tuple[str, str, str]:
    at = frame['time_ms']
    names, jobs = result.get('player_names', {}), result.get('player_jobs', {})
    live = {s['player']: s for s in frame.get('players', [])}
    next_positions = {s['player']: s for s in frame.get('next_positions', [])}
    dead_positions = {s['player']: s for s in frame.get('dead_positions', [])}
    zero = {s['player']: s for s in frame.get('zero_hp', [])}
    dead = set(frame.get('dead_players', [])) | dead_positions.keys() | zero.keys()
    deaths = {d['player']: d for d in result.get('map_deaths', [])
              if d['time_ms'] <= at and (d['end_ms'] is None or at < d['end_ms'])}
    dead.update(deaths)
    health = {s['player']: s for key in ('health_last_known', 'health') for s in frame.get(key, [])}
    targets = {c['target'] for c in frame['casts'] if c['target_kind'] == 'player'}
    party = jobs.keys() | names.keys() | live.keys() | dead | health.keys() | targets
    marks, rows, unplaced = [], [], []
    previous_role = None
    for player in sorted(party, key=lambda p: (PARTY_ROLE_ORDER.index(job_role(jobs.get(p))), p)):
        name, job = player_label(player, names), jobs.get(player)
        role = job_role(job)
        label = (f'<span class="map-swatch" aria-hidden="true"></span><span class="map-name">{escape(name)}</span> '
                 f'<small class="map-job">{escape(job_label(job))}</small>')
        sample = dead_positions.get(player) if player in dead else live.get(player)
        if sample is None:
            unplaced.append(name)
            label = f'<span title="Position unknown">{label}</span>'
        else:
            if player in dead:
                marker = dead_player(sample, panel, view.point(sample['position']), name, job)
                description = f'{name} · Dead · last sampled at {_clock(sample["time_ms"])}'
            else:
                marker, description = _live_player(sample, next_positions.get(player), at, panel, view, name, job)
            marks.append(marker)
            label = (f'<button type="button" aria-controls="{panel}-player-{int(player)}" '
                     f'aria-label="Locate {escape(description)}" title="{escape(description)}">{label}</button>')
        state = ' role-start' if previous_role and role != previous_role else ''
        previous_role = role
        status = 'Dead' if player in dead else ('Target' if player in targets else '—')
        hp = health_cell(health.get(player), deaths.get(player), at)
        heading = f'{panel}-member-{int(player)}'
        rows.append(f'<tr class="map-member{state}" data-player="{int(player)}" data-role="{role}" '
                    f'style="--job-colour:{job_colour(job)}"><th scope="row" id="{heading}" title="{role}">{label}</th>'
                    f'{hp}<td class="map-status">{status}</td></tr>')
        for cast in frame['casts']:
            for hit in losses.get(cast['event'], []):
                if hit['player'] == player:
                    rows.append(consequence_row(hit, cast['event'], at, heading, 3))
    roster = ('<table class="map-roster" aria-label="Party HP and cast targets"><thead><tr><th scope="col">Player</th>'
              '<th scope="col" class="map-hp">HP</th><th scope="col" class="map-status">Cast target</th></tr></thead>'
              f'<tbody>{"".join(rows)}</tbody></table>')
    notes = []
    if unplaced:
        notes.append(f'Position unknown for {", ".join(unplaced)}.')
    if frame.get('position_conflicts'):
        notes.append('Position samples disagree.')
    return ''.join(marks), roster, escape(' '.join(notes))


def tower_diagram(finding: Record, result: Record, index: int, focus_event: int | None = None, *,
                  initially_open: bool = True) -> str:
    """Render the original cast waves at a fixed scale and keep later hits at their logged times."""
    frames = finding.get('map_frames', [])
    if not frames:
        return ''
    estimate = finding.get('radius_estimate') or {}
    band = (estimate['lower'], estimate['upper']) if estimate.get('status') == 'conditional' else None
    view = _Viewport(frames, band[1] if band else None)
    group = f'map-{int(result["pull"])}-{int(index)}'
    anchor = finding['anchor']
    wanted = focus_event if focus_event is not None else anchor['event']
    selected = next((i for i, f in enumerate(frames) if any(c['event'] == wanted for c in f['casts'])), 0)
    closing = (result.get('wipe_sequence') or {}).get('closing_attack') or {}
    missed = (closing.get('preceding') or {}).get('event') if closing.get('missed_tower_soak') else None
    lethal = closing.get('event') if closing.get('direct_deaths') else None
    names = short_player_labels(result.get('player_names', {}))
    losses = delayed_consequences(finding, {})
    steps, panels = [], []
    for i, frame in enumerate(frames):
        panel = f'{group}-frame-{i}'
        at, casts = frame['time_ms'], frame['casts']
        label = ' / '.join(dict.fromkeys(c['name'] for c in casts))
        followup = frame['kind'] == 'followup'
        if len(casts) > 1:
            label += f' ×{len(casts)}'
        if followup:
            # Packet outcomes may be applied later. HP stays at the selected cast timestamp.
            detail = f'{label} · {_hit_count(casts)}'
        else:
            detail = f'{label} resolved'
        flagged = any(c['event'] in (missed, lethal) or c['event'] in losses or
                      any(h.get('death_event') is not None for h in c['hits']) for c in casts)
        warning = 'map-warning-mark' if flagged else ''
        steps.append(step_control(group, i, f'{_clock(at)} · {label}', f'{_clock(at)} · {detail}', i == selected, warning))
        players, roster, note = _party(frame, result, panel, view, losses)
        marks = _tower_marks(frame, view, names, band)
        boss, boss_key = _boss_layer(frame.get('boss') or {}, view)
        tower_labels = []
        for n, tower in enumerate(frame['towers']):
            _, heading = _tower_label(tower, n)
            tower_labels.append(f'<span>{escape(heading)} · {escape(_target(tower, names))} '
                                f'({_hit_count([tower])})</span>')
        tower_caption = '' if followup else f'<p class="tower-caption">{"".join(tower_labels)}</p>'
        plot = (f'<svg class="map-plot" viewBox="0 0 320 320" role="img" aria-labelledby="{panel}-plot-title">'
                f'<title id="{panel}-plot-title">{escape(label)} · boss, towers and party at {_clock(at)}</title>'
                f'<path class="map-guides" d="M160 4v292M4 149h312"/>{marks}{boss}{players}'
                f'{scale_bar(0, 0, 1, view.scale, yalms=True)}</svg>')
        tower_key = 'Earlier tower centre' if followup else 'Tower centre'
        legend = f'{boss_key}<span class="tower-key">{tower_key}</span>'
        if not followup:
            if band:
                legend += '<span class="tower-range-key">Estimated edge</span>'
                radius_note = f'Shared radius ≈ {_yalms(band[0])}–{_yalms(band[1])} yalms.'
            elif estimate.get('status') == 'contradicted':
                radius_note = 'No shared radius separates the recorded targets from nearby untargeted players.'
            elif estimate.get('reason') == 'additional_recipients':
                radius_note = 'Cast and hit targets differ. Tower radius unresolved.'
            else:
                radius_note = 'Tower radius unknown.'
            note = f'{radius_note} {note}'.rstrip()
        if any(c['target_kind'] == 'no_player' for c in frame['towers']):
            legend += '<span class="tower-empty-key">No player target</span>'
        if any(c['target_kind'] in ('unknown', 'other') for c in frame['towers']):
            legend += '<span class="tower-unknown-key">Other or unknown target</span>'
        if followup:
            legend += f'<span class="cast-key">{escape(label)}</span>'
        legend += '<span class="dead-key">Dead</span>' if 'map-dead-cross' in players else ''
        geometry_note = f'<p class="map-geometry-note">{note}</p>' if note else ''
        panels.append(f'<div class="map-frame" id="{panel}" role="group" tabindex="-1" aria-labelledby="{panel}-moment" '
                      f'data-index="{i}" data-time-ms="{int(at)}"><figure class="map-arena">{plot}<div class="map-readout">'
                      f'<p class="map-moment" id="{panel}-moment"><span class="clock">{_clock(at)}</span> {escape(detail)}</p>'
                      f'{tower_caption}{roster}</div><figcaption><div class="map-legend">{legend}</div>'
                      f'{geometry_note}</figcaption>'
                      '</figure></div>')
    return diagram_shell(group, finding['name'], anchor['time_ms'], steps, panels, initially_open)
