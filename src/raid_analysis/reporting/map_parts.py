"""Shared markers, scale and keyboard controls for encounter replays."""

from collections.abc import Collection, Iterable
from html import escape
from math import floor, log10

from ..service import Record, player_label
from .job_colours import job_colour
from .report_icon import job_label
from .time_format import elapsed_clock

# FF Logs positions use hundredths of an in-game unit.
LOG_UNITS_PER_YALM = 100


def map_names(players: Iterable[int], labels: dict[int, str]) -> str:
    return ", ".join(player_label(p, labels) for p in sorted(players))


def dodge_label(players: Collection[int], labels: dict[int, str]) -> str:
    noun = "dodge" if len(players) == 1 else "dodges"
    return f"Possible {noun} · {map_names(players, labels)}"


def position_line_legend(marks: str) -> str:
    """Identify just the lines present in this frame's log overlay."""
    keys = []
    if '<line class="map-sample-chord"' in marks:
        keys.append('<span class="map-log-only sample-line-key" title="Straight line joining two recorded positions">'
                    'Between samples</span>')
    if '<line class="map-clearance-line"' in marks:
        keys.append('<span class="map-log-only dodge-line-key" title="From the position estimate to the possible dodge">'
                    'Estimate to dodge</span>')
    return ''.join(keys)


def player_dot(x: float, y: float, ending: bool = False) -> str:
    centre = f'cx="{x:.2f}" cy="{y:.2f}"'
    halo = f'<circle class="map-halo" {centre} r="8"/>' if ending else ""
    return f'{halo}<circle class="map-dot" {centre} r="4.8"/>'


def dead_player(sample: Record, panel_id: str, position: tuple[float, float],
                name: str, job: str | None) -> str:
    player = sample["player"]
    x, y = position
    if "zero_ms" in sample:
        when = f"Dead · measured zero HP at {elapsed_clock(sample['zero_ms'], precise=True)}"
        evidence = f'data-zero-ms="{int(sample["zero_ms"])}" data-zero-event="{int(sample["zero_event"])}"'
    else:
        when = f"Dead · death recorded at {elapsed_clock(sample['death_ms'], precise=True)}"
        evidence = f'data-death-ms="{int(sample["death_ms"])}" data-death-event="{int(sample["death_event"])}"'
    title = escape(f"{name} · {job_label(job)} · {when}"
                   f" · last sampled at {elapsed_clock(sample['time_ms'], precise=True)}")
    return (f'<g id="{panel_id}-player-{int(player)}" class="map-player dead" data-player="{int(player)}" '
            f'style="--job-colour:{job_colour(job)}" data-event="{int(sample["event"])}" '
            f'data-time-ms="{int(sample["time_ms"])}" {evidence} transform="translate({x:.2f} {y:.2f})">'
            f'<title>{title}</title><path class="map-dead-cross" '
            'd="M-3 -4.5 0 -1.5 3 -4.5 4.5 -3 1.5 0 4.5 3 3 4.5 0 1.5 -3 4.5 -4.5 3 -1.5 0 -4.5 -3Z"/>'
            '</g>')


def scale_bar(x0: float, y0: float, unit: float, pixels_per_log_unit: float, *, yalms: bool = False) -> str:
    target = 62 * unit / pixels_per_log_unit
    decade = 10 ** floor(log10(target))
    length = max(n * decade for n in (1, 2, 5) if n * decade <= target)
    end = 8 + length * pixels_per_log_unit / unit
    label = f'{length:g} log units'
    if yalms:
        distance = length / LOG_UNITS_PER_YALM
        label = f'{distance:g} {"yalm" if distance == 1 else "yalms"}'
    return (f'<g transform="translate({x0:.4f} {y0:.4f}) scale({unit:.7f})">'
            f'<path class="map-scale" d="M8 316v-3H{end:.2f}v3"/>'
            f'<text class="map-scale-label" x="8" y="309">{label}</text>'
            '<text class="map-scale-label" x="312" y="313" text-anchor="end">Log X → · Y ↓</text></g>')


def step_control(group: str, i: int, label: str, description: str, selected: bool, marker: str = "") -> str:
    control, panel = f"{group}-time-{i}", f"{group}-frame-{i}"
    flag = f'<b class="{marker}" aria-hidden="true">!</b> ' if marker else ""
    description = escape(description)
    checked = " checked" if selected else ""
    return (f'<label title="{description}"><input type="radio" class="map-time" id="{control}" '
            f'name="{group}-time" value="{i}" aria-label="{description}" aria-controls="{panel}"{checked}>'
            f'<span>{flag}{escape(label)}</span></label>')


def diagram_shell(group: str, name: str, at: int, steps: list[str], panels: list[str],
                  initially_open: bool, note: str = "") -> str:
    opened = " open" if initially_open else ""
    return (f'<details id="{group}" class="mechanic-diagram"{opened}><summary>{escape(name)} '
            f'<span class="clock">{elapsed_clock(at, precise=True)}</span></summary>'
            '<fieldset class="map-times"><legend class="sr-only">Mechanic events</legend>'
            f'<div class="map-steps">{"".join(steps)}</div></fieldset>'
            '<label class="map-view-switch"><input type="checkbox"> Show log positions</label>'
            f'{"".join(panels)}'
            f'{note}</details>')
