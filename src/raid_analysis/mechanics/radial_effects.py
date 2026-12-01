"""Bound followup status timers using original debuff and life-cycle records."""

from collections import defaultdict
from itertools import groupby
from operator import itemgetter
from typing import Any

from .cast_context import CONTEXT_MS
from .packet_evidence import logged_duration_ms

Record = dict[str, Any]
Row = tuple[int, int, Record]
_APPLICATIONS = {"applydebuff", "refreshdebuff"}
_CHANGES = {"applydebuffstack", "removedebuffstack", "removedebuff"}
_BOUNDARIES = {"death", "resurrect", "dispel"}


def followup_effect_ids(episode: Record) -> set[int]:
    return {effect["ability"] for carrier in episode["carriers"] if (packet := carrier.get("followup"))
            for effect in packet["effects"] if effect.get("kind", "applydebuff") in _APPLICATIONS}


def _compatible_sources(a: Record, b: Record) -> bool:
    for key in ("sourceID", "sourceInstance"):
        x, y = a.get(key), b.get(key)
        if x not in (None, -1) and y not in (None, -1) and x != y:
            return False
    return True


def _interval(application: Row, boundary: Row | None, names: dict[int, str]) -> Record:
    start, number, raw = application
    duration = logged_duration_ms(raw, "duration")
    expiry = start + duration if duration is not None else None
    if boundary and (expiry is None or boundary[0] <= expiry):
        end, end_event, _ = boundary
    else:
        # Without either a duration or an ending, only the recorded instant
        # proves an application. The log timestamps have millisecond resolution.
        end, end_event = expiry if expiry is not None else start + 1, None
    ability = raw["abilityGameID"]
    return {"player": raw["targetID"], "ability": ability, "name": names.get(ability) or f"Ability {ability}",
            "time_ms": start, "event": number, "duration_ms": duration, "end_ms": end, "end_event": end_event}


def _intervals(changes: list[Row], names: dict[int, str]) -> list[Record]:
    result = []
    # Each original timer may have been overwritten by a different caster.
    # Keep its first such rival until a source-specific removal or refresh
    # confirms the earlier source also remained active.
    active: list[tuple[Row, Row | None]] = []
    for _, group in groupby(sorted(changes, key=itemgetter(0, 1)), key=itemgetter(0)):
        rows = list(group)
        starts = [r for r in rows if r[2]["type"] in _APPLICATIONS]
        continuing = []
        for application, rival in active:
            raw = application[2]
            stops = [r for r in rows if r[2]["type"] in _BOUNDARIES or _compatible_sources(raw, r[2])]
            if not stops:
                continuing.append((application, rival or next(iter(starts), None)))
                continue
            stop = stops[0]
            confirmed = (len(stops) == 1 and stop[2]["type"] in ("removedebuff", "refreshdebuff")
                         and raw.get("sourceID") not in (None, -1)
                         and all(raw.get(k) == stop[2].get(k) for k in ("sourceID", "sourceInstance")))
            result.append(_interval(application, stop if confirmed else rival or stop, names))
        for application in starts:
            raw = application[2]
            if any(r is not application and (r[2]["type"] in _BOUNDARIES or _compatible_sources(raw, r[2]))
                   for r in rows):
                continue
            rival = next((r for r in starts if r is not application), None)
            continuing.append((application, rival))
        active = continuing
    result.extend(_interval(application, rival, names) for application, rival in active)
    return [interval for interval in result if interval["end_ms"] > interval["time_ms"]]


def map_effect_intervals(rows: list[Row], episodes: list[Record], names: dict[int, str],
                         players: set[int] | None = None) -> list[Record]:
    """Keep only intervals of linked effect types overlapping candidate map windows."""
    windows: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    for episode in episodes:
        if episode["anchors"] and (effects := followup_effect_ids(episode)):
            begin = min(anchor["time_ms"] for anchor in episode["anchors"])
            last = max(c["removal_ms"] for c in episode["carriers"] if not c["excluded"]) + CONTEXT_MS
            recipients = players if players is not None else {c["player"] for c in episode["carriers"]}
            for player in recipients:
                for effect in effects:
                    windows[player, effect].append((begin, last))
    if not windows:
        return []
    changes: dict[tuple[int, int], list[Row]] = defaultdict(list)
    lives: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        raw = row[2]
        if raw.get("simulated"):
            continue
        kind, player = raw["type"], raw.get("targetID")
        if type(player) is not int:
            continue
        if kind in ("death", "resurrect"):
            lives[player].append(row)
        elif kind in _APPLICATIONS or kind in _CHANGES or kind == "dispel":
            ability = raw.get("extraAbilityGameID" if kind == "dispel" else "abilityGameID")
            if type(ability) is int and (player, ability) in windows:
                changes[player, ability].append(row)
    result = []
    for key, observed in changes.items():
        for interval in _intervals([*observed, *lives[key[0]]], names):
            if any(interval["time_ms"] <= last and interval["end_ms"] > begin for begin, last in windows[key]):
                result.append(interval)
    return sorted(result, key=itemgetter("time_ms", "event"))
