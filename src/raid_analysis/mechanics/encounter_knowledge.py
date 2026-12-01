"""Compact encounter history, projected onto game identifiers and observed ranges."""

from collections.abc import Iterable
from math import isfinite
from typing import Any

from .radial_model import radial_findings

Record = dict[str, Any]


def encounter_context(report: Record, fight: Record) -> Record | None:
    """Partition historical sightings by the encounter settings FF Logs supplies."""
    encounter = fight.get("encounterID")
    difficulty = fight.get("difficulty")
    size = fight.get("size")
    master_data = report.get("masterData")
    game_version = master_data.get("gameVersion") if isinstance(master_data, dict) else None
    echo = fight.get("hasEcho")
    composition = fight.get("standardComposition")
    if (any(type(value) is not int or value <= 0 for value in (encounter, difficulty, size))
            or type(game_version) is not int or game_version < 0 or type(echo) is not bool
            or (composition is not None and type(composition) is not bool)):
        return None
    return {"encounter_id": encounter, "difficulty": difficulty, "party_size": size,
            "game_version": game_version, "has_echo": echo, "standard_composition": composition}


def _ability_timings(observation: Record) -> Iterable[tuple[int, Record | None, Record | None]]:
    # Resolved casts are chronological and exclude simulated casts. A source
    # attributed only through another pull's roster cannot supply a timing here.
    first_casts = {}
    for cast in observation.get("resolved_casts", []):
        if "roster_evidence" not in cast:
            first_casts.setdefault(cast["ability"], cast)
    for key, entry in sorted(observation.get("abilities", {}).items(), key=lambda pair: int(pair[0])):
        ability = int(key)
        cast, damage = first_casts.get(ability), entry.get("damage")
        if ability > 0 and (cast is not None or damage is not None):
            yield ability, cast, damage


def _first_range(point: Record | None) -> list[int] | None:
    if point is None:
        return None
    time = point["time_ms"]
    if type(time) is not int:
        raise ValueError("Expected a pull-relative event time in milliseconds.")
    return [time, time]


def _bounds(a: list | None, b: list | None) -> list | None:
    values = (a or []) + (b or [])
    return [min(values), max(values)] if values else None


def _pairs(pairs: Iterable[Iterable[int]]) -> list[list[int]]:
    return [list(pair) for pair in sorted({tuple(pair) for pair in pairs})]


def _include_circle(circles: Record, status: str, anchor: str, circle: Record) -> None:
    by_anchor = circles.setdefault(status, {})
    previous = by_anchor.get(anchor, {})
    durations = {}
    for effect in [*previous.get("followup_effects", []), *circle["followup_effects"]]:
        pair = effect["attack_id"], effect["effect_id"]
        durations[pair] = _bounds(durations.get(pair), effect["duration_range_ms"])
    by_anchor[anchor] = {
        "alternative_anchors": sorted(set(previous.get("alternative_anchors", [])) | set(circle["alternative_anchors"])),
        "player_timer_competitive": previous.get("player_timer_competitive", False) or circle["player_timer_competitive"],
        "speed_range_per_second": _bounds(previous.get("speed_range_per_second"), circle["speed_range_per_second"]),
        "onset_offset_range_ms": _bounds(previous.get("onset_offset_range_ms"), circle["onset_offset_range_ms"]),
        "followup_effects": [{"attack_id": a, "effect_id": e, "duration_range_ms": durations[a, e]}
                             for a, e in sorted(durations)],
    }


def project_facts(observation: Record, analysis: Record | None = None) -> Record:
    """Keep observed ability timings, packet-linked effects and held-out circle fits."""
    abilities = {str(ability): {"first_cast_range_ms": _first_range(cast),
                                "first_damage_range_ms": _first_range(damage)}
                 for ability, cast, damage in _ability_timings(observation)}
    applied = _pairs((packet["ability"], effect["ability"])
                     for packet in observation.get("attack_packets", []) for effect in packet["applied"]
                     if packet["ability"] > 0 and effect["ability"] > 0)
    circles: Record = {}
    for finding in (analysis or {}).get("radial_findings", []):
        validation = finding.get("validation") or {}
        if (finding.get("kind") != "expanding_circle" or validation.get("peer_pulls", 0) <= 0
                or validation.get("subject_samples", 0) <= 0):
            continue
        speed = finding["speed_per_second"]
        if not isfinite(speed) or speed <= 0:
            raise ValueError("A fitted expanding circle must have a finite positive speed.")
        anchor = finding["anchor"]
        alternatives = {a["ability"] for a in finding.get("alternative_anchors", [])
                        if a["ability"] > 0 and a["ability"] != anchor["ability"]}
        onset = finding.get("onset_ms")
        if finding["status"] > 0 and anchor["ability"] > 0:
            offset = onset - anchor["time_ms"] if onset is not None else None
            _include_circle(circles, str(finding["status"]), str(anchor["ability"]), {
                "alternative_anchors": sorted(alternatives), "speed_range_per_second": [speed, speed],
                "player_timer_competitive": validation.get("player_timer_competitive") is True,
                "onset_offset_range_ms": [offset, offset] if offset is not None else None,
                "followup_effects": [{"attack_id": c["attack_id"], "effect_id": c["effect_id"],
                                      "duration_range_ms": c.get("duration_range_ms")}
                                     for c in finding["consequences"] if c["attack_id"] > 0 and c["effect_id"] > 0],
            })
    if not abilities and not applied and not circles:
        return {}
    return {"abilities": abilities, "applied_statuses": applied, "expanding_circles": circles}


