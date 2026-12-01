"""Keep the original cast, damage and status evidence for hostile attack packets."""

from collections import defaultdict, deque
from math import inf
from typing import Any

Record = dict[str, Any]
Row = tuple[int, int, Record]
PacketKey = tuple[int, int | None, int, int]
StatusKey = tuple[int, int, int | None, int | None]

# Bounds the search for candidate antecedents. Proximity alone does not establish a link.
REMOVAL_HISTORY_MS = 1_000
REMOVAL_LAG_MS = 200
_APPLICATIONS = {"applydebuff", "refreshdebuff", "applydebuffstack"}


def logged_duration_ms(application: Record, field: str = "duration_ms") -> int | float | None:
    """Read a positive, finite duration from this status application."""
    value = application.get(field)
    if (type(value) is int or type(value) is float) and 0 < value < inf:
        return value
    return None


def _packet_key(event: Record, ability: int | None) -> PacketKey | None:
    source, packet = event.get("sourceID"), event.get("packetID")
    if type(source) is int and type(ability) is int and type(packet) is int:
        return source, event.get("sourceInstance"), ability, packet
    return None


def _status(row: Row, names: dict[int, str]) -> Record:
    time, number, event = row
    ability = event["abilityGameID"]
    return {"player": event["targetID"], "ability": ability, "name": names.get(ability) or f"Ability {ability}",
            "time_ms": time, "event": number}


def unique_prior_removals(packet: Record) -> dict[int, Record]:
    """Find statuses with exactly one nearby removal on the roster, on a recipient."""
    removed = defaultdict(list)
    for row in packet["prior_removals"]:
        if (0 <= packet["time_ms"] - row["time_ms"] <= REMOVAL_LAG_MS
                and (row["time_ms"], row["event"]) < (packet["time_ms"], packet["event"])):
            removed[row["ability"]].append(row)
    recipients = {hit["player"] for hit in packet["hits"]}
    return {ability: changes[0] for ability, changes in removed.items()
            if len(changes) == 1 and changes[0]["player"] in recipients}


def _matched_dispels(rows: list[Row], players: set[int], names: dict[int, str]) -> dict[int, Record]:
    """Identify explicit dispels for the exact debuff and recipient in one log frame."""
    by_effect = defaultdict(list)
    boundaries = set()
    for row in rows:
        at, _, event = row
        kind, target = event["type"], event.get("targetID")
        if target not in players or event.get("simulated"):
            continue
        if kind in ("death", "resurrect"):
            boundaries.add((at, target))
        elif kind in _APPLICATIONS or kind in ("dispel", "removedebuff"):
            effect = event.get("extraAbilityGameID" if kind == "dispel" else "abilityGameID")
            if type(effect) is int and effect > 0:
                by_effect[at, target, effect].append(row)

    matches = {}
    for (at, target, _), effects in by_effect.items():
        # Reapplication, a second removal/dispeller or a life boundary leaves
        # the correspondence ambiguous, regardless of the rows' wire order.
        if len(effects) != 2 or (at, target) in boundaries:
            continue
        events = {r[2]["type"]: r for r in effects}
        if "dispel" not in events or "removedebuff" not in events:
            continue
        _, number, dispel = events["dispel"]
        _, removed, expiry = events["removedebuff"]
        ability, packet = dispel.get("abilityGameID"), dispel.get("packetID")
        if type(ability) is not int or ability <= 0:
            continue
        if packet is not None and expiry.get("packetID") not in (None, packet):
            continue
        if expiry.get("extraAbilityGameID") not in (None, ability):
            continue
        source = dispel.get("sourceID")
        matches[removed] = {"event": number, "time_ms": at, "ability": ability,
                            "name": names.get(ability) or f"Ability {ability}",
                            "source": source if type(source) is int and source > 0 else None}
    return matches


