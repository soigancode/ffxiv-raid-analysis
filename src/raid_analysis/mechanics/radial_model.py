"""Compare carrier removals with an expanding front around a recorded cast origin."""

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import combinations
from math import ceil, hypot
from statistics import fmean, median
from typing import Any

from .cast_context import surrounds_origin
from .overlap import compatible_peers
from .radial_consequences import consequence_summary
from .radial_effects import followup_effect_ids
from .radial_map import map_frames

Record = dict[str, Any]

# Sampling and discrimination requirements, independent of encounter and coordinate scale.
_SAMPLE_AGE_MS = 250
_MAX_TRACK_GAP_MS = 1000
_MIN_PEERS = 3
_MIN_POINTS = 4
_ERROR_RATIO = 0.8
_MAX_SLOPE_SAMPLES = 64


@dataclass(frozen=True)
class _Point:
    phase: int            # Ordinal of the anchor cast for this status within the pull.
    player: int
    x: float
    y: float
    delay: int            # Elapsed from the anchor cast.
    age: int              # Elapsed from the carrier's application.
    event: int            # Position sample in original packet order.
    removal: int

    @property
    def distance(self) -> float:
        return hypot(self.x, self.y)


@dataclass
class _Occurrence:
    pull: Record
    episode: Record
    anchor: Record
    points: list[_Point]


def _ref(pull: Record, number: int) -> str:
    return f'{pull["report_code"]}/fight {pull["fight_id"]}/event {number}'


def _near_loss(carrier: Record) -> Record | None:
    loss = carrier["removal_ms"]
    if loss is None or carrier["excluded"] or not carrier["positions"]:
        return None
    sample = min(carrier["positions"], key=lambda p: (abs(p["time_ms"] - loss), p["time_ms"]))
    age = abs(sample["time_ms"] - loss)
    if age > _SAMPLE_AGE_MS or any(abs(c["time_ms"] - loss) <= age for c in carrier.get("position_conflicts", [])):
        return None
    return sample


def _occurrences(pull: Record, episode: Record,
                 ordinals: dict[tuple[int, int, int], dict[int, int]]) -> dict[tuple[int, int], _Occurrence]:
    candidates: dict[tuple[int, int], list[Record]] = defaultdict(list)
    for anchor in episode["anchors"]:
        candidates[anchor["source"], anchor["ability"]].append(anchor)
    result = {}
    samples = [(c, s) for c in episode["carriers"] if (s := _near_loss(c)) is not None]
    for key, anchors in candidates.items():
        if len(anchors) != 1:  # No unique cast of this identity to align across occurrences.
            continue
        anchor, = anchors
        # Adjacent application frames can split recipients around one cast.
        # Count that original cast once for the player's phase-specific clock.
        events = ordinals.setdefault((episode["status"], *key), {})
        phase = events.setdefault(anchor["event"], len(events) + 1)
        if len(samples) < _MIN_POINTS or len(samples) * 2 < len(episode["carriers"]):
            continue
        cx, cy = anchor["position"]
        points = [_Point(phase, c["player"], s["position"][0] - cx, s["position"][1] - cy,
                         c["removal_ms"] - anchor["time_ms"], c["removal_ms"] - episode["time_ms"],
                         s["event"], c["removal_event"]) for c, s in samples]
        result[key] = _Occurrence(pull, episode, anchor, points)
    return result


def _surround_origin(points: Sequence[_Point]) -> bool:
    # If the observations lie in one half-plane, a directional sweep is hard to distinguish.
    return surrounds_origin((p.x, p.y) for p in points)


@dataclass
class _Clock:
    delay: float
    age: float
    radius: float


@dataclass
class _Front:
    intercept: float
    slope: float          # Milliseconds per raw coordinate unit.
    plane: tuple[float, float, float]
    clocks: dict[tuple[int | None, int | None], _Clock]
    fit_method: str = "least_squares"

    def errors(self, p: _Point) -> tuple[float, ...]:
        base, dx, dy = self.plane
        radial = abs(self.intercept + self.slope * p.distance - p.delay)
        line = abs(base + dx * p.x + dy * p.y - p.delay)
        common = self.clocks[None, None]
        phase = self.clocks.get((p.phase, None), common)
        player = self.clocks.get((None, p.player), common)
        slot = self.clocks.get((p.phase, p.player), player)
        # Score each alternative on the same held-out recipients. Choose the
        # stronger control once across folds, never retrospectively per event.
        timers = []
        for clock in (common, phase, player, slot):
            timers.extend((abs(clock.delay - p.delay), abs(clock.age - p.age)))
        adjusted = []
        for clock in (player, slot):
            shift = self.slope * (p.distance - clock.radius)
            adjusted.extend((abs(clock.delay + shift - p.delay), abs(clock.age + shift - p.age)))
        return (radial, line, *timers, *adjusted)


