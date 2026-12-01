"""Acquire one operator-selected report and build revisioned results from its evidence."""

import hashlib
import json
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from itertools import groupby, pairwise
from typing import Any, Protocol

from . import engine
from .cache import response_expiry
from .mechanics.cast_context import CONTEXT_MS
from .mechanics.encounter_knowledge import match_facts
from .mechanics.packet_evidence import logged_duration_ms
from .reporting.map_geometry import CastCheck, iter_disputed_casts
from .reporting.time_format import elapsed_clock
from .storage import StorageError, Store

Record = dict[str, Any]


class ReportSource(Protocol):
    """Metadata, event pages and response cache information used by the importer."""

    response_headers: dict[str, str]
    request_started_at: float

    def report(self, code: str) -> Record: ...

    def event_page(self, code: str, fight_id: int, start: int | float,
                   end: int | float) -> tuple[list[Record], int | None]: ...


@dataclass(frozen=True)
class ImportedPulls:
    metadata_digest: str
    fight_ids: tuple[int, ...]


@dataclass(frozen=True)
class _CastExample:
    pull: int
    at: int
    control: str
    check: CastCheck

    @property
    def evidence_rank(self) -> int:
        if "cast_time" in self.check.position_sources:
            return 0
        if self.check.replay.disputed:
            return 1
        return 2 if self.check.logged.disputed else 3


@dataclass(frozen=True)
class GeometryNotice:
    summary: str
    link_text: str
    control: str
    log_view: bool

    def __str__(self) -> str:
        return f"{self.summary} {self.link_text}"


@dataclass
class ReportReview:
    results: list[Record]
    unavailable: list[int]
    total_pulls: int
    report_start_ms: int | None = None

    @cached_property
    def disputed_casts(self) -> dict[tuple[int, int], list[_CastExample]]:
        """Group all appearances of a cast, including comparison-only warnings."""
        casts = defaultdict(list)
        for result in self.results:
            pull = result["pull"]
            for index, finding in enumerate(result.get("radial_findings", [])):
                for step, at, check in iter_disputed_casts(finding):
                    control = f"map-{pull}-{index}-time-{step}"
                    casts[pull, check.cast["event"]].append(_CastExample(pull, at, control, check))
        return dict(casts)

    def geometry_notice(self, preferred_pull: int | None = None) -> GeometryNotice | None:
        if not self.disputed_casts:
            return None
        examples = [min(group, key=lambda e: e.evidence_rank) for group in self.disputed_casts.values()]
        local = [e for e in examples if e.check.position_sources]
        abilities = {e.check.cast["ability"] for group in self.disputed_casts.values()
                     for e in group if e.check.comparison_disputed}
        parts = []
        if local:
            count = len(local)
            direct = sum("cast_time" in e.check.position_sources for e in local)
            noun = "cast" if count == 1 else "casts"
            parts.append(f"AoE position conflicts on {count} {noun} ({direct} with cast-time coordinates, "
                         f"{count - direct} with estimates or earlier coordinates only).")
        if abilities:
            count = len(abilities)
            noun = "ability" if count == 1 else "abilities"
            parts.append(f"Cross-pull radius evidence conflicts for {count} {noun}.")
        example = min(local or examples, key=lambda e: (e.pull != preferred_pull, e.pull, e.at, e.check.cast["event"]))
        cast = example.check.cast
        prompt = "Inspect" if local else "Inspect comparison evidence in"
        detail = (f'{prompt} Pull {example.pull} at {elapsed_clock(example.at, precise=True)} · '
                  f'{cast["name"]} (event {cast["event"]}).')
        return GeometryNotice(" ".join(parts), detail, example.control,
                              example.check.logged.disputed and not example.check.replay.disputed)


def player_label(player_id: int | None, player_names: dict[int, str]) -> str:
    if player_id is None:
        return "Player"
    name = player_names.get(player_id)
    if not name:
        return f"Player {player_id}"
    if list(player_names.values()).count(name) > 1:
        return f"{name} (actor {player_id})"
    return name


