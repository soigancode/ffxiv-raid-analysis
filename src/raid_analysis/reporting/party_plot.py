"""Place the boss and party at a replay snapshot, with each hit linked to its HP change."""

from collections.abc import Callable, Sequence
from html import escape

from ..mechanics.map_party import conflict_samples
from ..service import Record, player_label
from .contact_replay import interpolate_position
from .job_colours import PARTY_ROLE_ORDER, job_colour, job_role
from .map_health_report import consequence_row, health_cell
from .map_parts import dead_player, player_dot
from .report_icon import job_label
from .time_format import elapsed_clock


def _clock(at: int) -> str:
    return elapsed_clock(at, precise=True)


class PartyViewport:
    """Use a single north-up scale for the sequence, including the log-position overlay."""

    def __init__(self, frames: list[Record], extents: Sequence[Sequence[float]]):
        points = [row['position'] for frame in frames
                  for key in ('towers', 'casts', 'players', 'next_positions', 'dead_positions')
                  for row in frame.get(key, []) if row.get('position') is not None]
        for frame in frames:
            points.extend(s['position'] for readings in conflict_samples(frame).values() for s in readings)
            boss = frame.get('boss') or {}
            points.extend(s['position'] for s in boss.get('samples', []) if s.get('position') is not None)
            if boss.get('position') is not None:
                points.append(boss['position'])
        points.extend(extents)
        xs, ys = zip(*points)
        self.x = (min(xs) + max(xs)) / 2
        self.y = (min(ys) + max(ys)) / 2
        self.scale = 268 / max(max(xs) - min(xs), max(ys) - min(ys), 1)

    def point(self, xy: Sequence[float]) -> tuple[float, float]:
        return 160 + (xy[0] - self.x) * self.scale, 149 + (xy[1] - self.y) * self.scale


def _boss_diamond(point: Sequence[float], view: PartyViewport) -> str:
    x, y = view.point(point)
    return f'<path class="map-origin" transform="translate({x:.2f} {y:.2f})" d="M0 -9 9 0 0 9 -9 0Z"/>'


def boss_layer(boss: Record, view: PartyViewport) -> tuple[str, str]:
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


def _live_player(sample: Record, following: Record | None, at: int, panel: str, view: PartyViewport,
                 name: str, job: str | None, hit: bool, dodge: Record | None) -> tuple[str, str]:
    x, y = view.point(sample['position'])
    player, event, when = int(sample['player']), int(sample['event']), int(sample['time_ms'])
    basis = 'exact' if when == at else 'held'
    description = f'{name} · {"sampled" if when == at else "last sampled"} at {_clock(when)} · event {event}'
    px, py = x, y
    log_marks = f'<circle class="map-sample-point" data-side="before" data-event="{event}" cx="{x:.2f}" cy="{y:.2f}" r="3"/>'
    marks = player_dot(x, y, hit)
    if following and when < at < following['time_ms']:
        basis = 'interpolated'
        nx, ny = view.point(following['position'])
        px, py = view.point(interpolate_position(sample, following, at))
        next_event = int(following['event'])
        description = (f'{name} · interpolated between {_clock(when)} and {_clock(following["time_ms"])} '
                       f'· events {event}, {next_event}')
        chord = (f'<line class="map-sample-chord" x1="{x:.2f}" y1="{y:.2f}" x2="{nx:.2f}" y2="{ny:.2f}">'
                 f'<title>Position samples at {_clock(when)} and {_clock(following["time_ms"])}</title></line>')
        endpoint = (f'<circle class="map-sample-point" data-side="after" data-event="{next_event}" '
                    f'cx="{nx:.2f}" cy="{ny:.2f}" r="3"/>')
        log_marks = chord + log_marks + endpoint
        marks = (f'<g class="map-replay-only">{player_dot(px, py, hit)}</g>'
                 f'<g class="map-log-only">{chord}{marks}{endpoint}</g>')
    if dodge is not None:
        dx, dy = dodge['point']
        if dodge.get('event') is not None:
            description += f' · possible dodge at sample {int(dodge["event"])}'
        else:
            description += ' · possible dodge at the closest bounded safe edge'
        events = ' '.join(map(str, dodge.get('cast_events', ())))
        marks = (f'<g class="map-clearance-point" data-cast-events="{events}">{player_dot(dx, dy)}</g>'
                 f'<g class="map-log-only">{log_marks}'
                 f'<line class="map-clearance-line" x1="{px:.2f}" y1="{py:.2f}" x2="{dx:.2f}" y2="{dy:.2f}">'
                 '<title>From the position estimate to the possible dodge</title></line>'
                 f'<rect class="map-disputed-dot" data-kind="estimate" x="{px-3:.2f}" y="{py-3:.2f}" '
                 'width="6" height="6"/></g>')
    return (f'<g class="map-player" id="{panel}-player-{player}" data-player="{player}" data-event="{event}" '
            f'data-position="{basis}" data-time-ms="{when}" style="--job-colour:{job_colour(job)}">'
            f'<title>{escape(description)}</title>{marks}</g>'), description


