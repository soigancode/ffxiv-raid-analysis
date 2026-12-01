"""Track recorded deaths until the next observed sign of life."""

from itertools import groupby
from operator import itemgetter
from typing import Any

from .radial_evidence import Position, last_map_position

Record = dict[str, Any]
Row = tuple[int, int, Record]


def death_intervals(rows: list[Row], players: set[int], positions: dict[int, list[Position]]) -> list[Record]:
    """Use direct events in timestamp order; a raise cast on a corpse can still be pending."""
    intervals = []
    dead: dict[int, Record] = {}
    life_start: dict[int, int] = {}
    for at, group in groupby(rows, key=itemgetter(0)):
        deaths: dict[int, int] = {}
        raises: dict[int, int] = {}
        alive: dict[int, tuple[int, str]] = {}
        zero_hp = set()
        for _, number, event in group:
            if event.get("simulated"):
                continue
            kind, target = event["type"], event.get("targetID")
            if kind == "death" and target in players:
                deaths[target] = number
            elif kind == "resurrect" and target in players:
                raises[target] = number
            elif dead and kind in ("cast", "begincast"):
                for side in ("source", "target"):
                    actor = event.get(f"{side}ID")
                    if actor not in dead:
                        continue
                    resources = event.get(f"{side}Resources")
                    if not isinstance(resources, dict):
                        resources = {}
                    hp, maximum = resources.get("hitPoints"), resources.get("maxHitPoints")
                    if type(hp) is int and hp == 0:
                        zero_hp.add(actor)
                    elif type(hp) is int and hp > 0 and (maximum is None or type(maximum) is int and hp <= maximum):
                        alive[actor] = (number, "positive_hp")
                    elif hp is None and side == "source" and kind == "begincast":
                        alive.setdefault(actor, (number, "cast_started"))

        for player in dead.keys() & (deaths.keys() | raises.keys() | (alive.keys() - zero_hp)):
            if player in deaths:
                event, reason = deaths[player], "later_death"
            elif player in raises:
                event, reason = raises[player], "resurrection"
            else:
                event, reason = alive[player]
            dead.pop(player).update(end_ms=at, end_event=event, end_reason=reason)
            # A later death without a recorded raise leaves its preceding life
            # uncertain. Only coordinates at the new death itself remain usable.
            life_start[player] = at
        for player in raises:
            # Coordinates tied with a resurrection may still describe the corpse.
            life_start[player] = at + 1
        for player, event in deaths.items():
            # Opposing life events at the same timestamp leave the state unresolved.
            if player not in raises:
                interval = {"player": player, "time_ms": at, "event": event,
                            "end_ms": None, "end_event": None, "end_reason": None}
                position = last_map_position(positions.get(player, []), at, life_start.get(player))
                if position is not None:
                    interval["last_position"] = position
                dead[player] = interval
                intervals.append(interval)
    return intervals
