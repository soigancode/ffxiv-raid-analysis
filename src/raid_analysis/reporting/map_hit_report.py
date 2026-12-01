"""Present a recipient's original damage coordinates at their logged times."""

from html import escape

from ..mechanics.cast_context import primary_casts
from ..mechanics.radial_map import Record
from ..service import player_label
from .job_colours import job_colour
from .map_geometry import MapGeometry
from .time_format import elapsed_clock


def packet_markers(geometry: MapGeometry, at: int, panel_id: str, names: dict[int, str], jobs: dict[int, str | None]) -> str:
    """Plot each packet's own coordinate even when another simultaneous source disagrees."""
    actors = []
    for player, positions in geometry.packet_positions[at].items():
        marks = []
        for point, events in positions.items():
            x, y = geometry.point(point)
            refs = " ".join(str(e) for e in sorted(events))
            label = escape(f'{player_label(player, names)} · measured damage target · {elapsed_clock(at, precise=True)}')
            marks.append(f'<path class="map-packet-position" data-events="{refs}" transform="translate({x:.2f} {y:.2f})" '
                         f'd="M-9 0h3m12 0h3M0 -9v3m0 12v3"><title>{label} · events {refs}</title></path>')
        actors.append(f'<g class="map-hit-actor" data-player="{int(player)}" id="{panel_id}-hit-{int(player)}" '
                      f'style="--job-colour:{job_colour(jobs.get(player))}">{"".join(marks)}</g>')
    return f'<g class="map-hit-evidence map-log-only">{"".join(actors)}</g>' if actors else ""


def _relative_position(point: list[float], cast: Record, geometry: MapGeometry) -> str:
    if not cast.get("footprint"):
        return "position recorded"
    inner, outer = geometry.circles(cast)
    centre = geometry.point(point)
    if inner.contains(centre):
        return "inside the core" if outer else "inside estimated reach"
    if outer is None:
        return "beyond estimated reach"
    return "in the edge band" if outer.contains(centre, inclusive=False) else "outside the rim"


def conflict_evidence(record: Record) -> str:
    refs = record.get("conflicting_position_events")
    return f' · simultaneous coordinates disagree across events {", ".join(map(str, refs))}' if refs else ""


def hit_readout(frame: Record, geometry: MapGeometry, anchor: int, names: dict[int, str]) -> str:
    at = frame["time_ms"]
    rows = []
    for cast in primary_casts(frame["casts"], anchor):
        for hit in cast.get("hits", []):
            calculated = hit.get("calculated") or {}
            applied = hit.get("time_ms")
            point = hit.get("position")
            if not (calculated.get("position") or point):
                continue
            name = escape(player_label(hit["player"], names))
            label = escape(cast["name"])
            if cast.get("instance") is not None and len(frame["casts"]) > 1:
                label += f' #{int(cast["instance"])}'
            early = calculated.get("position") if calculated.get("time_ms") == at else None
            if early is None and applied == at:
                early = point
            then = f'cast sample {_relative_position(early, cast, geometry)}' if early else "no cast-time damage coordinate"
            detail = f"{name} · {label} · {then}"
            if applied is not None and applied > at:
                later = f'Damage +{(applied - at) / 1000:.3f} s'
                where = _relative_position(point, cast, geometry) if point else "no target coordinate"
                detail += f' · {later} · {where}'
            if calculated.get("conflicting_position_events") or hit.get("conflicting_position_events"):
                detail += " · simultaneous coordinates disagree (see events)"
            rows.append(f'<p class="map-packet-reading" data-hit-event="{int(hit["event"])}">{detail}.</p>')
    origins = {r["cast_time_ms"] for r in frame.get("damage_receipts", []) if r["cast_time_ms"] != at}
    for time in sorted(origins):
        rows.append(f'<p class="map-packet-reading">Damage landed {(at - time) / 1000:.3f} s '
                    f'after cast at {elapsed_clock(time, precise=True)}.</p>')
    for r in frame.get("damage_receipts", []):
        if refs := conflict_evidence(r):
            name = player_label(r["player"], names)
            rows.append(f'<p class="map-warning">{escape(name + refs)}. The crosshair shows this packet’s reading.</p>')
    return "".join(rows)