def merge_facts(existing: Record, incoming: Record) -> Record:
    """Union sightings and extend bounds. Replaying a batch gives exactly the same summary."""
    abilities: Record = {}
    applied = []
    circles: Record = {}
    for facts in (existing, incoming):
        for ability, entry in facts.get("abilities", {}).items():
            previous = abilities.get(ability, {})
            abilities[ability] = {field: _bounds(previous.get(field), entry[field])
                                  for field in ("first_cast_range_ms", "first_damage_range_ms")}
        applied.extend(facts.get("applied_statuses", []))
        for status, by_anchor in facts.get("expanding_circles", {}).items():
            for anchor, circle in by_anchor.items():
                _include_circle(circles, status, anchor, circle)
    if not abilities and not applied and not circles:
        return {}
    return {"abilities": abilities, "applied_statuses": _pairs(applied), "expanding_circles": circles}


def summarise_cohort(observations: list[Record]) -> Record:
    """Reduce original observations from one report variant before their source data is discarded."""
    facts: Record = {}
    for obs in observations:
        findings = radial_findings(obs, observations) if obs.get("radial_episodes") else []
        facts = merge_facts(facts, project_facts(obs, {"radial_findings": findings}))
    return facts


def match_facts(observation: Record, archive: Record, names: dict[int, str]) -> Record:
    """Match current events to historical sightings without using them as witnesses for the pull."""
    if not archive:
        return {}

    def label(ability: int) -> str:
        return names.get(ability) or f"Ability {ability}"

    abilities = []
    for ability, cast, damage in _ability_timings(observation):
        historic = archive["abilities"].get(str(ability))
        if historic and ((cast and historic["first_cast_range_ms"]) or (damage and historic["first_damage_range_ms"])):
            abilities.append({"ability_id": ability, "name": label(ability),
                              "current_cast_ms": cast["time_ms"] if cast else None,
                              "cast_event": cast["event"] if cast else None,
                              "current_damage_ms": damage["time_ms"] if damage else None,
                              "damage_event": damage["event"] if damage else None,
                              **historic})

    known_pairs = {tuple(pair) for pair in archive["applied_statuses"]}
    applications = {}
    for packet in observation.get("attack_packets", []):
        attack = packet["ability"]
        for effect in packet["applied"]:
            status = effect["ability"]
            if (attack, status) in known_pairs and (attack, status) not in applications:
                applications[attack, status] = {"attack_id": attack, "attack_name": label(attack),
                                                "status_id": status, "status_name": label(status),
                                                "cast_event": packet["event"], "application_event": effect["event"]}

    circles = {}
    for episode in observation.get("radial_episodes", []):
        status = episode["status"]
        by_anchor = archive["expanding_circles"].get(str(status), {})
        for anchor in episode["anchors"]:
            ability = anchor["ability"]
            circle = by_anchor.get(str(ability))
            if circle is not None and (status, ability) not in circles:
                circles[status, ability] = {
                    "status_id": status, "status_name": label(status), "anchor_id": ability,
                    "anchor_name": label(ability), "anchor_event": anchor["event"],
                    "alternative_anchors": [{"ability_id": a, "name": label(a)} for a in circle["alternative_anchors"]],
                    "player_timer_competitive": circle["player_timer_competitive"],
                    "speed_range_per_second": circle["speed_range_per_second"],
                    "onset_offset_range_ms": circle["onset_offset_range_ms"],
                    "followup_effects": [{**e, "attack_name": label(e["attack_id"]), "effect_name": label(e["effect_id"])}
                                         for e in circle["followup_effects"]],
                }
    if not abilities and not applications and not circles:
        return {}
    return {"abilities": abilities, "applied_statuses": [applications[k] for k in sorted(applications)],
            "expanding_circles": [circles[k] for k in sorted(circles)]}
