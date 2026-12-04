"""Derive encounter observations and compare them with other recorded pulls."""

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from .mechanics.actor_context import peer_cast_sources
from .mechanics.area_map import area_maps, area_sequences, comparison_sequences, opening_avoidable_losses
from .mechanics.boss_positions import BossPositions
from .mechanics.cast_avoidance import attach_avoidable_hits, clear_cast_groups
from .mechanics.cast_context import CONTEXT_MS, coordinates, nearby_casts, nearby_statuses, resolved_casts
from .mechanics.cast_positions import cast_snapshot_positions
from .mechanics.cast_predecessor import comparison_casts, positioned_waves
from .mechanics.cast_reach import attach_cast_reaches, cast_reach_samples
from .mechanics.closing_attack import closing_attack
from .mechanics.directional_shapes import directional_samples
from .mechanics.life_state import death_intervals
from .mechanics.map_health import health_reading, map_health_history
from .mechanics.overlap import compatible_peers, overlap_findings
from .mechanics.packet_evidence import attack_packets
from .mechanics.radial_cast_shapes import radial_samples
from .mechanics.radial_effects import map_effect_intervals
from .mechanics.radial_evidence import ObservedPosition, Position, map_position_history, party_map_windows, radial_episodes
from .mechanics.radial_model import radial_findings
from .mechanics.status_evidence import link_status_origins
from .mechanics.tower_map import paired_tower_candidates, tower_frame_times, tower_maps
from .mechanics.tower_radius import tower_radius_samples
from .mechanics.tower_soakers import soak_waves, usual_soaker

# Matching windows are deliberately narrow. They limit which observations we link,
# rather than describing the timing or requirements of any particular encounter.
DEATH_MATCH_MS = 1_000
CORROBORATION_WINDOW_MS = 5_000
TERMINAL_WINDOW_MS = 5_000
LOSS_SEQUENCE_GAP_MS = 30_000
HEAL_CONTEXT_MS = 5_000
ENGINE_VERSION = "39"
OBSERVATION_VERSION = "30"

Record = dict[str, Any]


def _integer(value: Any, field: str) -> int:
    if type(value) not in (int, float) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(f"Expected whole-number {field}.")
    return int(value)


def _optional_integer(record: Record, field: str) -> int | None:
    value = record.get(field)
    return None if value is None else _integer(value, field)


def _outcome(fight: Record) -> str:
    kill, in_progress = fight["kill"], fight["inProgress"]
    if any(value is not None and type(value) is not bool for value in (kill, in_progress)):
        raise ValueError("Invalid fight outcome flags.")
    if in_progress is True:
        return "incomplete"
    if kill is True:
        return "clear"
    if kill is False and in_progress is False:
        return "wipe"
    return "unknown"


def player_jobs(report: Record, fight: Record) -> dict[int, str | None]:
    """Keep unclassified players in the roster and exclude known Limit Break actors."""
    subtypes = {actor["id"]: actor["subType"] for actor in report["masterData"].get("actors") or ()}
    return {player: subtypes.get(player) for player in fight["friendlyPlayers"] or ()
            if subtypes.get(player) != "LimitBreak"}


def observe(report: Record, fight: Record, events: Iterable[Record]) -> Record:
    """Extract from one fight in its original event order. Event numbers start at one."""
    start = _integer(fight["startTime"], "fight start")
    end = _integer(fight["endTime"], "fight end")
    if end < start:
        raise ValueError("Fight ends before its start.")
    called = fight.get("wipeCalledTime")
    if called is not None:
        called = _integer(called, "called wipe timestamp") - start
        if not 0 <= called <= end - start:
            raise ValueError("Called wipe timestamp falls outside the fight.")

    master = report["masterData"]
    jobs = player_jobs(report, fight)
    players = set(jobs)
    enemies = {npc["id"] for npc in fight["enemyNPCs"] or ()}
    names = {a["gameID"]: a["name"] for a in master["abilities"] or ()}
    evidence = _extract_events(events, start, players, enemies, names, peer_cast_sources(report, fight),
                               BossPositions(report, fight))
    return {
        "observation_version": OBSERVATION_VERSION,
        "report_code": report["code"],
        "fight_id": fight["id"],
        "encounter_id": fight["encounterID"],
        "difficulty": fight["difficulty"],
        "has_echo": fight["hasEcho"],
        "start_epoch_ms": _integer(report["startTime"], "report start") + start,
        "outcome": _outcome(fight),
        "duration_ms": end - start,
        "players": sorted(players) if players else None,
        "classified_roster": all(jobs.values()),
        "party_size": fight.get("size"),
        "enemy_roster_known": fight["enemyNPCs"] is not None,
        "wipe_called_ms": called,
        **evidence,
    }


