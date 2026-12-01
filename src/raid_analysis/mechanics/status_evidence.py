"""Trace an explicitly credited periodic death back to the hit that applied its status."""

from collections import defaultdict
from typing import Any

Record = dict[str, Any]
Row = tuple[int, int, Record]

_APPLICATIONS = {"applydebuff", "refreshdebuff", "applydebuffstack"}
_STATUS_CHANGES = _APPLICATIONS | {"removedebuff"}


def _lethal_tick(life: list[Row], death: Row, names: dict[int, str], window: int) -> tuple[Row, Row] | None:
    time, _, event = death
    # The real tick is aggregate damage. The per-status row is FF Logs' estimate.
    # Only link when there is a single estimate for the entire lethal tick and
    # the death independently credits its exact source and status.
    last_changes = []
    last_cast = None
    for row in reversed(life):
        at, _, change = row
        if time - at > window or (last_changes and at < last_changes[0][0]):
            break
        if change["type"] in {"cast", "begincast"} and last_cast is None:
            last_cast = row[:2]
        if change["type"] in {"damage", "heal"} and (change.get("amount") or 0) > 0:
            last_changes.append(row)
    if len(last_changes) != 2:
        return None
    actual, estimate = sorted(last_changes, key=lambda row: bool(row[2].get("simulated")))
    real, attributed = actual[2], estimate[2]
    if (real.get("simulated") or not attributed.get("simulated")
            or any(row[2]["type"] != "damage" or not row[2].get("tick") for row in last_changes)
            or names.get(real.get("abilityGameID")) != "Combined DoTs" or real.get("packetID") is not None
            or (real.get("overkill") or 0) <= 0 or real["overkill"] != attributed.get("overkill")
            or real["amount"] != attributed["amount"] or attributed.get("sourceID") != event["killerID"]
            or attributed.get("sourceInstance") != event.get("killerInstance")
            or attributed.get("abilityGameID") != event["killingAbilityGameID"]
            or attributed.get("packetID") is None):
        return None
    if last_cast is not None and last_cast > min(actual[:2], estimate[:2]):
        return None
    return actual, estimate


def _application(life: list[Row], tick: tuple[Row, Row]) -> Row | None:
    # Full removal often follows the lethal tick before the delayed death event.
    # Reconstruct the active application at the tick using the original tie order.
    actual, estimate = tick
    first_tick = min(actual[:2], estimate[:2])
    attributed = estimate[2]
    source, instance = attributed["sourceID"], attributed.get("sourceInstance")
    status = attributed["abilityGameID"]
    stack_update_at = None
    for application in reversed(life):
        at, number, change = application
        if (at, number) > first_tick or change.get("abilityGameID") != status:
            continue
        if change["type"] not in _STATUS_CHANGES:
            continue
        if change.get("sourceID") not in (None, -1, source):
            continue
        observed_instance = change.get("sourceInstance")
        if observed_instance is not None and instance is not None and observed_instance != instance:
            continue
        # A separate stack-count update can accompany the fully identified
        # application in the same frame. An unpaired later change is ambiguous.
        if (change["type"] == "applydebuffstack" and change.get("packetID") is None
                and change.get("sourceID") == source and observed_instance == instance):
            if stack_update_at is not None and stack_update_at != at:
                return None
            stack_update_at = at
            continue
        if stack_update_at is not None and stack_update_at != at:
            return None
        if (change["type"] not in _APPLICATIONS or change.get("sourceID") != source
                or change.get("sourceInstance") != instance or change.get("packetID") != attributed["packetID"]):
            return None
        origin = change.get("extraAbilityGameID")
        if type(origin) is not int or origin <= 0 or origin == status:
            return None
        return application
    return None


def _origin(life: list[Row], death: Row, names: dict[int, str], window: int) -> Record | None:
    tick = _lethal_tick(life, death, names, window)
    if tick is None:
        return None
    application = _application(life, tick)
    if application is None:
        return None

    # The packet can apply a status and report its damage on different frames.
    # Require a unique real hit from that packet near application, before the tick.
    actual, estimate = tick
    first_tick = min(actual[:2], estimate[:2])
    data = application[2]
    origin = data["extraAbilityGameID"]
    hits = [number for at, number, hit in life
            if abs(at - application[0]) <= window and (at, number) < first_tick and hit["type"] == "damage"
            and not hit.get("simulated") and not hit.get("tick") and (hit.get("amount") or 0) > 0
            and hit.get("sourceID") == data["sourceID"] and hit.get("sourceInstance") == data.get("sourceInstance")
            and hit.get("abilityGameID") == origin and hit.get("packetID") == data["packetID"]]
    if len(hits) != 1:
        return None
    return {"name": names.get(origin) or f"Ability {origin}", "ability": origin,
            "evidence": sorted([hits[0], application[1], actual[1], estimate[1], death[1]])}


def link_status_origins(rows: list[Row], deaths: list[Record], enemies: set[int],
                        names: dict[int, str], window: int) -> None:
    """Attach only corroborated status origins to deaths within the same observed life."""
    credited = {death["event"]: death for death in deaths if death.get("killer") in enemies
                and death.get("killing_ability") is not None}
    if not credited:
        return
    sought = {(death["player"], death["killer"], death["killing_ability"]) for death in credited.values()}
    targets = {event["targetID"] for _, _, event in rows if event["type"] in _APPLICATIONS
               and (event.get("targetID"), event.get("sourceID"), event.get("abilityGameID")) in sought}
    if not targets:
        return
    lives: dict[int, list[Row]] = defaultdict(list)
    for row in rows:
        _, number, event = row
        kind = event["type"]
        if kind in {"cast", "begincast"} and event.get("sourceID") in targets:
            lives[event["sourceID"]].append(row)
        target = event.get("targetID")
        if target is None or target not in targets:
            continue
        if kind in {"death", "resurrect"}:
            life = lives.pop(target, [])
            if number in credited:
                origin = _origin(life, row, names, window)
                if origin:
                    credited[number]["status_origin"] = origin
        elif kind in _STATUS_CHANGES or kind in {"damage", "heal"}:
            lives[target].append(row)
