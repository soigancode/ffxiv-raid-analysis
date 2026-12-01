"""Count recurring attack packets and debuffs observed after a status carrier's loss."""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from .overlap import compatible_peers
from .packet_evidence import logged_duration_ms

Record = dict[str, Any]
Occurrence = tuple[Record, Record]
Signature = tuple[int, int, int]


@dataclass(frozen=True)
class _Witness:
    pull: int
    start: int
    attack: str
    effect: str
    duration: int | float | None
    refs: tuple[str, ...]


def _witnesses(pull: Record, carrier: Record) -> Iterable[tuple[Signature, _Witness]]:
    packet = carrier.get("followup")
    if not packet or (carrier["removal_ms"], carrier["removal_event"]) >= (packet["time_ms"], packet["event"]):
        return
    player = carrier["player"]
    hits = [hit for hit in packet["hits"] if hit["player"] == player and (hit["amount"] or 0) > 0]
    if len(hits) != 1:
        return
    hit, = hits
    effects = defaultdict(list)
    for effect in packet["effects"]:
        if effect["player"] == player and effect.get("kind") in ("applydebuff", "refreshdebuff"):
            effects[effect["ability"]].append(effect)
    prefix = f'{pull["report_code"]}/fight {pull["fight_id"]}/event '
    for ability, changes in effects.items():
        if len(changes) != 1:
            continue
        effect, = changes
        if not packet["time_ms"] <= effect["time_ms"] <= hit["time_ms"]:
            continue
        events = [carrier["application_event"], carrier["removal_event"], packet["event"], hit["event"], effect["event"]]
        yield ((packet["source"], packet["ability"], ability),
               _Witness(pull["fight_id"], pull["start_epoch_ms"], packet["name"], effect["name"],
                        logged_duration_ms(effect),
                        tuple(prefix + str(n) for n in sorted(set(events)))))


def _tally(occurrences: Iterable[Occurrence]) -> tuple[int, dict[Signature, list[_Witness]]]:
    removals: dict[tuple[int, int, int], tuple[Record, Record] | None] = {}
    for pull, episode in occurrences:
        for carrier in episode["carriers"]:
            if carrier["excluded"] or carrier["removal_event"] is None:
                continue
            key = pull["start_epoch_ms"], carrier["player"], carrier["removal_event"]
            if key not in removals:
                removals[key] = pull, carrier
            else:
                prior = removals[key]
                if prior and (prior[1]["application_event"] != carrier["application_event"]
                              or prior[1].get("followup") != carrier.get("followup")):
                    # Conflicting associations count as an observed loss without a verified packet.
                    removals[key] = None
    matches = defaultdict(list)
    for key in sorted(removals):
        pair = removals[key]
        if pair:
            for signature, witness in _witnesses(*pair):
                matches[signature].append(witness)
    return len(removals), matches


def consequence_summary(subject: Record, episode: Record, peer_episodes: Iterable[Occurrence]) -> list[Record]:
    """Require a subject witness and a majority of peer removals across distinct pull starts."""
    subject_count, observed = _tally([(subject, episode)])
    if not observed:
        return []
    candidates = [(p, ep) for p, ep in peer_episodes if ep["status"] == episode["status"]]
    eligible = {(p["report_code"], p["fight_id"], p["start_epoch_ms"])
                for p in compatible_peers(subject, (p for p, _ in candidates))}
    peer_count, matched = _tally((p, ep) for p, ep in candidates
                                 if (p["report_code"], p["fight_id"], p["start_epoch_ms"]) in eligible)
    result = []
    for (source, attack, effect), witnesses in sorted(observed.items()):
        peers = matched.get((source, attack, effect), [])
        if 2 * len(peers) <= peer_count:
            continue
        by_start = {}
        for peer in peers:
            by_start.setdefault(peer.start, peer)
        if len(by_start) < 3:
            continue
        durations = [w.duration for w in witnesses if w.duration is not None]
        peer_witnesses = [{"pull": w.pull, "evidence": list(w.refs)} for w in by_start.values()]
        refs = list(dict.fromkeys(ref for w in [*witnesses, *by_start.values()] for ref in w.refs))
        result.append({"source": source, "attack_id": attack, "effect_id": effect,
                       "attack_name": witnesses[0].attack, "effect_name": witnesses[0].effect,
                       "subject_matches": len(witnesses), "subject_removals": subject_count,
                       "peer_matches": len(peers), "peer_removals": peer_count, "peer_pulls": len(by_start),
                       "duration_range_ms": [min(durations), max(durations)] if durations else None,
                       "peer_witnesses": peer_witnesses, "evidence": refs})
    return result