def _chronological_events(
    events: Iterable[Record], start: int, players: set[int], enemies: set[int], bosses: BossPositions,
) -> tuple[list[tuple[int, int, Record]], dict[int, list[Position]], dict[int, list[Record]]]:
    # FF Logs can interleave event categories out of timestamp order. Keep the
    # source number as both the tie-breaker and the link back to the raw page.
    rows = []
    positions: dict[int, list[Position]] = defaultdict(list)
    health: dict[int, list[Record]] = defaultdict(list)
    for number, event in enumerate(events, start=1):
        kind, source, target = event["type"], event.get("sourceID"), event.get("targetID")
        if not event.get("simulated"):
            if source in bosses.candidates or target in bosses.candidates:
                bosses.observe(_integer(event["timestamp"], "event timestamp") - start, number, event, players)
            if target in players and kind in ("death", "resurrect"):
                time = _integer(event["timestamp"], "event timestamp") - start
                health[target].append({"time_ms": time, "event": number, "event_type": kind})
            for actor, side in ((source, "source"), (target, "target")):
                resources = event.get(f"{side}Resources")
                if actor not in players or not isinstance(resources, dict):
                    continue
                time = _integer(event["timestamp"], "event timestamp") - start
                if (reading := health_reading(resources, time, number, side, kind)) is not None:
                    health[actor].append(reading)
                if (point := coordinates(resources)) is not None:
                    independent = (kind in ("position", "movement") or
                                   source in players and kind in ("cast", "begincast", "damage", "calculateddamage",
                                                                   "heal", "calculatedheal"))
                    positions[actor].append(ObservedPosition(time, number, point, independent, kind, side,
                                                             bool(event.get("tick"))))
        if kind in ("cast", "begincast"):
            if source not in players and source not in enemies:
                continue
        elif target not in players or kind not in (
            "damage", "calculateddamage", "heal", "death", "resurrect", "applydebuff", "refreshdebuff",
            "applydebuffstack", "removedebuffstack", "removedebuff", "dispel",
        ):
            continue
        fields = ("type", "sourceID", "targetID", "abilityGameID", "sourceInstance", "targetInstance", "amount", "hitType",
                  "overkill", "absorbed", "mitigated", "simulated", "killerID", "killerInstance",
                  "killingAbilityGameID", "targetResources", "packetID", "extraAbilityGameID", "tick",
                  "duration")
        projection = {key: event[key] for key in fields if key in event}
        if source in enemies and (kind == "cast" or (kind == "damage" and event.get("packetID") is None
                                                     and event.get("amount") == 0)):
            # Compare original cast and zero-damage snapshots before extracting their coordinates.
            if isinstance(event.get("sourceResources"), dict):
                projection["sourceResources"] = event["sourceResources"]
        if kind in ("cast", "begincast") and source in players and isinstance(event.get("sourceResources"), dict):
            projection["sourceResources"] = {k: event["sourceResources"][k] for k in ("hitPoints", "maxHitPoints")
                                             if k in event["sourceResources"]}
        time = _integer(event["timestamp"], "event timestamp") - start
        rows.append((time, number, projection))
    return sorted(rows, key=lambda row: (row[0], row[1])), positions, health


def _extract_events(
    events: Iterable[Record], start: int, players: set[int], enemies: set[int], names: dict[int, str],
    peer_sources: dict[int, list[int]], bosses: BossPositions,
) -> Record:
    abilities: dict[str, Record] = {}
    deaths: list[Record] = []
    last_damage: dict[int, Record] = {}
    targeted_casts: dict[int, tuple[int, int, Record]] = {}
    last_lethal_ms: dict[int, int] = {}
    last_heal: dict[int, Record] = {}
    recoveries: list[Record] = []
    player_casts: dict[str, int] = {}
    status_applications = []
    cast_sources = enemies | peer_sources.keys()
    spatial_rows, positions, health = _chronological_events(events, start, players, cast_sources, bosses)
    # Keep the peer-based actor attribution confined to the cast/geometry path.
    rows = ([r for r in spatial_rows if r[2].get("sourceID") not in peer_sources
             or r[2]["type"] not in ("cast", "begincast")] if peer_sources else spatial_rows)
    for time, number, event in rows:
        kind = event["type"]
        source = event.get("sourceID")
        target = event.get("targetID")
        ability = event.get("abilityGameID")
        if (kind == "applydebuff" and target in players and type(ability) is int and ability > 0
                and not event.get("simulated")):
            status_applications.append({"time_ms": time, "event": number, "ability": ability, "player": target})
        if kind == "cast" and source in enemies and target in players:
            targeted_casts[target] = (time, number, event)
        if kind in ("cast", "begincast") and source in players:
            player_casts[str(source)] = time
            pending = last_damage.get(source)
            if pending and (pending["overkill"] or 0) > 0:
                last_damage.pop(source)
        if kind == "heal" and target in players:
            amount = _integer(event["amount"], "healing")
            if amount > 0:
                # Intervening healing breaks a proposed lethal damage/death link.
                last_damage.pop(target, None)
                last_lethal_ms.pop(target, None)
                last_heal[target] = {"time_ms": time, "event": number, "amount": amount,
                                     "simulated": bool(event.get("simulated"))}
        if kind == "resurrect" and target in players:
            recoveries.append({"time_ms": time, "event": number, "player": target})
            targeted_casts.pop(target, None)
            last_damage.pop(target, None)
            last_lethal_ms.pop(target, None)
            last_heal.pop(target, None)
        if kind == "death" and target in players:
            hit = last_damage.pop(target, None)
            targeted_casts.pop(target, None)
            last_lethal_ms.pop(target, None)
            heal = last_heal.pop(target, None)
            recent_heal = heal if heal and time - heal["time_ms"] <= HEAL_CONTEXT_MS else None
            death = _record_death(event, number, time, names, hit)
            death["heal"] = recent_heal
            deaths.append(death)

        if kind == "cast" and source in enemies and ability is not None:
            _record_ability(abilities, names, event, {"time_ms": time, "event": number})
        if kind != "damage" or target not in players:
            continue

        previous_lethal = last_lethal_ms.get(target)
        previous_hit = last_damage.pop(target, None)
        cast = targeted_casts.pop(target, None)
        if event.get("simulated"):
            continue
        if (_optional_integer(event, "overkill") or 0) > 0:
            last_lethal_ms[target] = time
        if source not in enemies or ability is None:
            continue
        point = {"time_ms": time, "event": number}
        hit = _record_ability(abilities, names, event, point)
        if hit is not None:
            if cast:
                sample = _cast_health(cast, event, time)
                if sample is not None:
                    hit["cast_health"] = sample
            if ((hit["overkill"] or 0) > 0 and previous_hit and previous_hit["amount"] > 0
                    and (previous_hit["overkill"] or 0) <= 0
                    and 0 < time - previous_hit["time_ms"] <= CORROBORATION_WINDOW_MS):
                hit["preceding_hit"] = previous_hit
            if previous_lethal is not None:
                hit["previous_lethal_ms"] = previous_lethal
            last_damage[target] = hit

    link_status_origins(rows, deaths, enemies, names, CORROBORATION_WINDOW_MS)
    casts = resolved_casts(spatial_rows, players, cast_sources)
    for cast in casts:
        if cast["source"] in peer_sources:
            cast["roster_evidence"] = peer_sources[cast["source"]]
            cast["name"] = names.get(cast["ability"]) or f'Ability {cast["ability"]}'
    packets = attack_packets(rows, players, enemies, names)
    episodes = radial_episodes(rows, positions, casts, packets, players, names)
    windows = party_map_windows(episodes)
    intervals = death_intervals(rows, players, positions)
    families = paired_tower_candidates(casts)
    paired_times, health_times = tower_frame_times(casts, players, families)
    sequences = area_sequences(casts, abilities)
    area_times = {c["time_ms"] for seq in sequences for wave in seq for c in wave}
    area_hits = {t for seq in sequences for wave in seq for c in wave for t in c.get("hit_times_ms", {}).values()}
    map_times = tuple(sorted(set(paired_times) | area_times))
    health_windows = [*windows, *((at, at) for at in health_times)]
    # Keep HP across each volley and through damage application on a comparable
    # clear. Damage and geometry retain their own original timestamps.
    for seq in sequences:
        health_windows.append((seq[0][0]["time_ms"], seq[-1][-1]["time_ms"] + CONTEXT_MS))
    health_windows.extend((at, at) for at in area_hits)
    map_health, zero_hp = map_health_history(health, health_windows, intervals, positions)
    snapshots = cast_snapshot_positions(rows, positions, casts, health, intervals, map_times)
    hit_samples, miss_samples, stationary_samples = cast_reach_samples(rows, casts, snapshots)
    return {
        "resolved_casts": casts,
        "tower_radius_samples": tower_radius_samples(families, players, snapshots),
        "directional_samples": directional_samples(casts, snapshots, sequences),
        "radial_samples": radial_samples(casts, snapshots),
        "cast_hit_samples": hit_samples,
        "cast_miss_samples": miss_samples,
        "cast_stationary_samples": stationary_samples,
        "status_applications": status_applications,
        "attack_packets": packets,
        "radial_episodes": episodes,
        "map_positions": map_position_history(positions, players, windows, map_times),
        "map_boss": bosses.frames(map_times),
        "map_health": map_health,
        "map_zero_hp": zero_hp,
        "map_effect_intervals": map_effect_intervals(rows, episodes, names, players),
        "map_deaths": intervals,
        "abilities": abilities,
        "death_events": deaths,
        "recoveries": recoveries,
        "last_player_cast_ms": player_casts,
    }