@dataclass
class _Scores:
    radial: float
    plane: float
    timer: float
    player_timer: float
    adjusted: float

    @classmethod
    def from_means(cls, means: Sequence[float]) -> "_Scores":
        return cls(means[0], means[1], min(means[2:6]), min(means[6:10]), min(means[10:14]))

    def discriminates(self) -> bool:
        return self.radial < _ERROR_RATIO * min(self.timer, self.plane)


def _fit(points: list[_Point]) -> _Front | None:
    if not _surround_origin(points):
        return None
    r = fmean(p.distance for p in points)
    x = fmean(p.x for p in points)
    y = fmean(p.y for p in points)
    t = fmean(p.delay for p in points)
    rr = xx = yy = xy = rt = xt = yt = 0.
    groups: dict[tuple[int | None, int | None], list[_Point]] = defaultdict(list)
    for p in points:
        dr, dx, dy, dt = p.distance - r, p.x - x, p.y - y, p.delay - t
        rr += dr * dr
        xx += dx * dx
        yy += dy * dy
        xy += dx * dy
        rt += dr * dt
        xt += dx * dt
        yt += dy * dt
        for key in ((None, None), (p.phase, None), (None, p.player), (p.phase, p.player)):
            groups[key].append(p)
    determinant = xx * yy - xy * xy
    if rr <= 0 or rt <= 0 or determinant <= 1e-10 * xx * yy:
        return None
    slope = rt / rr
    dx = (xt * yy - yt * xy) / determinant
    dy = (yt * xx - xt * xy) / determinant
    clocks = {key: _Clock(median(p.delay for p in group), median(p.age for p in group),
                          median(p.distance for p in group)) for key, group in groups.items()}
    return _Front(t - slope * r, slope, (t - dx * x - dy * y, dx, dy), clocks)


