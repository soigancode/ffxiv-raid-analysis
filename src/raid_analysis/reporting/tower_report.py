"""Draw the boss, tower centres and party at each cast."""

from collections.abc import Sequence
from html import escape

from ..service import Record, player_label, short_player_labels
from .map_health_report import delayed_consequences
from .map_parts import LOG_UNITS_PER_YALM, diagram_shell, position_line_legend, scale_bar, step_control
from .party_plot import PartyViewport, boss_layer, party_readout
from .time_format import elapsed_clock


def _clock(at: int) -> str:
    return elapsed_clock(at, precise=True)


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


def _tower_marks(frame: Record, view: PartyViewport, names: dict[int, str], band: tuple[float, float] | None) -> str:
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


def _yalms(distance: float) -> str:
    return f'{distance / LOG_UNITS_PER_YALM:.2f}'


def tower_diagram(finding: Record, result: Record, index: int, focus_event: int | None = None, *,
                  initially_open: bool = True) -> str:
    """Render the original cast waves at a fixed scale and keep later hits at their logged times."""
    frames = finding.get('map_frames', [])
    if not frames:
        return ''
    estimate = finding.get('radius_estimate') or {}
    band = (estimate['lower'], estimate['upper']) if estimate.get('status') == 'conditional' else None
    extents = []
    if band:
        for frame in frames:
            if frame['kind'] == 'towers':
                for cast in frame['towers']:
                    if cast.get('position') is not None:
                        x, y = cast['position']
                        extents.extend([(x - band[1], y - band[1]), (x + band[1], y + band[1])])
    view = PartyViewport(frames, extents)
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
        targets = {c['target']: 'Target' for c in casts if c['target_kind'] == 'player'}
        players, roster, note = party_readout(frame, result, panel, view, losses, targets, 'Cast target')
        marks = _tower_marks(frame, view, names, band)
        boss, boss_key = boss_layer(frame.get('boss') or {}, view)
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
        legend += position_line_legend(players)
        geometry_note = f'<p class="map-geometry-note">{note}</p>' if note else ''
        panels.append(f'<div class="map-frame" id="{panel}" role="group" tabindex="-1" aria-labelledby="{panel}-moment" '
                      f'data-index="{i}" data-time-ms="{int(at)}"><figure class="map-arena">{plot}<div class="map-readout">'
                      f'<p class="map-moment" id="{panel}-moment"><span class="clock">{_clock(at)}</span> {escape(detail)}</p>'
                      f'{tower_caption}{roster}</div><figcaption><div class="map-legend">{legend}</div>'
                      f'{geometry_note}</figcaption>'
                      '</figure></div>')
    return diagram_shell(group, finding['name'], anchor['time_ms'], steps, panels, initially_open)