def _cast_health(cast: tuple[int, int, Record], damage: Record, time: int) -> Record | None:
    at, number, event = cast
    if not 0 < time - at <= CORROBORATION_WINDOW_MS or event.get("simulated"):
        return None
    keys = ("sourceID", "sourceInstance", "targetID", "abilityGameID", "packetID")
    if damage.get("packetID") is None or any(event.get(key) != damage.get(key) for key in keys):
        return None
    resources = event.get("targetResources")
    if not isinstance(resources, dict) or resources.get("hitPoints") is None:
        return None
    return {"event": number, "hp": _integer(resources["hitPoints"], "hitPoints"),
            "max_hp": _optional_integer(resources, "maxHitPoints")}


def _record_death(event: Record, number: int, time: int, names: dict[int, str], hit: Record | None) -> Record:
    killer = _optional_integer(event, "killerID")
    ability = _optional_integer(event, "killingAbilityGameID")
    instance = _optional_integer(event, "killerInstance")
    linked = None
    if hit:
        agrees = (
            (killer is None or killer == hit["source"])
            and (ability is None or str(ability) == hit["ability"])
            and (instance is None or hit["instance"] is None or instance == hit["instance"])
        )
        confirmed_ids = killer is not None and ability is not None and (hit["overkill"] or 0) > 0
        window = CORROBORATION_WINDOW_MS if confirmed_ids else DEATH_MATCH_MS
        earlier = hit.get("previous_lethal_ms")
        if agrees and time - hit["time_ms"] <= window and (earlier is None or time - earlier > window):
            linked = hit
    return {
        "time_ms": time, "event": number, "player": event["targetID"],
        "killer": killer, "killer_instance": instance, "killing_ability": ability,
        "killing_name": (names.get(ability) or f"Ability {ability}") if ability is not None else None,
        "hit": linked,
    }