def short_player_labels(roster: dict[int, str]) -> dict[int, str]:
    """Use a first name when it identifies just one player in the pull."""
    given = {player: name.split()[0] for player, name in roster.items() if name.strip()}
    counts = Counter(name.casefold() for name in given.values())
    labels = {}
    for player, first in given.items():
        words = roster[player].split()
        if len(words) == 2 and words[1][0].isalpha() and counts[first.casefold()] == 1:
            labels[player] = first
        else:
            labels[player] = player_label(player, roster)
    return labels


def event_text(event: Record, player_names: dict[int, str]) -> str:
    if event.get("kind") != "death":
        return event["text"]
    actor = player_label(event.get("player_id"), player_names)
    return f"{actor} died. {event['text']}".rstrip()


def sequence_rows(sequence: Record) -> Iterator[tuple[int, str]]:
    """Keep the start and exact span of each recorded group on one timeline row."""
    for event in sorted(sequence.get("events", []), key=lambda e: e["first_ms"]):
        start = event["first_ms"]
        span = event["last_ms"] - start
        text = event["text"]
        if span:
            text += f" ({span} ms span)"
        yield start, text


def overlap_text(finding: Record, names: dict[int, str]) -> list[str]:
    """Describe the victims, the possible origins and the matched survival evidence separately."""
    labels = [player_label(p, names) for p in finding["players"]]
    victims = " and ".join([", ".join(labels[:-1]), labels[-1]]) if len(labels) > 1 else labels[0]
    elapsed = (finding["second_ms"] - finding["first_ms"]) / 1000
    effect = finding["status"]
    observed = (f"{victims} died from the second {finding['name']}. The casts were {elapsed:.3f} s "
                f"apart while {effect} from the first was active.")
    if isinstance(finding.get("duration_ms"), (int, float)):
        observed += f" Its recorded duration was {finding['duration_ms'] / 1000:g} s."
    hits = finding.get("lethal_damage", [])
    if {h["player"] for h in hits} == set(finding["players"]) and all(h["amount"] > h["max_hp"] for h in hits):
        low, high = min(h["amount"] for h in hits), max(h["amount"] for h in hits)
        totals = f"{low:,}" if low == high else f"{low:,}–{high:,}"
        observed += f" The second hit dealt {totals} including overkill, enough to kill even at full HP."
    paragraphs = [observed]
    first, second = finding.get("first_carrier"), finding.get("second_carrier")
    if first is not None and second is not None:
        paragraphs.append(f"{finding['carrier_status']} ended on {player_label(first, names)} just "
                          f"before the first cast and on {player_label(second, names)} just before the second.")
    clears = finding["clears"]
    if clears:
        examples = ", ".join(f"pull {c['pull']} ({c['gap_ms'] / 1000:.3f} s)" for c in clears)
        paragraphs.append(f"The same players survived both hits after the effect wore off before the "
                          f"second cast in {examples}.")
    else:
        paragraphs.append("A matching clear demonstrating how these players could survive both hits is unavailable.")
    return paragraphs


def enemy_label(source: int, names: dict[int, str], *, disambiguate: bool = True) -> str:
    actor = names.get(source) or f"Enemy {source}"
    if disambiguate and source in names and list(names.values()).count(actor) > 1:
        actor += f" (actor {source})"
    return actor


def _cast_text(group: Record, names: dict[int, str]) -> str:
    actor = enemy_label(group["source"], names)
    count = group["count"]
    casts = f" ×{count}" if count > 1 else ""
    hits = group["hit_players"]
    if hits is None:
        victims = "Player hit count unknown"
    elif hits:
        victims = f"{hits} {'player' if hits == 1 else 'players'} hit"
    else:
        victims = "No linked player hits"
    parts = [actor, f"{group['name']}{casts}", victims]
    if group.get("distance_range") is not None:
        low, high = group["distance_range"]
        distance = str(low) if low == high else f"{low}–{high}"
        parts.append(f"Cast origin {distance} log units from the overlap casts")
    return " · ".join(parts)


