"""Measure the angular spread of packet-linked hits from co-located, differently facing casters."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from math import atan2, degrees, dist, isfinite
from operator import itemgetter
from statistics import median
from typing import Any, NamedTuple

from .cast_positions import CastPosition

Record = dict[str, Any]
Family = tuple[int, int]


class VolleySeries(NamedTuple):
    source: int
    opening: int
    repeat: int
    emitters: int
    waves: int

# Tolerance for one firing sequence split over adjacent log updates. All casts
# must fit within this window of the first one; successive updates cannot chain.
VOLLEY_WINDOW_MS = 100


def _heading(facing: float) -> float:
    # FF Logs records a heading in hundredths of a radian, with +x at zero.
    # The map measures clockwise degrees from north (-y).
    return (degrees(facing / 100) + 90) % 360


def _gaps(headings: list[float]) -> list[float]:
    ordered = sorted(headings)
    return [b - a for a, b in zip(ordered, ordered[1:])] + [ordered[0] + 360 - ordered[-1]]


def _is_volley(casts: list[Record]) -> bool:
    if len(casts) < 3 or len({c.get("instance") for c in casts}) != len(casts):
        return False
    if any(c.get("instance") is None or c.get("packet") is None or c.get("position") is None or
           type(c.get("facing")) not in (int, float) or not isfinite(c["facing"]) for c in casts):
        return False
    if len({tuple(c["position"]) for c in casts}) != 1:
        return False
    if len({c["packet"] for c in casts}) != len(casts):
        return False
    gaps = _gaps([_heading(c["facing"]) for c in casts])
    return min(gaps) > 0 and max(gaps) < 180


def directional_waves(casts: Iterable[Record]) -> list[list[Record]]:
    """Find a single origin surrounded by distinct, contemporaneous caster headings."""
    grouped: dict[Family, list[Record]] = defaultdict(list)
    for cast in casts:
        grouped[cast["source"], cast["ability"]].append(cast)
    result = []
    for family in grouped.values():
        wave: list[Record] = []
        for cast in sorted(family, key=itemgetter("time_ms", "event")):
            if wave and cast["time_ms"] - wave[0]["time_ms"] > VOLLEY_WINDOW_MS:
                if _is_volley(wave):
                    result.append(wave)
                wave = []
            wave.append(cast)
        if _is_volley(wave):
            result.append(wave)
    return sorted(result, key=lambda group: (group[0]["time_ms"], group[0]["event"]))


def _signed(angle: float) -> float:
    return (angle + 180) % 360 - 180


def _alternating_axes(casts: list[Record], sequences: list[list[list[Record]]]) -> dict[int, tuple[float, list[int]]]:
    """Propose two alternating grids only where the same emitters made a common measured turn."""
    axes = {}
    tolerance = degrees(0.02)  # A difference uses two headings recorded to 0.01 radians.
    for sequence in sequences:
        if len(sequence) < 3 or not all(_is_volley(wave) for wave in sequence):
            continue
        first, second = sequence[:2]
        initial = {c["instance"]: _heading(c["facing"]) for c in first}
        if any({c["instance"] for c in wave} != initial.keys() for wave in sequence):
            continue
        if any(c["source"] != first[0]["source"] or c["position"] != first[0]["position"]
               for wave in sequence for c in wave):
            continue
        # A partial intervening volley makes the ordinal phase of later casts uncertain.
        included = {c["event"] for wave in sequence for c in wave}
        abilities = {c["ability"] for wave in sequence for c in wave}
        if any(c["source"] == first[0]["source"] and c["ability"] in abilities and c["event"] not in included
               and first[0]["time_ms"] <= c["time_ms"] <= sequence[-1][-1]["time_ms"] for c in casts):
            continue
        turns = [_signed(_heading(c["facing"]) - initial[c["instance"]]) for c in second]
        turn = median(turns)
        spacing = min(_gaps(list(initial.values())))
        if (not tolerance < abs(turn) < spacing - tolerance
                or sum(abs(_signed(value - turn)) <= tolerance for value in turns) <= len(turns) // 2):
            continue
        # A recorded orientation on a third grid cannot be dismissed as a stale
        # sample of either phase, even on a wave where the party received no hit.
        if any(min(abs(_signed(_heading(c["facing"]) - initial[c["instance"]] - offset))
                   for offset in (0, turn)) > tolerance for wave in sequence for c in wave):
            continue
        basis = [c["event"] for c in first + second]
        for index, wave in enumerate(sequence):
            for cast in wave:
                centre = initial[cast["instance"]] + (turn if index % 2 else 0)
                axes[cast["event"]] = centre % 360, basis
    return axes


def _sample(cast: Record, point: tuple | list, hit: bool, events: list[int]) -> Record | None:
    origin = cast["position"]
    radius = dist(origin, point)
    if radius == 0:
        return None  # The centre has no bearing.
    bearing = degrees(atan2(point[0] - origin[0], origin[1] - point[1]))
    offset = (bearing - _heading(cast["facing"]) + 180) % 360 - 180
    return {"source": cast["source"], "ability": cast["ability"], "facing": cast["facing"],
            "angle_deg": offset, "radius": radius, "hit": hit, "events": list(dict.fromkeys(events))}


def _width_series(sequences: list[list[list[Record]]],
                  phases: dict[int, tuple[float, list[int]]]) -> dict[int, VolleySeries]:
    """Associate distinct opening and repeat abilities only on a complete, measured two-grid sequence."""
    series = {}
    for sequence in sequences:
        if not sequence or not sequence[0]:
            continue
        opening = sequence[0][0]
        if opening["event"] not in phases:
            continue
        repeats = {c["ability"] for wave in sequence[1:] for c in wave}
        if (len(repeats) != 1 or opening["ability"] in repeats
                or any(c["ability"] != opening["ability"] for c in sequence[0])):
            continue
        key = VolleySeries(opening["source"], opening["ability"], repeats.pop(), len(sequence[0]), len(sequence))
        for wave in sequence:
            for cast in wave:
                series[cast["event"]] = key
    return series


def directional_samples(casts: list[Record], snapshots: dict[int, list[CastPosition]],
                        sequences: list[list[list[Record]]] | None = None) -> list[Record]:
    """Compare hit-calculation positions with live non-recipients of each individual packet."""
    samples = []
    phases = _alternating_axes(casts, sequences or [])
    series = _width_series(sequences or [], phases)
    for wave in directional_waves(casts):
        for cast in wave:
            start = len(samples)
            recipients = set()
            for player, event in cast["hits"]:
                recipients.add(player)
                key = str(event)
                calculated = cast.get("hit_coordinates", {}).get(key, {}).get("calculated", {})
                if (calculated.get("position") is None or calculated.get("time_ms") != cast["time_ms"]
                        or (cast.get("hit_amounts", {}).get(key) or 0) <= 0):
                    continue
                sample = _sample(cast, calculated["position"], True, [cast["event"], calculated["event"], event])
                if sample is not None:
                    samples.append(sample)
            readings = snapshots.get(cast["event"], ()) if cast["hit_players"] is not None else ()
            for reading in readings:
                if reading.player in recipients:
                    continue
                refs = (reading.bracket_events if reading.live_at_bracket else
                        reading.exact_events if reading.live_at_cast else [])
                if refs and (sample := _sample(cast, reading.point, False, [cast["event"], *refs])) is not None:
                    samples.append(sample)
            if len(samples) > start and cast["event"] in phases:
                axis, refs = phases[cast["event"]]
                for sample in samples[start:]:
                    sample["phase_angle_deg"] = _signed(sample["angle_deg"] + _heading(cast["facing"]) - axis)
                # The two original grids are shared by every measurement on this cast.
                samples[start]["phase_events"] = refs
                if key := series.get(cast["event"]):
                    samples[start]["width_series"] = list(key)
    return samples


@dataclass
class Bearing:
    pull: Record
    sample: Record
    angle: float


def _bounds(rows: list[Bearing]) -> tuple[Bearing, Bearing, Bearing] | None:
    """Bound a symmetric half-angle between an observed hit and a living miss within measured reach."""
    hits = [b for b in rows if b.sample["hit"]]
    if not hits or min(b.angle for b in hits) >= 0 or max(b.angle for b in hits) <= 0:
        return None
    furthest = max(hits, key=lambda b: b.sample["radius"])
    misses = [b for b in rows if not b.sample["hit"] and b.sample["radius"] <= furthest.sample["radius"]]
    if not misses or min(b.angle for b in misses) >= 0 or max(b.angle for b in misses) <= 0:
        return None
    inner = max(hits, key=lambda b: abs(b.angle))
    outer = min(misses, key=lambda b: abs(b.angle))
    return (inner, outer, furthest) if abs(inner.angle) < abs(outer.angle) else None


def _validated_fit(samples: list[tuple[Record, Record]], model: str) -> Record | None:
    field = "angle_deg" if model == "recorded" else "phase_angle_deg"
    # Both hypotheses must explain the same original packets. A missing phase
    # cannot remove an inconvenient cast or player from the validation.
    if not samples or any(field not in s for _, s in samples):
        return None
    rows = [Bearing(p, s, s[field]) for p, s in samples]
    hits = [b for b in rows if b.sample["hit"]]
    if (len({b.pull["start_epoch_ms"] for b in hits}) < 2 or
            len({_heading(b.sample["facing"]) for b in hits}) < 3):
        return None
    bounds = _bounds(rows)
    if bounds is None:
        return None
    starts = {b.pull["start_epoch_ms"] for b in rows}
    for start in starts:
        training = _bounds([b for b in rows if b.pull["start_epoch_ms"] != start])
        if training is None:
            return None
        lower, upper, reached = training
        midpoint = (abs(lower.angle) + abs(upper.angle)) / 2
        for b in rows:
            if b.pull["start_epoch_ms"] != start or not b.sample["hit"] and b.sample["radius"] > reached.sample["radius"]:
                continue
            if (abs(b.angle) <= midpoint) != b.sample["hit"]:
                return None

    inner, outer, furthest = bounds
    lo, hi = abs(inner.angle), abs(outer.angle)
    phase_refs = {(p["start_epoch_ms"], s["events"][0]): s["phase_events"]
                  for p, s in samples if model == "alternating" and s.get("phase_events")}
    refs = []
    for b in (inner, outer, furthest):
        events = b.sample["events"]
        grid = phase_refs.get((b.pull["start_epoch_ms"], events[0]), [])
        refs.extend(f'{b.pull["report_code"]}/fight {b.pull["fight_id"]}/event {n}' for n in [*grid, *events])
    return {"kind": "cone", "radius": None, "half_angle_deg": (lo + hi) / 2, "half_angle_bounds_deg": [lo, hi],
            "axis_model": model, "observed_reach": furthest.sample["radius"], "hit_count": len(hits),
            "validated_pulls": len(starts), "evidence": list(dict.fromkeys(refs)), "status": "estimate"}


def _unresolved(samples: list[tuple[Record, Record]]) -> Record:
    observation: Record = {"kind": "direction", "status": "unresolved", "evidence": []}
    hits = [(p, s) for p, s in samples if s["hit"]]
    if not hits:
        return observation
    edge = max(hits, key=lambda row: abs(row[1]["angle_deg"]))
    reach = max(hits, key=lambda row: row[1]["radius"])
    conflicts = [(p, s) for p, s in samples if not s["hit"] and s["radius"] <= reach[1]["radius"]
                 and abs(s["angle_deg"]) <= abs(edge[1]["angle_deg"])]
    if conflicts:
        refs = [f'{p["report_code"]}/fight {p["fight_id"]}/event {n}'
                for p, s in [edge, reach, conflicts[0]] for n in s["events"]]
        observation.update(status="conflict", conflict_count=len(conflicts), evidence=list(dict.fromkeys(refs)))
    return observation


def _series_fits(key: VolleySeries, samples: list[tuple[Record, Record]]) -> tuple[list[Record], Record | None]:
    """Test a shared width against independent opening witnesses, then refit the common edges."""
    opening = [(p, s) for p, s in samples if s["ability"] == key.opening]
    if not opening:
        return [], None
    repeats = [(p, s) for p, s in samples if s["ability"] == key.repeat]
    grids = {(p["start_epoch_ms"], s["events"][0]): s["phase_events"] for p, s in opening if "phase_events" in s}
    fits = []
    conflict = None
    for model in ("recorded", "alternating"):
        fit = _validated_fit(repeats, model)
        if fit is None:
            continue
        # On the opening volley both axis models use the original emitter heading.
        witnesses = [(p, s) for p, s in opening if s["hit"] or s["radius"] <= fit["observed_reach"]]
        lo, hi = fit["half_angle_bounds_deg"]
        rejected = [(p, s) for p, s in witnesses
                    if (s["hit"] and abs(s["angle_deg"]) >= hi) or (not s["hit"] and abs(s["angle_deg"]) <= lo)]
        if rejected:
            p, s = rejected[0]
            events = [*grids[p["start_epoch_ms"], s["events"][0]], *s["events"]]
            refs = [f'{p["report_code"]}/fight {p["fight_id"]}/event {n}' for n in events]
            conflict = {"kind": "direction", "status": "conflict", "conflict_count": len(rejected),
                        "evidence": list(dict.fromkeys([*fit["evidence"], *refs]))}
            continue
        if len({p["start_epoch_ms"] for p, _ in witnesses}) < 2:
            continue
        common = _validated_fit(samples, model)
        if common:
            # Keep two original opening observations even when neither defines the limiting edge.
            examples = {}
            edge = fit["half_angle_deg"]
            for p, s in sorted(witnesses, key=lambda row: abs(abs(row[1]["angle_deg"]) - edge)):
                examples.setdefault(p["start_epoch_ms"], (p, s))
                if len(examples) == 2:
                    break
            refs = [f'{p["report_code"]}/fight {p["fight_id"]}/event {n}' for p, s in examples.values()
                    for n in [*grids[p["start_epoch_ms"], s["events"][0]], *s["events"]]]
            common["evidence"] = list(dict.fromkeys([*fit["evidence"], *common["evidence"], *refs]))
            fits.append(common)
    return fits, conflict


def directional_shapes(casts: list[Record], pulls: Iterable[Record],
                       sequences: list[list[list[Record]]] | None = None) -> dict[int, Record]:
    """Test measured facings and repeated rotations on held-out pulls; keep original rays if width is unresolved."""
    waves = directional_waves(casts)
    phases = _alternating_axes(casts, sequences or [])
    series = _width_series(sequences or [], phases)
    series_samples: dict[VolleySeries, list[tuple[Record, Record]]] = {key: [] for key in series.values()}
    families: dict[Family, list[tuple[Record, Record]]] = {
        (wave[0]["source"], wave[0]["ability"]): [] for wave in waves
    }
    for pull in pulls:
        samples = pull.get("directional_samples", ())
        series_by_cast = {s["events"][0]: VolleySeries(*s["width_series"]) for s in samples if "width_series" in s}
        for sample in samples:
            if (family := (sample["source"], sample["ability"])) in families:
                families[family].append((pull, sample))
            key = series_by_cast.get(sample["events"][0])
            if key is not None and key in series_samples:
                series_samples[key].append((pull, sample))
    fits = {family: [fit for model in ("recorded", "alternating") if (fit := _validated_fit(samples, model))]
            for family, samples in families.items()}
    unresolved = {family: _unresolved(samples) for family, samples in families.items()}
    shared = {key: _series_fits(key, rows) for key, rows in series_samples.items()}
    result = {}
    for wave in waves:
        family = wave[0]["source"], wave[0]["ability"]
        key = series.get(wave[0]["event"])
        linked, conflict = shared[key] if key else ([], None)
        opening = key is not None and family[1] == key.opening
        measured = [_heading(c["facing"]) for c in wave]
        supported = []
        for fit in linked or fits[family]:
            if fit["axis_model"] == "alternating" and any(c["event"] not in phases for c in wave):
                continue
            headings = ([phases[c["event"]][0] for c in wave] if fit["axis_model"] == "alternating" else measured)
            if 2 * fit["half_angle_bounds_deg"][1] < min(_gaps(headings)):
                supported.append((fit, headings))
        if (len(supported) == 2 and
                any(abs(_signed(a - b)) > degrees(0.02) for a, b in zip(supported[0][1], supported[1][1]))):
            supported = []  # Equally supported models predict different directions in this volley.
        for index, cast in enumerate(wave):
            facing = measured[index]
            shape = {**(conflict if opening and conflict else unresolved[family]), "heading_deg": facing}
            if supported:
                fit, headings = supported[0]
                shape = {**fit, "heading_deg": headings[index]}
                if linked and opening and key:
                    shape.update(width_basis="shared_sequence", width_ability=key.repeat)
                if fit["axis_model"] == "alternating" or linked and opening:
                    shape["phase_events"] = phases[cast["event"]][1]
            result[cast["event"]] = {**shape, "facing_deg": facing}
    return result