def _robust_line(points: list[_Point]) -> tuple[float, float] | None:
    """Estimate intercept and slope without giving isolated large errors extra weight."""
    samples = sorted((p.distance, p.delay) for p in points)
    anchors = samples
    if len(samples) > _MAX_SLOPE_SAMPLES:
        # Evenly spaced ranks keep both ends of the observed distance range.
        last = len(samples) - 1
        anchors = [samples[i * last // (_MAX_SLOPE_SAMPLES - 1)] for i in range(_MAX_SLOPE_SAMPLES)]
    slopes = [(tb - ta) / (rb - ra) for (ra, ta), (rb, tb) in combinations(anchors, 2) if rb > ra]
    if not slopes or (slope := median(slopes)) <= 0:
        return None
    return median(t - slope * r for r, t in samples), slope


def _fit_pulls(groups: list[list[_Point]]) -> _Front | None:
    points = [p for group in groups for p in group]
    model = _fit(points)
    if model is None or len(groups) < 4:
        return model
    # Two inner splits compare both lines on independent pulls, keeping at
    # least two pulls on each side. The outer test pull never enters groups.
    gains = []
    for side in (0, 1):
        train = [p for group in groups[side::2] for p in group]
        ordinary = _fit(train)
        robust = _robust_line(train)
        if ordinary is None or robust is None:
            return model
        intercept, slope = robust
        for group in groups[1 - side::2]:
            gains.append(fmean(abs(ordinary.intercept + ordinary.slope * p.distance - p.delay)
                               - abs(intercept + slope * p.distance - p.delay) for p in group))
    # Prefer the original line on ties, gains within the log's millisecond
    # resolution or improvements driven by a minority of pulls.
    if fmean(gains) <= 1 or sum(g > 0 for g in gains) * 2 <= len(gains):
        return model
    robust = _robust_line(points)
    if robust is None:
        return model
    intercept, slope = robust
    return replace(model, intercept=intercept, slope=slope, fit_method="median_slope")


@dataclass
class _Candidate:
    model: _Front
    scores: _Scores
    tolerance: float
    pulls: int
    training: list[_Occurrence]


def _validate(occurrences: list[_Occurrence]) -> _Candidate | None:
    folds: dict[int, list[_Point]] = defaultdict(list)
    for occurrence in occurrences:
        folds[occurrence.pull["start_epoch_ms"]].extend(occurrence.points)
    if len(folds) < _MIN_PEERS:
        return None
    # Keep every occurrence of a fight in the same fold. All model selection
    # and error calibration here exclude the pull being explained.
    fold_means = []
    residuals = []
    groups = [folds[start] for start in sorted(folds)]
    for i, test in enumerate(groups):
        model = _fit_pulls(groups[:i] + groups[i + 1:])
        if model is None:
            return None
        errors = [model.errors(p) for p in test]
        fold_means.append([fmean(column) for column in zip(*errors)])
        residuals.extend(e[0] for e in errors)
    scores = _Scores.from_means([fmean(column) for column in zip(*fold_means)])
    wins = sum(_Scores.from_means(fold).discriminates() for fold in fold_means)
    if not scores.discriminates() or wins * 2 <= len(folds):
        return None
    # Fixed player assignments can reproduce both distances and timings on every
    # pull. Require position to add predictive information on unseen pulls.
    if min(scores.radial, scores.adjusted) >= 0.9 * scores.player_timer:
        return None
    full = _fit_pulls(groups)
    if full is None:
        return None
    # Empirical peer residual quantile, not a confidence interval for an individual.
    tolerance = sorted(residuals)[ceil(.9 * len(residuals)) - 1]
    return _Candidate(full, scores, tolerance, len(folds), occurrences)


def _contact(carrier: Record, anchor: Record, model: _Front, tolerance: float,
             applied_ms: int) -> tuple[str, list[int] | None, list[int]]:
    loss = carrier["removal_ms"]
    onset = anchor["time_ms"] + model.intercept
    start = max(applied_ms, onset)
    cx, cy = anchor["position"]
    samples = [s for s in carrier["positions"] if s.get("independent") is True
               and start - _MAX_TRACK_GAP_MS <= s["time_ms"] <= loss + _MAX_TRACK_GAP_MS]
    conflicts = carrier.get("position_conflicts", [])
    previous = None
    previous_side = 0.
    continuous = True
    evidence = []
    for s in samples:
        at = s["time_ms"]
        px, py = s["position"]
        side = at - onset - model.slope * hypot(px - cx, py - cy)
        # Seeing the player confidently behind the front with the status still
        # present contradicts first touch at the eventual removal.
        if at < loss - _SAMPLE_AGE_MS and side > tolerance:
            return "earlier_inside", None, [s["event"]]
        if previous is None:
            continuous = at <= start + _SAMPLE_AGE_MS and side <= 0
        elif at - previous["time_ms"] > _MAX_TRACK_GAP_MS:
            continuous = False
        evidence.append(s["event"])
        if previous is not None and previous_side < 0 <= side and at >= start:
            if previous["time_ms"] <= loss <= at and continuous and previous_side < -tolerance and side >= tolerance:
                if any(start <= c["time_ms"] <= at for c in conflicts):
                    return "insufficient_positions", None, []
                return "bracketed", [previous["time_ms"], at], evidence
            # An earlier observed sign change cannot be skipped in favour of a later one.
            continuous = False
        previous, previous_side = s, side
    return "insufficient_positions", None, []


def _carrier_result(carrier: Record, occurrence: _Occurrence, candidate: _Candidate) -> Record:
    raw_refs = [carrier["application_event"], *carrier.get("exclusion_events", [])]
    if carrier.get("timer_uncertain_event") is not None:
        raw_refs.append(carrier["timer_uncertain_event"])
    loss = carrier["removal_ms"]
    if carrier["removal_event"] is not None:
        raw_refs.append(carrier["removal_event"])
    status, interval, consistent = "excluded", None, None
    followup = None
    if not carrier["excluded"] and loss is not None:
        followup = carrier["followup"]
        point = next((p for p in occurrence.points if p.player == carrier["player"]), None)
        status = "insufficient_positions"
        if point:
            raw_refs.append(point.event)
            consistent = candidate.model.errors(point)[0] <= candidate.tolerance + _SAMPLE_AGE_MS
            status, interval, refs = _contact(carrier, occurrence.anchor, candidate.model,
                                              candidate.tolerance, occurrence.episode["time_ms"])
            raw_refs.extend(refs)
            if not consistent and status != "earlier_inside":
                status, interval = "timing_mismatch", None
        for conflict in carrier.get("position_conflicts", []):
            raw_refs.extend(conflict["events"])
    if followup:
        raw_refs.append(followup["event"])
        raw_refs.extend(h["event"] for h in followup["hits"])
        for effect in followup["effects"]:
            raw_refs.append(effect["event"])
            if effect.get("end_event") is not None:
                raw_refs.append(effect["end_event"])
    return {**{k: carrier[k] for k in ("player", "application_event", "removal_ms", "removal_event", "excluded")},
            "duration_ms": carrier.get("duration_ms"), "timer_uncertain_ms": carrier.get("timer_uncertain_ms"),
            "followup": followup, "consistent": consistent, "contact_status": status, "crossing_ms": interval,
            "evidence": [_ref(occurrence.pull, n) for n in sorted(set(raw_refs))]}


def _finding(occurrence: _Occurrence, candidate: _Candidate, alternatives: list[Record]) -> Record | None:
    model = candidate.model
    if not _surround_origin(occurrence.points):
        return None
    errors = _Scores.from_means([fmean(column) for column in zip(*(model.errors(p) for p in occurrence.points))])
    if not errors.discriminates():
        return None
    episode, anchor = occurrence.episode, occurrence.anchor
    carriers = [_carrier_result(c, occurrence, candidate) for c in episode["carriers"]]
    consequences = consequence_summary(occurrence.pull, episode, ((p.pull, p.episode) for p in candidate.training))
    speed, onset = 1000 / model.slope, round(anchor["time_ms"] + model.intercept)
    last_supported = anchor["time_ms"] + max(p.delay for p in occurrence.points)
    frames = map_frames(occurrence.pull, episode, anchor, onset, speed, last_supported)
    active_positions = []
    for carrier in episode["carriers"]:
        if carrier["excluded"] or carrier["removal_ms"] is None:
            continue
        track = occurrence.pull.get("map_positions", {}).get(str(carrier["player"]), carrier.get("positions", []))
        active_positions.extend({"player": carrier["player"], **{k: s[k] for k in ("time_ms", "position", "event")}}
                                for s in track if s.get("position") is not None
                                and max(onset, episode["time_ms"]) <= s["time_ms"] < carrier["removal_ms"])
    effect_types = followup_effect_ids(episode)
    recipients = set(occurrence.pull.get("players") or ()) | {c["player"] for c in carriers}
    intervals = [r for r in occurrence.pull.get("map_effect_intervals", []) if frames and r["ability"] in effect_types
                 and r["player"] in recipients and r["time_ms"] <= frames[-1]["time_ms"] and r["end_ms"] > frames[0]["time_ms"]]
    evidence = [_ref(occurrence.pull, a["event"]) for a in [anchor, *alternatives]]
    evidence.extend(_ref(occurrence.pull, s["event"]) for s in active_positions)
    evidence.extend(_ref(occurrence.pull, n) for interval in intervals
                    for n in (interval["event"], interval["end_event"]) if n is not None)
    evidence.extend(_ref(occurrence.pull, item["event"]) for frame in frames
                    for item in (*frame["players"], *frame["next_positions"], *frame["health"], *frame["casts"]))
    evidence.extend(_ref(occurrence.pull, n) for frame in frames for position in frame["dead_positions"]
                    for n in (position["event"], position.get("death_event", position.get("zero_event"))) if n is not None)
    evidence.extend(_ref(occurrence.pull, z["event"]) for frame in frames for z in frame["zero_hp"])
    for frame in frames:
        evidence.extend(_ref(occurrence.pull, d["event"]) for d in frame["deaths"])
        for outcome in frame["health_outcomes"]:
            events = [outcome["cast_event"], outcome["hit_event"], outcome.get("death_event"),
                      outcome.get("removal_event"), *outcome.get("after_conflict_events", [])]
            events.extend(r["event"] for k in ("before", "pre_hit", "after") if (r := outcome[k]) is not None)
            evidence.extend(_ref(occurrence.pull, n) for n in events if n is not None)
        for cast in frame["casts"]:
            for hit in cast["hits"]:
                evidence.append(_ref(occurrence.pull, hit["event"]))
                if hit.get("death_event") is not None:
                    evidence.append(_ref(occurrence.pull, hit["death_event"]))
                evidence.extend(_ref(occurrence.pull, n) for n in hit.get("conflicting_position_events", []))
                if calculation := hit.get("calculated"):
                    evidence.append(_ref(occurrence.pull, calculation["event"]))
                    evidence.extend(_ref(occurrence.pull, n) for n in calculation.get("conflicting_position_events", []))
    evidence.extend(ref for c in carriers for ref in c["evidence"])
    evidence.extend(ref for chain in consequences for ref in chain["evidence"])
    for peer in candidate.training:
        refs = {peer.anchor["event"]}
        for p in peer.points:
            refs.update((p.event, p.removal))
        refs.update(c["application_event"] for c in peer.episode["carriers"])
        evidence.extend(_ref(peer.pull, n) for n in sorted(refs))
    scores = candidate.scores
    return {"kind": "expanding_circle", "status": episode["status"], "status_name": episode["status_name"],
            "time_ms": episode["time_ms"], "anchor": anchor, "alternative_anchors": alternatives,
            "speed_per_second": speed, "onset_ms": onset, "map_frames": frames, "map_active_positions": active_positions,
            **({"effect_intervals": intervals} if "map_effect_intervals" in occurrence.pull else {}),
            "validation": {"peer_pulls": candidate.pulls, "samples": sum(len(o.points) for o in candidate.training),
                           "radial_fit": model.fit_method,
                           "radial_mae_ms": round(scores.radial), "timer_mae_ms": round(scores.timer),
                           "plane_mae_ms": round(scores.plane), "player_timer_mae_ms": round(scores.player_timer),
                           "adjusted_player_mae_ms": round(scores.adjusted),
                           "player_timer_competitive": scores.radial >= _ERROR_RATIO * scores.player_timer,
                           "subject_radial_mae_ms": round(errors.radial), "subject_samples": len(occurrence.points)},
            "carriers": carriers, "consequences": consequences, "evidence": list(dict.fromkeys(evidence))}


def _complete(pull: Record) -> bool:
    players = pull.get("players") or []
    return bool(players and pull.get("classified_roster") is True and len(set(players)) == pull.get("party_size"))


def _episodes(pull: Record) -> Iterator[tuple[Record, dict[tuple[int, int], _Occurrence]]]:
    ordinals: dict[tuple[int, int, int], dict[int, int]] = {}
    for episode in sorted(pull.get("radial_episodes", []), key=lambda e: e["time_ms"]):
        yield episode, _occurrences(pull, episode, ordinals)


def radial_findings(subject: Record, peers: Iterable[Record]) -> list[Record]:
    """Recognise outward timing at observed cast centres with a completely held-out subject pull."""
    episodes = subject.get("radial_episodes", [])
    if not episodes or not _complete(subject):
        return []

    training: dict[tuple[int, int, int], list[_Occurrence]] = defaultdict(list)
    for peer in compatible_peers(subject, (p for p in peers if _complete(p))):
        for episode, origins in _episodes(peer):
            for key, occurrence in origins.items():
                training[episode["status"], *key].append(occurrence)
    models = {}
    result = []
    for episode, origins in _episodes(subject):
        candidates = []
        for key, occurrence in origins.items():
            label = (episode["status"], *key)
            if label not in models:
                models[label] = _validate(training[label])
            candidate = models[label]
            if candidate:
                candidates.append((candidate, occurrence))
        if not candidates:
            continue
        # Favour repeatability over an unusually favourable subset of origins.
        candidates.sort(key=lambda c: (-c[0].pulls, c[0].scores.radial, c[1].anchor["event"]))
        best, occurrence = candidates[0]
        alternatives = [other.anchor for rival, other in candidates[1:] if rival.pulls * 2 >= best.pulls
                        and rival.scores.radial <= best.scores.radial * 1.1 + 1]
        # Near-tied timing fits can align to different actions at one location.
        # If they suggest materially different centres, the origin is ambiguous.
        x, y = occurrence.anchor["position"]
        tolerance = max(_SAMPLE_AGE_MS, best.tolerance)
        if any(best.model.slope * hypot(a["position"][0] - x, a["position"][1] - y) > tolerance
               for a in alternatives):
            continue
        finding = _finding(occurrence, best, alternatives)
        if finding:
            result.append(finding)
    return result
