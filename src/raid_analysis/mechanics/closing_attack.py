"""Trace closing deaths back to a specific cast and its recorded consequences."""

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from .cast_predecessor import preceding_cast

Record = dict[str, Any]


def closing_attack(obs: Record, closing: list[Record], peers: Iterable[Record]) -> Record | None:
    lethal = {(d["player"], hit["event"]): d for d in closing
              if (hit := d["hit"]) and hit["amount"] > 0 and (hit["overkill"] or 0) > 0}
    if len(lethal) < 2:
        return None

    # Cast resolution already matches actor, instance, ability and packet. An
    # ability name or a nearby cast time cannot distinguish simultaneous casts.
    matches = [c for c in obs.get("resolved_casts", [])
               if lethal.keys() <= {(player, event) for player, event in c["hits"]}]
    if len(matches) != 1:
        return None
    cast, = matches
    hits = {(player, event) for player, event in cast["hits"]}
    death_events = {d["event"] for d in lethal.values()}
    events = {cast["event"], *(event for _, event in hits)}

    status_losses = []
    credits = defaultdict(list)
    for death in closing:
        if (death["time_ms"] >= cast["time_ms"] and death["killing_ability"] is not None
                and death["killing_ability"] != cast["ability"]):
            credits[death["killing_ability"]].append(death)
    for ability, deaths in credits.items():
        traced = []
        for death in deaths:
            origin = death.get("status_origin")
            if (origin and origin["ability"] == cast["ability"]
                    and any((death["player"], event) in hits for event in origin["evidence"])):
                traced.append(death)
                events.update(origin["evidence"])
        if traced:
            death_events.update(d["event"] for d in deaths)
            status_losses.append({"ability": ability, "name": traced[0]["killing_name"],
                                  "first_ms": min(d["time_ms"] for d in deaths),
                                  "credited": len(deaths), "traced": len(traced)})
    predecessor = preceding_cast(obs, cast, peers)
    missed_target = bool(predecessor and predecessor["same_position"] and predecessor["target_kind"] == "no_player"
                         and predecessor["hit_players"] == 0
                         and any(c["target_kind"] == "player" for c in predecessor["companions"]))
    controls = predecessor["comparisons"] if predecessor else {}
    targeted, untargeted = controls.get("player"), controls.get("no_player")
    possible_soak = bool(missed_target and cast["hit_players"] == obs["party_size"]
                         and targeted and targeted["pulls"] >= 2 and not targeted["followed"]
                         and untargeted and untargeted["casts"] == untargeted["followed"] > 0)
    refs = [f'{obs["report_code"]}/fight {obs["fight_id"]}/event {n}' for n in sorted(events | death_events)]
    return {"event": cast["event"], "time_ms": cast["time_ms"], "source": cast["source"],
            "ability": cast["ability"], "name": obs["abilities"][str(cast["ability"])]["name"],
            "hit_players": cast["hit_players"], "direct_deaths": len(lethal), "death_events": sorted(death_events),
            "status_losses": sorted(status_losses, key=lambda group: group["first_ms"]),
            "preceding": predecessor, "missed_target": missed_target, "possible_soak": possible_soak, "evidence": refs}