def _record_ability(abilities: Record, names: dict[int, str], event: Record, point: Record) -> Record | None:
    ability = _integer(event["abilityGameID"], "ability ID")
    record = abilities.setdefault(str(ability), {
        "name": names.get(ability) or f"Ability {ability}",
        "cast": None,
        "damage": None,
        "overkill": None,
    })
    if event["type"] == "cast":
        if record["cast"] is None:
            record["cast"] = point
        return None

    amount = _integer(event["amount"], "damage")
    overkill = _optional_integer(event, "overkill")
    resources = event.get("targetResources")
    if resources is not None and not isinstance(resources, dict):
        raise ValueError("Damage targetResources must be an object or null.")
    if amount > 0 and record["damage"] is None:
        record["damage"] = point
    if overkill is not None and overkill > 0 and record["overkill"] is None:
        record["overkill"] = point
    return {
        **point,
        "source": event["sourceID"],
        "instance": event.get("sourceInstance"),
        "ability": str(ability),
        "amount": amount,
        "overkill": overkill,
        "absorbed": _optional_integer(event, "absorbed"),
        "mitigated": _optional_integer(event, "mitigated"),
        "hp": _optional_integer(resources or {}, "hitPoints"),
        "max_hp": _optional_integer(resources or {}, "maxHitPoints"),
    }


def learn(observations: Iterable[Record]) -> Record:
    """Index directly observed events from a single compatible encounter partition."""
    pulls: dict[tuple[str, int], Record] = {}
    for obs in observations:
        key = (obs["report_code"], obs["fight_id"])
        if key in pulls and pulls[key] != obs:
            raise ValueError(f"Conflicting observations for {key[0]} fight {key[1]}.")
        pulls[key] = obs

    abilities: dict[str, Record] = {}
    overlap_pulls = []
    radial_pulls = []
    reach_pulls = []
    cast_pulls = []
    area_pulls = []
    for key, obs in sorted(pulls.items()):
        source = {"report_code": key[0], "fight_id": key[1], "start_epoch_ms": obs["start_epoch_ms"],
                  "outcome": obs["outcome"]}
        reach_fields = ("cast_hit_samples", "cast_miss_samples", "cast_stationary_samples")
        if obs.get("classified_roster"):
            area_controls = comparison_sequences(obs)
            if area_controls or obs.get("directional_samples") or obs.get("radial_samples"):
                area_pulls.append({**source, **{k: obs[k] for k in (
                    "encounter_id", "difficulty", "has_echo", "party_size", "players")},
                    "directional_samples": obs.get("directional_samples", []),
                    "radial_samples": obs.get("radial_samples", []), "area_controls": area_controls})
            waves = list(positioned_waves(obs.get("resolved_casts", [])))
            larger_waves = [{k: wave[0][k] for k in ("source", "ability", "event")} for wave in waves
                            if len(wave) > 2 and not any(c.get("roster_evidence") for c in wave)]
            casts = comparison_casts(obs, waves)
            radius_samples = obs.get("tower_radius_samples", [])
            soaks = soak_waves(obs, waves)
            if casts or larger_waves or radius_samples or soaks:
                cast_pulls.append({**source, **{k: obs[k] for k in (
                    "encounter_id", "difficulty", "has_echo", "party_size", "players")},
                    "comparison_casts": casts, "larger_waves": larger_waves, "tower_radius_samples": radius_samples,
                    "soak_waves": soaks})
        clear_groups = clear_cast_groups(obs)
        if (clear_groups or any(obs.get(k) for k in reach_fields)) and obs.get("classified_roster"):
            reach_pulls.append({**source, **{k: obs[k] for k in (
                "encounter_id", "difficulty", "has_echo", "party_size", "players")},
                **{k: obs.get(k, []) for k in reach_fields}, "clear_cast_groups": clear_groups})
        if obs.get("radial_episodes") and obs["classified_roster"]:
            radial_pulls.append({**source, **{k: obs[k] for k in (
                "encounter_id", "difficulty", "has_echo", "party_size", "players", "classified_roster", "radial_episodes")}})
        if obs.get("attack_packets") and obs["classified_roster"]:
            overlap_pulls.append({
                **source,
                **{k: obs[k] for k in ("encounter_id", "difficulty", "has_echo", "party_size",
                                       "players", "attack_packets")},
                "death_events": [{k: d[k] for k in ("player", "time_ms", "event")}
                                 for d in obs["death_events"]],
                "recoveries": obs["recoveries"],
            })
        for ability, evidence in obs["abilities"].items():
            entry = abilities.setdefault(ability, {"name": evidence["name"], "samples": []})
            entry["samples"].append({**source, "cast": evidence["cast"], "damage": evidence["damage"],
                                     "overkill": evidence["overkill"]})

    for entry in abilities.values():
        samples = entry["samples"]
        times = [s["cast"]["time_ms"] for s in samples if s["cast"] is not None]
        entry["pull_count"] = len({s["start_epoch_ms"] for s in samples})
        entry["first_cast_range_ms"] = [min(times), max(times)] if times else None

    return {"pull_count": len({obs["start_epoch_ms"] for obs in pulls.values()}),
            "abilities": abilities, "overlap_pulls": overlap_pulls, "radial_pulls": radial_pulls,
            "reach_pulls": reach_pulls, "cast_pulls": cast_pulls, "area_pulls": area_pulls}


def _reference(pull: Record, event: int) -> str:
    return f'{pull["report_code"]}/fight {pull["fight_id"]}/event {event}'


def catalogue(
    observations: Iterable[Record], encounter_id: int, difficulty: int, *, has_echo: bool,
) -> dict[str, Record]:
    """Show where each ability was recorded, without pooling timings or outcomes."""
    if difficulty is None or type(has_echo) is not bool:
        raise ValueError("A known difficulty and Echo setting are required for the cross-report catalogue.")
    matching = (
        o for o in observations
        if o["encounter_id"] == encounter_id and o["difficulty"] == difficulty and o["has_echo"] is has_echo
    )
    result: dict[str, Record] = {}
    for obs in sorted(matching, key=lambda o: (o["report_code"], o["fight_id"])):
        for ability, seen in obs["abilities"].items():
            traces = [(seen[kind]["event"], kind) for kind in ("cast", "damage", "overkill") if seen[kind]]
            if not traces:
                continue
            number, kind = min(traces)
            entry = result.setdefault(ability, {"name": seen["name"], "reports": {}})
            entry["reports"].setdefault(obs["report_code"], {
                "fight_id": obs["fight_id"], "event": number, "kind": kind,
                "evidence": _reference(obs, number),
            })
    return result


