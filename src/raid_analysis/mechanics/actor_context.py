"""Resolve a cast source by its report-local FF Logs actor and hostile roster records."""

from collections import defaultdict
from typing import Any

Record = dict[str, Any]


def peer_cast_sources(report: Record, fight: Record) -> dict[int, list[int]]:
    """Find omitted NPCs identified as hostile in a matching fight of the same report."""
    variant = ("encounterID", "difficulty", "hasEcho", "size")
    if (any(fight.get(key) is None for key in variant) or fight["encounterID"] <= 0
            or fight.get("enemyNPCs") is None or not fight.get("friendlyPlayers")):
        return {}
    context = (*variant, "standardComposition")
    master = report.get("masterData") or {}
    npc_rows = master.get("npcs") or []
    eligible = {a["id"] for a in npc_rows if type(a.get("id")) is int}
    has_npc_catalogue = master.get("npcs") is not None
    excluded = {a["id"] for a in master.get("actors") or []}
    excluded.update(a["id"] for a in npc_rows if a.get("petOwner") is not None or a.get("type") not in (None, "NPC"))
    excluded.update(a["id"] for a in master.get("pets") or ())
    excluded.update(n["id"] for n in fight["enemyNPCs"])
    witnesses: dict[int, set[int]] = defaultdict(set)
    for other in [fight, *(report.get("fights") or [])]:
        excluded.update(other.get("friendlyPlayers") or ())
        excluded.update(other.get("enemyPlayers") or ())
        for field in ("friendlyNPCs", "friendlyPets", "enemyPets"):
            excluded.update(n["id"] for n in other.get(field) or ())
        excluded.update(n["id"] for n in other.get("enemyNPCs") or () if n.get("petOwner") is not None)
        if (other.get("id") == fight.get("id") or type(other.get("id")) is not int
                or any(fight.get(k) != other.get(k) for k in context)):
            continue
        for npc in other.get("enemyNPCs") or ():
            if not has_npc_catalogue or npc["id"] in eligible:
                witnesses[npc["id"]].add(other["id"])
    return {actor: sorted(fights) for actor, fights in witnesses.items() if actor not in excluded}