def remaining_effect_ms(removal: Record) -> float | None:
    """Read the original application timer at the instant the carrier's debuff ended."""
    effect = removal["active_effect"]
    if effect is None:
        return None
    duration = logged_duration_ms(effect)
    elapsed = removal["time_ms"] - effect["time_ms"]
    if duration is None or not 0 <= elapsed < duration:
        return None
    return duration - elapsed


def _removal_text(removal: Record, names: dict[int, str]) -> str:
    target = player_label(removal["player"], names)
    dispel = removal["dispel"]
    if dispel:
        source = dispel["source"]
        actor = (player_label(source, names) if source in names else
                 f"actor {source}" if source is not None else "an unidentified source")
        detail = f"{dispel['name']} from {actor} dispelled {removal['name']} on {target}."
    else:
        detail = f"{removal['name']} ended on {target}. FF Logs records no matching dispel."
    effect = removal["active_effect"]
    if effect:
        delta = (removal["time_ms"] - effect["time_ms"]) / 1000
        detail += f" {effect['name']} had been active for {delta:.3f} s"
        remaining = remaining_effect_ms(removal)
        if remaining is not None:
            detail += f", with {remaining / 1000:.3f} s left on its logged timer"
        detail += "."
    return detail


def _outward_waves(casts: list[Record], enemies: dict[int, str]) -> list[tuple[int, str, list[str]]]:
    """Describe successive multi-cast groups measured against the same closing casts."""
    times = {ref: cast["time_ms"] for cast in casts for ref in cast.get("cast_evidence", [])}
    by_ability = defaultdict(list)
    for cast in sorted(casts, key=lambda c: c["time_ms"]):
        by_ability[cast["source"], cast["ability"]].append(cast)
    summaries = []
    for (source, _), groups in by_ability.items():
        # Keep absent or changed measurement references as breaks in the sequence.
        for refs, run in groupby(groups, key=lambda g: tuple(g.get("origin_evidence", []))):
            waves = list(run)
            if (len(waves) < 3 or len(refs) < 2 or any(ref not in times for ref in refs)
                    or any(g["count"] < 2 or not g.get("distance_range")
                           or len(set(g["cast_evidence"])) < g["count"] for g in waves)):
                continue
            first, last = waves[0], waves[-1]
            # A first/second pair can have disjoint display windows. Require all
            # waves to be visible around at least one particular recorded cast.
            if not any(last["time_ms"] - CONTEXT_MS <= times[ref] <= first["time_ms"] + CONTEXT_MS for ref in refs):
                continue
            if any(a["time_ms"] >= b["time_ms"] or a["distance_range"][1] >= b["distance_range"][0]
                   for a, b in pairwise(waves)):
                continue
            counts = ", ".join(str(g["count"]) for g in waves)
            text = (f"{enemy_label(source, enemies)} · {first['name']} in {len(waves)} waves "
                    f"({counts} casts), each farther from the overlapping casts.")
            if all(g["hit_players"] == 0 and not g["damage_evidence"] for g in waves):
                text += " No linked player hits in these waves."
            evidence = dict.fromkeys([ref for g in waves for ref in g["evidence"]] + list(refs))
            summaries.append((first["time_ms"], text, list(evidence)))
    return summaries


def mechanic_timeline(result: Record) -> list[tuple[int, str, list[str]]]:
    """Interleave the cited casts and status changes surrounding a closing overlap."""
    enemies = result.get("enemy_names", {})
    casts = result.get("nearby_casts", [])
    rows = _outward_waves(casts, enemies)
    rows.extend(
        (cast["time_ms"], _cast_text(cast, enemies),
         list(dict.fromkeys(cast["evidence"] + cast.get("origin_evidence", []))))
        for cast in casts
    )
    for status in result.get("nearby_statuses", []):
        count = len(status["players"])
        text = f"{status['name']} applied to {count} {'player' if count == 1 else 'players'}."
        rows.append((status["time_ms"], text, status["evidence"]))
    names = {**enemies, **result.get("player_names", {})}
    seen = set()
    for finding in result.get("overlaps", []):
        if finding.get("closing"):
            for removal in finding.get("carrier_removals", []):
                detail = _removal_text(removal, names)
                key = (removal["event"], detail)
                if key not in seen:
                    rows.append((removal["time_ms"], detail, removal["evidence"]))
                    seen.add(key)
    return sorted(rows, key=lambda row: row[0])