def _comparisons(obs: Record, knowledge: Record) -> list[Record]:
    """Present clear counterexamples and a small number of recurring cast timings."""
    results = []
    cast_results = []
    for ability, seen in sorted(obs["abilities"].items()):
        entry = knowledge["abilities"].get(ability)
        if entry is None:
            continue
        peers = [s for s in entry["samples"] if s["start_epoch_ms"] != obs["start_epoch_ms"]]
        name = seen["name"]
        if seen["overkill"]:
            clears = [s for s in peers if s["outcome"] == "clear" and s["damage"]]
            if clears:
                count = len({s["start_epoch_ms"] for s in clears})
                noun = "clear" if count == 1 else "clears"
                results.append({
                    "text": f"{name} also dealt player damage on {count} other recorded {noun}.",
                    "evidence": [_reference(obs, seen["overkill"]["event"]),
                                 _reference(clears[0], clears[0]["damage"]["event"])],
                })
        if seen["cast"] is None:
            continue
        casts = [s for s in peers if s["cast"]]
        count = len({s["start_epoch_ms"] for s in casts})
        if count < 2:
            continue
        first = min(casts, key=lambda s: s["cast"]["time_ms"])
        last = max(casts, key=lambda s: s["cast"]["time_ms"])
        low, high = first["cast"]["time_ms"], last["cast"]["time_ms"]
        current = seen["cast"]["time_ms"]
        cast_results.append((current, {
            "text": f"First recorded {name} cast at {current / 1000:.1f}s. "
                    f"Across {count} other pulls the first recording ranged from {low / 1000:.1f}s "
                    f"to {high / 1000:.1f}s.",
            "evidence": list(dict.fromkeys([_reference(obs, seen["cast"]["event"]),
                                           _reference(first, first["cast"]["event"]),
                                           _reference(last, last["cast"]["event"])])),
        }))
    return results + [record for _, record in sorted(cast_results, key=lambda item: item[0])[:3]]


def _closing_losses(obs: Record) -> list[Record]:
    """Find the continuous tail of last deaths when the full roster has a recorded loss."""
    players = obs["players"]
    if obs["outcome"] != "wipe" or not players or len(players) < 2:
        return []
    if not obs["classified_roster"] or len(players) != obs["party_size"]:
        return []
    last_deaths = {death["player"]: death for death in obs["death_events"]}
    if set(last_deaths) != set(players):
        return []
    # A later death itself supersedes the older loss, even when no raise was logged.
    # A cast or resurrection after the last death also contradicts a terminal loss.
    for player, death in last_deaths.items():
        if (not 0 <= death["time_ms"] <= obs["duration_ms"]
                or obs["last_player_cast_ms"].get(str(player), -1) >= death["time_ms"]):
            return []
    if any(r["time_ms"] >= last_deaths[r["player"]]["time_ms"] for r in obs["recoveries"]):
        return []
    deaths = sorted(last_deaths.values(), key=lambda d: (d["time_ms"], d["event"]))
    end = deaths[-1]["time_ms"]
    if not 0 <= obs["duration_ms"] - end <= TERMINAL_WINDOW_MS:
        return []
    if obs["wipe_called_ms"] is not None and obs["wipe_called_ms"] <= end:
        return []
    start = len(deaths) - 1
    while start and deaths[start]["time_ms"] - deaths[start - 1]["time_ms"] <= LOSS_SEQUENCE_GAP_MS:
        start -= 1
    return deaths[start:]


def _terminal_loss(obs: Record, group: list[Record]) -> Record | None:
    """Explain a whole-roster loss only with paired lethal hits and player deaths."""
    if not group or len(group) != obs["party_size"]:
        return None
    if group[-1]["time_ms"] - group[0]["time_ms"] > DEATH_MATCH_MS:
        return None
    hits = [d["hit"] for d in group]
    if any(hit is None or hit["amount"] <= 0 or (hit["overkill"] or 0) <= 0 for hit in hits):
        return None
    sources = {(h["ability"], h["source"], d["killer_instance"] if d["killer_instance"] is not None else h["instance"])
               for d, h in zip(group, hits)}
    if len(sources) != 1:
        return None
    first_hit = min(hit["time_ms"] for hit in hits)
    if max(hit["time_ms"] for hit in hits) - first_hit > DEATH_MATCH_MS:
        return None
    if any(r["time_ms"] >= first_hit for r in obs["recoveries"]):
        return None
    name = obs["abilities"][hits[0]["ability"]]["name"]
    detail = (f"{name} dealt recorded overkill damage to all {len(group)} listed players "
              "immediately before their recorded deaths at the end of the pull.")
    return {
        "text": detail,
        "events": [{"first_ms": first_hit, "last_ms": group[-1]["time_ms"], "text": detail}],
        "context": [],
        "evidence": [_reference(obs, n) for d in group for n in (d["hit"]["event"], d["event"])],
    }