def sample_timing(when: int, at: int) -> str:
    offset = when - at
    return f'{abs(offset)} ms {"before" if offset < 0 else "after"} snapshot' if offset else 'at snapshot'


def nearest_player(readings: list[Record], player: int, at: int, panel: str,
                   project: Callable[[Sequence[float]], tuple[float, float]], name: str, job: str | None,
                   highlight: bool, *, contact: Sequence[float] | None = None, sample_only: bool = False) -> tuple[str, str]:
    sample = readings[0]
    when, event = int(sample['time_ms']), int(sample['event'])
    description = f'{name} · sampled at {_clock(when)} ({sample_timing(when, at)}) · event {event}'
    basis = 'sample-only' if sample_only else 'nearest'
    if contact is not None:
        basis = 'contact'
        description += ' · estimated contact on the expanding ring'
    x, y = project(contact if contact is not None else sample['position'])
    originals = []
    for reading in readings:
        px, py = project(reading['position'])
        ref = int(reading['event'])
        side = f' ({reading["resource_side"]})' if reading.get('resource_side') else ''
        title = f'{name} · {reading.get("event_type", "position")}{side} at {_clock(reading["time_ms"])} · event {ref}'
        originals.append(f'<circle class="map-sample-point" cx="{px:.2f}" cy="{py:.2f}" r="3" '
                         f'data-event="{ref}" data-time-ms="{int(reading["time_ms"])}"><title>{escape(title)}</title></circle>')
    return (f'<g class="map-player" id="{panel}-player-{player}" data-player="{player}" data-event="{event}" '
            f'data-position="{basis}" data-time-ms="{when}" style="--job-colour:{job_colour(job)}">'
            f'<title>{escape(description)}</title><g class="map-replay-only">{player_dot(x, y, highlight)}</g>'
            f'<g class="map-log-only" data-player="{player}">{"".join(originals)}</g></g>'), description


def party_readout(frame: Record, result: Record, panel: str, view: PartyViewport,
                  outcomes: dict[int, list[Record]], statuses: dict[int, str], status_heading: str, *,
                  hit_flags: dict[int, str] | None = None, dodges: dict[int, Record] | None = None
                  ) -> tuple[str, str, str]:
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
    alternatives = conflict_samples(frame)
    party = jobs.keys() | names.keys() | live.keys() | dead | health.keys() | statuses.keys() | alternatives.keys()
    marks, rows, unplaced = [], [], []
    previous_role = None
    for player in sorted(party, key=lambda p: (PARTY_ROLE_ORDER.index(job_role(jobs.get(p))), p)):
        name, job = player_label(player, names), jobs.get(player)
        role = job_role(job)
        label = (f'<span class="map-swatch" aria-hidden="true"></span><span class="map-name">{escape(name)}</span> '
                 f'<small class="map-job">{escape(job_label(job))}</small>')
        sample = dead_positions.get(player) if player in dead else live.get(player)
        hit = hit_flags is not None and player in statuses
        marker, description = '', ''
        if player not in dead and (choices := alternatives.get(player)):
            marker, description = nearest_player(choices, player, at, panel, view.point, name, job, hit)
        elif sample is not None and player in dead:
            marker = dead_player(sample, panel, view.point(sample['position']), name, job)
            description = f'{name} · Dead · last sampled at {_clock(sample["time_ms"])}'
        elif sample is not None:
            marker, description = _live_player(sample, next_positions.get(player), at, panel, view, name, job, hit,
                                               (dodges or {}).get(player))
        if marker:
            marks.append(marker)
            label = (f'<button type="button" aria-controls="{panel}-player-{int(player)}" '
                     f'aria-label="Locate {escape(description)}" title="{escape(description)}">{label}</button>')
        else:
            unplaced.append(name)
            label = f'<span title="Position unknown">{label}</span>'
        state = ' role-start' if previous_role and role != previous_role else ''
        previous_role = role
        status = 'Dead' if player in dead else statuses.get(player, '—')
        flag = (hit_flags or {}).get(player)
        symbol = f'<b class="{flag}" aria-hidden="true">!</b> ' if flag else ''
        hp = health_cell(health.get(player), deaths.get(player), at)
        heading = f'{panel}-member-{int(player)}'
        rows.append(f'<tr class="map-member{state}" data-player="{int(player)}" data-role="{role}" '
                    f'style="--job-colour:{job_colour(job)}"><th scope="row" id="{heading}" title="{role}">{label}</th>'
                    f'{hp}<td class="map-status">{symbol}{escape(status)}</td></tr>')
        for cast in frame['casts']:
            for hit in outcomes.get(cast['event'], []):
                if hit['player'] == player:
                    rows.append(consequence_row(hit, cast['event'], at, heading, 3))
    roster = ('<table class="map-roster" aria-label="Party HP and outcomes"><thead><tr><th scope="col">Player</th>'
              f'<th scope="col" class="map-hp">HP</th><th scope="col" class="map-status">{escape(status_heading)}</th></tr></thead>'
              f'<tbody>{"".join(rows)}</tbody></table>')
    note = f'Position unknown for {", ".join(unplaced)}.' if unplaced else ''
    return ''.join(marks), roster, escape(note)
