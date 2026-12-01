"""Compare repeated incoming hits against the same players' recorded clear attempts."""

from collections import defaultdict
from collections.abc import Collection, Iterable
from typing import Any

from .packet_evidence import REMOVAL_LAG_MS, logged_duration_ms, unique_prior_removals

Record = dict[str, Any]

# Observation matching tolerances, not encounter timings or mechanic requirements.
_PHASE_WINDOW_MS = 10_000
_DEATH_WINDOW_MS = 5_000


def _ref(pull: Record, event: int) -> str:
    return f'{pull["report_code"]}/fight {pull["fight_id"]}/event {event}'


def compatible_peers(subject: Record, candidates: Iterable[Record]) -> list[Record]:
    keys = ("report_code", "encounter_id", "difficulty", "has_echo", "party_size", "players")
    if any(subject.get(k) is None for k in keys) or not subject["players"]:
        return []
    seen = {subject["start_epoch_ms"]}
    result = []
    for peer in sorted(candidates, key=lambda p: p["fight_id"]):
        if any(peer.get(k) != subject[k] for k in keys) or peer["start_epoch_ms"] in seen:
            continue
        if peer["fight_id"] == subject["fight_id"]:
            continue
        seen.add(peer["start_epoch_ms"])
        result.append(peer)
    return result


def _active_effects(first: Record, second: Record, player: int) -> list[Record]:
    at = (second["time_ms"], second["event"])
    return [s for s in first["applied"] if s["player"] == player and s["end_event"] is not None
            and (s["time_ms"], s["event"]) < at < (s["end_ms"], s["end_event"])]


def _fatal_pairs(subject: Record) -> list[tuple[Record, Record, list[tuple[Record, Record]]]]:
    # The previous packet for this victim and ability must land in the same life.
    lethal = {d["hit"]["event"]: d for d in subject["death_events"]
              if d.get("hit") and (d["hit"].get("overkill") or 0) > 0}
    breaks = defaultdict(list)
    for life_event in [*subject["death_events"], *subject.get("recoveries", [])]:
        breaks[life_event["player"]].append(life_event["time_ms"])
    previous: dict[tuple, tuple[Record, Record]] = {}
    groups: dict[tuple, tuple[Record, Record, list]] = {}
    for packet in subject["attack_packets"]:
        for hit in packet["hits"]:
            player = hit["player"]
            key = (packet["ability"], packet["source"], player)
            prior = previous.get(key)
            previous[key] = packet, hit
            death = lethal.get(hit["event"])
            if not prior or not death or death["player"] != player:
                continue
            first, earlier_hit = prior
            if (first["packet_id"] == packet["packet_id"] or earlier_hit["time_ms"] >= hit["time_ms"]
                    or (earlier_hit["overkill"] or 0) > 0
                    or any(first["time_ms"] <= t < death["time_ms"] for t in breaks[player])):
                continue
            for status in _active_effects(first, packet, player):
                group_key = first["event"], packet["event"], status["ability"]
                group = groups.setdefault(group_key, (first, packet, []))
                group[2].append((death, status))
    return list(groups.values())


def _recipients(packet: Record) -> set[int]:
    return {hit["player"] for hit in packet["hits"]}


def _carrier_removal(row: Record, first: Record, effect_id: int) -> Record:
    effects = [s for s in first["applied"] if s["player"] == row["player"] and s["ability"] == effect_id]
    active = None
    if len(effects) == 1:
        effect, = effects
        if (effect["end_event"] is not None and effect["end_ms"] is not None
                and effect["time_ms"] < row["time_ms"] < effect["end_ms"]):
            active = {k: effect[k] for k in ("ability", "name", "time_ms", "event", "end_ms", "end_event")}
            active["duration_ms"] = logged_duration_ms(effect)
    return {**row, "dispel": row.get("dispel"), "active_effect": active}


def _carrier_proof(subject: Record, first: Record, second: Record, peers: list[Record],
                   effect_id: int) -> tuple[dict, list[str]]:
    """Require repeated agreement with explicit single-target casts in independent pulls."""
    a, b = unique_prior_removals(first), unique_prior_removals(second)
    candidates = a.keys() & b.keys()
    verified = []
    for status in sorted(candidates):
        if any(packet["cast_target"] in subject["players"] and packet["cast_target"] != row["player"]
               for packet, row in ((first, a[status]), (second, b[status]))):
            continue
        anchors = []
        contradicted = False
        for peer in peers:
            witness = None
            for packet in peer["attack_packets"]:
                recipient = packet["cast_target"]
                if ((packet["source"], packet["ability"]) != (first["source"], first["ability"])
                        or _recipients(packet) != {recipient}):
                    continue
                relevant = [r for r in packet["prior_removals"] if r["ability"] == status
                            and 0 <= packet["time_ms"] - r["time_ms"] <= REMOVAL_LAG_MS]
                matched = [r for r in relevant if r["player"] == recipient]
                if not matched:
                    contradicted = True
                    break
                if len(relevant) == 1 and witness is None:
                    witness = [_ref(peer, matched[0]["event"]), _ref(peer, packet["event"]),
                               _ref(peer, packet["hits"][0]["event"])]
            if contradicted:
                break
            if witness:
                anchors.append(witness)
        if not contradicted and len(anchors) >= 2:
            verified.append((status, anchors[:2]))
    if len(verified) != 1:
        return {"first_carrier": None, "second_carrier": None, "carrier_status": None, "carrier_removals": []}, []
    status, anchors = verified[0]
    removals = [_carrier_removal(row, first, effect_id) for row in (a[status], b[status])]
    for removal in removals:
        events = {removal["event"]}
        if removal["dispel"]:
            events.add(removal["dispel"]["event"])
        if effect := removal["active_effect"]:
            events.update((effect["event"], effect["end_event"]))
        removal["evidence"] = [_ref(subject, n) for n in sorted(events)]
    refs = [ref for removal in removals for ref in removal["evidence"]]
    refs.extend(ref for witness in anchors for ref in witness)
    return {"first_carrier": a[status]["player"], "second_carrier": b[status]["player"],
            "carrier_status": a[status]["name"], "carrier_removals": removals}, refs