def wipe_coverage(results: Iterable[Record]) -> str:
    """Count each recorded wipe once, at the level of evidence its ending supports."""
    counts: Counter[str] = Counter()
    for result in results:
        if result["outcome"] == "wipe":
            finding = result.get("wipe_sequence")
            counts[finding["kind"] if finding else "unresolved"] += 1
    if not counts:
        return ""
    labels = {
        "party_loss": "with a whole-party loss to one ability",
        "linked_losses": "with linked deaths",
        "wipe_call": "with a recorded wipe call",
        "unresolved": "unresolved",
    }
    groups = [f"{counts[kind]} {label}" for kind, label in labels.items() if counts[kind]]
    return " · ".join([f"Wipe evidence ({counts.total()})", *groups])


def _metadata_digest(report: Record) -> str:
    data = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def variant_key(report: Record, fight: Record) -> str:
    # FF Logs does not promise an FFXIV patch or synchronisation mode in these
    # fields. Compare recorded timings within a report; never pool unknown eras.
    context = {
        "report": report["code"], "encounter": fight["encounterID"],
        "difficulty": fight["difficulty"], "echo": fight["hasEcho"], "size": fight["size"],
        "game_version": report["masterData"]["gameVersion"],
        "standard_composition": fight.get("standardComposition"),
    }
    if any(fight[key] is None for key in ("difficulty", "hasEcho", "size")):
        context["fight"] = fight["id"]
    return json.dumps(context, sort_keys=True, separators=(",", ":"))


def select_fights(report: Record, fight_id: int | None = None,
                  encounter_id: int | None = None, *, difficulty: int | None = None,
                  echo: bool | None = None) -> list[Record]:
    fights = [f for f in report["fights"] if f["encounterID"] > 0
              and (fight_id is None or f["id"] == fight_id)
              and (encounter_id is None or f["encounterID"] == encounter_id)
              and (difficulty is None or f["difficulty"] == difficulty)
              and (echo is None or f["hasEcho"] is echo)]
    if fight_id is not None and not fights:
        raise ValueError(f"No encounter pull {fight_id} matches this selection.")
    return sorted(fights, key=lambda f: f["id"])


def _events(client: ReportSource, code: str, fight: Record, *, require_reusable: bool) -> Iterator[Record]:
    cursor = fight["startTime"]
    while cursor is not None:
        events, cursor = client.event_page(code, fight["id"], cursor, fight["endTime"])
        if require_reusable:
            _expiry(client)
        yield from events


class TransientResponse(RuntimeError):
    """This API response can only be used during the current request."""


def _expiry(client: ReportSource) -> float | None:
    now = time.time()
    deadline = response_expiry(client.response_headers, request_started_at=client.request_started_at, now=now)
    if deadline is not None and deadline <= now:
        raise TransientResponse("FF Logs restricted reuse of the response.")
    return deadline


def _current_fight(report: Record, fight_id: int) -> Record:
    fight = next((f for f in report["fights"] if f["id"] == fight_id), None)
    if fight is None:
        raise StorageError(f"Pull {fight_id} is missing from the current metadata for {report['code']}.")
    return fight


