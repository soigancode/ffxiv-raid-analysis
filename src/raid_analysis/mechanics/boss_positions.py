"""Place the encounter-named, party-damaged enemy on a replay using its own packets."""

from bisect import bisect_right
from collections import defaultdict
from itertools import groupby
from operator import itemgetter
from typing import Any

from .cast_context import CONTEXT_MS, coordinates
from .cast_positions import interpolate_position

Record = dict[str, Any]
Actor = tuple[int, int | None]


class BossPositions:
    """Collect original readings by actor and instance until the replay times are known."""

    def __init__(self, report: Record, fight: Record):
        self.name = (fight.get("name") or "").strip()
        hostile = {n["id"] for n in fight.get("enemyNPCs") or () if n.get("petOwner") is None}
        self.candidates = {n["id"] for n in report["masterData"].get("npcs") or ()
                           if n["id"] in hostile and n.get("petOwner") is None and self.name
                           and (n.get("name") or "").strip().casefold() == self.name.casefold()}
        self.tracks: dict[Actor, list[Record]] = defaultdict(list)
        self.damage: dict[Actor, tuple[int, int]] = {}
        self.numbered: set[int] = set()

    def observe(self, at: int, number: int, event: Record, players: set[int]) -> None:
        kind = event["type"]
        for side in ("source", "target"):
            actor = event.get(f"{side}ID")
            if type(actor) is not int or actor not in self.candidates:
                continue
            instance = event.get(f"{side}Instance")
            if instance is not None:
                if type(instance) is not int or instance <= 0:
                    continue
                self.numbered.add(actor)
            key = (actor, instance)
            if (side == "target" and kind == "damage" and event.get("sourceID") in players
                    and (event.get("amount") or 0) > 0):
                self.damage.setdefault(key, (number, at))
            resources = event.get(f"{side}Resources") or {}
            point = coordinates(resources)
            change = None
            if side == "target" and kind in ("death", "despawn", "spawn", "resurrect", "targetabilityupdate"):
                change = kind
            elif isinstance(resources, dict) and resources.get("hitPoints") == 0:
                change = "death"
            elif side == "source" and kind == "begincast":
                change = "active"
            if point is None and change is None:
                continue
            self.tracks[key].append({"time_ms": at, "event": number, "event_type": kind, "resource_side": side,
                                     "position": point, "change": change})

    def frames(self, times: tuple[int, ...]) -> dict[str, Record]:
        if not times:
            return {}
        unknown = {"name": self.name or "Boss", "method": "unknown", "position": None, "samples": []}
        if len(self.damage) != 1:
            reason = "Boss identity unclear." if self.damage else "Boss identity unavailable."
            return {str(at): {**unknown, "reason": reason} for at in times}
        (actor, instance), (witness, at) = next(iter(self.damage.items()))
        if instance is None and actor in self.numbered:
            # An unattributed packet could belong to any of the numbered instances.
            return {str(at): {**unknown, "reason": "Boss instance unclear."} for at in times}
        identity = {"name": self.name, "actor": actor, "instance": instance,
                    "identity_event": witness, "identity_time_ms": at}
        readings = self.tracks[(actor, instance)]
        if instance is not None:
            # A change without an instance can interrupt any track for this actor.
            barriers = ({**r, "change": "unattributed", "position": None}
                        for r in self.tracks.get((actor, None), []) if r["change"] not in (None, "active"))
            readings = [*readings, *barriers]
        timeline = _timeline(readings)
        observed = sorted(timeline)
        return {str(at): {**identity, **_position_at(timeline, observed, at)} for at in times}


def _timeline(readings: list[Record]) -> dict[int, list[Record]]:
    """An empty timestamp breaks a track across death, reappearance or targetability changes."""
    timeline = {}
    dead = False
    for at, group in groupby(sorted(readings, key=itemgetter("time_ms", "event")), key=itemgetter("time_ms")):
        rows = list(group)
        changes = {r["change"] for r in rows}
        if changes & {"death", "despawn"}:
            dead = True
            timeline[at] = []
            continue
        if changes & {"resurrect", "spawn"}:
            dead = False
            timeline[at] = []
            continue
        if changes & {"targetabilityupdate", "unattributed"}:
            timeline[at] = []
            continue
        if dead and "active" in changes:
            dead = False
        if not dead:
            samples = [{k: v for k, v in r.items() if k != "change"} for r in rows if r["position"] is not None]
            if samples:
                timeline[at] = samples
    return timeline


def _position_at(timeline: dict[int, list[Record]], observed: list[int], at: int) -> Record:
    index = bisect_right(observed, at)
    unknown = {"method": "unknown", "position": None, "samples": []}
    if not index or at - observed[index - 1] > CONTEXT_MS or not (before := timeline[observed[index - 1]]):
        return {**unknown, "reason": "Boss position unavailable."}

    groups = [before]
    if before[0]["time_ms"] < at and index < len(observed) and observed[index] - at <= CONTEXT_MS:
        if after := timeline[observed[index]]:
            groups.append(after)
    if any(len({tuple(r["position"]) for r in group}) != 1 for group in groups):
        return {**unknown, "reason": "Boss position samples disagree.", "samples": [r for g in groups for r in g]}
    samples = [group[0] for group in groups]
    if len(samples) == 2:
        point = interpolate_position(samples[0], samples[1], at)
        return {"method": "interpolated", "position": list(point), "samples": samples}
    basis = "exact" if samples[0]["time_ms"] == at else "held"
    return {"method": basis, "position": samples[0]["position"], "samples": samples}