def _loss_groups(obs: Record, closing: list[Record]) -> list[Record]:
    """Group tightly spaced, distinct victims by the identifiers supporting each link."""
    groups: list[Record] = []
    latest: dict[tuple, Record] = {}
    for death in closing:
        hit, origin = death["hit"], death.get("status_origin")
        ability = death["killing_ability"]
        origin_id = None
        if hit and hit["amount"] > 0 and (hit["overkill"] or 0) > 0:
            ability = int(hit["ability"])
            kind, source_name = "hit", None
            refs = [hit["event"], death["event"]]
        elif origin:
            kind, source_name = "status", origin["name"]
            origin_id = origin["ability"]
            refs = [*origin["evidence"], death["event"]]
        elif ability is not None:
            kind, source_name = "credit", None
            refs = [death["event"]]
        else:
            continue
        name = obs["abilities"].get(str(ability), {}).get("name") or death["killing_name"]
        key = (kind, ability, origin_id)
        group = latest.get(key)
        time = death["time_ms"]
        if group is None or time - group["last_ms"] > CORROBORATION_WINDOW_MS:
            group = {"kind": kind, "ability": ability, "name": name, "origin": source_name,
                     "origin_id": origin_id,
                     "first_ms": time, "last_ms": time, "count": 0, "events": []}
            latest[key] = group
            groups.append(group)
        group["last_ms"] = time
        group["count"] += 1
        group["events"].extend(refs)
    return groups


def _major_losses(groups: list[Record]) -> list[Record]:
    totals: dict[int, Record] = {}
    for group in groups:
        row = totals.setdefault(group["ability"], {"name": group["name"], "count": 0, "confirmed": 0,
                                                   "origins": {}, "first_ms": group["first_ms"]})
        row["count"] += group["count"]
        if group["kind"] == "hit":
            row["confirmed"] += group["count"]
        if group["kind"] == "status":
            origins = row["origins"]
            origin = (group["origin_id"], group["origin"])
            origins[origin] = origins.get(origin, 0) + group["count"]
    return [row for row in totals.values() if row["count"] > 1]


def _describe_group(group: Record) -> str:
    name, count = group["name"], group["count"]
    noun = "death" if count == 1 else "deaths"
    if group["confirmed"] == count:
        return f"{name} killed {count}"
    for (_, origin), traced in group["origins"].items():
        if traced == count:
            return f"{origin} applied {name}, credited for {count} {noun}"
    text = f"FF Logs credits {name} for {count} {noun}"
    for (_, origin), traced in group["origins"].items():
        text += f" ({traced} traced to {origin})"
    return text


def _fight_clock(time_ms: int) -> str:
    minutes, remainder = divmod(time_ms, 60_000)
    return f"{minutes}:{remainder // 1_000:02d}.{remainder % 1_000 // 100}"


def _wave_event(group: Record) -> Record:
    name, count = group["name"], group["count"]
    noun = "death" if count == 1 else "deaths"
    if group["kind"] == "hit":
        finding = f"{name} killed {count}"
    elif group["kind"] == "status":
        finding = f'FF Logs credits {count} {noun} to {name}, applied earlier by {group["origin"]}'
    else:
        finding = f"FF Logs credits {name} for {count} {noun}"
    return {"first_ms": group["first_ms"], "last_ms": group["last_ms"], "text": finding + "."}


def _wave_text(event: Record) -> str:
    start, end = (_fight_clock(event[key]) for key in ("first_ms", "last_ms"))
    when = start if start == end else f"{start}–{end}"
    return f"At {when}, {event['text']}"


def _call_sequence(obs: Record, called: int, terminal: Record | None) -> Record:
    clock = _fight_clock(called)
    text = f"A wipe was explicitly called at {clock}."
    refs = [f'{obs["report_code"]}/fight {obs["fight_id"]}/wipeCalledTime']
    events = []
    if terminal:
        text += " " + terminal["text"]
        refs.extend(terminal["evidence"])
        events.extend(terminal["events"])
    else:
        # Preserve relevant observations before a call without attaching subsequent
        # reset deaths to that decision or treating a preceding hit as proof of intent.
        before = {d["player"]: d for d in obs["death_events"]
                  if d["time_ms"] >= 0 and 0 < called - d["time_ms"] <= LOSS_SEQUENCE_GAP_MS}
        for recovery in obs["recoveries"]:
            prior = before.get(recovery["player"])
            if prior and prior["time_ms"] <= recovery["time_ms"] <= called:
                del before[recovery["player"]]
        before = {p: d for p, d in before.items()
                  if not d["time_ms"] <= obs["last_player_cast_ms"].get(str(p), -1) <= called}
        for wave in _loss_groups(obs, sorted(before.values(), key=lambda d: (d["time_ms"], d["event"]))):
            if wave["kind"] in ("hit", "status") and wave["count"] >= 2:
                event = _wave_event(wave)
                events.append(event)
                text += " " + _wave_text(event)
                refs.extend(_reference(obs, n) for n in sorted(set(wave["events"])))
    events.append({"first_ms": called, "last_ms": called, "text": "A wipe was explicitly called."})
    return {"kind": "wipe_call", "summary": f"Called at {clock}.", "text": text,
            "events": events, "context": [], "evidence": refs}