def _retain_pull(db: Store, client: ReportSource, report: Record, fight: Record) -> None:
    code, fight_id = report["code"], fight["id"]
    # The complete metadata snapshot is stored once in reports. Keep only the
    # dimensions needed to detect a changed source alongside a pull's pages.
    source = {"report": {k: report[k] for k in ("revision", "segments", "endTime")}, "fight": fight}
    mutable = fight["inProgress"] is not False
    deadline = time.time() + 300 if mutable else None
    if not db.begin_pull(code, fight_id, source, fight["startTime"], refresh=mutable, expires_at=deadline):
        return
    cursor = db.pending_cursor(code, fight_id)
    while cursor is not None:
        events, next_cursor = client.event_page(code, fight_id, cursor, fight["endTime"])
        deadline = _expiry(client)
        if deadline is not None:
            db.restrict_expiry(code, fight_id, deadline)
        db.stage_page(code, fight_id, cursor, events, next_cursor)
        cursor = next_cursor
    with db.analysis_snapshot():
        # Another importer can update peer rosters while these pages are being
        # fetched. Use the metadata current at publication under the same lock.
        current = db.report(code)
        if current is None:
            raise StorageError(f"Report {code} changed during acquisition.")
        current_fight = _current_fight(current, fight_id)
        observation = engine.observe(current, current_fight, db.staged_events(code, fight_id))
        db.finish_pull(code, fight_id, variant_key(current, current_fight), observation)


def import_report(db: Store, client: ReportSource, code: str, *, retain: bool = True,
                  fight_id: int | None = None, encounter_id: int | None = None,
                  difficulty: int | None = None, echo: bool | None = None,
                  require_reusable: bool = False) -> ImportedPulls:
    report = client.report(code)
    fights = select_fights(report, fight_id, encounter_id, difficulty=difficulty, echo=echo)
    def reobserve(fight: Record, events: Iterable[Record]) -> tuple[str, Record]:
        return variant_key(report, fight), engine.observe(report, fight, events)

    db.reconcile_report(code, report, expires_at=_expiry(client) if retain or require_reusable else None,
                        reobserve=reobserve)
    for fight in fights:
        if retain:
            _retain_pull(db, client, report, fight)
        else:
            obs = engine.observe(report, fight, _events(client, code, fight, require_reusable=require_reusable))
            db.record_transient_pull(code, fight["id"], variant_key(report, fight), obs)
    return ImportedPulls(_metadata_digest(report), tuple(fight["id"] for fight in fights))


def _reextract(db: Store, pulls: list[tuple[str, int]], *, variants: set[str] | None = None) -> None:
    sources: dict[tuple[str, int], tuple[Record, Record, str]] = {}
    for code, group in groupby(pulls, key=lambda key: key[0]):
        report = db.report(code)
        if report is None:
            raise StorageError(f"Missing report metadata for retained report {code}.")
        for _, fight_id in group:
            fight = _current_fight(report, fight_id)
            variant = variant_key(report, fight)
            # A change in the extractor can move a pull into or out of a group.
            if variants is None or variant in variants or db.variant(code, fight_id) in variants:
                sources[code, fight_id] = report, fight, variant

    def observations() -> Iterator[tuple[str, int, str, Record]]:
        for (code, fight_id), (report, fight, variant) in sources.items():
            obs = engine.observe(report, fight, db.raw_events(code, fight_id))
            yield code, fight_id, variant, obs

    if sources:
        db.replace_observations(observations(), targets=sources)


def knowledge_for(db: Store, variant: str) -> tuple[str, Record]:
    with db.analysis_snapshot():
        _reextract(db, db.stale_pulls(engine.OBSERVATION_VERSION), variants={variant})
        return _current_knowledge(db, variant)


def _current_knowledge(db: Store, variant: str) -> tuple[str, Record]:
    revision = db.revision(variant)
    cached = db.cached_knowledge(variant, engine.ENGINE_VERSION, revision)
    if cached is not None:
        return revision, cached
    revision, evidence = db.learning_input(variant)
    knowledge = engine.learn(obs for _, _, obs in evidence)
    db.save_knowledge(variant, engine.ENGINE_VERSION, revision, knowledge)
    return revision, knowledge