def _track_status(row: Row, names: dict[int, str], active: dict[StatusKey, Record],
                  applications: dict[PacketKey, list[Record]], recent: deque[Record],
                  dispels: dict[int, Record]) -> None:
    time, number, event = row
    target, ability = event["targetID"], event.get("abilityGameID")
    if type(ability) is not int:
        return
    source, instance = event.get("sourceID"), event.get("sourceInstance")
    key = (target, ability, source, instance)
    matches = [existing for existing in active if existing[:2] == key[:2]
               and (source in (None, -1) or existing[2] == source)
               and (instance is None or existing[3] is None or instance == existing[3])]
    # Removal or replacement from an unidentified instance can invalidate several
    # candidates, but cannot prove exactly when any one of them ended.
    previous = active.get(key) if len(matches) == 1 and source not in (None, -1) else None
    for existing in matches:
        del active[existing]
    if event["type"] == "removedebuff":
        removal = _status(row, names)
        if number in dispels:
            removal["dispel"] = dispels[number]
        recent.append(removal)
        if previous is not None:
            previous.update(end_ms=time, end_event=number)
        return

    packet = _packet_key(event, event.get("extraAbilityGameID"))
    if packet is not None:
        applied = {**_status(row, names), "end_ms": None, "end_event": None,
                   "duration_ms": event.get("duration")}
        applications[packet].append(applied)
        active[key] = applied


def _hit(row: Row, snapshot: Row | None) -> Record:
    time, number, event = row
    resources = event.get("targetResources") or {}
    before = snapshot[2] if snapshot is not None else {}
    return {"player": event["targetID"], "event": number, "time_ms": time,
            "amount": event.get("amount"), "overkill": event.get("overkill"),
            "hp": resources.get("hitPoints"), "max_hp": resources.get("maxHitPoints"),
            "snapshot_event": snapshot[1] if snapshot else None,
            "snapshot_hp": (before.get("targetResources") or {}).get("hitPoints"),
            "snapshot_amount": before.get("amount")}


def attack_packets(rows: list[Row], players: set[int], enemies: set[int], names: dict[int, str]) -> list[Record]:
    """Match unique hostile casts to actual player damage in one chronologically ordered pull."""
    casts: dict[PacketKey, Row] = {}
    damage: dict[PacketKey, dict[int, Row]] = defaultdict(dict)
    snapshots: dict[tuple[PacketKey, int], Row | None] = {}
    ambiguous: set[PacketKey] = set()
    applications: dict[PacketKey, list[Record]] = defaultdict(list)
    active: dict[StatusKey, Record] = {}
    recent: deque[Record] = deque()
    prior: dict[PacketKey, list[Record]] = {}
    dispels = _matched_dispels(rows, players, names)

    for row in rows:
        time, _, event = row
        kind, target = event["type"], event.get("targetID")
        if kind in _APPLICATIONS or kind == "removedebuff":
            if target in players and not event.get("simulated"):
                _track_status(row, names, active, applications, recent, dispels)
            continue
        if kind in ("death", "resurrect"):
            for status_key in [k for k in active if k[0] == target]:
                del active[status_key]
            continue
        if event.get("sourceID") not in enemies or event.get("simulated") or event.get("tick"):
            continue
        key = _packet_key(event, event.get("abilityGameID"))
        if key is None:
            continue
        if kind == "cast":
            if key in casts:
                ambiguous.add(key)
            casts[key] = row
            while recent and time - recent[0]["time_ms"] > REMOVAL_HISTORY_MS:
                recent.popleft()
            prior[key] = list(recent)
        elif target in players and kind == "damage":
            if target in damage[key]:
                ambiguous.add(key)
            damage[key][target] = row
        elif target in players and kind == "calculateddamage":
            where = (key, target)
            snapshots[where] = None if where in snapshots else row

    packets = []
    abilities_with_status = set()
    for key, (time, number, cast) in casts.items():
        targets = damage.get(key)
        if key in ambiguous or not targets or any(hit[0] < time for hit in targets.values()):
            continue
        source, instance, ability, packet_id = key
        hits = []
        for player, actual in targets.items():
            snapshot = snapshots.get((key, player))
            if snapshot and not time <= snapshot[0] <= actual[0]:
                snapshot = None
            hits.append(_hit(actual, snapshot))
        attached = [a for a in applications.get(key, ()) if a["player"] in targets
                    and time <= a["time_ms"] <= targets[a["player"]][0]]
        if attached:
            abilities_with_status.add(ability)
        packets.append({"ability": ability, "name": names.get(ability) or f"Ability {ability}",
                        "source": source, "instance": instance, "packet_id": packet_id, "time_ms": time,
                        "event": number, "cast_target": cast.get("targetID"), "hits": hits,
                        "applied": attached,
                        "prior_removals": prior[key]})
    # Preserve solitary and nonlethal controls for every status-bearing ability.
    # Other attacks remain available in the raw pages and ordinary death evidence.
    return [packet for packet in packets if packet["ability"] in abilities_with_status]