def _wipe_sequence(obs: Record, closing: list[Record], terminal: Record | None) -> Record | None:
    if obs["outcome"] != "wipe":
        return None
    called = obs["wipe_called_ms"]
    if called is not None:
        return _call_sequence(obs, called, terminal)
    if terminal:
        name = obs["abilities"][closing[0]["hit"]["ability"]]["name"]
        return {"kind": "party_loss", "summary": f"{name} killed all {len(closing)} players.", **terminal}
    groups = _loss_groups(obs, closing)
    supported = [g for g in groups if g["count"] >= 2 and g["kind"] in ("hit", "status")]
    if not supported:
        return None
    # Distinct game IDs may share a display name. Preserve that distinction in
    # both the detailed chronology and the short totals.
    names: dict[str, set[int]] = {}
    for group in groups:
        names.setdefault(group["name"], set()).add(group["ability"])
    for group in groups:
        if len(names[group["name"]]) > 1:
            group["name"] += f' (ID {group["ability"]})'
    major = _major_losses(groups)
    strongest = sorted(major, key=lambda g: g["confirmed"] + sum(g["origins"].values()), reverse=True)[:2]
    summary = ". ".join(_describe_group(g) for g in sorted(strongest, key=lambda g: g["first_ms"])) + "."
    if len(major) > 2:
        summary += " Further losses in detail."
    events = [_wave_event(group) for group in groups]
    context = []
    unnamed = len(closing) - sum(g["count"] for g in groups)
    if unnamed:
        noun = "death" if unnamed == 1 else "deaths"
        context.append(f"The closing losses include {unnamed} {noun} with no recorded killing ability or linked lethal hit.")
    earlier = len(obs["death_events"]) - len(closing)
    if earlier:
        noun = "death" if earlier == 1 else "deaths"
        context.append(f"The pull had {earlier} earlier recorded {noun} outside this sequence.")
    context.append("Every listed player had a final recorded death, with no later cast or resurrection recorded for them.")
    refs = [n for g in groups for n in g["events"]] + [d["event"] for d in obs["death_events"]]
    details = [_wave_text(event) for event in events] + context
    return {"kind": "linked_losses", "summary": summary, "text": " ".join(details),
            "events": events, "context": context,
            "evidence": [_reference(obs, n) for n in sorted(set(refs))]}


def _unresolved_wipe(obs: Record, closing: list[Record]) -> str:
    if obs["players"] is None:
        return "Wipe. Player roster unavailable."
    deaths = obs["death_events"]
    if not deaths:
        return "Wipe. No player deaths recorded."
    if closing:
        unnamed = sum(d["killing_ability"] is None and not (d["hit"] and (d["hit"]["overkill"] or 0) > 0)
                      for d in closing)
        if unnamed == len(closing):
            noun = "death" if unnamed == 1 else "deaths"
            return f"Wipe. No killing ability recorded for the {unnamed} closing {noun}."
        return f"Wipe. {len(closing)} closing deaths. No confirmed multi-player damage sequence."
    if len(deaths) == 1 and deaths[0]["killing_name"]:
        return f'Wipe. Wipe trigger unknown · {deaths[0]["killing_name"]} recorded for 1 death.'
    return "Wipe. The recorded deaths do not establish a closing loss sequence."


def _health_sample(record: Record) -> str:
    hp = f'{record["hp"]:,}'
    if record["max_hp"] is not None:
        hp += f'/{record["max_hp"]:,}'
    return hp + " HP"


def _describe_death(obs: Record, death: Record) -> Record:
    refs = []
    parts = []
    if death["killing_name"] is not None:
        parts.append(f'FF Logs identifies {death["killing_name"]} as the killing ability.')
    if death["killer"] is not None:
        parts.append(f'The recorded source was actor {death["killer"]}.')
    origin = death.get("status_origin")
    if origin:
        parts.append(f'{origin["name"]} applied the status credited with this death.')
        refs.extend(origin["evidence"])
    hit = death["hit"]
    if hit:
        name = obs["abilities"][hit["ability"]]["name"]
        prior = hit.get("preceding_hit")
        if prior:
            previous_name = obs["abilities"][prior["ability"]]["name"]
            gap = (hit["time_ms"] - prior["time_ms"]) / 1000
            parts.append(f'{previous_name} recorded {prior["amount"]:,} damage {gap:.3f}s before {name}.')
            cast = prior.get("cast_health")
            if cast:
                parts.append(f'The {previous_name} cast sampled {_health_sample(cast)}.')
                refs.append(cast["event"])
            if prior["hp"] is not None:
                parts.append(f'The {previous_name} damage packet sampled {_health_sample(prior)}.')
            refs.append(prior["event"])
        cast = hit.get("cast_health")
        if cast:
            parts.append(f'The {name} cast sampled {_health_sample(cast)}.')
            refs.append(cast["event"])
        interval = death["time_ms"] - hit["time_ms"]
        text = f'{name} recorded {hit["amount"]:,} damage {interval} ms before death'
        if hit["overkill"] is not None and hit["overkill"] > 0:
            text += f' with {hit["overkill"]:,} overkill'
        parts.append(text + ".")
        if hit["absorbed"] is not None:
            parts.append(f'The hit records {hit["absorbed"]} shield absorption.')
        if hit["mitigated"] is not None:
            parts.append(f'The hit records {hit["mitigated"]} mitigated damage.')
        if hit["hp"] is not None:
            parts.append(f"The accompanying health sample was {_health_sample(hit)}.")
        refs.append(hit["event"])
    heal = death["heal"]
    if heal:
        interval = death["time_ms"] - heal["time_ms"]
        if heal["simulated"]:
            parts.append(f'FF Logs estimated healing of {heal["amount"]} HP {interval} ms before death.')
        else:
            parts.append(f'The last recorded positive heal restored {heal["amount"]} HP '
                         f'{interval} ms before death.')
        refs.append(heal["event"])
    refs.append(death["event"])
    return {
        "kind": "death", "player_id": death["player"], "killing_name": death["killing_name"],
        "time_ms": death["time_ms"],
        "text": " ".join(parts),
        "evidence": [_reference(obs, n) for n in sorted(set(refs))],
    }