def _successful_control(peer: Record, start: Record, finish: Record, players: set[int],
                        status_id: int) -> Record | None:
    candidates = [p for p in peer["attack_packets"]
                  if (p["ability"], p["source"]) == (start["ability"], start["source"])
                  and start["time_ms"] - _PHASE_WINDOW_MS <= p["time_ms"] <= finish["time_ms"] + _PHASE_WINDOW_MS
                  and _recipients(p) & players]
    pairs = [(a, b) for a, b in zip(candidates, candidates[1:])
             if _recipients(a) == _recipients(start) and _recipients(b) == _recipients(finish)
             and abs(a["time_ms"] - start["time_ms"]) <= _PHASE_WINDOW_MS
             and abs(b["time_ms"] - finish["time_ms"]) <= _PHASE_WINDOW_MS
             and a["packet_id"] != b["packet_id"]]
    # Resolve the occurrence before inspecting its outcome to avoid choosing a favourable one.
    if len(pairs) != 1:
        return None
    first, second = pairs[0]
    statuses = [s for s in first["applied"] if s["ability"] == status_id and s["player"] in players]
    if {s["player"] for s in statuses} != players or len(statuses) != len(players):
        return None
    # A clear alone says nothing about whether these players survived these hits.
    hits = [h for packet in (first, second) for h in packet["hits"] if h["player"] in players]
    if any((h["overkill"] or 0) > 0 or h["hp"] is None or h["hp"] <= 0 for h in hits):
        return None
    if any(s["end_ms"] is None or not s["time_ms"] < s["end_ms"] < second["time_ms"] for s in statuses):
        return None
    end = max(h["time_ms"] for h in hits)
    if any(first["time_ms"] <= d["time_ms"] <= end + _DEATH_WINDOW_MS and d["player"] in players
           for d in [*peer["death_events"], *peer.get("recoveries", [])]):
        return None
    refs = [first["event"], second["event"], *(h["event"] for h in hits)]
    refs.extend(n for s in statuses for n in (s["event"], s["end_event"]))
    return {"pull": peer["fight_id"], "gap_ms": second["time_ms"] - first["time_ms"],
            "evidence": [_ref(peer, n) for n in sorted(set(refs))]}


def overlap_findings(subject: Record, peers: Iterable[Record], *,
                     closing_deaths: Collection[int] = ()) -> list[Record]:
    """Identify repeated hits and match their victims' death events to the supported wipe ending."""
    if not subject.get("attack_packets"):
        return []
    candidates = compatible_peers(subject, peers)
    findings = []
    for first, second, losses in _fatal_pairs(subject):
        players = {d["player"] for d, _ in losses}
        status = losses[0][1]
        carrier, carrier_refs = _carrier_proof(subject, first, second, candidates, status["ability"])
        clears = []
        for peer in candidates:
            if peer["outcome"] == "clear":
                matched = _successful_control(peer, first, second, players, status["ability"])
                if matched:
                    clears.append(matched)
        refs = {first["event"], second["event"]}
        for packet in (first, second):
            refs.update(h["event"] for h in packet["hits"] if h["player"] in players)
        lethal_damage = []
        for hit in second["hits"]:
            if (hit["player"] in players and hit.get("snapshot_event") is not None
                    and (hit.get("overkill") or 0) > 0 and (hit.get("max_hp") or 0) > 0
                    and hit.get("amount") is not None and hit.get("snapshot_amount") == hit["amount"] + hit["overkill"]):
                refs.add(hit["snapshot_event"])
                lethal_damage.append({"player": hit["player"], "amount": hit["snapshot_amount"],
                                      "max_hp": hit["max_hp"]})
        for death, effect in losses:
            refs.update([death["event"], effect["event"], effect["end_event"]])
        evidence = [_ref(subject, n) for n in sorted(refs)] + carrier_refs
        evidence.extend(ref for clear in clears for ref in clear["evidence"])
        findings.append({"ability": second["ability"], "name": second["name"],
                         "status_id": status["ability"], "status": status["name"],
                         "players": sorted(players), "first_ms": first["time_ms"], "second_ms": second["time_ms"],
                         "first_cast_event": first["event"], "second_cast_event": second["event"],
                         "closing": all(death["event"] in closing_deaths for death, _ in losses),
                         "duration_ms": logged_duration_ms(status), "lethal_damage": lethal_damage, **carrier, "clears": clears,
                         "evidence": list(dict.fromkeys(evidence))})
    return sorted(findings, key=lambda f: (f["second_ms"], f["players"], f["status"]))