def results_for(db: Store, code: str, selection: ImportedPulls | None = None, *,
                detail: int | None = None) -> ReportReview:
    """Resolve metadata, evidence and results from one local snapshot."""
    with db.analysis_snapshot():
        report = db.report(code)
        if report is None:
            if selection is not None:
                raise ValueError(f"The snapshot for {code} expired or was removed. Run the import again.")
            raise ValueError(f"No retained report {code}. Run 'raid-analysis analyse {code}' online to fetch it again.")
        if selection is not None and selection.metadata_digest != _metadata_digest(report):
            raise ValueError(f"Report {code} changed after import. Run the analysis again.")
        encounters = select_fights(report)
        available = {fight_id for _, fight_id in db.pulls(code)}
        requested = available if selection is None else set(selection.fight_ids)
        if detail is not None:
            if detail not in requested or detail not in available:
                raise ValueError(f"Pull {detail} is unavailable in the selected evidence for {code}.")
            requested = {detail}
        fights = [f for f in encounters if f["id"] in requested and f["id"] in available]
        return ReportReview(
            results=_analyse_fights(db, report, fights),
            unavailable=sorted(requested - available),
            total_pulls=len(encounters),
            report_start_ms=int(report["startTime"]),
        )


def _actor_names(actors: Iterable[Record] | None) -> dict[int, str]:
    return {actor["id"]: actor["name"].strip() for actor in actors or ()
            if type(actor.get("id")) is int and isinstance(actor.get("name"), str) and actor["name"].strip()}


def _analyse_fights(db: Store, report: Record, fights: list[Record]) -> list[Record]:
    code = report["code"]
    # Finish updating all comparison inputs before any pull uses their revision.
    _reextract(db, db.stale_pulls(engine.OBSERVATION_VERSION, code=code),
               variants={variant_key(report, fight) for fight in fights})
    player_names = _actor_names(report["masterData"].get("actors"))
    npc_names = _actor_names(report["masterData"].get("npcs"))
    ability_names = {a["gameID"]: a["name"] for a in report["masterData"]["abilities"] or ()}
    results = []
    partitions: dict[str, tuple[str, Record]] = {}
    for fight in fights:
        fight_id = fight["id"]
        variant = db.variant(code, fight_id)
        if variant not in partitions:
            partitions[variant] = _current_knowledge(db, variant)
        revision, knowledge = partitions[variant]
        result = db.cached_analysis(code, fight_id, engine.ENGINE_VERSION, revision)
        observation = None
        if result is None:
            observation = db.observation(code, fight_id)
            result = engine.analyse(observation, knowledge)
            result.update(engine_version=engine.ENGINE_VERSION, knowledge_revision=revision)
            db.save_analysis(code, fight_id, engine.ENGINE_VERSION, revision, result)
        # Archived comparisons describe earlier encounters. Keep them out of the
        # current report's fit, wipe attribution and cached, source-linked evidence.
        archive = db.encounter_knowledge(report, fight)
        if archive:
            if observation is None:
                observation = db.observation(code, fight_id)
            history = match_facts(observation, archive, ability_names)
            if history:
                result = {**result, "encounter_history": history}
        jobs = engine.player_jobs(report, fight)
        enemies = {npc["id"] for npc in fight.get("enemyNPCs") or ()}
        enemies.update(cast["source"] for finding in result.get("radial_findings", [])
                       for frame in finding.get("map_frames", []) for cast in frame["casts"])
        results.append({**result, "pull": fight_id, "encounter": fight["name"],
                        "duration_ms": int(fight["endTime"] - fight["startTime"]),
                        "player_jobs": jobs,
                        "player_names": {player: player_names[player] for player in jobs if player in player_names},
                        "enemy_names": {enemy: npc_names[enemy] for enemy in enemies if enemy in npc_names}})
    return results


def rebuild(db: Store) -> int:
    """Re-extract available downloads and rebuild knowledge from current observations."""
    with db.analysis_snapshot():
        # A stale observation with cleared pages must also be attempted, so
        # the caller receives the report to reimport before relying on a rebuild.
        pulls = sorted(set(db.rebuildable_pulls()) | set(db.stale_pulls(engine.OBSERVATION_VERSION)))
        _reextract(db, pulls)
        for variant in sorted({db.variant(code, fight_id) for code, fight_id in db.pulls()}):
            _current_knowledge(db, variant)
        return len(pulls)