def _timeline(obs: Record) -> list[Record]:
    timeline = []
    for _, record in sorted(obs["abilities"].items()):
        cast = record["cast"]
        if cast:
            timeline.append({"kind": "cast", "time_ms": cast["time_ms"], "text": f'First recorded enemy cast of {record["name"]}.',
                             "evidence": [_reference(obs, cast["event"])]})
    timeline.extend(_describe_death(obs, death) for death in obs["death_events"])
    called = obs["wipe_called_ms"]
    if called is not None:
        timeline.append({"kind": "wipe_call", "time_ms": called, "text": "A wipe was explicitly called.",
                         "evidence": [f'{obs["report_code"]}/fight {obs["fight_id"]}/wipeCalledTime']})
    timeline.sort(key=lambda entry: entry["time_ms"])
    return timeline


def analyse(observation: Record, knowledge: Record) -> Record:
    """Describe a pull using direct event references and comparisons with other starts."""
    obs = observation
    outcome, called = obs["outcome"], obs["wipe_called_ms"]
    closing = _closing_losses(obs)
    terminal = _terminal_loss(obs, closing)
    sequence = _wipe_sequence(obs, closing, terminal)
    closing_deaths = set()
    if sequence and sequence["kind"] in {"linked_losses", "party_loss"}:
        closing_deaths = {death["event"] for death in closing}
        sequence["closing_deaths"] = len(closing_deaths)
        if attack := closing_attack(obs, closing, knowledge.get("cast_pulls", ())):
            remaining = [d for d in closing if d["event"] not in attack["death_events"]]
            attack["other_losses"] = [_wave_event(group) for group in _loss_groups(obs, remaining)]
            sequence["closing_attack"] = attack
    overlaps = overlap_findings(obs, knowledge.get("overlap_pulls", []), closing_deaths=closing_deaths)
    context = nearby_casts(obs, overlaps)
    statuses = nearby_statuses(obs, overlaps)
    for group in statuses:
        group["evidence"] = [_reference(obs, n) for n in group.pop("events")]
    for cast in context:
        for kind in ("cast", "damage", "origin"):
            cast[kind + "_evidence"] = [_reference(obs, n) for n in cast.pop(kind + "_events")]
        cast["evidence"] = cast["cast_evidence"] + cast["damage_evidence"]
    attack = (sequence or {}).get("closing_attack")
    towers = tower_maps(obs, knowledge.get("cast_pulls", ()), attack)
    if attack:
        # A local closing cast can earn a replay on its own. Naming a missed
        # tower also requires the same pattern on independent comparable pulls.
        missed = next((tower for tower in towers if attack["possible_soak"] and tower["comparison_evidence"]
                       and tower["anchor"]["event"] == attack["preceding"]["event"]), None)
        attack["missed_tower_soak"] = missed is not None
        if missed:
            event = missed["anchor"]["event"]
            frame = next(f for f in missed["map_frames"] if any(c["event"] == event for c in f["casts"]))
            peers = compatible_peers(obs, knowledge.get("cast_pulls", ()))
            waves = soak_waves(obs, list(positioned_waves(obs["resolved_casts"])))
            if assignment := usual_soaker(obs, event, waves, peers, missed["radius_estimate"], frame):
                attack["usual_soaker"] = assignment
    summaries = {"clear": "Clear.", "wipe": "", "incomplete": "Pull still in progress.",
                 "unknown": "Encounter outcome unknown."}
    summary = summaries[outcome]
    limitations = []
    if outcome == "wipe":
        summary = "Wipe. " + sequence["summary"] if sequence else _unresolved_wipe(obs, closing)
        limitations.append("Spoken assignments and the party’s intent before a wipe call are unknown.")
    if obs["death_events"]:
        limitations.append("Healing, shield absorption, mitigation and HP are shown where recorded. "
                           "The timing of an attached HP sample relative to damage application is uncertain.")
    if obs["players"] is None:
        limitations.append("The friendly player roster is unavailable. Player deaths cannot be counted.")
    elif not obs["classified_roster"]:
        limitations.append("Some listed friendly actors lack a player subtype. Whole-party coverage is uncertain.")
    elif obs["party_size"] is None:
        limitations.append("Party size is unavailable. Death counts cover the listed players.")
    elif len(obs["players"]) != obs["party_size"]:
        limitations.append("The listed player count differs from the reported party size. "
                           "Death observations cover listed players only.")
    if not obs["enemy_roster_known"]:
        limitations.append("The enemy NPC roster is unavailable. Enemy abilities cannot be identified.")
    circles = radial_findings(obs, knowledge.get("radial_pulls", []))
    attach_cast_reaches(circles, obs, knowledge.get("reach_pulls", []))
    attach_avoidable_hits(circles, obs, knowledge.get("reach_pulls", []))
    areas = area_maps(obs, knowledge.get("area_pulls", ()))
    if sequence and (losses := opening_avoidable_losses(areas, closing)):
        sequence["opening_avoidable_losses"] = losses
    return {
        "outcome": outcome, "summary": summary,
        "deaths": len(obs["death_events"]) if obs["players"] is not None else None,
        "root_cause": None, "responsibility": None, "wipe_sequence": sequence,
        "terminal_event": terminal["text"] if terminal else None,
        "terminal_evidence": terminal["evidence"] if terminal else [],
        "wipe_called": called is not None, "timeline": _timeline(obs), "overlaps": overlaps,
        "nearby_casts": context,
        "nearby_statuses": statuses,
        "radial_findings": circles,
        "tower_maps": towers,
        "avoidable_maps": areas,
        "map_deaths": obs.get("map_deaths", []),
        "comparisons": _comparisons(obs, knowledge), "limitations": limitations,
    }
