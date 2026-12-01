"""Find spatial hits the same living party avoided on a comparable clear."""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from operator import itemgetter
from typing import Any

from .cast_context import CONTEXT_MS, cast_waves, primary_casts
from .overlap import compatible_peers

Record = dict[str, Any]


def _live_events(point: Record) -> list[int]:
    # Two percentages can disagree while every original reading still shows life.
    samples = point.get("readings", [point])
    return [s["event"] for s in samples] if all((s.get("hp") or 0) > 0 for s in samples) else []


def _live_party(pull: Record, at: int) -> tuple[int, list[int]] | None:
    """Bracket the cast for every roster member and date how long the common evidence extends."""
    references = []
    until = at + CONTEXT_MS
    for player in pull["players"]:
        track = pull.get("map_health", {}).get(str(player), [])
        i = bisect_right(track, at, key=itemgetter("time_ms"))
        if not i or at - track[i - 1]["time_ms"] > CONTEXT_MS:
            return None
        before = track[i - 1]
        earlier = _live_events(before)
        if not earlier:
            return None
        # A previous life cannot provide either end of the bracket. Include a
        # measured zero even when the confirming death record was delayed.
        changes = (d["time_ms"] for field in ("map_deaths", "map_zero_hp") for d in pull.get(field, [])
                   if d["player"] == player and (d.get("end_ms") is None or d["end_ms"] >= before["time_ms"]))
        stop = min(at + CONTEXT_MS + 1, min(changes, default=at + CONTEXT_MS + 1))
        last = at
        later = []
        end = bisect_right(track, stop - 1, key=itemgetter("time_ms"))
        for point in track[i:end]:
            positive = _live_events(point)
            if not positive:
                break
            last, later = point["time_ms"], positive
        if not later:
            return None
        until = min(until, last)
        references.extend([*earlier, *later])
    return until, sorted(set(references))


def _cast_groups(casts: Iterable[Record]) -> dict[tuple[int, int, int], list[Record]]:
    groups: dict[tuple[int, int, int], list[Record]] = defaultdict(list)
    for cast in casts:
        groups[cast["time_ms"], cast["source"], cast["ability"]].append(cast)
    return groups


def clear_cast_groups(pull: Record) -> list[Record]:
    """Index original cast occurrences before looking for a favourable outcome."""
    if (pull["outcome"] != "clear" or not pull.get("classified_roster") or not pull.get("map_health")
            or len(pull.get("players") or []) != pull.get("party_size")):
        return []
    result = []
    for (at, source, ability), casts in _cast_groups(pull.get("resolved_casts", [])).items():
        group: Record = {"time_ms": at, "source": source, "ability": ability, "count": len(casts)}
        if (all(c.get("position") is not None and c.get("hit_players") == 0 and not c["hits"] for c in casts)
                and (len(casts) == 1 or cast_waves(casts).get((source, ability)) == len(casts))):
            if live := _live_party(pull, at):
                end, lives = live
                group.update(live_until_ms=end, events=[*(c["event"] for c in casts), *lives])
        result.append(group)
    return result


def _survival_sources(hit: Record, outcome: Record | None, track: list[Record]) -> list[int]:
    """The damage target itself must retain positive HP in this life."""
    if (outcome is None or hit.get("death_event") is not None or outcome.get("death_event") is not None
            or type(hit.get("time_ms")) is not int):
        return []
    after = outcome.get("after") or {}
    if (after.get("event") != hit["event"] or after.get("time_ms") != hit["time_ms"]
            or (after.get("hp") or 0) <= 0):
        return []
    if outcome.get("after_conflict_events"):
        index = bisect_right(track, hit["time_ms"], key=itemgetter("time_ms"))
        if index and track[index - 1]["time_ms"] == hit["time_ms"]:
            return _live_events(track[index - 1])
        return []
    return [hit["event"]]


def _refs(pull: Record, events: Iterable[int]) -> list[str]:
    return [f'{pull["report_code"]}/fight {pull["fight_id"]}/event {n}' for n in events]


def _clear_witnesses(at: int, delay: int, subject_times: list[int],
                     controls: list[tuple[Record, list[Record]]]) -> list[str]:
    evidence = []
    for peer, groups in controls:
        matches = [g for g in groups if abs(g["time_ms"] - at) <= CONTEXT_MS]
        if len(matches) != 1:
            continue
        group, = matches
        peer_time = group["time_ms"]
        # Match in both directions before inspecting the outcome. A single
        # empty cast cannot stand in for two different casts in the subject.
        if ([t for t in subject_times if abs(t - peer_time) <= CONTEXT_MS] == [at]
                and "events" in group and group["live_until_ms"] >= peer_time + delay):
            evidence.extend(_refs(peer, group["events"]))
    return evidence


def attach_avoidable_hits(findings: list[Record], subject: Record, peers: Iterable[Record]) -> None:
    """Annotate survived applications only when a clear avoided the entire matching cast or wave."""
    if (not findings or not subject.get("classified_roster")
            or len(subject.get("players") or []) != subject.get("party_size")):
        return
    originals = _cast_groups(subject.get("resolved_casts", []))
    times: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for (at, source, ability), group in originals.items():
        times[source, ability, len(group)].append(at)
    controls: dict[tuple[int, int, int], list[tuple[Record, list[Record]]]] = defaultdict(list)
    for peer in compatible_peers(subject, peers):
        groups: dict[tuple[int, int, int], list[Record]] = defaultdict(list)
        for group in peer.get("clear_cast_groups", []):
            groups[group["source"], group["ability"], group["count"]].append(group)
        for key, occurrences in groups.items():
            controls[key].append((peer, occurrences))

    for finding in findings:
        for frame in finding["map_frames"]:
            at = frame["time_ms"]
            outcomes = {o["hit_event"]: o for o in frame.get("health_outcomes", [])}
            displayed: dict[tuple[int, int], list[Record]] = defaultdict(list)
            for cast in primary_casts(frame["casts"], finding["anchor"]["event"]):
                displayed[cast["source"], cast["ability"]].append(cast)
            for (source, ability), casts in displayed.items():
                cast_events = {c["event"] for c in casts}
                if (not all(c.get("footprint") and c.get("hit_players") == len({h["player"] for h in c["hits"]})
                            for c in casts)
                        or cast_events != {c["event"] for c in originals.get((at, source, ability), [])}):
                    continue
                hits: dict[int, list[Record]] = defaultdict(list)
                for cast in casts:
                    for hit in cast["hits"]:
                        hits[hit["player"]].append(hit)
                key = source, ability, len(casts)
                for player, target_hits in hits.items():
                    track = subject.get("map_health", {}).get(str(player), [])
                    survival = [_survival_sources(h, outcomes.get(h["event"]), track) for h in target_hits]
                    if not all(survival):
                        continue
                    delay = max(h["time_ms"] for h in target_hits) - at
                    witnesses = _clear_witnesses(at, delay, times[key], controls[key])
                    if witnesses:
                        events = cast_events.union(*survival)
                        for hit in target_hits:
                            if (hit.get("amount") or 0) > 0:
                                hit["avoidable_evidence"] = [*_refs(subject, sorted(events)), *witnesses]
